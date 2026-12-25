#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发现项：P0–P3 结构校验、规则来源与 findings 命令。"""

from __future__ import annotations

import ast
import json
import re

from decimal import Decimal
from pathlib import Path
from .core import (
    AuditError, _active_flags, _canonical_hash, _instrument_hashes, audit_dir, d, find_secret_matches,
    home_dir, load_json, now_iso, read_text, round1, sha256_text, slug_ok_or_raise, write_json,
)
from .scoring_base import _load_evidence_lenient, _refutation_valid  # noqa: F401

FINDING_PRIORITIES = {"P0", "P1", "P2", "P3"}


FINDING_STATUSES = {"open", "fixed", "accepted", "closed", "false_positive"}


def _rubric_rule_index(rubric: dict) -> dict:
    idx = {}
    for dim in rubric.get("dimensions") or []:
        for it in dim.get("items") or []:
            src_key = it.get("source") or ""
            catalog = (rubric.get("sources_catalog") or {}).get(src_key) or {}
            idx[it["id"]] = {"item": it["id"], "dimension": dim["id"], "dimension_name": dim.get("name", ""),
                             "title": it.get("title", ""), "source": src_key,
                             "source_label": catalog.get("label") or "", "citation": catalog.get("citation") or ""}
    return idx


def _resolve_rule_ref(ref: str, idx: dict):
    s = str(ref).strip()
    if s in idx:
        return idx[s]
    if "/" in s:
        did, iid = s.split("/", 1)
        for v in idx.values():
            if v["dimension"] == did and v["item"] == iid:
                return v
    return None


def _validate_findings_doc(doc, rubric: dict, evidence_ids=None, errors=None, warnings=None):
    if errors is None:
        errors = []
    if warnings is None:
        warnings = []
    if doc is None:
        return None
    if not isinstance(doc, dict):
        errors.append("findings.json 必须是对象（包含 findings / anti_patterns 数组）")
        return None
    raw_findings = doc.get("findings")
    if not isinstance(raw_findings, list):
        errors.append("findings.json 缺少 findings 数组")
        raw_findings = []
    raw_anti = doc.get("anti_patterns") or []
    if not isinstance(raw_anti, list):
        errors.append("findings.json 的 anti_patterns 必须是数组")
        raw_anti = []
    idx = _rubric_rule_index(rubric)
    out_findings = []
    seen = set()
    open_p0 = 0
    for i, f in enumerate(raw_findings, 1):
        if not isinstance(f, dict):
            errors.append(f"findings 第 {i} 项不是对象")
            continue
        fid = str(f.get("id") or "").strip()
        if not fid:
            errors.append(f"findings 第 {i} 项缺少 id")
            continue
        if fid in seen:
            errors.append(f"finding id 重复: {fid}")
            continue
        seen.add(fid)
        title = str(f.get("title") or "").strip()
        if not title:
            errors.append(f"finding {fid} 缺少 title")
        priority = f.get("priority")
        if priority not in FINDING_PRIORITIES:
            errors.append(f"finding {fid} 的 priority 必须是 P0/P1/P2/P3")
            continue
        status = f.get("status", "open")
        if status not in FINDING_STATUSES:
            errors.append(f"finding {fid} 的 status 必须是 open/fixed/accepted/closed/false_positive")
            continue
        desc = str(f.get("description") or "").strip()
        if not desc:
            errors.append(f"finding {fid} 缺少 description")
        evs = f.get("evidence") or []
        if not isinstance(evs, list) or not evs or not all(isinstance(x, str) and x for x in evs):
            errors.append(f"finding {fid} 必须提供非空 evidence 证据 ID 数组")
            evs = []
        if evidence_ids is not None:
            for ref in evs:
                if ref not in evidence_ids:
                    errors.append(f"finding {fid} 引用了不存在的证据 ID {ref}")
        rules = f.get("rules") or []
        if not isinstance(rules, list):
            errors.append(f"finding {fid} 的 rules 必须是数组")
            rules = []
        resolved = []
        unresolved = []
        for r in rules:
            rv = _resolve_rule_ref(r, idx)
            if rv is None:
                unresolved.append(str(r))
            else:
                resolved.append(rv)
        if unresolved:
            errors.append(f"finding {fid} 引用了不存在的检查项: {', '.join(unresolved)}")
        if priority in {"P0", "P1"}:
            if not rules:
                errors.append(f"finding {fid} 为 {priority}，必须用 rules 引用至少一条检查项及来源")
            sourced = [rv for rv in resolved if rv.get("source_label")]
            if rules and resolved and not sourced:
                errors.append(f"finding {fid} 为 {priority}，但所引用规则缺少来源（sources_catalog），无来源规则不能作为高风险发现的唯一依据")
        ref = f.get("refutation")
        ref_ok, ref_reason = (True, "") if ref is None else _refutation_valid(ref)
        if priority in {"P0", "P1"}:
            if ref is None:
                errors.append(f"finding {fid} 为 {priority}，必须提供 refutation 反驳记录（attempts + conclusion）")
            elif not ref_ok:
                errors.append(f"finding {fid} 的 refutation 无效: {ref_reason}")
            elif isinstance(ref, dict):
                if ref.get("conclusion") == "downgrade":
                    errors.append(f"finding {fid} 反驳结论为 downgrade，优先级不应仍为 {priority}（应降为 P2/P3）")
                if ref.get("conclusion") == "withdraw" and status == "open":
                    errors.append(f"finding {fid} 反驳结论为 withdraw，状态不能保持 open（应为 false_positive 或 closed）")
        elif ref is not None and not ref_ok:
            errors.append(f"finding {fid} 的 refutation 无效: {ref_reason}")
        if priority == "P0" and status == "open":
            open_p0 += 1
        cbr = f.get("closed_by_review")
        if cbr is not None and not isinstance(cbr, str):
            errors.append(f"finding {fid} 的 closed_by_review 必须是字符串")
            cbr = None
        cbr = (cbr or "").strip() or None
        fbr = f.get("found_by_review")
        if fbr is not None and not isinstance(fbr, str):
            errors.append(f"finding {fid} 的 found_by_review 必须是字符串")
            fbr = None
        fbr = (fbr or "").strip() or None
        rh = f.get("reopen_history")
        if rh is None:
            rh = []
        if not isinstance(rh, list):
            errors.append(f"finding {fid} 的 reopen_history 必须是数组")
            rh = []
        out_findings.append({
            "id": fid, "title": title, "priority": priority, "status": status,
            "description": desc, "evidence": evs, "rules": [str(x) for x in rules],
            "rule_sources": resolved,
            "business_impact": str(f.get("business_impact") or ""),
            "recommendation": str(f.get("recommendation") or ""),
            "refutation": ref, "category": str(f.get("category") or ""),
            "closed_by_review": cbr,
            "verified_by": str(f.get("verified_by") or ""),
            "verified_at": str(f.get("verified_at") or ""),
            "found_by_review": fbr,
            "reopen_history": rh,
        })
    out_anti = []
    seen_a = set()
    for i, a in enumerate(raw_anti, 1):
        if not isinstance(a, dict):
            errors.append(f"anti_patterns 第 {i} 项不是对象")
            continue
        aid = str(a.get("id") or a.get("code") or f"AP-{i}").strip()
        if aid in seen_a:
            errors.append(f"anti_pattern id 重复: {aid}")
            continue
        seen_a.add(aid)
        if not str(a.get("title") or "").strip():
            errors.append(f"anti_pattern {aid} 缺少 title")
        evs = a.get("evidence") or []
        if not isinstance(evs, list) or not evs:
            errors.append(f"anti_pattern {aid} 必须提供 evidence")
            evs = []
        if evidence_ids is not None:
            for ref in evs:
                if ref not in evidence_ids:
                    errors.append(f"anti_pattern {aid} 引用了不存在的证据 ID {ref}")
        out_anti.append({"id": aid, "code": str(a.get("code") or aid), "title": str(a.get("title") or ""),
                         "description": str(a.get("description") or ""), "evidence": evs,
                         "status": str(a.get("status") or "open"), "note": str(a.get("note") or "")})
    return {"findings": out_findings, "anti_patterns": out_anti,
            "summary": {"total": len(out_findings), "open_p0": open_p0,
                        "by_priority": {p: sum(1 for x in out_findings if x["priority"] == p) for p in ("P0", "P1", "P2", "P3")}}}


def _evidence_id_set(adir: Path) -> set:
    return {e.get("id") for e in _load_evidence_lenient(adir / "evidence.jsonl") if e.get("id")}


_REVIEW_CLOSURE_KEYS = ("closed_by_review", "verified_by", "verified_at")
_CLOSURE_SIG_KEYS = ("title", "priority", "description", "evidence", "rules", "refutation", "category")


def _finding_closure_sig(f: dict) -> str:
    payload = {k: f.get(k) for k in _CLOSURE_SIG_KEYS}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)


def _explicit_clear_ids(raw_doc) -> set:
    out = set()
    if isinstance(raw_doc, dict):
        for f in raw_doc.get("findings") or []:
            if (isinstance(f, dict) and f.get("id") and isinstance(f.get("closed_by_review"), str)
                    and f.get("closed_by_review").strip() == ""):
                out.add(str(f.get("id")))
    return out


def _preserve_review_closure(old_doc, new_doc, explicit_clear_ids=None) -> list:
    """重存 findings 时保留旧档案里已通过独立复核的关单关联。

    仅当新提交的同 ID finding 状态仍为 fixed/closed、未显式给出 closed_by_review、
    且复核相关字段（title/priority/description/evidence/rules/refutation/category）与旧记录一致时才沿用；
    内容被改写后不再自动继承旧关单（需重新独立复核）。
    显式 closed_by_review: "" 视为清空关单；显式非空新值永远优先。
    """
    preserved = []
    explicit_clear_ids = explicit_clear_ids or set()
    old_rows = old_doc.get("findings") if isinstance(old_doc, dict) else None
    if not isinstance(old_rows, list):
        return preserved
    old_map = {str(f.get("id")): f for f in old_rows if isinstance(f, dict) and f.get("id")}
    for f in new_doc.get("findings") or []:
        if not isinstance(f, dict):
            continue
        fid = str(f.get("id"))
        if fid in explicit_clear_ids:
            f["closed_by_review"] = None
            f["verified_by"] = ""
            f["verified_at"] = ""
            continue
        old = old_map.get(fid)
        if not old:
            continue
        same_content = _finding_closure_sig(f) == _finding_closure_sig(old)
        carried_closure = False
        if (same_content and f.get("status") in ("fixed", "closed") and not f.get("closed_by_review")
                and old.get("closed_by_review")):
            for k in _REVIEW_CLOSURE_KEYS:
                if not f.get(k) and old.get(k):
                    f[k] = old.get(k)
            carried_closure = True
        if same_content:
            for k in ("found_by_review", "reopen_history"):
                if not f.get(k) and old.get(k):
                    f[k] = old.get(k)
        if carried_closure:
            preserved.append(fid)
    return preserved


def cmd_findings(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    rubric = load_json(home / "rubric" / "rubric.v1.json")
    doc = load_json(Path(args.entry).resolve())
    errors, warnings = [], []
    norm = _validate_findings_doc(doc, rubric, _evidence_id_set(adir), errors, warnings)
    if errors:
        raise AuditError("findings 校验失败: " + "; ".join(errors))
    fpath = adir / "findings.json"
    old_doc = None
    if fpath.exists():
        try:
            old_doc = load_json(fpath)
        except Exception:
            old_doc = None
    preserved = _preserve_review_closure(old_doc, norm, _explicit_clear_ids(doc)) if old_doc else []
    norm["slug"] = slug
    norm["saved_at"] = now_iso()
    # v0.5 起：findings.json 一旦经 auditkit 保存即启用独立复核关单门槛（fixed/closed 必须有 pass 复核记录）
    norm["review_gate"] = "v1"
    write_json(fpath, norm)
    print(json.dumps({"slug": slug, "summary": norm["summary"], "anti_patterns": len(norm["anti_patterns"]),
                      "preserved_review_links": preserved,
                      "findings": [{"id": f["id"], "priority": f["priority"], "title": f["title"]} for f in norm["findings"]],
                      "file": str(fpath)}, ensure_ascii=False, indent=2))
    return 0
