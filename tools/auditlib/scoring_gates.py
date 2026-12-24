#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评分门禁：告警、完成度、等级封顶、single_pass 与证据反稀释。"""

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
from .scoring_base import LEVEL_LABELS, _grade_from_score, _worse_grade  # noqa: F401

def apply_gates(*, rubric, findings, A_val, B_val, C_val, S_val, dim_results, b_items, ev_map, ctx, out_in,
                unverified_items, unverified_criteria, not_evaluated_dims, A_struct, B_struct):
    """告警、完成度门禁、等级封顶、single_pass 与证据反稀释。"""
    # 告警
    alerts = []
    thr = rubric.get("alert_thresholds") or {"low_score": 60, "spread": 30}
    numeric = [("A", A_val), ("B", B_val), ("C", C_val)]
    for k, v in numeric:
        if v is not None and v < thr["low_score"]:
            alerts.append({"type": "low_score", "message": f"短板：{LEVEL_LABELS[k]} {v} 低于 {thr['low_score']}"})
    valid = [(k, v) for k, v in numeric if v is not None]
    if len(valid) >= 2:
        hi = max(valid, key=lambda kv: kv[1])
        lo = min(valid, key=lambda kv: kv[1])
        spread = round1(d(hi[1]) - d(lo[1]))
        if spread >= thr["spread"]:
            alerts.append({"type": "spread", "message": f"背离：{LEVEL_LABELS[hi[0]]}({hi[1]}) 与 {LEVEL_LABELS[lo[0]]}({lo[1]}) 相差 {spread} ≥ {thr['spread']}，综合分不应掩盖短板"})

    # 完成度门禁、综合等级与严重缺陷封顶（I-2 / I-3）
    flist = []
    if isinstance(findings, dict):
        flist = findings.get("findings") or []
    elif isinstance(findings, list):
        flist = findings
    flist = [f for f in flist if isinstance(f, dict)]
    open_critical = [f for f in flist if f.get("priority") == "P0" and str(f.get("status", "open")).lower() == "open"]
    gates = rubric.get("gates") or {}
    min_cov = float(gates.get("completeness_min_coverage", 0.95))
    cap_letter = str(gates.get("open_critical_grade_cap", "C"))
    sp_gate = gates.get("single_pass") or {}
    mandatory = [str(x) for x in (sp_gate.get("mandatory_items") or [])]
    max_reuse = int(sp_gate.get("max_evidence_reuse_for_L3", 8) or 8)
    single_pass = {"deepchecks_required": bool(sp_gate.get("require_deepchecks_file")), "deepchecks_present": None,
                   "max_evidence_reuse": max_reuse, "passed": True, "reasons": [], "missing_mandatory_items": []}
    if ctx is not None and "deepchecks_present" in ctx:
        single_pass["deepchecks_present"] = bool(ctx.get("deepchecks_present"))
    item_state = {it["id"]: it["state"] for dv in dim_results.values() for it in dv["items"]}
    missing_mand = [m for m in mandatory if item_state.get(m) != "scored"]
    if missing_mand:
        single_pass["missing_mandatory_items"] = missing_mand
        single_pass["passed"] = False
        single_pass["reasons"].append("必评深水项未评或未适用：" + ", ".join(missing_mand))
    ev_quality = None
    if ev_map:
        cite = {}
        items_for_q = []
        for did, dv in dim_results.items():
            for it in dv["items"]:
                if it["state"] == "scored":
                    for eid in it.get("evidence") or []:
                        cite[eid] = cite.get(eid, 0) + 1
                    items_for_q.append(("dim", did, it))
        for c in b_items:
            if c["state"] == "scored":
                for eid in c.get("evidence") or []:
                    cite[eid] = cite.get(eid, 0) + 1
                items_for_q.append(("out", "output", c))
        diluted = []
        for _kind, owner, it in items_for_q:
            lv = it.get("level")
            if not isinstance(lv, int) or lv < 3:
                continue
            refs = [e for e in (it.get("evidence") or []) if isinstance(ev_map.get(e), dict)]
            strong = [e for e in refs if isinstance(ev_map[e].get("tier"), int) and ev_map[e]["tier"] >= 2
                      and ev_map[e].get("confidence") != "low"]
            if not strong:
                continue
            if all(cite.get(e, 0) > max_reuse for e in strong):
                diluted.append({"item": it["id"], "owner": owner, "level": lv, "evidence": strong,
                                "cited_by": {e: cite.get(e, 0) for e in strong}})
        shared = [{"id": e, "cited_by": n, "tier": ev_map[e].get("tier")}
                  for e, n in sorted(cite.items(), key=lambda x: -x[1]) if n > max_reuse and isinstance(ev_map.get(e), dict)]
        ev_quality = {"cited_items": len(items_for_q), "distinct_evidence": len(cite), "max_reuse": max_reuse,
                      "max_cited_by": max(cite.values()) if cite else 0, "shared_evidence": shared[:20],
                      "diluted_item_count": len(diluted), "diluted_items": diluted[:20]}
        if diluted:
            single_pass["passed"] = False
            single_pass["reasons"].append(f"证据稀释：{len(diluted)} 个 L3+ 检查项仅由被超过 {max_reuse} 项共用的通用证据支撑，需补项级 E2+/E3 证据或降级")
    if single_pass.get("deepchecks_present") is False:
        single_pass["passed"] = False
        single_pass["reasons"].append("缺少 deepchecks.json（先运行 auditkit deepchecks --slug <slug>）")
    comp_reasons = []
    if A_val is None:
        comp_reasons.append("A 未评估")
    if B_val is None:
        comp_reasons.append("B 未评估")
    if C_val is None:
        comp_reasons.append("C 未评估")
    if unverified_items:
        comp_reasons.append(f"存在 {len(unverified_items)} 个未检查的工程检查项")
    if unverified_criteria:
        comp_reasons.append(f"存在 {len(unverified_criteria)} 个未检查的产出准则")
    if not_evaluated_dims:
        comp_reasons.append("存在未评估维度: " + ", ".join(not_evaluated_dims))
    a_cov_val = float(A_struct.get("coverage") or 0.0)
    b_cov_val = float(B_struct.get("coverage") or 0.0)
    if A_val is not None and a_cov_val < min_cov:
        comp_reasons.append(f"A 覆盖率 {a_cov_val:.1%} < {min_cov:.0%}")
    if B_val is not None and b_cov_val < min_cov:
        comp_reasons.append(f"B 覆盖率 {b_cov_val:.1%} < {min_cov:.0%}")
    sample_cov = out_in.get("sample_coverage")
    if B_val is not None:
        if sample_cov is None:
            comp_reasons.append("未记录 B 样本覆盖率")
        else:
            try:
                if float(sample_cov) < min_cov:
                    comp_reasons.append(f"B 样本覆盖率 {float(sample_cov):.1%} < {min_cov:.0%}")
            except (TypeError, ValueError):
                comp_reasons.append("B 样本覆盖率非法")
    boundary_cov = out_in.get("boundary_coverage")
    if isinstance(boundary_cov, dict) and boundary_cov.get("required"):
        missing_b = [str(x) for x in (boundary_cov.get("missing") or [])]
        if missing_b:
            comp_reasons.append(
                "冻结验收要求的业务边界样本未覆盖：" + "、".join(missing_b[:10]) + "（补 evalset --boundary 后重新 evaluate --apply）"
            )
    for _r in single_pass["reasons"]:
        comp_reasons.append("一次审完未通过：" + _r)
    completeness_status = "complete" if not comp_reasons else "incomplete"
    completeness = {
        "status": completeness_status, "threshold": min_cov,
        "coverage": {"A": round(a_cov_val, 4), "B": round(b_cov_val, 4), "B_sample": sample_cov},
        "unchecked": {"dimension_items": len(unverified_items), "output_criteria": len(unverified_criteria)},
        "reasons": comp_reasons,
    }
    raw_grade = _grade_from_score(S_val, rubric) if S_val is not None else None
    effective_grade = raw_grade
    caps = []
    if open_critical and raw_grade is not None:
        effective_grade = _worse_grade(raw_grade, cap_letter)
        caps.append({"rule": "open_critical_defect", "cap_grade": cap_letter, "raw_grade": raw_grade,
                     "effective_grade": effective_grade, "findings": [str(f.get("id") or "?") for f in open_critical]})
    if completeness_status != "complete":
        verdict_code, verdict_label = "incomplete", "审计不完整，不得视为完整通过"
    elif S_val is None:
        verdict_code, verdict_label = "incomplete", "存在未评估项，无法给出通过结论"
    elif open_critical:
        verdict_code = "capped"
        verdict_label = f"存在 {len(open_critical)} 个开放 P0 严重缺陷，综合等级封顶不高于 {cap_letter}（原始 {raw_grade}，有效 {effective_grade}）"
    elif effective_grade in {"A", "B"}:
        verdict_code, verdict_label = "pass", f"完整审计通过（综合等级 {effective_grade}，无开放 P0）"
    else:
        verdict_code, verdict_label = "fail", f"完整审计但综合等级为 {effective_grade}"
    verdict = {"code": verdict_code, "label": verdict_label, "completeness": completeness_status,
               "raw_grade": raw_grade, "effective_grade": effective_grade, "caps": caps}
    findings_summary = {
        "total": len(flist),
        "open_p0": [str(f.get("id") or "?") for f in open_critical],
        "open_p0_count": len(open_critical),
        "open_p1_count": sum(1 for f in flist if f.get("priority") == "P1" and str(f.get("status", "open")).lower() == "open"),
    }
    return {"alerts": alerts, "completeness": completeness, "verdict": verdict,
            "findings_summary": findings_summary, "single_pass": single_pass, "ev_quality": ev_quality}
