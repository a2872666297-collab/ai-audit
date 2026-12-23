#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit 拆分模块：audit_misc（由 audit.py 按职责拆出，经 audit 门面导出）。"""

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



def cmd_sample(args) -> int:
    base = resolve_target(args.dir)
    count = args.count
    if count < 1:
        raise AuditError("--count 必须 >= 1")
    exts = None
    if args.ext:
        exts = {e.strip().lower() if e.strip().startswith(".") else "." + e.strip().lower() for e in args.ext.split(",") if e.strip()}
    items = []
    for p in iter_files(base):
        if exts is not None and p.suffix.lower() not in exts:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        rel = p.relative_to(base).as_posix()
        items.append({"path": str(p), "rel": rel, "size": st.st_size, "mtime": st.st_mtime,
                      "mtime_iso": datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds")})
    if not items:
        print(json.dumps({"dir": str(base), "total": 0, "count": 0, "seed": args.seed, "samples": []}, ensure_ascii=False, indent=2))
        return 0
    items_sorted = sorted(items, key=lambda x: (x["mtime"], x["rel"]))
    selected = []
    if len(items_sorted) <= count:
        for it in reversed(items_sorted):
            rec = dict(it); rec["role"] = "all"
            selected.append(rec)
    elif count == 1:
        rec = dict(items_sorted[-1]); rec["role"] = "latest"
        selected.append(rec)
    else:
        latest = items_sorted[-1]
        earliest = items_sorted[0]
        chosen_keys = {latest["rel"], earliest["rel"]}
        rec = dict(latest); rec["role"] = "latest"; selected.append(rec)
        rec = dict(earliest); rec["role"] = "earliest"; selected.append(rec)
        remaining = [it for it in items_sorted if it["rel"] not in chosen_keys]
        k = min(count - 2, len(remaining))
        rng = random.Random(args.seed)
        for it in rng.sample(remaining, k):
            rec = dict(it); rec["role"] = "random"; selected.append(rec)
    samples = []
    for it in selected:
        samples.append({
            "path": it["path"], "rel": it["rel"], "role": it["role"],
            "size": it["size"], "mtime": it["mtime_iso"],
            "sha256": sha256_file(Path(it["path"])),
        })
    out = {"dir": str(base), "total": len(items), "count": len(samples), "seed": args.seed, "samples": samples}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_redact(args) -> int:
    if bool(args.text is not None) == bool(args.file):
        raise AuditError("redact 需要且只能提供 --text 或 --file 之一")
    if args.text is not None:
        new_text, n = redact_text(args.text)
        sys.stdout.write(new_text + ("" if new_text.endswith("\n") else "\n"))
        return 0
    p = Path(args.file).resolve()
    if not p.is_file():
        raise AuditError(f"文件不存在: {p}")
    raw = read_text(p)
    new_text, n = redact_text(raw)
    if args.in_place:
        p.write_text(new_text, encoding="utf-8")
        print(json.dumps({"file": str(p), "redactions": n, "in_place": True}, ensure_ascii=False))
    else:
        sys.stdout.write(new_text)
    return 0


def cmd_baseline(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    target = _target_for_slug(home, slug, args)
    files_info, digest, _ = walk_and_hash(target)
    rubric = load_json(home / "rubric" / "rubric.v1.json")
    baseline = {
        "slug": slug, "target": str(target), "created_at": now_iso(),
        "rubric_version": rubric.get("version"), "digest": digest,
        "files_total": len(files_info),
        "files": {rel: info["sha256"] for rel, info in sorted(files_info.items())},
    }
    write_json(adir / "baseline.json", baseline)
    print(json.dumps({"slug": slug, "files_total": len(files_info), "digest": digest,
                      "baseline": str(adir / "baseline.json")}, ensure_ascii=False, indent=2))
    return 0


def cmd_diff(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    baseline = load_json(adir / "baseline.json")
    target = _target_for_slug(home, slug, args)
    files_info, digest, _ = walk_and_hash(target)
    old = baseline.get("files") or {}
    new = {rel: info["sha256"] for rel, info in files_info.items()}
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    modified = sorted(r for r in (set(new) & set(old)) if new[r] != old[r])
    result = {
        "slug": slug, "baseline_created_at": baseline.get("created_at"),
        "baseline_digest": baseline.get("digest"), "current_digest": digest,
        "unchanged": len(set(new) & set(old)) - len(modified),
        "added": added, "modified": modified, "removed": removed,
        "counts": {"added": len(added), "modified": len(modified), "removed": len(removed)},
    }
    write_json(adir / "diff.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _locator_file(locator: str) -> str:
    s = str(locator or "").strip()
    if not s:
        return ""
    m = re.match(r"^[A-Za-z]:[\\/]", s)
    start = 3 if m else 0
    idx = s.find(":", start)
    path = s[:idx] if idx != -1 else s
    return _norm_rel_path(path)


def _reverse_affected(graph: dict, changed) -> set:
    reverse: dict = {}
    for e in graph.get("edges") or []:
        reverse.setdefault(e.get("to"), set()).add(e.get("from"))
    affected = set(changed)
    stack = list(changed)
    while stack:
        cur = stack.pop()
        for up in reverse.get(cur, set()):
            if up not in affected:
                affected.add(up)
                stack.append(up)
    return affected


def cmd_incremental(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    baseline_path = adir / "baseline.json"
    if not baseline_path.exists():
        raise AuditError("缺少 baseline.json，请先完成首次审计并保存基线")
    baseline = load_json(baseline_path)
    target = resolve_target(args.target) if getattr(args, "target", None) else resolve_target(baseline["target"])
    files_info, digest, _ = walk_and_hash(target)
    old = baseline.get("files") or {}
    new = {r: i["sha256"] for r, i in files_info.items()}
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    modified = sorted(r for r in (set(new) & set(old)) if new[r] != old[r])
    changed = sorted(set(added) | set(modified) | set(removed))
    graph_used = False
    affected = set(changed)
    gpath = adir / "graph.json"
    if gpath.exists():
        g = load_json(gpath)
        if g.get("target") and str(Path(g["target"]).resolve()) == str(target):
            affected = _reverse_affected(g, changed)
            graph_used = True
    affected_sorted = sorted(affected)
    affected_set = set(affected_sorted)
    ev = {}
    ev_path = adir / "evidence.jsonl"
    if ev_path.exists():
        for line in ev_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if item.get("id"):
                    ev[item["id"]] = item
    stale_ev = set()
    for eid, item in ev.items():
        fp = _locator_file(item.get("locator", ""))
        if fp and fp in affected_set:
            stale_ev.add(eid)
    scoring_path = adir / "scoring.json"
    if not scoring_path.exists():
        raise AuditError("缺少 scoring.json")
    scoring = load_json(scoring_path)
    stale_items = []
    cached_items = []
    for did, dspec in (scoring.get("dimensions") or {}).items():
        for it in dspec.get("items") or []:
            if it.get("state") != "scored":
                continue
            refs = list(it.get("evidence") or [])
            s = [r for r in refs if r in stale_ev]
            if s:
                stale_items.append({"kind": "dimension", "owner": did, "item": it.get("id"), "stale_evidence": s, "previous_level": it.get("level")})
            elif refs:
                cached_items.append({"kind": "dimension", "owner": did, "item": it.get("id"), "level": it.get("level")})
    out = scoring.get("output") or {}
    for c in out.get("criteria") or []:
        if c.get("state") != "scored":
            continue
        refs = list(c.get("evidence") or [])
        s = [r for r in refs if r in stale_ev]
        if s:
            stale_items.append({"kind": "criterion", "owner": "output", "item": c.get("id"), "stale_evidence": s, "previous_level": c.get("level")})
        elif refs:
            cached_items.append({"kind": "criterion", "owner": "output", "item": c.get("id"), "level": c.get("level")})
    invalidated = []
    if args.invalidate and stale_items:
        stale_keys = {(x["kind"], x["owner"], x["item"]): set(x["stale_evidence"]) for x in stale_items}
        for did, dspec in (scoring.get("dimensions") or {}).items():
            for it in dspec.get("items") or []:
                key = ("dimension", did, it.get("id"))
                if key in stale_keys and it.get("state") == "scored":
                    sids = stale_keys[key]
                    it["evidence"] = [r for r in (it.get("evidence") or []) if r not in sids]
                    it["stale_evidence"] = sorted(set(it.get("stale_evidence") or []) | sids)
                    it["state"] = "not_checked"
                    it["level"] = None
                    invalidated.append(f"dimension:{did}/{it.get('id')}")
        for c in out.get("criteria") or []:
            key = ("criterion", "output", c.get("id"))
            if key in stale_keys and c.get("state") == "scored":
                sids = stale_keys[key]
                c["evidence"] = [r for r in (c.get("evidence") or []) if r not in sids]
                c["stale_evidence"] = sorted(set(c.get("stale_evidence") or []) | sids)
                c["state"] = "not_checked"
                c["level"] = None
                invalidated.append(f"criterion:output/{c.get('id')}")
        if any(x["kind"] == "criterion" for x in stale_items):
            out["sample_coverage"] = None
        scoring["output"] = out
        write_json(scoring_path, scoring)
    total_scored = len(cached_items) + len(stale_items)
    plan = {
        "slug": slug, "created_at": now_iso(), "target": str(target),
        "baseline_created_at": baseline.get("created_at"), "current_digest": digest, "graph_used": graph_used,
        "changed": {"added": added, "modified": modified, "removed": removed,
                    "counts": {"added": len(added), "modified": len(modified), "removed": len(removed)}},
        "affected_files": affected_sorted,
        "affected_tests": [f for f in affected_sorted if is_test_path(f)],
        "stale_evidence": sorted(stale_ev), "stale_items": stale_items,
        "cached_items_count": len(cached_items), "cached_items": cached_items,
        "reuse_ratio": round(len(cached_items) / total_scored, 4) if total_scored else None,
        "invalidate_requested": bool(args.invalidate), "invalidated": invalidated,
    }
    write_json(adir / "incremental-plan.json", plan)
    compact = {k: plan[k] for k in ("slug", "graph_used", "changed", "affected_files", "affected_tests",
                                    "stale_evidence", "cached_items_count", "reuse_ratio",
                                    "invalidate_requested", "invalidated")}
    compact["stale_items"] = [f"{x['kind']}:{x['owner']}/{x['item']}" for x in stale_items]
    compact["plan_file"] = str(adir / "incremental-plan.json")
    print(json.dumps(compact, ensure_ascii=False, indent=2))
    return 0
