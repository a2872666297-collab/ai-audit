#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agentguard 拆分模块：agentguard_base（由 agentguard.py 按职责拆出，经 agentguard 门面导出）。"""

from __future__ import annotations

import json
import re

from pathlib import Path

from .core import (
    _target_for_slug, audit_dir, home_dir, is_test_path, iter_files, now_iso, read_text, redact_text,
    slug_ok_or_raise, write_json,
)
from .agentguard_supply_parse import scrub_sensitive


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
    if name.endswith(".md") and "skills" in parts[:-1] and (
        name == "skill.md" or any(seg.startswith(".") for seg in parts[:-1])
    ):
        tags.add("skill_files")
    if name in {".mcp.json", "mcp.json", "mcp_servers.json", "claude_desktop_config.json"}:
        tags.add("mcp_configs")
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
        "hook_files": [], "ci_files": [], "codeowners_files": [], "mcp_configs": [],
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
        or inv["settings_files"] or inv["hook_files"] or inv["mcp_configs"]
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
        "mcp_configs": inv["mcp_configs"][:20],
        "note": "只描述发现的文件；存在不等于已正确配置，缺失不等于项目未使用编码 Agent。",
    }


def _short(text: str, limit: int = MAX_EXCERPT) -> str:
    cleaned, _ = redact_text(str(text))
    cleaned = scrub_sensitive(cleaned)
    cleaned = cleaned.replace("\r", " ").replace("\n", " ").strip()
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _cue(cues: list[dict], kind: str, title: str, path: str, locator: str,
         excerpt: str, reason: str, recommendation: str, verification: str,
         maps_to: list[str] | None = None) -> None:
    cues.append({
        "id": f"AG-CUE-{len(cues) + 1:03d}",
        "kind": kind,
        "title": scrub_sensitive(title),
        "path": path.replace("\\", "/"),
        "locator": scrub_sensitive(locator),
        "excerpt": _short(excerpt),
        "reason": scrub_sensitive(reason),
        "recommendation": scrub_sensitive(recommendation),
        "verification": scrub_sensitive(verification),
        "maps_to": list(maps_to or []),
        "test_path": is_test_path(path),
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
        "MCP 服务是否真实连通/被信任、Skill 引用的脚本实际行为与权限：只做静态配置与引用扫描，未运行、未联网",
        "分支保护、CODEOWNERS 审批是否在平台上生效：未联网、未调用平台 API，未检查",
        "精确 Token 成本：只统计字符/行数，未使用模型 tokenizer 实测",
    ]


def _review_questions() -> list[str]:
    return [
        "硬规则是否真正落地：关键 never/always 是否仍在提示词里，还是已有 deny 规则、钩子、CI 或权限兜底？",
        "验证是否闭环：检查脚本/测试是否会被自动执行，失败能否回传并阻止交付？",
        "门禁是否自保护：测试、钩子、settings、CI 定义是否受保护，独立复核是否真能阻止合并？",
        "爆炸半径：allow 是否过宽，是否真的需要联网/云环境，凭据是否可被 Agent 读到？",
        "扩展面是否可信：MCP server 与 Skill 脚本的来源/版本是否固定，权限与数据外发边界是否清楚？",
        "是否值得：项目是否长期运行编码 Agent，成本/维护是否匹配业务收益？小项目可以维持现状。",
    ]
