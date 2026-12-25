#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 工程实践确定性线索（agent_practice）。

只读扫描被审项目的代码/配置/测试/CI，输出若干"线索"供审计员参考：
- 线索不是结论：未命中不代表项目没有该实践（可能写在文档、外部系统或用了别的命名）；
  命中也不等于已正确实现，仍需按 rubric 取 E1+ 证据并走五问。
- 不计入 A/B/C、不改变 complete 门槛、不进入 required_deep_checks。
- 每类线索映射到现有 rubric 检查项，只作取证提示。
"""

from __future__ import annotations

import re

from pathlib import Path

from .core import CODE_EXTS, is_secret_like_name, is_test_path, iter_files, read_text, redact_text
from .agentguard_supply_parse import scrub_sensitive

_MAX_FILES = 1500
_MAX_BYTES = 300_000
_MAX_HITS_PER_CUE = 8
_SNIPPET_CHARS = 110
_SCAN_EXTS = CODE_EXTS | {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg"}
_EXTRA_SCAN_NAMES = {".importlinter", "makefile", "justfile"}
_RUNTIME_TOPS = {"audits", "bench_work", "dist", "outputs", "output", "archive", "runs", "node_modules"}

_DOC_PATH_RE = re.compile(
    r"(^|/)(readme[^/]*\.md|agents\.md|claude\.md|contributing[^/]*\.md)$",
    re.I,
)
_CI_PATH_RE = re.compile(
    r"(\.github/workflows/|(^|/)\.gitlab-ci\.ya?ml$|(^|/)(jenkinsfile|makefile|tox\.ini|\.pre-commit-config\.yaml|justfile|ci/)"
    r"|(^|/)(pyproject\.toml|package\.json)$)",
    re.I,
)

CUE_SPECS = [
    {
        "id": "tool_contract",
        "title": "工具契约：入参 schema、结构化结果、错误类型、超时、读写分离",
        "why": "工具是模型与真实世界的契约：公开接口应比底层服务更窄，带严格入参校验、显式错误、超时与副作用区分。",
        "maps_to": ["rel-tool-perm", "rel-external", "data-idempotency"],
        "pattern": re.compile(
            r"(input_schema|json_schema|jsonschema|pydantic|BaseModel|@tool\b|tool_schema|"
            r"\"parameters\"\s*:|parameters\s*=\s*\{|error_type|ToolError|requires_approval|read_only)",
            re.I,
        ),
    },
    {
        "id": "bounded_loop",
        "title": "有界循环：轮次/时长/token 上限与重复失败停机",
        "why": "循环必须有代码写死的上限（轮次、时长、token/费用）、可衡量的成功条件、失败停机与升级人工通道。",
        "maps_to": ["rel-bounded-loop", "eff-budget", "rel-limits"],
        "pattern": re.compile(
            r"(max_iterations|max_turns|max_steps|max_attempts|max_retries|max_tokens|max_cost|"
            r"max_duration|step_limit|iteration_limit|circuit_breaker|escalat(e|ion)|stop_condition)",
            re.I,
        ),
    },
    {
        "id": "trajectory_eval",
        "title": "轨迹评估：除最终结果外，还检查工具选择、参数、顺序与交接",
        "why": "一段有说服力的文字回复不能证明外部动作真的发生；评估应同时覆盖结果与轨迹。",
        "maps_to": ["test-evals", "test-keypath", "obs-tracing"],
        "pattern": re.compile(
            r"(trajectory|tool_calls?\b|expected_tools|tool_choice|assert_tool|handoff|span_id|gen_ai\.evaluation)",
            re.I,
        ),
    },
    {
        "id": "eval_isolation",
        "title": "评测隔离：留出集/固定回归集与开发集分离，避免针对评测过拟合",
        "why": "同一评测集反复调参容易过拟合；应保留未参与调优的留出集并固定回归基线。",
        "maps_to": ["test-evals", "test-eval-version", "test-regression"],
        "pattern": re.compile(
            r"(held[_-]?out|holdout|dev_set|test_split|golden_set|golden_dataset|eval_dataset|"
            r"baseline_scores?|regression_snapshot)",
            re.I,
        ),
    },
    {
        "id": "memory_governance",
        "title": "记忆治理：过期/删除/修正与来源、置信度字段",
        "why": "记忆需要清理与溯源机制（TTL、删除、来源、置信度），否则会累积错误且无法追责。",
        "maps_to": ["data-agent-state", "data-checkpoint", "data-rag-quality"],
        "pattern": re.compile(
            r"(\bttl\b|expires?_at|expire_after|\bforget\b|delete_memory|memory_type|provenance|"
            r"source_id|confidence\s*[:=])",
            re.I,
        ),
    },
    {
        "id": "human_approval",
        "title": "不可逆动作前的人工确认/审批卡口",
        "why": "高风险、不可逆动作应在生效前由人确认，且人要看得到证据、能改能拒。",
        "maps_to": ["sec-guardrails", "sec-least-priv", "sec-web-perm"],
        "pattern": re.compile(
            r"(human[_-]?in[_-]?the[_-]?loop|requires?_approval|awaiting_approval|manual_approval|"
            r"confirm_action|--approve|approved_by|dry[_-]?run)",
            re.I,
        ),
        "extra_paths": True,
    },
    {
        "id": "deterministic_gate",
        "title": "确定性闸门：CI/脚本里先跑廉价客观检查再进入语义审查与人工批准",
        "why": "格式、lint、类型、单测、密钥扫描、依赖扫描、评测等客观检查应前置，失败能阻断交付。",
        "maps_to": ["test-regression", "sec-history", "rel-delivery-verify", "rel-output-check"],
        "pattern": re.compile(r"(lint|typecheck|mypy|ruff|eslint|secret[_-]?scan|dependency[_-]?scan|policy[_-]?check|\bevals?\b)", re.I),
        "ci_only": True,
    },
    {
        "id": "architecture_fitness",
        "title": "架构 fitness：用依赖/边界规则或结构测试自动检查架构约束",
        "why": "架构约束若只靠口头约定，Agent 改动后容易悄悄越界；fitness function 把边界变成可执行的确定性检查。",
        "maps_to": ["arch-boundaries", "arch-cohesion"],
        "pattern": re.compile(
            r"(importlinter|import-linter|dependency-cruiser|depcruise|archunit|architecture[_-]?test"
            r"|test[_-]?architecture|no-restricted-imports|no-restricted-paths|eslint-plugin-boundaries"
            r"|forbidden[_-]?imports?|module[_-]?boundar|tach\.toml)",
            re.I,
        ),
        "path_match_re": re.compile(
            r"(^|/)(\.importlinter|importlinter\.toml|tach\.toml|\.dependency-cruiser\.(?:js|cjs|mjs|json|ts))$",
            re.I,
        ),
    },
    {
        "id": "actionable_feedback",
        "title": "可行动反馈：pre-commit/autofix/自定义 lint 给 Agent 可自纠的反馈",
        "why": "反馈信号若直接给出修复建议或能自动修复，Agent 更容易在到达人眼前自纠；只有报告不阻断往往不够。",
        "maps_to": ["rel-output-check", "test-regression", "doc-claims-executed"],
        "pattern": re.compile(
            r"(pre-commit|pre_commit|lint-staged|lefthook|husky|autofix|auto-fix|fix-hint"
            r"|suggested[ _-]?fix|--fix\b)",
            re.I,
        ),
    },
    {
        "id": "harnessability",
        "title": "可 harness 性：文档给出单条可复现验证命令（测试/检查）",
        "why": "外层 harness 依赖可快速重复执行的验证命令；没有可复制的统一入口，Agent 只能猜怎么验证，反馈环不闭合。",
        "maps_to": ["test-exist", "doc-claims-executed", "rel-delivery-verify", "ops-run"],
        "pattern": re.compile(
            r"(pytest|npm\s+(run\s+)?test|pnpm\s+(run\s+)?test|yarn\s+test|node\s+--test"
            r"|make\s+(test|check|verify|lint)|just\s+(test|check|verify|lint)|tox\b|nox\b"
            r"|auditkit\s+verify|pre-commit\s+run)",
            re.I,
        ),
        "path_re": re.compile(
            r"(^|/)(readme[^/]*\.md|agents\.md|claude\.md|contributing[^/]*\.md|makefile|justfile|tox\.ini|noxfile\.py)$",
            re.I,
        ),
    },
    {
        "id": "multi_trial_eval",
        "title": "多次 trial：对非确定性 Agent 输出重复运行并报告通过率/一致性",
        "why": "模型输出每次不同；单次运行无法区分真实退化与噪声，评测应多次 trial 并统计一致性。",
        "maps_to": ["test-evals", "test-repro", "test-trajectory"],
        "pattern": re.compile(
            r"(pass@k|pass_at_k|multiple[ _-]?trials"
            r"|(?:n_trials|num_trials|trial_count|trials?|repeat(?:s|ed)?)\s*[:=]\s*(?:[2-9]|\d{2,})\b"
            r"|runs_per_(?:case|task|item)|consistency_rate)",
            re.I,
        ),
    },
    {
        "id": "grader_calibration",
        "title": "评分器校准：确定性 grader 优先；LLM judge 需人工标注校准/一致性证据",
        "why": "LLM-as-judge 有偏差且不稳定；应优先代码/规则 grader，并对 judge 与人工标注做校准。",
        "maps_to": ["test-evals", "test-trajectory", "test-eval-version"],
        "pattern": re.compile(
            r"(llm[_-]?(?:as[_-]?a?[_-]?)?judge|judge[_-]?model|judge[_-]?calibrat"
            r"|human[_-]?(?:label|annotat|agreement|calibrat)|inter[_-]?rater|cohen[_-]?kappa"
            r"|agreement_rate|code[_-]?grader|deterministic[_-]?grader|grader[_-]?type|programmatic[_-]?grader)",
            re.I,
        ),
    },
]


def _iter_scan_files(target: Path, self_path: Path):
    count = 0
    for p in iter_files(target):
        if count >= _MAX_FILES:
            break
        try:
            if p.resolve() == self_path:
                continue
        except OSError:
            continue
        rel = p.relative_to(target).as_posix()
        top = rel.split("/", 1)[0].lower() if "/" in rel else ""
        if top in _RUNTIME_TOPS or is_secret_like_name(rel):
            continue
        if p.suffix.lower() not in _SCAN_EXTS and p.name.lower() not in _EXTRA_SCAN_NAMES:
            continue
        try:
            if p.stat().st_size > _MAX_BYTES:
                continue
        except OSError:
            continue
        count += 1
        yield rel, read_text(p, limit=_MAX_BYTES)


_DOC_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
_DOC_TOOL_RE = re.compile(
    r"^(?:\$|>)?\s*(pytest|npm|pnpm|yarn|node|make|just|tox|nox|auditkit|pre-commit)\b(.*)$",
    re.I,
)
_DOC_PY_MODULE_RE = re.compile(r"^(?:\$|>)?\s*(?:python3?|py)\s+-m\s+(?:pytest|tox|nox|auditkit)\b", re.I)
_DOC_SUBCOMMANDS = {"test", "run", "exec", "dlx", "x", "check", "verify", "lint", "build", "install", "start", "ci"}
_DOC_SINGLE_TOOL_RE = re.compile(r"^(?:pytest|tox|nox|auditkit)$", re.I)
_RUN_CALL_RE = re.compile(
    r"(?i)\b(?:run|run_always|popen|check_call|check_output|call)\s*\(\s*\[?\s*[\"\'](?:pytest|tox|nox|auditkit|pre-commit)\b"
)


def _looks_like_command(text: str) -> bool:
    s = text.strip()
    if _DOC_PY_MODULE_RE.match(s):
        return True
    m = _DOC_TOOL_RE.match(s)
    if not m:
        return False
    rest = m.group(2).strip()
    if not rest:
        return False  # 单个工具名（如行内 `pytest`）不算可执行命令
    first = rest.split()[0]
    if "/" in first or "\\" in first:
        return True
    if first.startswith(("-", "/", "./", ".\\")) or (first.startswith("-") and "=" in first):
        return True
    if first.lower() in _DOC_SUBCOMMANDS:
        return True
    return bool(re.search(r"[\w.-]+\.(?:py|js|mjs|cjs|ts|sh|ps1|bat|cmd)$", first, re.I))


def _command_file_candidate(line: str) -> str | None:
    s = line.strip()
    if not s or s.startswith(("#", ";", "[", "import ", "from ")):
        return None
    if "=" in s:
        key, val = s.split("=", 1)
        if key.strip().lower() in {"commands", "cmd", "test", "check", "verify", "lint"}:
            s = val.strip()
            if not s:
                return None
    if _looks_like_command(s):
        return s
    if _RUN_CALL_RE.search(line):
        return s
    return None


def _doc_command_candidates(line: str, in_fence: bool) -> list[str]:
    """只把真实命令形态的片段当候选：代码块内也要像命令，散文/注释/echo/行内工具名不算。"""
    if in_fence:
        if _looks_like_command(line) or _DOC_SINGLE_TOOL_RE.match(line.strip()):
            return [line]
        return []
    out = [span for span in re.findall(r"`([^`]+)`", line) if _looks_like_command(span)]
    if _looks_like_command(line):
        out.append(line.strip())
    return out


def _record_cue_hit(row: dict, rel: str, lineno: int, is_test: bool, text: str) -> None:
    if is_test:
        row["test"] += 1
    else:
        row["non_test"] += 1
    if len(row["hits"]) < _MAX_HITS_PER_CUE * 4:
        snippet, _ = redact_text(text)
        snippet = scrub_sensitive(snippet)
        row["hits"].append({"path": rel, "line": lineno, "in_test": is_test, "snippet": snippet[:_SNIPPET_CHARS]})
    if rel not in row["files"]:
        row["files"].append(rel)


def agent_practice_payload(target: Path) -> dict:
    """只读扫描目标目录，返回 agent_practice 线索段（不含评分结论）。"""
    scanned = 0
    cue_rows = {spec["id"]: {"hits": [], "files": [], "non_test": 0, "test": 0} for spec in CUE_SPECS}
    self_path = Path(__file__).resolve()
    for rel, text in _iter_scan_files(target, self_path):
        scanned += 1
        lines = text.splitlines()
        is_test = is_test_path(rel)
        is_ci = bool(_CI_PATH_RE.search(rel))
        for spec in CUE_SPECS:
            if spec.get("ci_only") and not is_ci:
                continue
            if spec.get("path_re") and not spec["path_re"].search(rel):
                continue
            row = cue_rows[spec["id"]]
            if spec.get("path_match_re") and spec["path_match_re"].search(rel):
                _record_cue_hit(row, rel, 1, is_test, f"[path] {rel}")
            for lineno, line in enumerate(lines, 1):
                if spec.get("path_re"):
                    candidate = _command_file_candidate(line)
                    if candidate is None or not spec["pattern"].search(candidate):
                        continue
                elif not spec["pattern"].search(line):
                    continue
                _record_cue_hit(row, rel, lineno, is_test, line.strip())
    doc_spec = next(spec for spec in CUE_SPECS if spec["id"] == "harnessability")
    doc_row = cue_rows["harnessability"]
    doc_scanned = 0
    for p in iter_files(target):
        if doc_scanned >= 40:
            break
        try:
            rel = p.relative_to(target).as_posix()
        except ValueError:
            continue
        parts = rel.split("/")
        if parts[0].lower() in _RUNTIME_TOPS or any(part.startswith(".") for part in parts[:-1]):
            continue
        if not _DOC_PATH_RE.search(rel) or is_secret_like_name(rel):
            continue
        try:
            if p.stat().st_size > _MAX_BYTES:
                continue
        except OSError:
            continue
        doc_scanned += 1
        in_fence = False
        for lineno, line in enumerate(read_text(p, limit=_MAX_BYTES).splitlines(), 1):
            if _DOC_FENCE_RE.match(line):
                in_fence = not in_fence
                continue
            for candidate in _doc_command_candidates(line, in_fence):
                if doc_spec["pattern"].search(candidate):
                    _record_cue_hit(doc_row, rel, lineno, is_test_path(rel), line.strip())
                    break

    cues = []
    for spec in CUE_SPECS:
        row = cue_rows[spec["id"]]
        total = row["non_test"] + row["test"]
        hits = sorted(row["hits"], key=lambda h: (1 if h["in_test"] else 0, h["path"], h["line"]))[:_MAX_HITS_PER_CUE]
        files = sorted(row["files"], key=lambda f: (1 if is_test_path(f) else 0, f))
        cues.append({
            "id": spec["id"],
            "title": spec["title"],
            "why": spec["why"],
            "maps_to": list(spec["maps_to"]),
            "status": "cue_found" if total else "no_cue",
            "hit_count": total,
            "non_test_hit_count": row["non_test"],
            "test_hit_count": row["test"],
            "files": files[:12],
            "hits": hits,
        })
    return {
        "scanned_files": scanned,
        "cue_found_count": sum(1 for c in cues if c["status"] == "cue_found"),
        "cues": cues,
        "note": "线索不是结论：未命中不代表项目没有该实践，命中也不等于已正确实现；不计分、不改 complete 门槛，须按 rubric 取 E1+ 证据并走五问",
    }
