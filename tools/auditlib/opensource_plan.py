#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""opensource_scan 拆分模块：opensource_plan（由 opensource_scan.py 按职责拆出，经 opensource_scan 门面导出）。"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import stat
from pathlib import Path

from .core import AuditError, SECRET_RULES, is_secret_like_name
from .opensource_scan_base import DEFAULT_EXCLUDE_DIRS, DEFAULT_MAX_FILE_MB, MIB, _LOCAL_PATH_RULES, _PLACEHOLDER_HOME_NAMES, _decode_text, _default_file_excluded, _finding_allowed, _gitignore_match, _is_sensitive_dir, _is_sensitive_file, _link_reason, _local_path_mask, _looks_binary, _normalize_patterns, _parse_gitignore, _pattern_match, _review_cues, _secret_hits, _sha256_file, _split_allow_hits, redact_local_paths, REVIEW_CUE_CAP  # noqa: F401



def _include_hits(includes, rel: str, name: str, is_dir: bool = False) -> bool:
    '''--include 强制纳入：目录/文件/glob；目录前缀也算（便于整棵源码目录纳入）。'''
    for pat in includes:
        if _pattern_match(pat, rel, name):
            return True
        if is_dir and not any(ch in pat for ch in "*?[") and pat.startswith(rel + "/"):
            return True
    return False


def build_plan(
    target: Path,
    *,
    exclude_patterns=(),
    include_patterns=(),
    allow_hits=(),
    use_gitignore: bool = True,
    out_path: Path | None = None,
    max_file_bytes: int = int(DEFAULT_MAX_FILE_MB * MIB),
    redact_secrets: bool = False,
    redact_local_paths: bool = False,
) -> dict:
    """只读扫描 target，返回 included / excluded / findings 计划。"""
    target = target.resolve()
    excludes = _normalize_patterns(exclude_patterns)
    includes = _normalize_patterns(include_patterns)
    gi_rules = _parse_gitignore(target) if use_gitignore else []
    allow = _split_allow_hits(allow_hits)

    out_rel = None
    if out_path is not None:
        try:
            out_rel = out_path.resolve().relative_to(target).as_posix()
        except ValueError:
            out_rel = None

    included: list[dict] = []
    excluded: list[dict] = []
    cues: list[dict] = []
    default_dirs_low = {d.lower() for d in DEFAULT_EXCLUDE_DIRS}

    for root, dirs, files in os.walk(target, followlinks=False):
        rp = Path(root)
        relroot = "" if rp == target else rp.relative_to(target).as_posix()
        kept = []
        for name in sorted(dirs):
            p = rp / name
            rel = f"{relroot}/{name}" if relroot else name
            link_reason = _link_reason(p)
            if link_reason:
                excluded.append({"path": rel, "kind": "dir", "reason": link_reason})
                continue
            if out_rel is not None and (rel == out_rel or rel.startswith(out_rel + "/")):
                excluded.append({"path": rel, "kind": "dir", "reason": "output_dir"})
                continue
            low = name.lower()
            reason = None
            forced = bool(includes) and _include_hits(includes, rel, name, is_dir=True)
            if _is_sensitive_dir(name):
                reason = "sensitive_dir"
            elif forced:
                reason = None
            elif low in default_dirs_low:
                reason = "default_exclude_dir"
            elif gi_rules and _gitignore_match(rel, name, True, gi_rules):
                reason = "gitignore"
            elif excludes and any(_pattern_match(pat, rel, name) for pat in excludes):
                reason = "exclude"
            if reason:
                excluded.append({"path": rel, "kind": "dir", "reason": reason})
                continue
            kept.append(name)
        dirs[:] = kept

        for name in sorted(files):
            p = rp / name
            rel = f"{relroot}/{name}" if relroot else name
            link_reason = _link_reason(p)
            if link_reason:
                excluded.append({"path": rel, "kind": "file", "reason": link_reason})
                continue
            if _is_sensitive_file(name):
                excluded.append({"path": rel, "kind": "file", "reason": "sensitive_name"})
                continue
            forced = bool(includes) and _include_hits(includes, rel, name)
            reason = None
            if forced:
                reason = None
            elif _default_file_excluded(name):
                reason = "default_exclude_file"
            elif gi_rules and _gitignore_match(rel, name, False, gi_rules):
                reason = "gitignore"
            elif excludes and any(_pattern_match(pat, rel, name) for pat in excludes):
                reason = "exclude"
            if reason:
                excluded.append({"path": rel, "kind": "file", "reason": reason})
                continue
            try:
                st = p.stat()
                if not p.is_file():
                    excluded.append({"path": rel, "kind": "file", "reason": "not_regular_file"})
                    continue
                digest = _sha256_file(p)
            except OSError:
                excluded.append({"path": rel, "kind": "file", "reason": "unreadable"})
                continue
            included.append({"path": rel, "size": st.st_size, "sha256": digest})

    findings: list[dict] = []
    for rec in included:
        rel = rec["path"]
        if rec["size"] > max_file_bytes:
            findings.append({
                "kind": "large_file", "rule": "large_file", "path": rel, "line": None,
                "preview": f"{rec['size']} bytes > {max_file_bytes} bytes",
            })
            continue
        try:
            blob = (target / rel).read_bytes()
        except OSError:
            findings.append({
                "kind": "unreadable_file", "rule": "unreadable_file", "path": rel,
                "line": None, "preview": "无法读取内容，未扫描",
            })
            continue
        text, is_binary = _decode_text(blob)
        if is_binary:
            rec["binary"] = True
            continue
        if len(cues) < REVIEW_CUE_CAP:
            cues.extend(_review_cues(text, rel)[: REVIEW_CUE_CAP - len(cues)])
        for h in _secret_hits(text, rel):
            try:
                line = int(h["locator"].rsplit(":", 1)[1])
            except (ValueError, IndexError):
                line = None
            findings.append({
                "kind": "scan_limit_exceeded" if h["rule"] == "scan_limit_exceeded" else "secret",
                "rule": h["rule"], "path": rel,
                "line": line, "preview": h["preview"],
            })
        for rule_name, rx in _LOCAL_PATH_RULES:
            for m in rx.finditer(text):
                uname = re.split(r"[\\/]", m.group(0))[-1]
                if uname.lower() in _PLACEHOLDER_HOME_NAMES:
                    continue
                findings.append({
                    "kind": "local_path", "rule": rule_name, "path": rel,
                    "line": text.count("\n", 0, m.start()) + 1,
                    "preview": _local_path_mask(m.group(0)),
                })

    for f in findings:
        if f["kind"] == "scan_limit_exceeded":
            # 不可放行、不可脱敏：只能排除/处理该文件后重跑。
            f["action"] = "blocking"
        elif _finding_allowed(f, allow):
            f["action"] = "allowed"
        elif f["kind"] == "secret" and redact_secrets:
            f["action"] = "redacted"
        elif f["kind"] == "local_path" and redact_local_paths:
            f["action"] = "redacted"
        else:
            f["action"] = "blocking"

    return {"included": included, "excluded": excluded, "findings": findings, "review_cues": cues}


def summarize_plan(plan: dict) -> dict:
    findings = plan["findings"]
    return {
        "included_files": len(plan["included"]),
        "included_bytes": sum(r["size"] for r in plan["included"]),
        "excluded_entries": len(plan["excluded"]),
        "findings": len(findings),
        "blocking": sum(1 for f in findings if f["action"] == "blocking"),
        "allowed": sum(1 for f in findings if f["action"] == "allowed"),
        "redacted": sum(1 for f in findings if f["action"] == "redacted"),
        "review_cues": len(plan.get("review_cues") or []),
    }


def _top_level_has(included: list[dict], prefixes) -> bool:
    for rec in included:
        if "/" in rec["path"]:
            continue
        low = rec["path"].lower()
        if any(low.startswith(p) for p in prefixes):
            return True
    return False


def readiness(plan: dict, license_choice: str) -> dict:
    included = plan["included"]
    has_readme = _top_level_has(included, ("readme",))
    has_license = _top_level_has(included, ("license", "licence", "copying"))
    has_gitignore = any(r["path"] == ".gitignore" for r in included)
    will_create_license = license_choice != "none" and not has_license
    warnings = []
    if not has_readme:
        warnings.append("缺少 README：GitHub 首页不会显示项目说明。")
    if not (has_license or will_create_license):
        warnings.append("缺少 LICENSE：未声明开源许可，默认保留所有权利；可加 --license mit。")
    if not has_gitignore:
        warnings.append("缺少 .gitignore：生成副本时会写入一个通用 .gitignore。")
    return {
        "has_readme": has_readme,
        "has_license": has_license,
        "has_gitignore": has_gitignore,
        "will_create_license": license_choice if will_create_license else None,
        "warnings": warnings,
    }
