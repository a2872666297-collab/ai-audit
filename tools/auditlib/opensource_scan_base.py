#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""opensource_scan 拆分模块：opensource_scan_base（由 opensource_scan.py 按职责拆出，经 opensource_scan 门面导出）。"""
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
    ".serverless", ".workbuddy",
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
