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


def _decode_text(blob: bytes) -> tuple[str, bool]:
    '''解码文本文件：识别 UTF-8 / UTF-16 / UTF-32 的 BOM；无 BOM 且前 8KB 含 NUL 才当二进制。

    Windows PowerShell 5.1 的 Out-File 默认写 UTF-16LE（带 BOM）；旧实现只按 UTF-8 解码并把含 NUL
    的文件一律当二进制跳过，会静默漏扫其中的密钥与本地路径。
    '''
    if blob.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return blob.decode("utf-32", errors="replace"), False
    if blob.startswith((b"\xff\xfe", b"\xfe\xff")):
        return blob.decode("utf-16", errors="replace"), False
    if blob.startswith(b"\xef\xbb\xbf"):
        return blob.decode("utf-8-sig", errors="replace"), False
    if b"\x00" in blob[:8192]:
        return "", True
    return blob.decode("utf-8", errors="replace"), False


def _looks_binary(blob: bytes) -> bool:
    return _decode_text(blob)[1]


# 内部过程用语 / 占位符线索：只提示人工复核，不阻断，也不计入 summary 的 blocking/allowed/redacted。
# 这类词写进要公开的 README/文档/提交信息，通常意味着把内部流程、脱敏动作或 AI 工具名带给了外部。
REVIEW_CUE_TERMS = (
    "开源版说明", "开源工程版", "内部仓库", "内部审计", "清洗后的工程版", "未随开源版",
    "已脱敏", "B0SAMPLE", "GPT-Image", "gpt-image", "ChatGPT", "Midjourney", "AI 生成", "AI生成",
)
REVIEW_CUE_CAP = 200


def _review_cues(text: str, label: str, limit: int = 10) -> list[dict]:
    '''扫描内部过程用语线索（不阻断，供人工复核）。'''
    out: list[dict] = []
    lines = text.splitlines()
    for term in REVIEW_CUE_TERMS:
        low = term.lower()
        shown = 0
        for i, line in enumerate(lines, 1):
            if low in line.lower():
                out.append({"rule": "meta_term", "term": term, "path": label,
                            "line": i, "preview": line.strip()[:120]})
                shown += 1
                if shown >= limit:
                    break
    return out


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
