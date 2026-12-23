#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""intake 基础层：候选记录存取、生命周期状态、candidate_hash 与把候选应用到文件树（沙盒与合并共用同一实现）。"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from pathlib import Path

from .core import AuditError, _canonical_hash, load_json, now_iso, today_str, write_json
from .teaching import _jsonl_load, load_glossary

INTAKE_SCHEMA = "intake/v1"
INTAKE_KINDS = ("glossary", "lesson", "rubric")
INTAKE_STATUSES = ("candidate", "rejected", "merged", "rolled_back")
# 仍占用查重名额的状态：rejected / rolled_back 允许修正后重新摄入
ACTIVE_DUP_STATUSES = {"candidate", "merged"}
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def intake_dir(home: Path) -> Path:
    return home / "learning" / "intake"


def intake_id_or_raise(value: str) -> str:
    s = str(value or "").strip()
    if not _ID_RE.match(s) or ".." in s:
        raise AuditError(f"非法 intake id: {value!r}（仅限字母数字与 . _ -，1-64 字符，不含 ..）")
    return s


def intake_path(home: Path, intake_id: str) -> Path:
    return intake_dir(home) / f"{intake_id_or_raise(intake_id)}.json"


def load_record(home: Path, intake_id: str) -> dict:
    p = intake_path(home, intake_id)
    if not p.is_file():
        raise AuditError(f"intake 候选记录不存在: {intake_id}")
    doc = load_json(p)
    if not isinstance(doc, dict) or doc.get("schema") != INTAKE_SCHEMA:
        raise AuditError(f"非法 intake 记录文件: {p}")
    return doc


def save_record(home: Path, record: dict) -> Path:
    p = intake_path(home, record["id"])
    write_json(p, record)
    return p


def list_records(home: Path) -> list[dict]:
    d = intake_dir(home)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.json")):
        if not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(doc, dict) and doc.get("schema") == INTAKE_SCHEMA:
            out.append(doc)
    out.sort(key=lambda r: (str(r.get("created_at") or ""), str(r.get("id") or "")))
    return out


def new_intake_id(home: Path, requested: str | None = None) -> str:
    if requested:
        rid = intake_id_or_raise(requested)
        if intake_path(home, rid).exists():
            raise AuditError(f"intake id 已存在: {rid}")
        return rid
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for _ in range(20):
        rid = f"IN-{stamp}-{uuid.uuid4().hex[:4]}"
        if not intake_path(home, rid).exists():
            return rid
    raise AuditError("无法生成唯一 intake id")


def candidate_hash(items: list[dict]) -> str:
    return _canonical_hash(items)


def touch(record: dict, event: str, detail="") -> None:
    ts = now_iso()
    record["updated_at"] = ts
    hist = record.setdefault("history", [])
    hist.append({"at": ts, "event": event, "detail": detail})


def reject_record(record: dict, stage: str, reasons: list[str], extra: dict | None = None) -> None:
    record["status"] = "rejected"
    rec = {"stage": stage, "reasons": [str(x) for x in reasons], "at": now_iso()}
    if extra:
        rec.update(extra)
    record["reject"] = rec
    touch(record, f"rejected:{stage}", "; ".join(str(x) for x in reasons)[:300])


def _append_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = ""
    if path.exists():
        existing = path.read_text(encoding="utf-8")
    prefix = existing if (not existing or existing.endswith("\n")) else existing + "\n"
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
    path.write_text(prefix + body, encoding="utf-8")


def _next_seq_id(existing_ids, prefix: str) -> str:
    rx = re.compile(rf"^{re.escape(prefix)}(\d+)$")
    nums = []
    for x in existing_ids:
        m = rx.match(str(x or ""))
        if m:
            nums.append(int(m.group(1)))
    return f"{prefix}{(max(nums) if nums else 0) + 1:03d}"


def apply_items_to_tree(root: Path, items: list[dict], intake_id: str) -> dict:
    """把已核验的候选条目写入 root 下的 glossary / lessons / rubric。沙盒与正式合并共用。"""
    summary = {"glossary": [], "lesson": [], "rubric": [], "files_changed": []}
    changed = set()

    g_items = [x for x in items if x.get("kind") == "glossary"]
    if g_items:
        p = root / "learning" / "glossary.jsonl"
        glossary = load_glossary(root)
        taken = {str(g.get("id")) for g in glossary}
        new_rows = []
        for it in g_items:
            gid = _next_seq_id(taken, "T")
            taken.add(gid)
            rec = {
                "id": gid, "en": it["en"], "ipa": it["ipa"], "zh": it["zh"],
                "plain": it["plain"], "technical": it["technical"], "domain": it["domain"],
                "purpose": it["purpose"], "scenarios": list(it["scenarios"]),
                "project_examples": list(it.get("project_examples") or []),
                "related": list(it.get("related") or []), "status": it["status"],
                "sources": list(it["sources"]), "first_seen": today_str(),
                "depth": it.get("depth", "deep"), "intake_id": intake_id,
            }
            new_rows.append(rec)
            summary["glossary"].append({"id": gid, "en": it["en"]})
        _append_jsonl(p, new_rows)
        changed.add("learning/glossary.jsonl")

    l_items = [x for x in items if x.get("kind") == "lesson"]
    if l_items:
        p = root / "learning" / "lessons.jsonl"
        lessons = _jsonl_load(p)
        taken = {str(x.get("id")) for x in lessons}
        new_rows = []
        for it in l_items:
            lid = _next_seq_id(taken, "L")
            taken.add(lid)
            rec = {
                "id": lid, "created_at": now_iso(), "category": it["category"],
                "title": it["title"], "symptom": it["symptom"],
                "recommendation": it["recommendation"], "verification": it["verification"],
                "applicable_flags": list(it.get("applicable_flags") or []),
                "applicable_types": list(it.get("applicable_types") or []),
                # 按 D-2 纪律，合并入经验库的条目状态统一为 candidate（不因单次复核直接升级为 verified）
                "status": "candidate",
                "source_note": it.get("source_note") or "intake 独立复核合并",
                "sources": list(it["sources"]), "intake_id": intake_id,
            }
            new_rows.append(rec)
            summary["lesson"].append({"id": lid, "title": it["title"]})
        _append_jsonl(p, new_rows)
        changed.add("learning/lessons.jsonl")

    r_items = [x for x in items if x.get("kind") == "rubric"]
    if r_items:
        rp = root / "rubric" / "rubric.v1.json"
        rubric = load_json(rp)
        catalog = rubric.setdefault("sources_catalog", {})
        dims = {d["id"]: d for d in rubric.get("dimensions") or []}
        for it in r_items:
            skey = it["source"]
            if skey not in catalog:
                catalog[skey] = {
                    "label": it.get("source_label") or it["title"],
                    "citation": it.get("source_citation") or (it["sources"][0] if it.get("sources") else ""),
                }
            dims[it["dimension"]]["items"].append({
                "id": it["id"], "title": it["title"], "weight": it["weight"],
                "trigger": list(it.get("trigger") or []), "source": skey,
            })
            summary["rubric"].append({"id": it["id"], "dimension": it["dimension"]})
        write_json(rp, rubric)
        changed.add("rubric/rubric.v1.json")

    summary["files_changed"] = sorted(changed)
    return summary
