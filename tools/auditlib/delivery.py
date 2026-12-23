#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""审计交付索引：为每个 slug 写 manifest.json，并汇总成 audits/index.json（交付物可发现、可校验哈希）。"""

from __future__ import annotations

import json

from pathlib import Path
from .core import now_iso, sha256_file, write_json

ARTIFACTS = (
    ("report.md", "report"), ("scores.json", "scores"), ("evidence.jsonl", "evidence"),
    ("findings.json", "findings"), ("deepchecks.json", "deepchecks"), ("self-review.json", "self_review"),
    ("agentchecks.json", "agentchecks"), ("scoring.json", "scoring"),
    ("probe.json", "probe"),
)


def update_delivery_index(home: Path, slug: str | None = None) -> dict:
    audits_root = home / "audits"
    audits: dict = {}
    if audits_root.is_dir():
        for d in sorted(p for p in audits_root.iterdir() if p.is_dir() and not p.name.startswith(".")):
            arts = []
            for fname, role in ARTIFACTS:
                fp = d / fname
                if fp.is_file():
                    arts.append({"path": fp.relative_to(home).as_posix(), "role": role, "sha256": sha256_file(fp)})
            if not arts:
                continue
            scores = {}
            if (d / "scores.json").is_file():
                try:
                    scores = json.loads((d / "scores.json").read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    scores = {}
            rounds = 0
            rl = d / "rounds.jsonl"
            if rl.is_file():
                rounds = len([x for x in rl.read_text(encoding="utf-8").splitlines() if x.strip()])
            s = scores.get("scores") or {}
            manifest = {
                "slug": d.name, "generated_at": now_iso(), "latest_round": rounds,
                "scores": {k: (s.get(k) or {}).get("value") for k in ("A", "B", "C", "S")} if scores else {},
                "verdict": (scores.get("verdict") or {}).get("code") if scores else None,
                "artifacts": arts,
            }
            write_json(d / "manifest.json", manifest)
            audits[d.name] = {
                "latest_round": rounds, "verdict": manifest["verdict"], "scores": manifest["scores"],
                "manifest": f"audits/{d.name}/manifest.json",
                "report": next((a["path"] for a in arts if a["role"] == "report"), None),
                "scores_path": next((a["path"] for a in arts if a["role"] == "scores"), None),
            }
    topics = {s: {"manifestPath": v["manifest"]} for s, v in audits.items()}
    current = slug if slug in audits else (sorted(audits)[-1] if audits else None)
    index = {
        "schema": 1, "generated_at": now_iso(),
        "current": f"audits/{current}/manifest.json" if current else None,
        "topics": topics, "audits": audits,
    }
    write_json(audits_root / "index.json", index)
    return index
