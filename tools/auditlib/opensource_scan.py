#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""auditkit opensource 的只读扫描层：规则匹配 + 敏感命中 + 发布计划。

不做任何写操作；只依赖 core 的 SECRET_RULES / 敏感文件名判断。
公开入口：build_plan(target, ...) -> {included, excluded, findings}。
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import stat
from pathlib import Path

from .core import AuditError, SECRET_RULES, is_secret_like_name


MIB = 1024 * 1024
DEFAULT_MAX_FILE_MB = 50.0

# 依赖/缓存/构建/本地工具状态：默认不进开源包
DEFAULT_EXCLUDE_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".tox", ".nox", ".venv", "venv", "env", "node_modules", ".next", ".nuxt",
    ".svelte-kit", ".turbo", ".parcel-cache", ".webpack", "dist", "build", "coverage",
    "htmlcov", ".cache", ".eggs", "site-packages", ".gradle", ".mvn", "target",
    ".bench-home", ".playwright-mcp", ".idea", ".vscode", ".terraform", ".pulumi",
    ".serverless",
}
DEFAULT_EXCLUDE_FILE_PATTERNS = (
    "*.pyc", "*.pyo", "*.pyd", ".DS_Store", "Thumbs.db", "*~", "*.log",
)
SENSITIVE_DIR_NAMES = {".ssh", ".aws", ".gnupg", ".kube", ".azure"}
EXTRA_SENSITIVE_NAMES = {
    ".npmrc", ".pypirc", ".git-credentials", ".htpasswd", ".pgpass", ".dockercfg",
    "auth.json", "token.json",
}
EXTRA_SENSITIVE_SUFFIXES = (".kdbx", ".ppk", ".p8", ".mobileprovision")

# 个人信息扫描：只匹配指向真实用户主目录的绝对路径（示例占位符不报）。
_LOCAL_PATH_RULES = (
    ("local_path_win", re.compile(r"(?i)\b[A-Z]:[\\/]Users[\\/][^\\/\s\"'<>]+")),
    ("local_path_unix", re.compile(r"(?<![\w.])/(?:Users|home)/[^/\s\"'<>]+")),
)
_PLACEHOLDER_HOME_NAMES = {
    "user", "username", "you", "yourname", "your-name", "your_user", "runner",
    "node", "example", "name", "me", "someone",
}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_sensitive_file(name: str) -> bool:
    low = name.lower()
    if is_secret_like_name(name):
        return True
    if low in EXTRA_SENSITIVE_NAMES:
        return True
    if low.endswith(EXTRA_SENSITIVE_SUFFIXES):
        return True
    return False


def _is_sensitive_dir(name: str) -> bool:
    return name.lower() in SENSITIVE_DIR_NAMES


def _normalize_patterns(patterns) -> list[str]:
    out = []
    for raw in patterns or []:
        s = str(raw).strip().replace("\\", "/")
        if s.startswith("./"):
            s = s[2:]
        s = s.strip("/")
        if s:
            out.append(s)
    return out


def _pattern_match(pat: str, rel: str, name: str) -> bool:
    """fnmatch 风格的 glob/路径前缀/目录名匹配（gitignore 与 --exclude 共用）。"""
    if not pat:
        return False
    has_glob = any(ch in pat for ch in "*?[")
    if fnmatch.fnmatchcase(rel, pat) or fnmatch.fnmatchcase(name, pat):
        return True
    if has_glob:
        return False
    if rel == pat or rel.startswith(pat + "/"):
        return True
    if "/" not in pat and pat in rel.split("/"):
        return True
    return False


def _parse_gitignore(target: Path) -> list[tuple[str, bool, bool]]:
    """读根目录 .gitignore 的常见子集：pattern、取反、仅目录。完整 git 语义不保证。"""
    p = target / ".gitignore"
    if not p.is_file():
        return []
    try:
        lines = p.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return []
    rules: list[tuple[str, bool, bool]] = []
    for raw in lines:
        s = raw.rstrip()
        if not s.strip() or s.lstrip().startswith("#"):
            continue
        neg = s.startswith("!")
        if neg:
            s = s[1:]
        dir_only = s.endswith("/")
        if dir_only:
            s = s[:-1]
        if s.startswith("/"):
            s = s[1:]
        s = s.strip()
        if s:
            rules.append((s, neg, dir_only))
    return rules


def _gitignore_match(rel: str, name: str, is_dir: bool, rules) -> bool:
    matched = False
    for pat, neg, dir_only in rules:
        if dir_only and not is_dir:
            continue
        if _pattern_match(pat, rel, name):
            matched = not neg
    return matched


def _split_allow_hits(specs) -> list[tuple[str, str]]:
    """--allow-hit 必须是精确的 `项目内相对路径::规则名`；不支持通配符或裸路径。"""
    out = []
    for raw in specs or []:
        s = str(raw).strip()
        if not s:
            continue
        if "::" not in s:
            raise AuditError(f"--allow-hit 必须写成 PATH::RULE（例如 tests/a.py::openai_style_key）: {s!r}")
        path_pat, rule = s.rsplit("::", 1)
        path_pat = path_pat.strip().replace("\\", "/")
        rule = rule.strip()
        if not path_pat or not rule:
            raise AuditError(f"--allow-hit 的 PATH 和 RULE 都不能为空: {s!r}")
        if any(ch in path_pat for ch in "*?["):
            raise AuditError(f"--allow-hit 的 PATH 必须是精确相对路径（不支持通配符）: {path_pat!r}")
        if any(ch in rule for ch in "*?["):
            raise AuditError(f"--allow-hit 的 RULE 必须是精确规则名（不支持通配符）: {rule!r}")
        out.append((path_pat, rule))
    return out


def _finding_allowed(f: dict, allow) -> bool:
    return any(f["path"] == path and f.get("rule") == rule for path, rule in allow)


def _local_path_mask(s: str) -> str:
    parts = re.split(r"([\\/])", s)
    tail = parts[-1] if parts else s
    if not tail:
        return "[本地路径]"
    return s[: max(0, len(s) - len(tail))] + "…"


def redact_local_paths(text: str) -> tuple[str, int]:
    count = 0
    for _name, rx in _LOCAL_PATH_RULES:
        text, n = rx.subn("<USER_HOME>", text)
        count += n
    return text, count


def _looks_binary(blob: bytes) -> bool:
    return b"\x00" in blob[:8192]


SECRET_HIT_LIMIT = 2000


def _link_reason(p: Path) -> str | None:
    """符号链接或 Windows 目录联接（junction）都会让遍历越出项目根，必须排除。"""
    try:
        if p.is_symlink():
            return "symlink"
    except OSError:
        return "symlink"
    try:
        is_junction = getattr(p, "is_junction", None)
        if is_junction is not None:
            if is_junction():
                return "junction"
        elif os.name == "nt":
            attrs = getattr(p.lstat(), "st_file_attributes", 0)
            if attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
                return "junction"
    except OSError:
        return "symlink"
    return None


def _secret_hits(text: str, label: str, limit: int = SECRET_HIT_LIMIT) -> list[dict]:
    """用 core.SECRET_RULES 扫文本；跳过脱敏后的占位符，避免复扫误报。

    返回结构与 core.find_secret_matches 相同（locator 带行号、preview 打码）。
    预览上限只截断“报告条数”：超过时追加一个 scan_limit_exceeded 哨兵，
    由 build_plan 标成不可放行的 blocking，绝不让放行规则掩盖后续规则。
    """
    hits: list[dict] = []
    for name, rx in SECRET_RULES:
        for m in rx.finditer(text):
            if name in {"bearer_token", "generic_assignment"}:
                value = m.group(2) if m.lastindex and m.lastindex >= 2 else m.group(0)
            else:
                value = m.group(0)
            if value.strip("'\" ") in {"[REDACTED]", "<USER_HOME>", "REDACTED"}:
                continue
            line_no = text.count("\n", 0, m.start()) + 1
            full = m.group(0)
            masked = full[:6] + "…[MASKED]" if len(full) > 6 else "[MASKED]"
            hits.append({"rule": name, "locator": f"{label}:{line_no}", "preview": masked})
            if len(hits) >= limit:
                hits.append({
                    "rule": "scan_limit_exceeded",
                    "locator": f"{label}:{line_no}",
                    "preview": "命中数量超过报告上限，扫描被截断：必须排除或处理该文件",
                })
                return hits
    return hits


def _default_file_excluded(name: str) -> bool:
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, pat.lower()) for pat in DEFAULT_EXCLUDE_FILE_PATTERNS)


def build_plan(
    target: Path,
    *,
    exclude_patterns=(),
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
            if low in default_dirs_low:
                reason = "default_exclude_dir"
            elif _is_sensitive_dir(name):
                reason = "sensitive_dir"
            elif gi_rules and _gitignore_match(rel, name, True, gi_rules):
                reason = "gitignore"
            elif excludes and _pattern_match(rel, name, excludes):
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
            if _default_file_excluded(name):
                excluded.append({"path": rel, "kind": "file", "reason": "default_exclude_file"})
                continue
            if gi_rules and _gitignore_match(rel, name, False, gi_rules):
                excluded.append({"path": rel, "kind": "file", "reason": "gitignore"})
                continue
            if excludes and _pattern_match(rel, name, excludes):
                excluded.append({"path": rel, "kind": "file", "reason": "exclude"})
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
        if _looks_binary(blob):
            rec["binary"] = True
            continue
        text = blob.decode("utf-8", errors="replace")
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

    return {"included": included, "excluded": excluded, "findings": findings}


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
