#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""intake 独立复核：复用 review_common 纪律（评审人≠作者、独立只读上下文、范围与证据、pass/reject），结果直接驱动状态流转。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .core import AuditError, now_iso
from .review_common import _norm_identity, _norm_verdict, _validate_common
from .intake_base import _append_jsonl, candidate_hash, intake_dir, reject_record, save_record, touch, load_record


def _normalize_findings_found(raw, errors: list) -> list:
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append("findings_found 必须是数组（字符串问题描述或对象）")
        return []
    out = []
    for i, x in enumerate(raw, 1):
        if isinstance(x, str) and x.strip():
            out.append(x.strip())
        elif isinstance(x, dict) and x:
            out.append(x)
        else:
            errors.append(f"findings_found[{i}] 必须是非空字符串或对象")
    return out


def review_intake(home: Path, intake_id: str, entry: dict) -> int:
    if not isinstance(entry, dict):
        raise AuditError("复核记录 entry 必须是 JSON 对象")
    rec = load_record(home, intake_id)
    if rec.get("status") != "candidate":
        raise AuditError(f"仅 status=candidate 的候选可记录复核，当前为 {rec.get('status')}；被拒后如需重试请重新 ingest")

    author = str(rec.get("author") or "").strip()
    if entry.get("author") is not None and _norm_identity(entry.get("author")) != _norm_identity(author):
        raise AuditError("复核记录中的 author 必须与候选记录的 author 一致，不得更换作者来绕过独立复核")

    doc = {
        "author": author,
        "reviewer": entry.get("reviewer"),
        "reviewer_context": entry.get("reviewer_context"),
        "scope": entry.get("scope"),
        "verdict": entry.get("verdict"),
        "notes": entry.get("notes"),
        "evidence": entry.get("evidence"),
    }
    errors: list[str] = []
    _validate_common(doc, None, errors, f"intake {intake_id} 复核")
    verdict = _norm_verdict(entry.get("verdict"))
    if verdict in {"pass", "reject"}:
        doc["verdict"] = verdict

    findings = _normalize_findings_found(entry.get("findings_found"), errors)
    if verdict == "reject" and not findings:
        errors.append("打回修改（reject）必须在 findings_found 中列出至少一条复核发现")

    cur_hash = candidate_hash(rec.get("items") or [])
    if verdict == "pass":
        if (rec.get("checks") or {}).get("passed") is not True:
            errors.append("复核给出 pass 前，候选必须通过确定性核验（checks.passed=true）")
        sb = rec.get("sandbox") or {}
        if sb.get("passed") is not True:
            errors.append("复核给出 pass 前，候选必须通过沙盒评估（sandbox.passed=true）")
        if (rec.get("checks") or {}).get("candidate_hash") != cur_hash or sb.get("candidate_hash") != cur_hash:
            errors.append("当前候选 items 与 check/sandbox 时不一致（candidate_hash 不匹配），必须重新 check 与 sandbox 后再复核")

    if errors:
        raise AuditError("intake 复核校验失败: " + "; ".join(errors))

    reviews = rec.setdefault("reviews", [])
    nums = [int(m.group(1)) for r in reviews for m in [re.match(r"IR-(\d+)$", str(r.get("review_id") or ""))] if m]
    n = (max(nums) if nums else 0) + 1
    review_id = f"IR-{n:03d}"
    existing = {str(r.get("review_id")) for r in reviews}
    while review_id in existing:
        n += 1
        review_id = f"IR-{n:03d}"

    review = {
        "review_id": review_id, "reviewed_at": now_iso(),
        "author": author, "reviewer": doc["reviewer"], "reviewer_context": doc["reviewer_context"],
        "scope": [s.strip() for s in doc["scope"]], "verdict": verdict,
        "notes": doc["notes"], "evidence": [s.strip() for s in doc["evidence"]],
        "findings_found": findings, "candidate_hash": cur_hash,
        "sandbox_finished_at": (rec.get("sandbox") or {}).get("finished_at"),
        "saved_at": now_iso(),
    }
    reviews.append(review)
    _append_jsonl(intake_dir(home) / "reviews.jsonl", [review])

    if verdict == "reject":
        reject_record(rec, "review", [f"{review_id} 独立复核打回（reviewer={review['reviewer']}）: {review['notes']}"],
                      extra={"review_id": review_id, "reviewer": review["reviewer"], "findings_found": findings})
        nxt = "候选已置为 rejected（终态）；如需修正后重试，请用新条目重新 intake ingest"
    else:
        touch(rec, "review_pass", f"{review_id} 由 {review['reviewer']} 独立复核通过")
        nxt = "门禁齐备，可执行 auditkit intake merge --id " + intake_id

    save_record(home, rec)
    print(json.dumps({
        "id": intake_id, "review_id": review_id, "verdict": verdict, "reviewer": review["reviewer"],
        "status": rec["status"], "findings_found_count": len(findings), "next": nxt,
    }, ensure_ascii=False, indent=2))
    return 0
