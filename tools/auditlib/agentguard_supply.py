#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agentguard 拆分模块：MCP 配置与 Skill 脚本引用的只读线索（不计分）。

只输出脱敏摘要与待确认线索：不运行 MCP server、不执行 Skill 脚本、不联网；
env/headers 的值、启动参数与 URL 用户信息/查询串一律不写入线索或摘要。
"""
from __future__ import annotations

import re
from pathlib import Path

from .core import is_test_path, read_text
from .agentguard_base import _cue
from .agentguard_supply_parse import (  # noqa: F401
    _SAFE_TRANSPORTS, _basename, _clean_token, _launch_parts, _pinned_package,
    _safe_label, _safe_remote_url, _secret_arg_indexes, _secret_field_hits,
    _unpinned_launch_reason, _url_has_secret, parse_mcp_text,
)

MAX_SUPPLY_FILE_BYTES = 500_000
MAX_CUES_PER_KIND = 10
MAX_SERVERS_PER_CONFIG = 30
MAX_SKILL_FILES = 60

_SCRIPT_REF_RE = re.compile(
    r"(?<![\w:/-])((?:\$\{[^}\r\n]+\}[\\/]|\$[A-Za-z_][A-Za-z0-9_]*[\\/]|%[A-Za-z_][A-Za-z0-9_]*%[\\/]"
    r"|\.{1,2}[\\/]|[\w.-]+[\\/])*[\w.-]+(?: [\w.-]+)*\.(?:sh|bash|py|js|mjs|cjs|ts|ps1|bat|cmd|rb|pl|php))",
    re.I,
)
_SCRIPT_SUFFIX_RE = re.compile(r"\.(?:sh|bash|py|js|mjs|cjs|ts|ps1|bat|cmd|rb|pl|php)$", re.I)
_VAR_PREFIX_RE = re.compile(r"^(?:\$\{[^}/]+\}|\$[A-Za-z_][A-Za-z0-9_]*|%[A-Za-z_][A-Za-z0-9_]*%)/")


def inspect_mcp_configs(target: Path, rels: list[str], cues: list[dict]) -> tuple[list[dict], dict]:
    """只读解析 MCP 配置，返回脱敏摘要与截断统计；可疑配置只追加待确认线索。"""
    summaries: list[dict] = []
    kind_counts: dict[str, int] = {}
    kind_emitted: dict[str, int] = {}

    def add(kind, title, path, locator, excerpt, reason, recommendation, verification, maps_to):
        kind_counts[kind] = kind_counts.get(kind, 0) + 1
        if kind_emitted.get(kind, 0) >= MAX_CUES_PER_KIND:
            return
        kind_emitted[kind] = kind_emitted.get(kind, 0) + 1
        _cue(cues, kind, title, path, locator, excerpt, reason, recommendation, verification, maps_to=maps_to)

    for rel in sorted(rels):
        path = target / rel
        summary = {"path": rel.replace("\\", "/"), "parse_status": "ok", "server_count": 0,
                   "truncated": False, "test_path": is_test_path(rel), "servers": []}
        try:
            if path.stat().st_size > MAX_SUPPLY_FILE_BYTES:
                summary["parse_status"] = "skipped_too_large"
                summaries.append(summary)
                continue
        except OSError:
            summary["parse_status"] = "unreadable"
            summaries.append(summary)
            continue
        data, parse_err = parse_mcp_text(read_text(path, limit=MAX_SUPPLY_FILE_BYTES + 1))
        if parse_err is not None:
            summary["parse_status"] = "invalid"
            summaries.append(summary)
            add("invalid_mcp_config_json", "MCP 配置无法按严格 JSON 解析（可能是 JSONC/带 BOM）", rel, "whole file",
                parse_err,
                "严格 JSON 解析失败，配置可能不生效或被 harness 忽略（部分 harness 支持 JSONC/带 BOM，需按实际校验）。",
                "按当前 harness 的 MCP 配置格式核对并用其诊断方式确认；不要在未验证时假定已生效。",
                "用当前 harness 的配置诊断/重新加载验证，或在隔离环境确认 server 是否出现。",
                ["sec-untrusted"])
            continue
        if not isinstance(data, dict):
            summary["parse_status"] = "not_object"
            summaries.append(summary)
            continue
        servers_raw = None
        for key in ("mcpServers", "servers", "mcp_servers"):
            if isinstance(data.get(key), dict):
                servers_raw = data[key]
                break
        if servers_raw is None:
            summary["parse_status"] = "no_servers"
            summaries.append(summary)
            continue
        all_names = sorted(str(k) for k in servers_raw.keys())
        names = all_names[:MAX_SERVERS_PER_CONFIG]
        summary["server_count"] = len(all_names)
        summary["truncated"] = len(all_names) > len(names)
        for name in names:
            conf = servers_raw.get(name)
            if not isinstance(conf, dict):
                continue
            command, args = _launch_parts(conf)
            base = _basename(command) if command else ""
            safe_base = _safe_label(base) if base else ""
            safe_name = _safe_label(name)
            url = conf.get("url") or conf.get("serverUrl") or conf.get("endpoint")
            raw_url = str(url) if url else ""
            raw_type = str(conf.get("type") or "").strip().lower()
            if raw_type in _SAFE_TRANSPORTS:
                transport = raw_type
            else:
                transport = "stdio" if base else ("http" if raw_url else "unknown")
            env = conf.get("env") if isinstance(conf.get("env"), dict) else {}
            headers = conf.get("headers") if isinstance(conf.get("headers"), dict) else {}
            summary["servers"].append({
                "name": safe_name,
                "transport": transport,
                "command": safe_base or None,
                "arg_count": len(args),
                "env_keys": [_safe_label(k) for k in sorted(str(k) for k in env.keys())[:20]],
                "header_keys": [_safe_label(k) for k in sorted(str(k) for k in headers.keys())[:20]],
                "has_remote_url": bool(raw_url),
            })
            reason = _unpinned_launch_reason(command, args)
            if reason:
                add("mcp_unpinned_launcher", "MCP server 通过未固定版本的包启动（待确认）", rel,
                    f"mcpServers.{safe_name}.command", f"{safe_base} + {len(args)} args",
                    f"{reason}；启动时拉取的第三方代码可能随上游变化，形成供应链风险。",
                    "固定确切版本或摘要（或改用受控的本地可执行文件/镜像），并记录来源与更新评审方式。",
                    "核对实际安装包的版本/哈希与来源；在隔离环境观察启动行为（需用户同意）。",
                    ["sec-untrusted", "sec-least-priv"])
            for section, key in _secret_field_hits(conf):
                safe_key = _safe_label(key)
                add("mcp_plaintext_secret", "MCP 配置疑似含明文密钥（值已隐藏）", rel,
                    f"mcpServers.{safe_name}.{section}.{safe_key}", f"{section}.{safe_key}=<hidden>",
                    "配置文件可能被提交或分享，明文密钥会随仓库/备份分发，且可被能读取该文件的 Agent 使用。",
                    "移除明文值，改用环境变量引用或密钥管理注入；如密钥可能已提交，请评估轮换（需用户确认）。",
                    "核对仓库历史与分享范围；确认 harness 是否支持环境变量展开；不要在本工具或报告中写出密钥。",
                    ["sec-secrets", "sec-least-priv"])
            for idx in _secret_arg_indexes(args):
                add("mcp_plaintext_secret", "MCP 配置疑似通过启动参数传递明文密钥（值已隐藏）", rel,
                    f"mcpServers.{safe_name}.args[{idx}]", f"args[{idx}]=<hidden>",
                    "明文密钥写在启动参数里，会进入配置/进程列表/日志，可能随仓库分发。",
                    "改用环境变量引用或密钥管理注入；如密钥可能已暴露，请评估轮换（需用户确认）。",
                    "核对配置与进程记录是否暴露该值；不要在本工具或报告中写出密钥。",
                    ["sec-secrets", "sec-least-priv"])
            if raw_url and _url_has_secret(raw_url):
                add("mcp_plaintext_secret", "MCP 远程 URL 疑似含明文凭据（值已隐藏）", rel,
                    f"mcpServers.{safe_name}.url", "url query/userinfo=<hidden>",
                    "URL 查询串或 userinfo 里的密钥会进入日志/代理/配置与历史记录，可能随仓库分发。",
                    "改用环境变量或请求头传凭据；如密钥可能已暴露，请评估轮换（需用户确认）。",
                    "核对网关/日志是否记录完整 URL；不要在本工具或报告中写出密钥。",
                    ["sec-secrets", "sec-least-priv"])
            safe_url = _safe_label(_safe_remote_url(raw_url)) if raw_url else None
            if safe_url:
                add("mcp_remote_server", "MCP 配置连接远程服务（待确认信任与数据边界）", rel,
                    f"mcpServers.{safe_name}.url", safe_url,
                    "远程 MCP 服务会接收工具调用参数与相关上下文，返回内容也可能携带不可信指令。",
                    "确认服务方身份、认证方式与数据外发边界；不需要远程能力时移除，或改用本地受控 server。",
                    "按服务方文档核对端点与认证；在隔离环境观察实际请求/返回（需用户同意）。",
                    ["sec-egress", "sec-untrusted"])
        summaries.append(summary)
    truncated = {k: n - kind_emitted.get(k, 0) for k, n in kind_counts.items() if n > kind_emitted.get(k, 0)}
    return summaries, {"cue_counts": kind_counts, "cues_truncated": truncated}


def inspect_skill_scripts(target: Path, skill_files: list[str], cues: list[dict]) -> dict:
    """扫描 Skill 文件里引用的项目内脚本（只读存在性检查，不执行）；返回统计。"""
    root = target.resolve()
    seen: set[tuple[str, str]] = set()
    total = 0
    emitted = 0
    for rel in sorted(skill_files)[:MAX_SKILL_FILES]:
        path = target / rel
        try:
            if path.stat().st_size > MAX_SUPPLY_FILE_BYTES:
                continue
        except OSError:
            continue
        text = read_text(path, limit=MAX_SUPPLY_FILE_BYTES)
        base_dir = Path(rel).parent
        for lineno, line in enumerate(text.splitlines(), 1):
            for match in _SCRIPT_REF_RE.finditer(line):
                if match.start() > 0 and line[match.start() - 1] == "\\":
                    continue
                ref = _clean_token(match.group(1)).replace("\\", "/").rstrip(".")
                while True:
                    vm = _VAR_PREFIX_RE.match(ref)
                    if not vm:
                        break
                    ref = ref[vm.end():]
                while ref.startswith("./"):
                    ref = ref[2:]
                if (not ref or ref.startswith("/") or re.match(r"^[A-Za-z]:/", ref)
                        or ".." in ref.split("/")):
                    continue
                resolved = None
                for candidate in (base_dir / ref, Path(ref)):
                    try:
                        p = (target / candidate).resolve()
                        p.relative_to(root)
                    except (OSError, ValueError):
                        continue
                    if p.is_file() and _SCRIPT_SUFFIX_RE.search(p.name):
                        resolved = p
                        break
                if resolved is None:
                    continue
                real = resolved.relative_to(root).as_posix()
                if real == rel or (rel, real) in seen:
                    continue
                seen.add((rel, real))
                total += 1
                if emitted >= MAX_CUES_PER_KIND:
                    continue
                emitted += 1
                _cue(cues, "skill_executable_ref", "Skill 引用了可执行脚本，需审查其内容与副作用", rel,
                     f"line {lineno}", f"{_safe_label(ref)} -> {_safe_label(real)}",
                     "Skill 可引导 Agent 执行随附脚本（Skill-Inject 类供应链风险）；脚本若联网外发或做破坏性操作，风险会随 Skill 被复用。",
                     "审查脚本内容与权限；只保留/使用可信来源的技能，必要时把脚本行为与所需权限写入证据。",
                     "只读查看脚本内容并核对来源/哈希（不执行）；需要运行时须按 S2 另行征得用户同意。",
                     maps_to=["sec-untrusted", "sec-least-priv"])
    return {
        "ref_count": total,
        "cues_emitted": emitted,
        "cues_truncated": total - emitted,
        "files_truncated": max(0, len(skill_files) - MAX_SKILL_FILES),
    }
