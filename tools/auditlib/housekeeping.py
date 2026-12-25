#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""housekeeping：只读列出 / 可选归档 audits/ 下明显的测试与压测遗留目录（绝不触碰 registry 登记的 slug）。"""

from __future__ import annotations

import json
import re
import shutil

from datetime import datetime
from pathlib import Path
from .core import AuditError, home_dir, load_json, now_iso, write_json

_TEST_DIR_PATTERNS = (
    re.compile(r"^app-[0-9a-f]{6}$"),
    re.compile(r"^rw-bench-.+"),
    re.compile(r"^(?:good|bad)-app-[0-9a-f]+$"),
)
_PROTECTED = {"registry.json", ".locks", ".jobs"}
_REAL_ARCHIVE_MARKERS = ("report.md", "scores.json", "findings.json", "reviews.jsonl", "acceptance.json",
                         "evaluation.json", "authorization.json", "rounds.jsonl", "baseline.json",
                         "evidence.jsonl", "scoring.json", "plan.json",
                         "scan.json", "profile.json", "precheck.json", "checks.json", "checks-output.json",
                         "graph.json", "deepchecks.json", "injection-scan.json", "agentchecks.json", "manifest.json")


def _looks_like_real_archive(d: Path) -> bool:
    """带任何真实审计阶段产物标记（报告/评分/发现/复核/授权/基线/scan/deepchecks 等）的目录一律不当作测试垃圾；读不了时保守返回 True。"""
    try:
        return any((d / m).is_file() for m in _REAL_ARCHIVE_MARKERS)
    except OSError:
        return True


def _registered_slugs(home: Path) -> set:
    out: set = set()
    reg = home / "audits" / "registry.json"
    if not reg.exists():
        return out
    try:
        doc = load_json(reg)
    except Exception as exc:
        raise AuditError(f"audits/registry.json 无法解析，拒绝 housekeeping 以免误移已登记档案: {exc}") from exc
    if not isinstance(doc, dict):
        raise AuditError("audits/registry.json 结构非法，拒绝 housekeeping 以免误移已登记档案")
    targets = doc.get("targets", {})
    if targets is None:
        targets = {}
    if not isinstance(targets, dict):
        raise AuditError("audits/registry.json 结构非法：targets 必须是对象，拒绝 housekeeping 以免误移已登记档案")
    for k, v in targets.items():
        if not isinstance(v, dict) or not isinstance(v.get("slug"), str) or not v.get("slug").strip():
            raise AuditError(f"audits/registry.json 结构非法：targets[{k!r}] 必须是含非空字符串 slug 的对象，拒绝 housekeeping")
        out.add(v["slug"].strip())
    slugs = doc.get("slugs", {})
    if slugs is None:
        slugs = {}
    if isinstance(slugs, dict):
        for k, v in slugs.items():
            if not isinstance(k, str) or not k.strip():
                raise AuditError("audits/registry.json 结构非法：slugs 键必须是非空字符串")
            if isinstance(v, dict):
                tp = v.get("target")
                if tp is not None and not isinstance(tp, str):
                    raise AuditError("audits/registry.json 结构非法：slugs 条目的 target 必须是字符串")
            elif not isinstance(v, str):
                raise AuditError("audits/registry.json 结构非法：slugs 值必须是字符串或含 target 的对象")
            out.add(k.strip())
    elif isinstance(slugs, list):
        for x in slugs:
            if not isinstance(x, str) or not x.strip():
                raise AuditError("audits/registry.json 结构非法：slugs 数组元素必须是非空字符串")
            out.add(x.strip())
    else:
        raise AuditError("audits/registry.json 结构非法：slugs 必须是对象或数组，拒绝 housekeeping")
    return out


def find_housekeeping_candidates(home: Path) -> list:
    audits = home / "audits"
    if not audits.is_dir():
        return []
    registered = _registered_slugs(home)
    out = []
    for d in sorted(audits.iterdir()):
        if not d.is_dir() or d.name in _PROTECTED or d.name in registered or d.name.startswith("_"):
            continue
        if any(p.match(d.name) for p in _TEST_DIR_PATTERNS) and not _looks_like_real_archive(d):
            try:
                size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            except OSError:
                size = 0
            out.append({"name": d.name, "bytes": size})
    return out


def cmd_housekeeping(args) -> int:
    home = home_dir(args)
    audits = home / "audits"
    cands = find_housekeeping_candidates(home)
    total = sum(c["bytes"] for c in cands)
    res = {
        "mode": "apply" if getattr(args, "apply", False) else "dry-run",
        "candidate_count": len(cands), "candidate_bytes": total,
        "candidates": [c["name"] for c in cands][:200], "candidate_sizes": cands[:60],
        "note": ("仅匹配明显的测试/压测命名（app-<6位hex>、rw-bench-*、good/bad-app-*）且未在 registry 登记的目录；"
                 "registry 登记 slug（无论目标是否存在）与含 report/scores/findings 等真实审计标记的目录一律保护，registry 不可解析/字段类型非法时拒绝执行；"
                 "dry-run 默认；--apply 只移动到 audits/_trash/trash-<时间戳>/ 并写 manifest.json，可手动移回还原。"),
    }
    if getattr(args, "apply", False) and cands:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        dest = audits / "_trash" / f"trash-{ts}"
        dest.mkdir(parents=True, exist_ok=True)
        manifest = []
        for c in cands:
            src = audits / c["name"]
            try:
                shutil.move(str(src), str(dest / c["name"]))
                manifest.append({"name": c["name"], "bytes": c["bytes"]})
            except OSError as exc:
                manifest.append({"name": c["name"], "bytes": c["bytes"], "error": str(exc)})
        write_json(dest / "manifest.json", {"created_at": now_iso(), "moved": manifest,
                                             "note": "按原目录名移回 audits/ 即可还原；未触碰任何未匹配目录与 registry 登记 slug"})
        res["trash_dir"] = str(dest)
        res["moved_count"] = sum(1 for m in manifest if "error" not in m)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0
