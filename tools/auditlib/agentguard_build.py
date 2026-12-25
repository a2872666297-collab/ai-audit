#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agentguard 拆分模块：agentguard_build（由 agentguard.py 按职责拆出，经 agentguard 门面导出）。"""

from __future__ import annotations

import json
import re

from pathlib import Path

from .core import (
    _target_for_slug, audit_dir, home_dir, iter_files, now_iso, read_text, redact_text,
    slug_ok_or_raise, write_json,
)
from .agentguard_base import LARGE_INSTRUCTION_CHARS, MAX_AGENT_CONFIG_BYTES, SCHEMA_VERSION, _broad_allow_reason, _cue, _empty_not_checked, _hook_handlers, _hook_script_refs, _review_questions, _under, classify_agent_files, summarize_coding_agent_surface  # noqa: F401
from .agentguard_supply import inspect_mcp_configs, inspect_skill_scripts
from .agentguard_supply_parse import scrub_sensitive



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
    mcp_summaries: list[dict] = []
    mcp_stats: dict = {}
    skill_stats: dict = {}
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
            raw_event_names = sorted(str(k) for k in hooks.keys())
            hook_event_names = [scrub_sensitive(e) for e in raw_event_names]
            for event in hook_event_names:
                if event not in hook_events:
                    hook_events.append(event)
            for raw_event, spec in hooks.items():
                for handler in _hook_handlers(spec):
                    for orig, ref in _hook_script_refs(handler):
                        if (target / ref).is_file():
                            continue
                        key = scrub_sensitive(f"{ref}@{raw_event}")
                        if key in missing_refs:
                            continue
                        missing_refs.append(key)
                        _cue(
                            cues, "hook_script_missing", "钩子引用的脚本在项目内不存在",
                            rel, f"hooks.{raw_event}", orig,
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

        # B2. MCP 配置与 Skill 脚本引用：只读静态线索，不执行/不联网
        mcp_summaries, mcp_stats = inspect_mcp_configs(target, inv["mcp_configs"], cues)
        skill_stats = inspect_skill_scripts(target, inv["skill_files"], cues)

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
            "mcp_configs": inv["mcp_configs"],
        },
        "settings": settings_summaries,
        "mcp": {"configs": mcp_summaries},
        "signals": {
            "allow_rule_count": total_allow,
            "deny_rule_count": total_deny,
            "hook_events": hook_events,
            "missing_hook_script_refs": missing_refs,
            "github_pr_trigger_found": ci_pr_found,
            "codeowners_present": bool(inv["codeowners_files"]),
            "mcp_config_count": len(inv["mcp_configs"]),
            "mcp_server_count": sum(int(s.get("server_count") or 0) for s in mcp_summaries),
            "mcp_cue_counts": mcp_stats.get("cue_counts", {}),
            "mcp_cues_truncated": mcp_stats.get("cues_truncated", {}),
            "skill_executable_ref_count": int(skill_stats.get("ref_count") or 0),
            "skill_executable_ref_cues_truncated": int(skill_stats.get("cues_truncated") or 0),
            "skill_files_truncated": int(skill_stats.get("files_truncated") or 0),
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
