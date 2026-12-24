#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评分主流程：A/B/S 计算并调用 C 分与门禁函数。"""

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
from .delivery import update_delivery_index  # noqa: F401
from .scoring_base import _build_self_review, _load_evidence_lenient, LEVEL_LABELS, LEVEL_SCORE, _check_state_level, _conf_level, _evidence_map, normalize_weights  # noqa: F401
from .scoring_gates import apply_gates  # noqa: F401
from .scoring_prop import score_proportionality  # noqa: F401

def compute_scores(scoring: dict, rubric: dict, findings=None, evidence=None, ctx=None) -> dict:
    ev_map = _evidence_map(evidence)
    project = scoring.get("project") or {}
    low_thr = float(rubric.get("coverage_low_threshold", 0.6))
    high_thr = float((rubric.get("confidence_thresholds") or {}).get("high", 0.85))
    dims_in = scoring.get("dimensions") or {}

    dim_results = {}
    applicable_weights: list[tuple[str, Decimal]] = []
    total_app_w = Decimal(0)
    total_assessed_w = Decimal(0)
    unverified_items = []
    not_evaluated_dims = []

    for dim in rubric["dimensions"]:
        did = dim["id"]
        spec = dims_in.get(did)
        if spec is None:
            items = [{"id": it["id"], "title": it["title"], "weight": it["weight"], "state": "not_checked", "level": None} for it in dim["items"]]
        else:
            items = spec.get("items") or []
        app_w = Decimal(0)
        ass_w = Decimal(0)
        acc = Decimal(0)
        detail_items = []
        seen = set()
        for it in items:
            iid = it.get("id")
            if not iid or iid in seen:
                raise AuditError(f"维度 {did} 存在缺失或重复的检查项 id: {iid}")
            seen.add(iid)
            w = d(it.get("weight", 1))
            if w <= 0:
                raise AuditError(f"检查项 {iid} 的 weight 必须大于 0")
            state, level = _check_state_level(it, f"检查项 {iid}")
            rec = {"id": iid, "title": it.get("title", ""), "weight": float(w), "state": state,
                   "level": level, "evidence": list(it.get("evidence") or [])}
            if state == "scored":
                app_w += w
                ass_w += w
                s = d(LEVEL_SCORE[level])
                acc += w * s
                rec["score"] = LEVEL_SCORE[level]
            elif state == "not_checked":
                app_w += w
                unverified_items.append({"dimension": did, "item": iid, "title": it.get("title", "")})
            detail_items.append(rec)

        base = {"name": dim.get("name", did), "weight": float(dim["weight"]), "items": detail_items}
        if app_w == 0:
            base.update({"status": "not_applicable", "score": None, "coverage": None, "confidence": None})
            unverified_note = "不适用"
            base["not_applicable_items"] = [x["id"] for x in detail_items if x["state"] == "not_applicable"]
        else:
            cov = float(ass_w / app_w)
            cov_r = round(cov, 4)
            if ass_w == 0:
                base.update({"status": "not_evaluated", "score": None, "coverage": 0.0, "confidence": "low"})
                not_evaluated_dims.append(did)
            else:
                base.update({"status": "evaluated", "score": round1(acc / ass_w), "coverage": cov_r,
                             "confidence": _conf_level(cov, low_thr, high_thr)})
            applicable_weights.append((did, d(dim["weight"])))
            total_app_w += app_w
            total_assessed_w += ass_w
        dim_results[did] = base

    norm = normalize_weights(applicable_weights) if applicable_weights else {}

    # A
    A_val = None
    A_cov = float(total_assessed_w / total_app_w) if total_app_w > 0 else 0.0
    if not applicable_weights:
        A_struct = {"value": None, "label": LEVEL_LABELS["A"], "status": "not_applicable", "coverage": 0.0, "confidence": None}
    elif any(dim_results[did]["status"] != "evaluated" for did, _ in applicable_weights):
        A_struct = {"value": None, "label": LEVEL_LABELS["A"], "status": "not_evaluated",
                    "coverage": round(A_cov, 4), "confidence": "low"}
    else:
        acc_a = Decimal(0)
        for did, w in norm.items():
            acc_a += (w / Decimal(100)) * d(dim_results[did]["score"])
        A_val = round1(acc_a)
        A_struct = {"value": A_val, "label": LEVEL_LABELS["A"], "status": "evaluated",
                    "coverage": round(A_cov, 4), "confidence": _conf_level(A_cov, low_thr, high_thr)}
    for did, w in norm.items():
        dim_results[did]["weight_normalized"] = float(w)

    # B
    out_in = scoring.get("output") or {}
    crits = out_in.get("criteria") or []
    b_app = Decimal(0)
    b_ass = Decimal(0)
    b_acc = Decimal(0)
    b_items = []
    unverified_criteria = []
    seen = set()
    for c in crits:
        cid = c.get("id")
        if not cid or cid in seen:
            raise AuditError(f"产出准则存在缺失或重复的 id: {cid}")
        seen.add(cid)
        w = d(c.get("weight", 1))
        if w <= 0:
            raise AuditError(f"产出准则 {cid} 的 weight 必须大于 0")
        state, level = _check_state_level(c, f"产出准则 {cid}")
        rec = {"id": cid, "name": c.get("name", ""), "weight": float(w), "state": state,
               "level": level, "evidence": list(c.get("evidence") or [])}
        if state == "scored":
            b_app += w
            b_ass += w
            s = d(LEVEL_SCORE[level])
            b_acc += w * s
            rec["score"] = LEVEL_SCORE[level]
        elif state == "not_checked":
            b_app += w
            unverified_criteria.append({"criterion": cid, "name": c.get("name", "")})
        b_items.append(rec)
    if b_app == 0 or b_ass == 0:
        B_val = None
        B_struct = {"value": None, "label": LEVEL_LABELS["B"], "status": "not_evaluated" if b_app > 0 else "not_applicable",
                    "coverage": 0.0 if b_app > 0 else None, "confidence": "low" if b_app > 0 else None,
                    "template": out_in.get("template"), "sample_coverage": out_in.get("sample_coverage")}
    else:
        b_cov = round(float(b_ass / b_app), 4)
        B_val = round1(b_acc / b_ass)
        B_struct = {"value": B_val, "label": LEVEL_LABELS["B"], "status": "evaluated",
                    "coverage": b_cov, "confidence": _conf_level(float(b_ass / b_app), low_thr, high_thr),
                    "template": out_in.get("template"), "sample_coverage": out_in.get("sample_coverage")}
        if out_in.get("sample_coverage") is not None:
            try:
                if float(out_in["sample_coverage"]) < low_thr:
                    B_struct["confidence"] = "low"
            except (TypeError, ValueError):
                pass
    B_struct["unchecked_criteria"] = len(unverified_criteria)
    B_struct["total_applicable_criteria"] = sum(1 for c in b_items if c["state"] in {"scored", "not_checked"})
    A_struct["unchecked_items"] = len(unverified_items)
    A_struct["total_applicable_items"] = sum(1 for dv in dim_results.values() for it in dv["items"] if it["state"] in {"scored", "not_checked"})
    C_val, C_struct, prop_details = score_proportionality(scoring, rubric, ev_map)

    # S
    preset_name = project.get("composite_preset") or "default"
    presets = rubric.get("composite_presets") or {}
    if preset_name not in presets:
        raise AuditError(f"未知的综合权重预设: {preset_name}")
    preset = presets[preset_name]
    S_struct = {"value": None, "label": LEVEL_LABELS["S"], "preset": preset_name,
                "preset_label": preset.get("label", preset_name),
                "weights": {"A": preset["A"], "B": preset["B"], "C": preset["C"]},
                "status": "not_evaluated"}
    S_val = None
    if A_val is not None and B_val is not None and C_val is not None:
        S_val = round1(d(preset["A"]) * d(A_val) + d(preset["B"]) * d(B_val) + d(preset["C"]) * d(C_val))
        S_struct["value"] = S_val
        S_struct["status"] = "evaluated"

    _gates = apply_gates(
        rubric=rubric, findings=findings, A_val=A_val, B_val=B_val, C_val=C_val, S_val=S_val,
        dim_results=dim_results, b_items=b_items, ev_map=ev_map, ctx=ctx, out_in=out_in,
        unverified_items=unverified_items, unverified_criteria=unverified_criteria,
        not_evaluated_dims=not_evaluated_dims, A_struct=A_struct, B_struct=B_struct,
    )
    alerts = _gates["alerts"]
    completeness = _gates["completeness"]
    verdict = _gates["verdict"]
    findings_summary = _gates["findings_summary"]
    single_pass = _gates["single_pass"]
    ev_quality = _gates["ev_quality"]

    out_summary = {"template": out_in.get("template"), "template_name": out_in.get("template_name"),
                   "criteria": b_items, "sample_coverage": out_in.get("sample_coverage")}
    # v1.15.1：声明了业务边界时在 scores.json 的 output 同步回写 boundary_coverage，便于直接查看 incomplete 原因
    if isinstance(out_in.get("boundary_coverage"), dict) and out_in["boundary_coverage"].get("required"):
        out_summary["boundary_coverage"] = out_in["boundary_coverage"]

    return {
        "slug": project.get("slug") or scoring.get("slug"),
        "rubric_version": rubric.get("version"),
        "computed_at": now_iso(),
        "scores": {"A": A_struct, "B": B_struct, "C": C_struct, "S": S_struct},
        "alerts": alerts,
        "completeness": completeness,
        "verdict": verdict,
        "findings_summary": findings_summary,
        "dimensions": dim_results,
        "output": out_summary,
        "proportionality": prop_details,
        "evidence_quality": ev_quality,
        "single_pass": single_pass,
        "unverified": {
            "dimension_items": unverified_items,
            "output_criteria": unverified_criteria,
            "dimensions_not_evaluated": not_evaluated_dims,
        },
    }


def cmd_score(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    scoring = load_json(adir / "scoring.json")
    from .evaluation_binding import validate_evaluation_binding
    acceptance_path = adir / "acceptance.json"
    acceptance = load_json(acceptance_path) if acceptance_path.exists() else {}
    eval_path = adir / "evaluation.json"
    evaluation = load_json(eval_path) if eval_path.exists() else None
    b_errors, _b_warnings = validate_evaluation_binding(home, adir, scoring, acceptance, evaluation)
    if b_errors:
        raise AuditError("B 类产出符合度绑定校验失败（score 拒绝按手改等级算分）: " + "; ".join(b_errors[:8]))
    from .core_util import _archive_rubric
    prior_path = adir / "scores.json"
    prior_scores = load_json(prior_path) if prior_path.exists() else None
    rubric, rb_info, rb_err = _archive_rubric(home, adir, scoring, prior_scores)
    if rb_err:
        raise AuditError(rb_err)
    findings_path = adir / "findings.json"
    findings_doc = load_json(findings_path) if findings_path.exists() else None
    ev_items = _load_evidence_lenient(adir / "evidence.jsonl")
    ev_map = {str(e["id"]): e for e in ev_items if isinstance(e, dict) and e.get("id") is not None}
    result = compute_scores(scoring, rubric, findings_doc, evidence=ev_map,
                            ctx={"deepchecks_present": (adir / "deepchecks.json").exists()})
    result["slug"] = slug
    result["instrument"] = _instrument_hashes(home, adir, rubric=rubric)
    result["rubric_basis"] = rb_info
    write_json(adir / "scores.json", result)
    self_review = _build_self_review(home, adir, scoring, result, ev_items, findings_doc)
    write_json(adir / "self-review.json", self_review)
    update_delivery_index(home, slug)
    compact = {
        "slug": slug,
        "scores": {k: {"value": v.get("value"), "status": v.get("status"), "coverage": v.get("coverage"),
                       "confidence": v.get("confidence"),
                       "unchecked_items": v.get("unchecked_items"), "total_applicable_items": v.get("total_applicable_items"),
                       "unchecked_criteria": v.get("unchecked_criteria"), "total_applicable_criteria": v.get("total_applicable_criteria")}
                   for k, v in result["scores"].items()},
        "alerts": result["alerts"],
        "completeness": result["completeness"],
        "verdict": result["verdict"],
        "findings_summary": result["findings_summary"],
        "dimensions": {k: {"score": v.get("score"), "status": v.get("status"), "coverage": v.get("coverage"),
                           "weight_normalized": v.get("weight_normalized")} for k, v in result["dimensions"].items()},
        "unverified_counts": {"dimension_items": len(result["unverified"]["dimension_items"]),
                              "output_criteria": len(result["unverified"]["output_criteria"])},
        "evidence_quality": result.get("evidence_quality"),
        "single_pass": result.get("single_pass"),
        "scores_file": str(adir / "scores.json"),
        "self_review_file": str(adir / "self-review.json"),
    }
    print(json.dumps(compact, ensure_ascii=False, indent=2))
    return 0
