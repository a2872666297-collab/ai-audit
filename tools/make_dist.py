#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成干净的正式分发包：排除 __pycache__、*.pyc/*.pyo 与运行时产物。"""
from __future__ import annotations

import argparse
import fnmatch
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXCLUDE_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".tox", ".bench-home", "audits", "dist", "node_modules", "venv", ".venv", ".eggs",
}
EXCLUDE_FILE_PATTERNS = ("*.pyc", "*.pyo", "*.pyd", ".DS_Store", "Thumbs.db", "*~")


def iter_dist_files(root: Path):
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        if p.is_dir() or p.is_symlink():
            continue
        lname = p.name.lower()
        if any(fnmatch.fnmatch(lname, pat.lower()) for pat in EXCLUDE_FILE_PATTERNS):
            continue
        yield rel


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="生成排除缓存与 .pyc 的干净分发包")
    parser.add_argument("--out", default=str(ROOT / "dist" / "ai-audit.zip"), help="输出 ZIP 路径")
    parser.add_argument("--prefix", default="ai-audit", help="压缩包内顶层目录名")
    args = parser.parse_args(argv)
    out = Path(args.out).expanduser()
    if not out.is_absolute():
        out = (Path.cwd() / out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    files = [rel for rel in iter_dist_files(ROOT) if (ROOT / rel).resolve() != out.resolve()]
    bad = [str(rel) for rel in files
           if "__pycache__" in rel.parts or rel.suffix.lower() in {".pyc", ".pyo"}]
    if bad:
        raise SystemExit("分发文件仍包含缓存或字节码: " + ", ".join(bad))
    prefix = (args.prefix or "").strip("/")
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in files:
            arc = (prefix + "/" if prefix else "") + rel.as_posix()
            zf.write(ROOT / rel, arcname=arc)
    names = []
    with zipfile.ZipFile(out, "r") as zf:
        names = zf.namelist()
    leaked = [n for n in names if "__pycache__" in n.split("/") or n.lower().endswith((".pyc", ".pyo"))]
    if leaked:
        raise SystemExit("分发包校验失败，包含缓存/字节码: " + ", ".join(leaked[:5]))
    print(json.dumps({"out": str(out), "files": len(files), "bytes": out.stat().st_size,
                      "prefix": prefix, "excluded": ["__pycache__", "*.pyc", "*.pyo", "audits/", ".bench-home/"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
