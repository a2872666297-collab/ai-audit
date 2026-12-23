#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review 拆分模块：review_records（由 review.py 按职责拆出，经 review 门面导出）。"""

from __future__ import annotations

import json
import re

from pathlib import Path
from .core import (
    AuditError, audit_dir, home_dir, load_json, now_iso, read_text, slug_ok_or_raise, write_json,
)
from .review_common import (
    _REVIEW_ID_RE, _load_reviews, _next_finding_id, _nonempty_str, _norm_independence,
    _norm_verdict, _validate_common, reviews_path,
)



def cmd_review(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)

    if getattr(args, "list_reviews", False):
        recs = _load_reviews(adir)
        rows = [{
            "review_id": r.get("review_id"), "reviewed_at": r.get("reviewed_at"),
            "stage": r.get("stage"), "author": r.get("author"), "reviewer": r.get("reviewer"),
            "independence_level": r.get("independence_level"),
            "verdict": r.get("verdict"), "findings_found_ids": r.get("findings_found_ids") or [],
            "verified_findings": r.get("verified_findings") or [],
        } for r in recs]
        print(json.dumps({"slug": slug, "count": len(rows), "reviews": rows}, ensure_ascii=False, indent=2))
        return 0

    entry = getattr(args, "entry", None)
    if not entry:
        raise AuditError("review 需要 --entry FILE 或 --list")

    doc = load_json(Path(entry).resolve())
    if not isinstance(doc, dict):
        raise AuditError("复核记录必须是 JSON 对象")

    errors: list[str] = []
    warnings: list[str] = []
    existing = _load_reviews(adir, errors)
    if errors:
        raise AuditError("reviews.jsonl 解析失败: " + "; ".join(errors))
    ev_path = adir / "evidence.jsonl"
    evidence_ids = set()
    if ev_path.exists():
        for line in read_text(ev_path).splitlines():
            if line.strip():
                try:
                    item = json.loads(line)
                    if isinstance(item, dict) and item.get("id"):
                        evidence_ids.add(item["id"])
                except json.JSONDecodeError:
                    pass
    rubric = load_json(home / "rubric" / "rubric.v1.json")

    # ---- 复核记录自身字段 ----
    rec_stub = dict(doc)
    reviewed_at = rec_stub.get("reviewed_at") or now_iso()
    rec_stub["reviewed_at"] = reviewed_at
    review_id = str(rec_stub.get("review_id") or "").strip()
    existing_ids = {str(r.get("review_id")) for r in existing if r.get("review_id")}
    if not review_id:
        nums = [int(m.group(1)) for eid in existing_ids if (m := _REVIEW_ID_RE.match(eid))]
        n = max(nums, default=0) + 1
        review_id = f"R-{n:03d}"
        while review_id in existing_ids:
            n += 1
            review_id = f"R-{n:03d}"
    elif review_id in existing_ids:
        raise AuditError(f"review_id 已存在: {review_id}")
    rec_stub["review_id"] = review_id

    verdict = _norm_verdict(rec_stub.get("verdict"))
    if verdict:
        rec_stub["verdict"] = verdict
    stage = rec_stub.get("stage") or "initial"
    rec_stub["stage"] = stage

    _validate_common(rec_stub, evidence_ids, errors, f"复核记录 {review_id}", require_independence=True)
    if not _nonempty_str(reviewed_at):
        errors.append("reviewed_at 必须是非空时间字符串")
    if rec_stub.get("re_review_of"):
        target = next((r for r in existing if r.get("review_id") == rec_stub.get("re_review_of")), None)
        if target is None:
            errors.append(f"re_review_of 引用了不存在的复核记录: {rec_stub.get('re_review_of')}")
        elif _norm_verdict(target.get("verdict")) != "reject":
            errors.append(f"re_review_of={rec_stub.get('re_review_of')} 的初评结论不是打回修改（reject），无需复评")
    elif stage == "re-review":
        errors.append("复评（stage=re-review）必须提供 re_review_of 指向被打回的初评记录")

    # ---- 读取当前 findings 并在副本上合并复核发现 ----
    findings_path = adir / "findings.json"
    fdoc = load_json(findings_path) if findings_path.exists() else {"findings": [], "anti_patterns": []}
    if not isinstance(fdoc, dict):
        raise AuditError("findings.json 必须是对象")
    flist = [dict(f) for f in (fdoc.get("findings") or []) if isinstance(f, dict)]
    fmap = {str(f.get("id")): f for f in flist if f.get("id")}
    taken_ids = set(fmap.keys())

    from .scoring_findings import _validate_findings_doc  # 延迟导入到叶子模块，避免与 scoring 门面形成循环

    found_raw = doc.get("findings_found") or []
    if not isinstance(found_raw, list):
        errors.append("findings_found 必须是数组（新发现给 finding 对象，重开既有 finding 给 ID 字符串）")
        found_raw = []
    new_ids: list[str] = []
    reopened_ids: list[str] = []
    for idx, item in enumerate(found_raw, 1):
        if isinstance(item, str):
            fid = item.strip()
            if fid not in fmap:
                errors.append(f"findings_found[{idx}] 引用了不存在的 finding ID: {fid}（新发现请给 finding 对象）")
                continue
            target = fmap[fid]
            prev_status = target.get("status")
            if prev_status not in {"fixed", "closed"}:
                errors.append(f"findings_found[{idx}] 的 {fid} 当前状态为 {prev_status}，无需重开；复核发现的未关闭项请用 finding 对象记录")
                continue
            hist = target.get("reopen_history") if isinstance(target.get("reopen_history"), list) else []
            hist.append({
                "review_id": review_id, "reopened_at": reviewed_at,
                "previous_status": prev_status, "previous_review": target.get("closed_by_review"),
            })
            target["reopen_history"] = hist
            target["status"] = "open"
            target["closed_by_review"] = None
            target["verified_by"] = ""
            target["verified_at"] = ""
            reopened_ids.append(fid)
            if fid not in taken_ids:
                taken_ids.add(fid)
        elif isinstance(item, dict):
            item = dict(item)
            item_id = str(item.get("id") or "").strip()
            if item_id and item_id in fmap:
                errors.append(f"findings_found[{idx}] 的 ID {item_id} 已存在；重开既有 finding 请直接用字符串 ID")
                continue
            if not item_id:
                item_id = _next_finding_id(flist, taken_ids)
                item["id"] = item_id
            sub_errors: list[str] = []
            norm_doc = _validate_findings_doc({"findings": [item], "anti_patterns": []}, rubric, evidence_ids, sub_errors, [])
            if sub_errors:
                errors.extend(f"findings_found[{idx}] 校验失败: {e}" for e in sub_errors)
                continue
            norm = dict((norm_doc or {}).get("findings", [{}])[0])
            norm["status"] = "open"
            norm["found_by_review"] = review_id
            norm["closed_by_review"] = None
            norm["verified_by"] = ""
            norm["verified_at"] = ""
            norm.setdefault("reopen_history", [])
            flist.append(norm)
            fmap[item_id] = norm
            taken_ids.add(item_id)
            new_ids.append(item_id)
        else:
            errors.append(f"findings_found[{idx}] 只能是 finding ID 字符串或 finding 对象")

    # ---- verified_findings：只有 pass 复核可以确认关单 ----
    verified_raw = doc.get("verified_findings") or []
    if not isinstance(verified_raw, list) or not all(isinstance(x, str) and x.strip() for x in verified_raw):
        errors.append("verified_findings 必须是 finding ID 字符串数组")
        verified = []
    else:
        verified = list(dict.fromkeys(x.strip() for x in verified_raw))
    if verdict != "pass" and verified:
        errors.append("打回修改（reject）的复核不能确认 finding 关单（verified_findings 必须为空）")
    if verified and _norm_independence(rec_stub.get("independence_level")) == "self_same_context":
        errors.append(
            "同上下文自审（self_same_context）不是独立复核，不能确认 finding 关单（verified_findings 必须为空）；"
            "请由非作者的独立复核人（至少同模型独立上下文）完成 review"
        )
    for fid in verified:
        if fid in set(new_ids) | set(reopened_ids):
            errors.append(f"{fid} 同时出现在复核发现与 verified_findings 中：同一复核不能既重开/新增又确认关闭")
            continue
        target = fmap.get(fid)
        if target is None:
            errors.append(f"verified_findings 引用了不存在的 finding ID: {fid}")
            continue
        if target.get("status") == "false_positive":
            errors.append(f"verified_findings 不能确认已判为 false_positive 的发现: {fid}")
            continue
        prev_review = target.get("closed_by_review")
        if target.get("status") in {"fixed", "closed"} and prev_review and prev_review != review_id:
            errors.append(f"{fid} 已由复核记录 {prev_review} 关单，不能由 {review_id} 覆盖；如需重复确认请先重开")

    if verdict == "reject" and not (new_ids or reopened_ids):
        errors.append("打回修改（reject）必须在 findings_found 中列出至少一条复核发现（新 finding 对象或重开的 finding ID）")

    if errors:
        raise AuditError("复核记录校验失败: " + "; ".join(errors))

    # ---- 应用关单 ----
    for fid in verified:
        target = fmap[fid]
        target["status"] = "fixed"
        target["closed_by_review"] = review_id
        target["verified_by"] = rec_stub.get("reviewer")
        target["verified_at"] = reviewed_at

    # ---- 写复核记录 + 回写 findings.json ----
    rec = {
        "review_id": review_id,
        "reviewed_at": reviewed_at,
        "stage": stage,
        "author": rec_stub.get("author"),
        "reviewer": rec_stub.get("reviewer"),
        "reviewer_context": rec_stub.get("reviewer_context"),
        "independence_level": _norm_independence(rec_stub.get("independence_level")),
        "scope": [s.strip() for s in rec_stub.get("scope") or []],
        "verdict": verdict,
        "notes": rec_stub.get("notes"),
        "evidence": [s.strip() for s in rec_stub.get("evidence") or []],
    }
    if rec_stub.get("re_review_of"):
        rec["re_review_of"] = rec_stub.get("re_review_of")
    rec["new_finding_ids"] = new_ids
    rec["reopened_finding_ids"] = reopened_ids
    rec["findings_found_ids"] = new_ids + reopened_ids
    rec["verified_findings"] = verified
    rec["saved_at"] = now_iso()

    adir.mkdir(parents=True, exist_ok=True)
    with reviews_path(adir).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    write_json(adir / "reviews" / f"{review_id}.json", rec)

    open_p0 = sum(1 for f in flist if f.get("priority") == "P0" and f.get("status") == "open")
    out_doc = {
        "findings": flist,
        "anti_patterns": fdoc.get("anti_patterns") if isinstance(fdoc.get("anti_patterns"), list) else [],
        "summary": {
            "total": len(flist),
            "open_p0": open_p0,
            "by_priority": {p: sum(1 for f in flist if f.get("priority") == p) for p in ("P0", "P1", "P2", "P3")},
        },
        "slug": slug,
        "saved_at": now_iso(),
        "review_gate": "v1",
    }
    write_json(findings_path, out_doc)

    print(json.dumps({
        "slug": slug, "review_id": review_id, "verdict": verdict, "reviewer": rec.get("reviewer"),
        "independence_level": rec.get("independence_level"),
        "new_finding_ids": new_ids, "reopened_finding_ids": reopened_ids,
        "findings_found_ids": rec["findings_found_ids"], "verified_findings": verified,
        "findings_file": str(findings_path), "reviews_file": str(reviews_path(adir)),
        "next": "如复核改变开放 P0，请重新运行 auditkit score；完成后运行 auditkit validate",
    }, ensure_ascii=False, indent=2))
    return 0
