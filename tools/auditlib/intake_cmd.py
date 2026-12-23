#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""auditkit intake 子命令分发。"""

from __future__ import annotations

import json
from pathlib import Path

from .core import AuditError, home_dir, load_json, now_iso, redact_text
from .intake_base import (
    INTAKE_SCHEMA, INTAKE_STATUSES, list_records, load_record, new_intake_id,
    reject_record, save_record, touch,
)
from .intake_validate import normalize_items, verify_items
from .intake_sandbox import run_sandbox
from .intake_review import review_intake
from .intake_merge import merge_candidate, rollback_intake
from .intake_patrol import run_patrol


def _redact_record_for_secret_safety(rec: dict) -> None:
    """疑似含密钥时，只把脱敏副本写入 intake 记录文件，原文不落盘。"""
    for key in ("quote", "source", "items"):
        if key not in rec or rec[key] is None:
            continue
        raw = json.dumps(rec[key], ensure_ascii=False)
        red, _ = redact_text(raw)
        rec[key] = json.loads(red)


def _cmd_ingest(home: Path, args) -> int:
    doc = load_json(Path(args.entry).resolve())
    if not isinstance(doc, dict):
        raise AuditError("--entry 必须是 JSON 对象（{source, quote, items:[...]} 或单条候选对象）")

    default_kind = doc.get("kind")
    raw_items = doc["items"] if isinstance(doc.get("items"), list) else [doc]
    if isinstance(raw_items, list):
        prepared = []
        for r in raw_items:
            if isinstance(r, dict) and "kind" not in r and default_kind in {"glossary", "lesson", "rubric"}:
                r = dict(r)
                r["kind"] = default_kind
            prepared.append(r)
        raw_items = prepared

    items, norm_errors = normalize_items(raw_items)
    source = doc.get("source")
    if source is None and doc.get("source_url"):
        source = {"url": doc["source_url"]}
    elif isinstance(source, str):
        source = {"url": source}
    quote = doc.get("quote") if doc.get("quote") is not None else doc.get("excerpt")
    author = str(args.author or doc.get("author") or "audit-agent").strip() or "audit-agent"
    rid = new_intake_id(home, args.id)

    chk = verify_items(home, items, source, quote, exclude_intake_id=rid)
    if norm_errors:
        chk["errors"] = norm_errors + chk["errors"]
        chk["passed"] = False

    rec = {
        "schema": INTAKE_SCHEMA, "id": rid, "status": "candidate",
        "created_at": now_iso(), "updated_at": now_iso(),
        "author": author, "source": source, "quote": quote,
        "claimed_status": doc.get("claimed_status"), "items": items,
        "checks": chk, "sandbox": None, "reviews": [], "merge": None, "history": [],
    }
    touch(rec, "ingested", f"author={author}, items={len(items)}")
    if not chk["passed"]:
        reject_record(rec, "check", chk["errors"])
    if chk.get("secret_detected"):
        _redact_record_for_secret_safety(rec)

    save_record(home, rec)
    print(json.dumps({
        "id": rid, "status": rec["status"], "author": author, "items_count": len(items),
        "kinds": sorted({x.get("kind") for x in items if isinstance(x, dict)}),
        "checks_passed": chk["passed"], "errors": chk["errors"], "warnings": chk["warnings"],
        "candidate_hash": chk["candidate_hash"], "file": str(Path(home) / "learning" / "intake" / f"{rid}.json"),
        "next": ("确定性核验通过，候选状态为 candidate；下一步 --print-commands 预览沙盒命令" if rec["status"] == "candidate"
                 else "确定性核验未通过，已直接置为 rejected（不进入沙盒/复核/合并）"),
    }, ensure_ascii=False, indent=2))
    return 0 if rec["status"] == "candidate" else 1


def _cmd_check(home: Path, args) -> int:
    rec = load_record(home, args.id)
    if rec.get("status") != "candidate":
        raise AuditError(f"仅 status=candidate 可重新 check（当前 {rec.get('status')}）")
    chk = verify_items(home, rec.get("items") or [], rec.get("source"), rec.get("quote"), exclude_intake_id=rec["id"])
    prev_h = (rec.get("checks") or {}).get("candidate_hash")
    rec["checks"] = chk
    if rec.get("sandbox") and rec["sandbox"].get("candidate_hash") != chk["candidate_hash"]:
        rec["sandbox"]["stale"] = True
    if chk.get("secret_detected"):
        _redact_record_for_secret_safety(rec)
    if not chk["passed"]:
        reject_record(rec, "check", chk["errors"])
    else:
        touch(rec, "check_passed", "重新核验通过" if prev_h == chk["candidate_hash"] else "候选内容有变化，已重新核验（旧沙盒/复核哈希失效）")
    save_record(home, rec)
    print(json.dumps({"id": rec["id"], "status": rec["status"], "checks_passed": chk["passed"],
                      "candidate_hash": chk["candidate_hash"], "errors": chk["errors"],
                      "warnings": chk["warnings"]}, ensure_ascii=False, indent=2))
    return 0 if chk["passed"] else 1


def _summary_row(r: dict) -> dict:
    revs = r.get("reviews") or []
    return {
        "id": r.get("id"), "status": r.get("status"), "author": r.get("author"),
        "created_at": r.get("created_at"), "updated_at": r.get("updated_at"),
        "items_count": len(r.get("items") or []),
        "kinds": sorted({x.get("kind") for x in (r.get("items") or []) if isinstance(x, dict)}),
        "checks_passed": (r.get("checks") or {}).get("passed"),
        "sandbox_passed": (r.get("sandbox") or {}).get("passed"),
        "last_review_verdict": revs[-1].get("verdict") if revs else None,
    }


def cmd_intake(args) -> int:
    home = home_dir(args)
    act = args.intake_action
    if act == "ingest":
        return _cmd_ingest(home, args)
    if act == "check":
        return _cmd_check(home, args)
    if act == "sandbox":
        rec = load_record(home, args.id)
        from .core_util import _resolve_command_approval
        _ok, _by = _resolve_command_approval(args)
        return run_sandbox(home, rec, timeout=args.timeout, pytest_workers=args.pytest_workers,
                           print_commands=args.print_commands, approve_commands=_ok,
                           approved_by=_by, model_channel=args.model_channel)
    if act == "review":
        entry = load_json(Path(args.entry).resolve())
        return review_intake(home, args.id, entry)
    if act == "merge":
        return merge_candidate(home, args.id, slug=args.slug or "ai-audit")
    if act == "rollback":
        return rollback_intake(home, args.id, confirm=args.confirm, approved_by=args.approved_by,
                               reason=args.reason, slug=args.slug or "ai-audit")
    if act == "reject":
        rec = load_record(home, args.id)
        if rec.get("status") != "candidate":
            raise AuditError(f"仅 status=candidate 可手动 reject（当前 {rec.get('status')}）")
        reason = str(args.reason or "").strip()
        if not reason:
            raise AuditError("手动 reject 必须提供 --reason")
        reject_record(rec, "manual", [reason], extra={"rejected_by": args.approved_by or "user"})
        save_record(home, rec)
        print(json.dumps({"id": rec["id"], "status": "rejected", "reject": rec["reject"]}, ensure_ascii=False, indent=2))
        return 0
    if act == "list":
        rows = [_summary_row(r) for r in list_records(home)]
        if args.status:
            if args.status not in INTAKE_STATUSES:
                raise AuditError("status 过滤只能是: " + " / ".join(INTAKE_STATUSES))
            rows = [r for r in rows if r["status"] == args.status]
        print(json.dumps({"count": len(rows), "records": rows}, ensure_ascii=False, indent=2))
        return 0
    if act == "show":
        print(json.dumps(load_record(home, args.id), ensure_ascii=False, indent=2))
        return 0
    if act == "patrol":
        return run_patrol(home, urls=args.url, query=args.query, from_file=args.from_file,
                          limit=args.limit, timeout=args.timeout,
                          approve_web=args.approve_web, approved_by=args.approved_by)
    raise AuditError(f"未知 intake 子命令: {act}")
