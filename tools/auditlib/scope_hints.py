#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scope_hints：IMPLEMENT 范围校验辅助（建议排除模式与源码类豁免识别），供 verification_rollback 调用。"""

from __future__ import annotations

import re

from pathlib import Path
from .core import CODE_EXTS


_NON_SOURCE_EXTS = {
    ".md", ".markdown", ".txt", ".rst", ".json", ".jsonl", ".ndjson", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".log", ".csv", ".tsv", ".html", ".htm", ".xml", ".css", ".scss", ".lock", ".png", ".jpg", ".jpeg", ".webp", ".gif",
    ".svg", ".ico", ".pdf", ".zip", ".gz", ".tar", ".7z", ".bin", ".exe", ".dll", ".so", ".dylib", ".pyc", ".pyo",
    ".sqlite", ".db", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp3", ".mp4", ".wav", ".mov", ".xlsx", ".docx",
    ".pptx", ".parquet",
}
_SOURCE_SNIFF_RE = re.compile(
    r"(?m)^\s*(?:#!|def |class |import |from \w+ import |function\s|const\s+\w+\s*=\s*(?:async\s*)?(?:function|\(|[A-Za-z_$][\w$]*\s*=>)"
    r"|let\s|var\s|export\s|public\s+|private\s+|protected\s+|package\s+main|#include\s|using\s+namespace|interface\s|fn\s+\w+\s*\(|func\s+\w+\s*\()")
_MAX_SNIFF_FILES = 120


def _looks_like_source(target: Path, rel: str) -> bool:
    """源码类文件识别：代码扩展名直接判定；无/冷门扩展名时读前 4KB 做内容嗅探（限流防慢）。"""
    ext = Path(rel).suffix.lower()
    if ext in CODE_EXTS:
        return True
    if ext in _NON_SOURCE_EXTS:
        return False
    p = target / rel
    try:
        if p.stat().st_size > 2_000_000:
            return False
        raw = p.read_bytes()[:4096]
    except OSError:
        return False
    if b"\x00" in raw:
        return False
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1", errors="ignore")
    return bool(_SOURCE_SNIFF_RE.search(text))


def _classify_ignored_source_like(target: Path, ignored: list[str]) -> list[str]:
    out: list[str] = []
    sniffed = 0
    for r in ignored or []:
        ext = Path(r).suffix.lower()
        if ext in CODE_EXTS:
            out.append(r)
            continue
        if ext in _NON_SOURCE_EXTS or sniffed >= _MAX_SNIFF_FILES:
            continue
        sniffed += 1
        if _looks_like_source(target, r):
            out.append(r)
    return sorted(out)


def _suggest_excludes(violations: list[str], limit: int = 8) -> list[str]:
    """根据越界清单给出候选 --exclude 模式（dirname/*，短前缀去重），仅作提示，绝不自动豁免。"""
    groups: dict[str, list[str]] = {}
    for v in violations or []:
        rel = str(v).replace("\\", "/")
        d = rel.rsplit("/", 1)[0] if "/" in rel else ""
        pat = (d + "/*") if d else rel
        groups.setdefault(pat, []).append(rel)
    # 含源码扩展名的目录不给建议（避免引导把 src/* 之类加进 runtime_excludes）
    counts = {pat: len(rels) for pat, rels in groups.items()
              if all(Path(r).suffix.lower() not in CODE_EXTS for r in rels)}
    ordered = sorted(counts, key=lambda p: (-counts[p], p))

    def _covered(pat: str, selected: list) -> bool:
        if not pat.endswith("/*"):
            return False
        base = pat[:-2]
        return any(q.endswith("/*") and (base == q[:-2] or base.startswith(q[:-2] + "/")) for q in selected if q != pat)

    selected: list[str] = []
    for pat in ordered:
        if not _covered(pat, selected):
            selected.append(pat)
    out = [p for p in selected if not _covered(p, selected)]
    return out[:limit]
