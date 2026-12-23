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

_MAX_FILES = 1500
_MAX_BYTES = 300_000
_MAX_HITS_PER_CUE = 8
_SNIPPET_CHARS = 110
_SCAN_EXTS = CODE_EXTS | {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg"}
_RUNTIME_TOPS = {"audits", "bench_work", "dist", "outputs", "output", "archive", "runs", "node_modules"}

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
        if p.suffix.lower() not in _SCAN_EXTS:
            continue
        try:
            if p.stat().st_size > _MAX_BYTES:
                continue
        except OSError:
            continue
        count += 1
        yield rel, read_text(p, limit=_MAX_BYTES)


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
            row = cue_rows[spec["id"]]
            for lineno, line in enumerate(lines, 1):
                if not spec["pattern"].search(line):
                    continue
                if is_test:
                    row["test"] += 1
                else:
                    row["non_test"] += 1
                if len(row["hits"]) < _MAX_HITS_PER_CUE * 4:
                    snippet, _ = redact_text(line.strip()[:_SNIPPET_CHARS])
                    row["hits"].append({"path": rel, "line": lineno, "in_test": is_test, "snippet": snippet})
                if rel not in row["files"]:
                    row["files"].append(rel)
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
