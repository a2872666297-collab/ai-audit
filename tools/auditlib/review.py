#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立复核机制：复核记录（reviews.jsonl）、复核发现回流 findings、validate 关单门槛。

规则对齐 `docs/代码评审.md`：
- 评审人不能是作者（reviewer != author），且必须写明独立只读上下文 reviewer_context；
- 结论只有 pass（通过）或 reject（打回修改）；reject 必须列出复核发现；
- 复核发现（findings_found）保存时自动回流 findings.json：新发现对象入库、既有 fixed/closed 的 finding ID 重开；
- 只有 pass 复核的 verified_findings 才能把 finding 置为 fixed 并写入 closed_by_review；
- validate 校验：fixed/closed 必须有独立复核通过记录；复核记录里的发现必须已经回流。
"""

from __future__ import annotations

import json
import re

from pathlib import Path
from .core import (
    AuditError, audit_dir, home_dir, load_json, now_iso, read_text, slug_ok_or_raise, write_json,
)


REVIEW_VERDICTS = {"pass", "reject"}

_VERDICT_ALIASES = {
    "pass": "pass", "通过": "pass",
    "reject": "reject", "打回": "reject", "打回修改": "reject",
}

_REVIEW_STAGES = {"initial", "re-review"}

_FINDING_STATUSES = {"open", "fixed", "accepted", "closed", "false_positive"}

_FINDING_ID_RE = re.compile(r"^F-(\d+)$")
_REVIEW_ID_RE = re.compile(r"^R-(\d+)$")


def _norm_verdict(value) -> str | None:
    if not isinstance(value, str):
        return None
    return _VERDICT_ALIASES.get(value.strip().lower()) or _VERDICT_ALIASES.get(value.strip())


def _norm_identity(value) -> str:
    """归一化身份：去掉括号/空白后的说明，例如 "MCode（主代理）" -> "mcode"、"verifier (初评)" -> "verifier"。"""
    s = str(value or "").strip().lower()
    if not s:
        return ""
    return re.split(r"[（(\s]", s, 1)[0]


def reviews_path(adir: Path) -> Path:
    return adir / "reviews.jsonl"


def _load_reviews(adir: Path, errors: list | None = None) -> list[dict]:
    p = reviews_path(adir)
    if not p.exists():
        return []
    out: list[dict] = []
    for i, line in enumerate(read_text(p).splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as exc:
            if errors is not None:
                errors.append(f"reviews.jsonl 第 {i} 行不是合法 JSON: {exc}")
            continue
        if not isinstance(rec, dict):
            if errors is not None:
                errors.append(f"reviews.jsonl 第 {i} 行不是对象")
            continue
        out.append(rec)
    return out


def _nonempty_str(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _str_list(value, nonempty_item: bool = True) -> list[str] | None:
    if not isinstance(value, list):
        return None
    out = []
    for x in value:
        if not isinstance(x, str) or (nonempty_item and not x.strip()):
            return None
        out.append(x.strip())
    return out


def _validate_common(rec: dict, evidence_ids: set | None, errors: list, label: str) -> None:
    author = rec.get("author")
    reviewer = rec.get("reviewer")
    if not _nonempty_str(author):
        errors.append(f"{label} 缺少 author（作者）")
    if not _nonempty_str(reviewer):
        errors.append(f"{label} 缺少 reviewer（独立评审人）")
    if _nonempty_str(author) and _nonempty_str(reviewer) and _norm_identity(author) == _norm_identity(reviewer):
        errors.append(f"{label} 评审人不能是作者本人（独立复核要求 reviewer != author）")
    if not _nonempty_str(rec.get("reviewer_context")):
        errors.append(f"{label} 缺少 reviewer_context（必须写明独立只读上下文，如“独立只读子代理，未继承作者结论”）")
    if not _nonempty_str(rec.get("notes")):
        errors.append(f"{label} 缺少 notes（通过也要写清检查了什么）")
    scope = _str_list(rec.get("scope"))
    if not scope:
        errors.append(f"{label} 缺少评审范围 scope（非空字符串数组，逐文件/逐项列出）")
    verdict = _norm_verdict(rec.get("verdict"))
    if verdict not in REVIEW_VERDICTS:
        errors.append(f"{label} 的 verdict 只能是 pass（通过）或 reject（打回修改）")
    evs = _str_list(rec.get("evidence"))
    if not evs:
        errors.append(f"{label} 缺少 evidence（关联证据 ID 数组，至少 1 条）")
    elif evidence_ids is not None:
        for ref in evs:
            if ref not in evidence_ids:
                errors.append(f"{label} 引用了不存在的证据 ID: {ref}")
    stage = rec.get("stage", "initial")
    if stage not in _REVIEW_STAGES:
        errors.append(f"{label} 的 stage 只能是 initial 或 re-review")


def _next_finding_id(flist: list[dict], taken: set) -> str:
    nums = []
    for f in flist:
        m = _FINDING_ID_RE.match(str(f.get("id") or ""))
        if m:
            nums.append(int(m.group(1)))
    for fid in taken:
        m = _FINDING_ID_RE.match(str(fid))
        if m:
            nums.append(int(m.group(1)))
    n = max(nums, default=0) + 1
    while f"F-{n:03d}" in taken:
        n += 1
    return f"F-{n:03d}"


def _validate_persisted_record(rec: dict, evidence_ids: set | None, errors: list, label: str) -> None:
    _validate_common(rec, evidence_ids, errors, label)
    if not _nonempty_str(rec.get("review_id")):
        errors.append(f"{label} 缺少 review_id")
    if not _nonempty_str(rec.get("reviewed_at")):
        errors.append(f"{label} 缺少 reviewed_at")
    stage = rec.get("stage", "initial")
    if stage == "re-review" and not _nonempty_str(rec.get("re_review_of")):
        errors.append(f"{label} 为复评（re-review）但缺少 re_review_of（被复评的初评 review_id）")
    if rec.get("re_review_of") is not None and not _nonempty_str(rec.get("re_review_of")):
        errors.append(f"{label} 的 re_review_of 必须是非空字符串")
    ff_ids = _str_list(rec.get("findings_found_ids"))
    if ff_ids is None:
        errors.append(f"{label} 的 findings_found_ids 必须是字符串数组")
        ff_ids = []
    vf = _str_list(rec.get("verified_findings"))
    if vf is None:
        errors.append(f"{label} 的 verified_findings 必须是字符串数组")
        vf = []
    verdict = _norm_verdict(rec.get("verdict"))
    if verdict == "reject" and not ff_ids:
        errors.append(f"{label} 结论为打回修改（reject）但没有复核发现（findings_found_ids 为空）")


def cmd_review(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)

    if getattr(args, "list_reviews", False):
        recs = _load_reviews(adir)
        rows = [{
            "review_id": r.get("review_id"), "reviewed_at": r.get("reviewed_at"),
            "stage": r.get("stage"), "author": r.get("author"), "reviewer": r.get("reviewer"),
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

    _validate_common(rec_stub, evidence_ids, errors, f"复核记录 {review_id}")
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

    from .scoring import _validate_findings_doc  # 延迟导入，避免 scoring.cmd_validate → review 的循环导入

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
        "new_finding_ids": new_ids, "reopened_finding_ids": reopened_ids,
        "findings_found_ids": rec["findings_found_ids"], "verified_findings": verified,
        "findings_file": str(findings_path), "reviews_file": str(reviews_path(adir)),
        "next": "如复核改变开放 P0，请重新运行 auditkit score；完成后运行 auditkit validate",
    }, ensure_ascii=False, indent=2))
    return 0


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
