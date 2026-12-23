#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""C 分（工程适配度）计算：审查完整性、OE/UG 扣分、证据校验与上限。"""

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
from .scoring_base import LEVEL_LABELS, OE_CATEGORIES, _deduction_evidence_problem, _five_questions_valid, _refutation_valid, _review_evidence_problems  # noqa: F401

def score_proportionality(scoring, rubric, ev_map):
    """计算工程适配度 C：适配性审查完整性、OE/UG 扣分与上限。"""
    # C（工程适配度）：必须先有完整的适配性审查记录，否则为“未评估”，不得默认满分
    prop = scoring.get("proportionality") or {}
    if not isinstance(prop, dict):
        raise AuditError("proportionality 必须是对象")
    tiers = rubric["proportionality"]
    prop_details = {}
    applied_totals = {"oe": Decimal(0), "ug": Decimal(0)}
    excluded_any = False
    review = prop.get("review") if isinstance(prop.get("review"), dict) else {}
    missing_review = []
    if not review:
        missing_review.append("review")
    for f in ("overengineering_checked", "underengineering_checked", "five_questions_completed"):
        if review.get(f) is not True:
            missing_review.append(f)
    raw_review_ev = review.get("evidence")
    review_evidence = [str(x) for x in raw_review_ev] if isinstance(raw_review_ev, list) else []
    if not review_evidence:
        missing_review.append("evidence")
    review_evidence_problems = []
    if review_evidence and ev_map is not None:
        review_evidence_problems = _review_evidence_problems(review_evidence, ev_map)
        for problem in review_evidence_problems:
            missing_review.append("evidence:" + problem)
    for key in ("oe", "ug"):
        cap = d(tiers[key]["cap"])
        total = Decimal(0)
        details = []
        cat_counts: dict[str, int] = {}
        seen_p = set()
        for rec in prop.get(key) or []:
            pid = rec.get("id") or f"{key}-{len(details) + 1}"
            if pid in seen_p:
                raise AuditError(f"适配性扣分项 id 重复: {pid}")
            seen_p.add(pid)
            sev = rec.get("severity")
            if sev not in {"light", "medium", "heavy"}:
                raise AuditError(f"{pid} 的 severity 必须是 light / medium / heavy")
            cat = rec.get("category")
            if cat is not None and cat not in OE_CATEGORIES:
                raise AuditError(f"{pid} 的 category 必须是 {', '.join(OE_CATEGORIES)} 之一（复杂度成本口径）")
            cat_name = cat or "unspecified"
            lo, hi = tiers[key][sev]
            ded = rec.get("deduction")
            if isinstance(ded, bool) or not isinstance(ded, (int, float)):
                raise AuditError(f"{pid} 的 deduction 必须是数字")
            ded_d = d(ded)
            if ded_d < d(lo) or ded_d > d(hi):
                raise AuditError(f"{pid} 的扣分 {ded} 超出 {sev} 区间 {lo}-{hi}")
            conf = rec.get("confidence", "medium")
            if conf not in {"high", "medium", "low"}:
                raise AuditError(f"{pid} 的 confidence 必须是 high / medium / low")
            excluded = conf == "low"
            ev_refs = rec.get("evidence") or []
            if not isinstance(ev_refs, list) or not all(isinstance(x, str) and x for x in ev_refs):
                raise AuditError(f"{pid} 的 evidence 必须是字符串数组")
            fq_ok = _five_questions_valid(rec.get("five_questions"))
            ev_verified = None
            if excluded:
                excluded_any = True
            else:
                if not ev_refs:
                    raise AuditError(f"{pid} 计入扣分但缺少 evidence（每条扣分必须提供证据）")
                if not fq_ok:
                    raise AuditError(f"{pid} 计入扣分但缺少有效的 five_questions 五问记录")
                if bool((rubric.get("gates") or {}).get("oe_refutation_required", True)):
                    ref_ok, ref_reason = _refutation_valid(rec.get("refutation"), require_maintain=True)
                    if not ref_ok:
                        raise AuditError(f"{pid} 计入扣分但反驳记录无效: {ref_reason}")
                required_support = "overengineering" if key == "oe" else "underengineering"
                if ev_map is not None:
                    ev_problem = _deduction_evidence_problem(ev_refs, ev_map, required_support)
                    if ev_problem:
                        raise AuditError(f"{pid} 计入扣分但证据不能支撑适配性审查结论: {ev_problem}")
                    ev_verified = True
                total += ded_d
            ref_obj = rec.get("refutation") if isinstance(rec.get("refutation"), dict) else None
            details.append({"id": pid, "title": rec.get("title", ""), "severity": sev,
                            "category": cat_name,
                            "deduction": float(ded_d), "confidence": conf,
                            "counted": not excluded, "evidence": ev_refs,
                            "evidence_verified": ev_verified,
                            "evidence_supports": ("overengineering" if key == "oe" else "underengineering"),
                            "five_questions_recorded": fq_ok,
                            "refutation_conclusion": ref_obj.get("conclusion") if ref_obj else None})
            if not excluded:
                cat_counts[cat_name] = cat_counts.get(cat_name, 0) + 1
        capped = min(total, cap)
        applied_totals[key] = capped
        prop_details[key] = {"raw_total": float(total), "applied": float(capped), "cap": float(cap),
                             "cap_applied": total > cap, "category_counts": cat_counts, "items": details}
    review_ev_verified = (not review_evidence_problems) if (ev_map is not None and review_evidence) else None
    prop_details["review"] = {
        "complete": not missing_review,
        "missing": sorted(set(missing_review)),
        "overengineering_checked": review.get("overengineering_checked") is True,
        "underengineering_checked": review.get("underengineering_checked") is True,
        "five_questions_completed": review.get("five_questions_completed") is True,
        "evidence": review_evidence,
        "evidence_verified": review_ev_verified,
        "evidence_problems": review_evidence_problems,
        "scope": review.get("scope", ""),
    }
    if missing_review:
        C_val = None
        C_struct = {"value": None, "label": LEVEL_LABELS["C"], "status": "not_evaluated", "coverage": None,
                    "confidence": "low", "missing_review": sorted(set(missing_review))}
    else:
        C_val = round1(max(Decimal(0), Decimal(100) - applied_totals["oe"] - applied_totals["ug"]))
        C_struct = {"value": C_val, "label": LEVEL_LABELS["C"], "status": "evaluated", "coverage": 1.0,
                    "confidence": "medium" if excluded_any else "high",
                    "review_evidence": review_evidence,
                    "review_evidence_verified": review_ev_verified,
                    "counts": {"oe_items": len(prop_details.get("oe", {}).get("items", [])),
                               "ug_items": len(prop_details.get("ug", {}).get("items", []))}}
    return C_val, C_struct, prop_details
