#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review 拆分模块：review_gate（由 review.py 按职责拆出，经 review 门面导出）。"""

from __future__ import annotations

import json
import re

from pathlib import Path
from .core import (
    AuditError, audit_dir, home_dir, load_json, now_iso, read_text, slug_ok_or_raise, write_json,
)
from .review_common import (
    _load_reviews, _nonempty_str, _norm_identity, _norm_independence, _norm_verdict,
    _validate_persisted_record,
)



def validate_review_gate(adir: Path, findings_doc, evidence_ids: set | None, errors: list, warnings: list) -> None:
    """validate 的独立复核门槛：复核记录合法性、fixed/closed 关单记录、复核发现回流。"""
    reviews = _load_reviews(adir, errors)
    seen: set[str] = set()
    for idx, rec in enumerate(reviews, 1):
        rid = str(rec.get("review_id") or "").strip()
        label = f"复核记录 {rid}" if rid else f"复核记录第 {idx} 条"
        if not rid:
            errors.append(f"{label} 缺少 review_id")
        elif rid in seen:
            errors.append(f"复核记录 review_id 重复: {rid}")
        else:
            seen.add(rid)
        _validate_persisted_record(rec, evidence_ids, errors, label)
        if not rec.get("independence_level"):
            warnings.append(f"{label} 为历史记录：缺少 independence_level 独立性档位披露（新复核记录必填）")
        elif _norm_independence(rec.get("independence_level")) == "self_same_context" and rec.get("verified_findings"):
            errors.append(f"{label} 为同上下文自审（self_same_context），不得作为独立复核确认 finding 关单")

    for rec in reviews:
        ref = rec.get("re_review_of")
        if not _nonempty_str(ref):
            continue
        target = next((r for r in reviews if r.get("review_id") == ref), None)
        if target is None:
            errors.append(f"复核记录 {rec.get('review_id')} 的 re_review_of={ref} 不存在")
        elif _norm_verdict(target.get("verdict")) != "reject":
            errors.append(f"复核记录 {rec.get('review_id')} 的 re_review_of={ref} 不是打回修改（reject）的初评")

    flist: list[dict] = []
    if isinstance(findings_doc, dict) and isinstance(findings_doc.get("findings"), list):
        flist = [f for f in findings_doc["findings"] if isinstance(f, dict)]
    fmap = {str(f.get("id")): f for f in flist if f.get("id")}

    gate_on = bool(reviews) or (isinstance(findings_doc, dict) and findings_doc.get("review_gate") == "v1")
    if reviews and findings_doc is None:
        errors.append("存在复核记录（reviews.jsonl）但缺少 findings.json")

    legacy_noted = False
    for f in flist:
        fid = str(f.get("id") or "")
        status = f.get("status")
        if status not in {"fixed", "closed"}:
            continue
        cr = f.get("closed_by_review")
        if not _nonempty_str(cr):
            if gate_on:
                errors.append(
                    f"finding {fid} 状态为 {status} 但缺少独立复核关单记录（closed_by_review）："
                    "必须由非作者的独立复核人在 auditkit review 中以 pass + verified_findings 关单，禁止自查自关"
                )
            elif not legacy_noted:
                warnings.append(
                    "findings.json 为历史格式（未启用 review_gate）：存在未经独立复核关单的 fixed/closed finding；"
                    "新审计经 auditkit findings/review 保存后强制复核关单"
                )
                legacy_noted = True
            continue
        rec = next((r for r in reviews if r.get("review_id") == cr), None)
        if rec is None:
            errors.append(f"finding {fid} 的 closed_by_review={cr} 不存在于 reviews.jsonl")
            continue
        if _norm_verdict(rec.get("verdict")) != "pass":
            errors.append(f"finding {fid} 的关单复核记录 {cr} 结论不是 pass（通过），不能作为关单依据")
        if fid not in (rec.get("verified_findings") or []):
            errors.append(f"finding {fid} 的关单复核记录 {cr} 未在 verified_findings 中确认该 finding")
        vb = f.get("verified_by")
        if _nonempty_str(vb) and _norm_identity(vb) != _norm_identity(rec.get("reviewer")):
            errors.append(f"finding {fid} 的 verified_by={vb} 与复核记录 {cr} 的评审人 {rec.get('reviewer')} 不一致")

    review_order = {r.get("review_id"): i for i, r in enumerate(reviews)}
    for rec in reviews:
        rid = rec.get("review_id")
        for fid in (rec.get("findings_found_ids") or []):
            f = fmap.get(fid)
            if f is None:
                errors.append(f"复核记录 {rid} 的复核发现 {fid} 未回流 findings.json（findings.json 中不存在该 finding）")
                continue
            hist = f.get("reopen_history") if isinstance(f.get("reopen_history"), list) else []
            reopened = any(isinstance(h, dict) and h.get("review_id") == rid for h in hist)
            if f.get("found_by_review") != rid and not reopened:
                errors.append(f"复核记录 {rid} 的复核发现 {fid} 未回流 findings.json（缺少 found_by_review / reopen_history 标记）")
        for fid in (rec.get("verified_findings") or []):
            f = fmap.get(fid)
            if f is None:
                errors.append(f"复核记录 {rid} 在 verified_findings 中确认的 finding {fid} 不在 findings.json 中")
            elif f.get("closed_by_review") != rid:
                # 历史关单可以被后续复核重开/重新关单：只要存在排在后面的复核记录重开过该 finding 即合法
                later_reopened = any(
                    review_order.get(r2.get("review_id"), -1) > review_order.get(rid, -1)
                    and fid in (r2.get("reopened_finding_ids") or [])
                    for r2 in reviews
                )
                if not later_reopened:
                    errors.append(
                        f"复核记录 {rid} 在 verified_findings 中确认 {fid} 已修复，但 findings.json 的 closed_by_review="
                        f"{f.get('closed_by_review')} 未关联该复核记录"
                    )
