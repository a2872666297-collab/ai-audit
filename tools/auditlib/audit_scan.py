#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit 拆分模块：audit_scan（由 audit.py 按职责拆出，经 audit 门面导出）。"""

from __future__ import annotations

import ast
import hashlib
import json
import posixpath
import random
import re
import sys
import uuid

from datetime import datetime
from pathlib import Path
from .core import (
    AuditError, CODE_EXTS, CONTENT_OUTPUT_EXTS, IGNORE_FILE_NAMES, MANIFEST_NAMES, OUTPUT_DIR_NAMES,
    TEXT_EXTS, _norm_rel_path, _target_for_slug, audit_dir, count_lines, find_secret_matches, home_dir,
    is_secret_like_name, is_test_path, iter_files, load_json, now_iso, parse_dependencies, read_text,
    redact_text, resolve_target, sha256_file, slug_ok_or_raise, walk_and_hash, write_json,
)
from .agentguard import summarize_coding_agent_surface
from .injection import scan_injection_target


def cmd_scan(args) -> int:
    target = resolve_target(args.target)
    files_info, digest, total_bytes = walk_and_hash(target)

    rels = sorted(files_info.keys())
    coding_agent_surface = summarize_coding_agent_surface(rels)
    by_ext: dict[str, dict] = {}
    top_dirs: dict[str, int] = {}
    manifests, entries, tests, docs, ci, dockerfiles, secret_like = [], [], [], [], [], [], []
    lines_total = 0

    entry_names = {
        "main.py", "app.py", "run.py", "cli.py", "index.js", "index.ts", "server.js",
        "app.js", "app.ts", "main.ts", "app.tsx", "Main.java", "main.go", "main.rs",
    }

    for rel in rels:
        info = files_info[rel]
        ext = Path(rel).suffix.lower() or "(none)"
        b = by_ext.setdefault(ext, {"count": 0, "bytes": 0})
        b["count"] += 1
        b["bytes"] += info["size"]

        top = rel.split("/", 1)[0] if "/" in rel else "."
        top_dirs[top] = top_dirs.get(top, 0) + 1

        name = Path(rel).name
        low = name.lower()
        depth = rel.count("/")

        if ext in TEXT_EXTS and info["size"] <= 1_000_000:
            lines_total += count_lines(read_text(target / rel))

        if low in MANIFEST_NAMES or low.endswith(".csproj"):
            if len(manifests) < 30:
                manifests.append(rel)
        is_entry = name in entry_names or low in {n.lower() for n in entry_names}
        if not is_entry and ext in {".py", ".js", ".ts", ".mjs", ".cjs"} and info["size"] <= 100_000 and len(entries) < 30:
            head = read_text(target / rel, limit=20000)
            if "__name__ == " in head or "__main__" in head or "app.listen(" in head or "createServer(" in head:
                is_entry = True
        if is_entry and len(entries) < 30:
            entries.append(rel)
        if is_test_path(rel):
            tests.append(rel)
        if low.startswith("readme") or low == "agents.md" or rel.startswith("docs/") and ext == ".md":
            docs.append(rel)
        if rel.startswith(".github/workflows/") or low in {"jenkinsfile", "azure-pipelines.yml", ".gitlab-ci.yml"} or rel.startswith(".circleci/"):
            ci.append(rel)
        if low.startswith("dockerfile") or low.startswith("docker-compose"):
            dockerfiles.append(rel)
        if is_secret_like_name(name):
            secret_like.append(rel)

    content_like_outputs = []
    for rel in rels:
        top = rel.split("/", 1)[0] if "/" in rel else ""
        if top and top.lower() in OUTPUT_DIR_NAMES and Path(rel).suffix.lower() in CONTENT_OUTPUT_EXTS:
            content_like_outputs.append(rel)

    summary = {
        "slug": args.slug,
        "target": str(target),
        "scanned_at": now_iso(),
        "digest": digest,
        "files_total": len(rels),
        "total_bytes": total_bytes,
        "lines_total": lines_total,
        "by_ext": dict(sorted(by_ext.items(), key=lambda kv: (-kv[1]["count"], kv[0]))[:30]),
        "top_dirs": top_dirs,
        "manifests": manifests,
        "entries": entries,
        "tests": {"count": len(tests), "files": tests[:150]},
        "docs": {"count": len(docs), "files": docs[:60]},
        "ci": ci[:30],
        "dockerfiles": dockerfiles[:15],
        "output_dirs": sorted({r.split("/", 1)[0] for r in content_like_outputs if "/" in r}),
        "content_like_outputs": {"count": len(content_like_outputs), "files": content_like_outputs[:50]},
        "secret_like_files": secret_like[:50],
        "coding_agent_surface": coding_agent_surface,
        "test_file_count": len(tests),
        "files": files_info,
    }

    if getattr(args, "digest_only", False):
        print(json.dumps({"target": str(target), "files_total": len(rels), "digest": digest}, ensure_ascii=False, indent=2))
        return 0

    if not getattr(args, "slug", None):
        raise AuditError("scan 需要 --slug（或使用 --digest-only）")
    slug_ok_or_raise(args.slug)
    inj = scan_injection_target(target, files_info)
    summary["injection_scan"] = {k: inj[k] for k in ("scan_version", "generated_at", "scanned_files",
                                                     "count", "by_rule", "cues", "truncated", "note")}
    out_dir = audit_dir(home_dir(args), args.slug)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "scan.json", summary)

    printed = {k: v for k, v in summary.items() if k != "files"}
    print(json.dumps(printed, ensure_ascii=False, indent=2))
    return 0


def cmd_hash(args) -> int:
    target = resolve_target(args.target)
    files_info, digest, _ = walk_and_hash(target)
    print(json.dumps({"target": str(target), "files_total": len(files_info), "digest": digest}, ensure_ascii=False, indent=2))
    return 0
