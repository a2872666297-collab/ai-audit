#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""编码 Agent 护栏专项：只读、确定性的线索收集，不计入 A/B/C。

设计边界（重要）：
- 只看被审项目内的文件，不修改、不执行项目代码/钩子、不联网；
- 只输出“待确认线索”，不替代审计员的证据判断、五问与反驳；
- 不假定 Claude Code 或其他厂商的全部功能都存在、都适用；
- 不把“没有某配置文件”当作“项目没有做这件事”。
"""

from __future__ import annotations

import json
import re

from pathlib import Path

from .core import (
    _target_for_slug, audit_dir, home_dir, iter_files, now_iso, read_text, redact_text,
    slug_ok_or_raise, write_json,
)

SCHEMA_VERSION = 1
LARGE_INSTRUCTION_CHARS = 16000  # 启发式复核阈值，不是标准，也不证明“必须删”
MAX_AGENT_CONFIG_BYTES = 1_000_000
MAX_EXCERPT = 240

_INSTRUCTION_NAMES = {
    "claude.md", "agents.md", "gemini.md", ".cursorrules", ".windsurfrules",
    ".clinerules", "copilot-instructions.md",
}
_CI_NAMES = {"jenkinsfile", ".gitlab-ci.yml", "azure-pipelines.yml", "bitbucket-pipelines.yml"}
_SCRIPT_SUFFIX = re.compile(r"\.(?:sh|bash|zsh|py|js|mjs|cjs|ts|ps1|bat|cmd)$", re.IGNORECASE)


def _low(rel: str) -> str:
    return str(rel).replace("\\", "/").lower()


def _under(rel: str, folder: str) -> bool:
    low = _low(rel)
    folder = folder.lower().rstrip("/") + "/"
    return low.startswith(folder) or ("/" + folder) in low


def _classify(rel: str) -> set[str]:
    low = _low(rel)
    name = low.rsplit("/", 1)[-1]
    parts = low.split("/")
    tags: set[str] = set()

    if (
        name in _INSTRUCTION_NAMES
        or (_under(rel, ".claude/rules") and name.endswith(".md"))
        or (_under(rel, ".claude/commands") and name.endswith(".md"))
        or (_under(rel, ".claude/agents") and name.endswith(".md"))
        or (_under(rel, ".cursor/rules") and name.endswith((".md", ".mdc")))
        or (_under(rel, ".github/instructions") and name.endswith(".md"))
    ):
        tags.add("instruction_files")
    if _under(rel, ".claude/skills") and name.endswith(".md"):
        tags.add("skill_files")
    if len(parts) >= 2 and parts[-2] == ".claude" and name.startswith("settings") and name.endswith(".json"):
        tags.add("settings_files")
    if _under(rel, ".claude/hooks") and not low.endswith("/"):
        tags.add("hook_files")
    if (_under(rel, ".github/workflows") and name.endswith((".yml", ".yaml"))) or name in _CI_NAMES:
        tags.add("ci_files")
    if name == "codeowners":
        tags.add("codeowners_files")
    return tags


def classify_agent_files(rels: list[str]) -> dict[str, list[str]]:
    """按路径归类常见编码 Agent 指示/配置/门禁文件；不读取内容。"""
    out: dict[str, list[str]] = {
        "instruction_files": [], "skill_files": [], "settings_files": [],
        "hook_files": [], "ci_files": [], "codeowners_files": [],
    }
    for rel in sorted(rels):
        for tag in sorted(_classify(rel)):
            out[tag].append(rel)
    return out


def _harness_hints(rels: list[str]) -> list[str]:
    hints: list[str] = []
    lows = [_low(r) for r in rels]
    names = {x.rsplit("/", 1)[-1] for x in lows}
    if any(_under(r, ".claude") for r in rels) or "claude.md" in names:
        hints.append("claude-code")
    if "agents.md" in names:
        hints.append("agents-md")
    if any(_under(r, ".cursor") for r in rels) or ".cursorrules" in names:
        hints.append("cursor")
    if any(_under(r, ".github/copilot-instructions") for r in rels) or "copilot-instructions.md" in names:
        hints.append("github-copilot")
    if "gemini.md" in names or any(_under(r, ".gemini") for r in rels):
        hints.append("gemini-cli")
    if any(_under(r, ".codex") for r in rels):
        hints.append("codex")
    return hints


def summarize_coding_agent_surface(rels: list[str]) -> dict:
    """供 scan.json 使用的轻量摘要：只说明是否存在常见文件，不断言实际使用。"""
    inv = classify_agent_files(rels)
    applicable = bool(
        inv["instruction_files"] or inv["skill_files"]
        or inv["settings_files"] or inv["hook_files"]
    )
    return {
        "applicable": applicable,
        "harness_hints": _harness_hints(rels),
        "counts": {k: len(v) for k, v in inv.items()},
        "instruction_files": inv["instruction_files"][:20],
        "skill_files": inv["skill_files"][:20],
        "settings_files": inv["settings_files"][:20],
        "hook_files": inv["hook_files"][:20],
        "ci_files": inv["ci_files"][:20],
        "codeowners_files": inv["codeowners_files"][:5],
        "note": "只描述发现的文件；存在不等于已正确配置，缺失不等于项目未使用编码 Agent。",
    }


def _short(text: str, limit: int = MAX_EXCERPT) -> str:
    cleaned, _ = redact_text(str(text))
    cleaned = cleaned.replace("\r", " ").replace("\n", " ").strip()
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _cue(cues: list[dict], kind: str, title: str, path: str, locator: str,
         excerpt: str, reason: str, recommendation: str, verification: str) -> None:
    cues.append({
        "id": f"AG-CUE-{len(cues) + 1:03d}",
        "kind": kind,
        "title": title,
        "path": path.replace("\\", "/"),
        "locator": locator,
        "excerpt": _short(excerpt),
        "reason": reason,
        "recommendation": recommendation,
        "verification": verification,
        "status": "candidate_requires_auditor_confirmation",
    })


def _script_tokens(value: str) -> list[str]:
    """从钩子命令/参数中粗略抽取可能的脚本路径；不执行、不展开 shell。"""
    return [m.group(0).strip("\"'`,;)") for m in re.finditer(r"[^\s\"'`,;)]+", value or "")]


def _hook_handlers(obj):
    """递归找出含 command/args 的钩子处理器对象（适配嵌套的 hooks 结构）。"""
    if isinstance(obj, dict):
        if "command" in obj or "args" in obj:
            yield obj
            return
        for v in obj.values():
            yield from _hook_handlers(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _hook_handlers(v)


def _hook_script_refs(handler: dict) -> list[tuple[str, str]]:
    """返回 [(原始引用, 可校验的项目内相对路径)]，绝对路径/越界路径不纳入相对校验。"""
    tokens: list[str] = []
    cmd = handler.get("command")
    if isinstance(cmd, str):
        tokens.extend(_script_tokens(cmd))
    args = handler.get("args")
    if isinstance(args, list):
        for a in args:
            if isinstance(a, str):
                tokens.extend(_script_tokens(a))
    elif isinstance(args, str):
        tokens.extend(_script_tokens(args))

    refs: list[tuple[str, str]] = []
    for tok in tokens:
        if not isinstance(tok, str):
            continue
        orig = tok.strip()
        if not orig:
            continue
        has_project_var = ("CLAUDE_PROJECT_DIR" in orig) or ("CLAUDE_PROJECT_ROOT" in orig)
        replaced = orig.replace("${CLAUDE_PROJECT_DIR}", "").replace("$CLAUDE_PROJECT_DIR", "")
        replaced = replaced.replace("${CLAUDE_PROJECT_ROOT}", "").replace("$CLAUDE_PROJECT_ROOT", "")
        replaced = re.sub(r"%CLAUDE_PROJECT_DIR%", "", replaced, flags=re.IGNORECASE)
        replaced = re.sub(r"\$env:CLAUDE_PROJECT_DIR", "", replaced, flags=re.IGNORECASE)
        if not (has_project_var or _SCRIPT_SUFFIX.search(replaced) or "/.claude/hooks/" in replaced.lower()):
            continue
        if "$" in replaced or "%" in replaced:
            continue  # 含无法解析的变量：不据此判定脚本缺失
        if not has_project_var and (
            re.match(r"^[A-Za-z]:[\\/]", replaced) or replaced.startswith("/") or replaced.startswith("\\\\")
        ):
            continue  # 不在仓库内：不读取、不判定
        if has_project_var:
            replaced = replaced.lstrip("/\\")
        rel = replaced.replace("\\", "/")
        while rel.startswith("./"):
            rel = rel[2:]
        if not rel or ".." in rel.split("/") or not _SCRIPT_SUFFIX.search(rel):
            continue
        refs.append((orig, rel))
    return refs


_INTERPRETERS = {
    "python", "python3", "py", "node", "nodejs", "deno", "bun", "ruby", "perl", "php",
    "lua", "bash", "sh", "zsh", "fish", "powershell", "pwsh", "cmd", "eval", "exec",
    "env", "xargs", "sudo", "su",
}
_BROAD_IMPACT = {
    "git", "gh", "docker", "kubectl", "terraform", "helm", "aws", "gcloud", "az",
    "ssh", "scp", "rsync", "curl", "wget", "rm", "dd", "chmod", "chown",
}


def _broad_allow_reason(rule: str) -> str | None:
    """识别值得人工复核的宽泛 Bash allow 规则；不判断当前权限模式是否采用它。"""
    s = (rule or "").strip()
    m = re.match(r"^Bash\((.*)\)$", s, flags=re.IGNORECASE | re.DOTALL)
    if not m:
        return None
    inner = m.group(1).strip()
    if not inner or "*" not in inner:
        return None
    if inner in {"*", ":*"}:
        return "Bash(*) 允许所有 shell 命令；是否仍受权限模式约束需按当前版本实测"
    parts = re.split(r"\s+", inner)
    head = parts[0].strip(":").rstrip("*").rstrip(":")
    head = head.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
    sub = parts[1].strip(":*").lower() if len(parts) > 1 else ""
    if head in _INTERPRETERS:
        return "通配的脚本解释器/Shell allow（如 python*、bash*）可能允许任意脚本；需确认当前权限模式是否仍交由分类器"
    if head in _BROAD_IMPACT:
        if head in {"git", "gh"}:
            if sub in {"", "*"} or sub in {"push", "reset", "clean", "checkout", "switch", "branch", "tag", "rebase", "merge"}:
                return "宽泛的版本控制 allow 可能匹配强制推送/重置等不可逆命令；需确认实际匹配范围"
            return None
        return "宽泛的高影响命令 allow 可能覆盖删除、发布、网络外发等子命令；需确认实际匹配范围与当前权限模式"
    return None


def _empty_not_checked() -> list[str]:
    return [
        "是否真的使用编码 Agent、实际 harness/版本、权限模式：仓库文件不能证明实际使用，未检查",
        "用户级/全局设置、组织策略、沙箱是否真实可用：不在目标仓库内，未检查",
        "指令删改对模型行为的影响：静态扫描不能证明，需在当前模型/版本上另行评估",
        "钩子是否实际触发、退出码是否阻断、是否重试/超时：未执行任何项目代码或钩子，需另行授权验证",
        "分支保护、CODEOWNERS 审批是否在平台上生效：未联网、未调用平台 API，未检查",
        "精确 Token 成本：只统计字符/行数，未使用模型 tokenizer 实测",
    ]


def _review_questions() -> list[str]:
    return [
        "硬规则是否真正落地：关键 never/always 是否仍在提示词里，还是已有 deny 规则、钩子、CI 或权限兜底？",
        "验证是否闭环：检查脚本/测试是否会被自动执行，失败能否回传并阻止交付？",
        "门禁是否自保护：测试、钩子、settings、CI 定义是否受保护，独立复核是否真能阻止合并？",
        "爆炸半径：allow 是否过宽，是否真的需要联网/云环境，凭据是否可被 Agent 读到？",
        "是否值得：项目是否长期运行编码 Agent，成本/维护是否匹配业务收益？小项目可以维持现状。",
    ]


def build_agentchecks(target: Path, slug: str) -> dict:
    """构建 agentchecks.json 的完整负载。只读目标目录，不修改、不执行。"""
    files = []
    for p in iter_files(target):
        try:
            files.append(p.relative_to(target).as_posix())
        except ValueError:
            continue
    files.sort()
    inv = classify_agent_files(files)
    surface = summarize_coding_agent_surface(files)

    cues: list[dict] = []
    settings_summaries: list[dict] = []
    hook_events: list[str] = []
    total_allow = total_deny = 0
    missing_refs: list[str] = []
    dry_instruction_files: list[dict] = []
    ci_pr_found: bool | None = None
    gh_workflows = [f for f in inv["ci_files"] if _under(f, ".github/workflows")]

    if surface["applicable"]:
        # A. 指令文件：大小只是启发式线索，是否精简需要模型/任务评估
        for rel in inv["instruction_files"]:
            text = read_text(target / rel, limit=MAX_AGENT_CONFIG_BYTES + 1)
            chars = len(text)
            entry = {
                "path": rel,
                "characters": chars,
                "lines": text.count("\n") + (1 if text and not text.endswith("\n") else 0),
                "large_heuristic": chars >= LARGE_INSTRUCTION_CHARS,
            }
            dry_instruction_files.append(entry)
            if chars >= LARGE_INSTRUCTION_CHARS:
                _cue(
                    cues, "large_instruction_file", "指令文件较大，建议检查重复/过期内容（启发式）",
                    rel, "whole file", f"{chars} chars / {entry['lines']} lines",
                    f"字符数达到启发式复核阈值 {LARGE_INSTRUCTION_CHARS}；体积本身不证明应当删除，且指令效果依赖模型/版本。",
                    "只删除已确认重复、过期、与代码矛盾的规则；能由工具检查的规则移到 hook/linter/CI；保留代码看不出的业务约束，并说明原因。",
                    "先与当前模型/版本做小样本前后对照或复评，再决定是否精简；不以厂商文章的通用断言直接当结论。",
                )

        # B. 项目内 .claude settings：只读解析，只输出脱敏后的规则摘要
        for rel in inv["settings_files"]:
            try:
                size = (target / rel).stat().st_size
            except OSError:
                size = 0
            if size > MAX_AGENT_CONFIG_BYTES:
                settings_summaries.append({"path": rel, "parse_status": "skipped_too_large"})
                continue
            raw = read_text(target / rel)
            try:
                data = json.loads(raw)
            except Exception as exc:
                _cue(
                    cues, "invalid_agent_settings_json", "编码 Agent 配置文件不是合法 JSON",
                    rel, "whole file", f"{type(exc).__name__}: {exc}",
                    "设置文件无法解析，相关 allow/deny/hooks 可能整体不生效或报错（是否为有效配置需实看 harness）。",
                    "修正 JSON 语法并以当前 harness 的校验/诊断命令确认；不要在未验证时假定规则生效。",
                    "检查 JSON 解析、harness 配置校验输出；必要时在隔离环境验证。",
                )
                settings_summaries.append({"path": rel, "parse_status": "invalid"})
                continue
            if not isinstance(data, dict):
                _cue(
                    cues, "invalid_agent_settings_json", "编码 Agent 配置文件结构不是对象",
                    rel, "root", type(data).__name__,
                    "设置根节点不是 JSON 对象，无法按权限/hooks 结构解析。",
                    "按当前 harness 的配置格式修正；实看版本文档。",
                    "用 harness 的配置校验命令确认。",
                )
                settings_summaries.append({"path": rel, "parse_status": "invalid"})
                continue

            perms = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
            allow = [x for x in (perms.get("allow") or []) if isinstance(x, str)] if isinstance(perms.get("allow"), list) else []
            deny = [x for x in (perms.get("deny") or []) if isinstance(x, str)] if isinstance(perms.get("deny"), list) else []
            total_allow += len(allow)
            total_deny += len(deny)
            broad = 0
            for i, rule in enumerate(allow):
                reason = _broad_allow_reason(rule)
                if not reason:
                    continue
                broad += 1
                _cue(
                    cues, "broad_allow_rule", "Bash allow 规则范围较宽（待确认）",
                    rel, f"permissions.allow[{i}]", rule, reason,
                    "先确认当前 harness 版本、权限模式与此规则的实际匹配范围；把规则收窄为精确命令，或交由 deny 规则/沙箱兜底。",
                    "按当前 harness 文档核对权限模式，再在隔离环境用只读命令验证匹配范围（需用户同意）；不要为省事直接开 auto mode 或放宽权限。",
                )

            hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
            hook_event_names = sorted(str(k) for k in hooks.keys())
            for event in hook_event_names:
                if event not in hook_events:
                    hook_events.append(event)
            for event, spec in hooks.items():
                for handler in _hook_handlers(spec):
                    for orig, ref in _hook_script_refs(handler):
                        if (target / ref).is_file():
                            continue
                        key = f"{ref}@{event}"
                        if key in missing_refs:
                            continue
                        missing_refs.append(key)
                        _cue(
                            cues, "hook_script_missing", "钩子引用的脚本在项目内不存在",
                            rel, f"hooks.{event}", orig,
                            f"配置引用了项目内路径 {ref}，但目标文件不存在；钩子可能报错或静默不执行（是否生效仍需验证）。",
                            "核对路径、变量展开和文件名；修复后按当前 harness 的配置校验/诊断方式确认。",
                            "在隔离环境按用户确认执行该钩子或看 harness 诊断输出；不要直接修改被审项目。",
                        )

            settings_summaries.append({
                "path": rel,
                "parse_status": "ok",
                "allow_count": len(allow),
                "deny_count": len(deny),
                "broad_allow_count": broad,
                "hook_events": hook_event_names,
                "has_auto_mode_config": "autoMode" in data,
                "has_sandbox_config": "sandbox" in data,
            })

        # C. CI：只做 PR 触发文本线索；不把 GitHub 特定事实当通用要求
        if gh_workflows:
            ci_pr_found = False
            for rel in gh_workflows:
                text = read_text(target / rel, limit=300_000)
                if re.search(r"\bpull_request(?:_target)?\b", text):
                    ci_pr_found = True
                    break
            if not ci_pr_found:
                _cue(
                    cues, "ci_pr_trigger_not_found", "GitHub workflow 中未发现 pull_request 触发（待确认）",
                    gh_workflows[0], "on", ", ".join(gh_workflows),
                    "在 workflow 文本中未找到 pull_request 触发词；可能是 push 触发、其他 CI、或注释/写法造成漏判。",
                    "确认是否需要在每个 PR 上运行同一套检查；若需要，补上 PR 触发并核实实际阻断与保护规则。",
                    "以平台实际运行记录/分支保护设置为准；本工具未联网、未执行 CI。",
                )

    not_checked = _empty_not_checked()
    if not surface["applicable"]:
        not_checked.insert(0, "未发现常见编码 Agent 指示/配置，本专项不适用；这不证明项目没有使用编码 Agent")

    return {
        "slug": slug,
        "target": str(target),
        "checked_at": now_iso(),
        "schema_version": SCHEMA_VERSION,
        "scored": False,
        "scope_note": "只读确定性线索；不计入 A/B/C，不改 complete/既有轮次；不是最终 finding，需审计员逐条确认、反证与五问。",
        "surface": surface,
        "inventory": {
            "instruction_files": dry_instruction_files,
            "skill_files": inv["skill_files"],
            "settings_files": inv["settings_files"],
            "hook_files": inv["hook_files"],
            "ci_files": inv["ci_files"],
            "codeowners_files": inv["codeowners_files"],
        },
        "settings": settings_summaries,
        "signals": {
            "allow_rule_count": total_allow,
            "deny_rule_count": total_deny,
            "hook_events": hook_events,
            "missing_hook_script_refs": missing_refs,
            "github_pr_trigger_found": ci_pr_found,
            "codeowners_present": bool(inv["codeowners_files"]),
        },
        "cues": cues,
        "review_questions": _review_questions() if surface["applicable"] else [],
        "not_checked": not_checked,
    }


def cmd_agentchecks(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    target = _target_for_slug(home, slug, args)
    adir = audit_dir(home, slug)
    payload = build_agentchecks(target, slug)
    write_json(adir / "agentchecks.json", payload)
    printed = {
        "slug": slug,
        "out": str(adir / "agentchecks.json"),
        "applicable": payload["surface"]["applicable"],
        "harness_hints": payload["surface"]["harness_hints"],
        "counts": payload["surface"]["counts"],
        "signals": payload["signals"],
        "cue_count": len(payload["cues"]),
        "cues": [{"id": c["id"], "kind": c["kind"], "path": c["path"], "locator": c["locator"]}
                 for c in payload["cues"][:20]],
        "scored": False,
        "note": "可选专项、只读线索；不计入 A/B/C；按 AGENTS §3.7 逐条确认。",
    }
    print(json.dumps(printed, ensure_ascii=False, indent=2))
    return 0
