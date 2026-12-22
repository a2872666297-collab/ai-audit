#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评分与判定模块：评分计算、报告校验、自审表、发现项、轮次、迭代终止与分层视图。"""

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

def _safe_eval(node):
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        v = _safe_eval(node.operand)
        return +v if isinstance(node.op, ast.UAdd) else -v
    if isinstance(node, ast.BinOp):
        left = _safe_eval(node.left)
        right = _safe_eval(node.right)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if right == 0:
                raise AuditError("除数不能为 0")
            return left / right
        if isinstance(node.op, ast.FloorDiv):
            if right == 0:
                raise AuditError("除数不能为 0")
            return left // right
        if isinstance(node.op, ast.Mod):
            if right == 0:
                raise AuditError("除数不能为 0")
            return left % right
        if isinstance(node.op, ast.Pow):
            if abs(right) > 100 or abs(left) > 1e6:
                raise AuditError("指数或底数过大")
            return left ** right
    raise AuditError("表达式仅支持数字与 + - * / // % ** 和括号")


def cmd_calc(args) -> int:
    expr = (args.expr or "").strip()
    if not expr or len(expr) > 500:
        raise AuditError("表达式为空或过长")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise AuditError(f"表达式语法错误: {exc.msg}")
    value = _safe_eval(tree)
    if isinstance(value, float):
        value = round(value, 6)
    if value == 0:
        value = 0
    print(json.dumps({"expr": expr, "value": value}, ensure_ascii=False))
    return 0


LEVEL_SCORE = {0: 0, 1: 25, 2: 50, 3: 75, 4: 100}


REQUIRED_TIER = {0: 0, 1: 0, 2: 1, 3: 2, 4: 4}


LEVEL_LABELS = {"A": "工程化成熟度", "B": "产出符合度", "C": "工程适配度", "S": "综合评分"}


def normalize_weights(weighted: list[tuple[str, Decimal]]) -> dict[str, Decimal]:
    """把适用维度权重按比例归一为合计 100.0，保留 1 位小数（最大余数法）。"""
    if not weighted:
        return {}
    total = sum(w for _, w in weighted)
    if total <= 0:
        raise AuditError("维度权重合计必须大于 0")
    if len(weighted) == 1:
        return {weighted[0][0]: Decimal("100.0")}
    raw = []
    floors = {}
    for key, w in weighted:
        x = w * Decimal(1000) / total  # 以 0.1 为单位
        fl = int(x)
        floors[key] = fl
        raw.append((key, x - Decimal(fl), w))
    remain = 1000 - sum(floors.values())
    order = sorted(raw, key=lambda t: (-t[1], -t[2], t[0]))
    for i in range(int(remain)):
        floors[order[i % len(order)][0]] += 1
    return {k: Decimal(v) / Decimal(10) for k, v in floors.items()}


def _conf_level(cov: float, low_thr: float, high_thr: float) -> str:
    if cov < low_thr:
        return "low"
    if cov < high_thr:
        return "medium"
    return "high"


def _check_state_level(item: dict, where: str):
    state = item.get("state")
    level = item.get("level")
    if state is None:
        state = "scored" if level is not None else "not_checked"
    if state not in {"scored", "not_checked", "not_applicable"}:
        raise AuditError(f"{where} 的 state 必须是 scored / not_checked / not_applicable")
    if state == "scored":
        if isinstance(level, bool) or not isinstance(level, int) or level not in LEVEL_SCORE:
            raise AuditError(f"{where} 的 level 在 scored 状态下必须是 0-4 整数")
    if state != "scored" and level is not None:
        raise AuditError(f"{where} 状态为 {state} 时不得带 level（未检查不是 0 分）")
    return state, level


FIVE_QUESTION_KEYS = ("problem", "usage", "impact_if_removed", "simpler_alternative", "cost")


def _five_questions_valid(v) -> bool:
    """五问记录：dict（5 个固定键均有非空答案）或恰好 5 个非空字符串的数组。"""
    if isinstance(v, dict):
        return all(str(v.get(k) or "").strip() for k in FIVE_QUESTION_KEYS)
    if isinstance(v, list):
        return len(v) == 5 and all(str(x or "").strip() for x in v)
    return False


C_EVIDENCE_SUPPORT_TAGS = ("overengineering", "underengineering")
C_EVIDENCE_CONFIRMED_STATUSES = {"confirmed_present", "confirmed_absent"}


def _evidence_map(evidence):
    """把 evidence（dict 或 list）规范为 {id: item}；None 表示调用方未提供证据上下文。"""
    if evidence is None:
        return None
    if isinstance(evidence, dict):
        return evidence
    out = {}
    if isinstance(evidence, (list, tuple)):
        for item in evidence:
            if isinstance(item, dict) and item.get("id") is not None:
                out[str(item["id"])] = item
    return out


def _c_evidence_supports(e: dict) -> set:
    raw = e.get("supports")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return set()
    return {str(x).strip().lower() for x in raw if str(x).strip().lower() in C_EVIDENCE_SUPPORT_TAGS}


def _c_evidence_problem(e, required_support: str | None) -> str:
    """确定性校验证据质量与结论绑定；语义真伪仍需宿主 Agent 的取证与反驳记录。"""
    if not isinstance(e, dict):
        return "证据不是对象"
    for field in ("claim", "kind", "locator", "excerpt"):
        if not str(e.get(field) or "").strip():
            return f"缺少 {field}"
    kind = str(e.get("kind") or "").strip().lower()
    if kind in {"doc", "document", "claim", "opinion", "self_report"}:
        return f"kind={kind} 属于声明/文档类证据，不足以支撑适配性结论"
    tier = e.get("tier")
    if isinstance(tier, bool) or not isinstance(tier, int) or tier < 1:
        return "证据等级不足（需 E1+ 代码/配置/依赖/测试/运行证据）"
    if e.get("status") not in C_EVIDENCE_CONFIRMED_STATUSES:
        return f"证据状态为 {e.get('status')!r}，尚未确认"
    if e.get("confidence") == "low":
        return "证据可信度为 low"
    supports = _c_evidence_supports(e)
    if required_support:
        if required_support not in supports:
            return f"未声明 supports 包含 {required_support}，不能证明支持该适配性结论"
    elif not supports:
        return "未声明 supports（需 overengineering / underengineering）"
    return ""


def _review_evidence_problems(review_evidence: list[str], ev_map: dict) -> list[str]:
    problems = []
    covered = set()
    for ref in review_evidence:
        e = ev_map.get(ref)
        if not isinstance(e, dict):
            problems.append(f"{ref} 不存在于 evidence.jsonl")
            continue
        why = _c_evidence_problem(e, None)
        if why:
            problems.append(f"{ref}: {why}")
        else:
            covered |= _c_evidence_supports(e)
    for tag in C_EVIDENCE_SUPPORT_TAGS:
        if tag not in covered:
            problems.append(f"review.evidence 缺少已确认且 supports 包含 {tag} 的证据")
    return problems


def _deduction_evidence_problem(ev_refs: list[str], ev_map: dict, required_support: str) -> str:
    if not ev_refs:
        return "缺少 evidence"
    ok = False
    problems = []
    for ref in ev_refs:
        e = ev_map.get(ref)
        if not isinstance(e, dict):
            problems.append(f"{ref} 不存在于 evidence.jsonl")
            continue
        why = _c_evidence_problem(e, required_support)
        if why:
            problems.append(f"{ref}: {why}")
        else:
            ok = True
    if ok:
        return ""
    return "；".join(problems) + f"（需至少一条已确认证据支持 {required_support}）"


GRADE_RANK = {"A": 0, "B": 1, "C": 2, "D": 3, "F": 4}


def _grade_from_score(score, rubric: dict) -> str:
    bands = rubric.get("grade_bands") or [
        {"grade": "A", "min": 90}, {"grade": "B", "min": 75}, {"grade": "C", "min": 60},
        {"grade": "D", "min": 40}, {"grade": "F", "min": 0},
    ]
    for b in sorted(bands, key=lambda x: -float(x.get("min", 0))):
        if float(score) >= float(b.get("min", 0)):
            return str(b.get("grade", "F"))
    return "F"


def _worse_grade(g1: str, g2: str) -> str:
    return g1 if GRADE_RANK.get(g1, 9) >= GRADE_RANK.get(g2, 9) else g2


def _refutation_valid(v, require_maintain: bool = False):
    """反驳记录：attempts 非空、conclusion ∈ maintain/downgrade/withdraw；计入扣分时必须为 maintain。"""
    if not isinstance(v, dict):
        return False, "缺少 refutation 对象"
    attempts = v.get("attempts")
    if isinstance(attempts, str):
        attempts = [attempts]
    if not isinstance(attempts, list) or not attempts or not all(str(a or "").strip() for a in attempts):
        return False, "refutation.attempts 必须是非空字符串数组"
    concl = v.get("conclusion")
    if concl not in {"maintain", "downgrade", "withdraw"}:
        return False, "refutation.conclusion 必须是 maintain / downgrade / withdraw"
    if require_maintain and concl != "maintain":
        return False, f"反驳结论为 {concl}，不应继续计入扣分"
    note = v.get("note")
    if note is not None and not isinstance(note, str):
        return False, "refutation.note 必须是字符串"
    return True, ""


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
        seen_p = set()
        for rec in prop.get(key) or []:
            pid = rec.get("id") or f"{key}-{len(details) + 1}"
            if pid in seen_p:
                raise AuditError(f"适配性扣分项 id 重复: {pid}")
            seen_p.add(pid)
            sev = rec.get("severity")
            if sev not in {"light", "medium", "heavy"}:
                raise AuditError(f"{pid} 的 severity 必须是 light / medium / heavy")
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
                            "deduction": float(ded_d), "confidence": conf,
                            "counted": not excluded, "evidence": ev_refs,
                            "evidence_verified": ev_verified,
                            "evidence_supports": ("overengineering" if key == "oe" else "underengineering"),
                            "five_questions_recorded": fq_ok,
                            "refutation_conclusion": ref_obj.get("conclusion") if ref_obj else None})
        capped = min(total, cap)
        applied_totals[key] = capped
        prop_details[key] = {"raw_total": float(total), "applied": float(capped), "cap": float(cap),
                             "cap_applied": total > cap, "items": details}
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
        "output": {"template": out_in.get("template"), "template_name": out_in.get("template_name"),
                   "criteria": b_items, "sample_coverage": out_in.get("sample_coverage")},
        "proportionality": prop_details,
        "evidence_quality": ev_quality,
        "single_pass": single_pass,
        "unverified": {
            "dimension_items": unverified_items,
            "output_criteria": unverified_criteria,
            "dimensions_not_evaluated": not_evaluated_dims,
        },
    }


def _load_evidence_lenient(path: Path) -> list:
    items = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    it = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(it, dict):
                    items.append(it)
    return items


def _build_self_review(home: Path, adir: Path, scoring: dict, result: dict, evidence_items: list, findings_doc) -> dict:
    tier_counts = {f"E{i}": 0 for i in range(5)}
    low_conf = 0
    for e in evidence_items:
        t = e.get("tier")
        if isinstance(t, int) and 0 <= t <= 4:
            tier_counts[f"E{t}"] += 1
        if e.get("confidence") == "low":
            low_conf += 1
    item_states = {"scored": 0, "not_checked": 0, "not_applicable": 0}
    for dv in result["dimensions"].values():
        for it in dv["items"]:
            if it["state"] in item_states:
                item_states[it["state"]] += 1
    crit_states = {"scored": 0, "not_checked": 0, "not_applicable": 0}
    for c in result["output"]["criteria"]:
        if c["state"] in crit_states:
            crit_states[c["state"]] += 1
    flist = []
    anti = []
    if isinstance(findings_doc, dict):
        flist = [f for f in (findings_doc.get("findings") or []) if isinstance(f, dict)]
        anti = findings_doc.get("anti_patterns") or []
    refuted = []
    for f in flist:
        ref = f.get("refutation")
        if isinstance(ref, dict) and ref.get("conclusion") in {"withdraw", "downgrade"}:
            refuted.append(f.get("id"))
    review = (result.get("proportionality") or {}).get("review") or {}
    return {
        "slug": result.get("slug"), "generated_at": now_iso(), "rubric_version": result.get("rubric_version"),
        "instrument": _instrument_hashes(home, adir),
        "coverage": {"A": (result["scores"]["A"] or {}).get("coverage"),
                     "B": (result["scores"]["B"] or {}).get("coverage"),
                     "B_sample": (result["scores"]["B"] or {}).get("sample_coverage")},
        "item_states": item_states, "criteria_states": crit_states,
        "evidence": {"total": len(evidence_items), "tier_counts": tier_counts, "low_confidence": low_conf},
        "proportionality": {"review_complete": bool(review.get("complete")),
                            "oe_counted": sum(1 for x in (result["proportionality"].get("oe") or {}).get("items", []) if x.get("counted")),
                            "ug_counted": sum(1 for x in (result["proportionality"].get("ug") or {}).get("items", []) if x.get("counted"))},
        "findings": {"total": len(flist), "open_p0": (result.get("findings_summary") or {}).get("open_p0", []),
                     "refuted_or_downgraded": [x for x in refuted if x], "anti_patterns": len(anti)},
        "completeness": result.get("completeness"), "verdict": result.get("verdict"),
        "unverified": {
            "dimension_items": [f"{u['dimension']}/{u['item']}" for u in result["unverified"]["dimension_items"]],
            "output_criteria": [u["criterion"] for u in result["unverified"]["output_criteria"]],
            "dimensions_not_evaluated": result["unverified"]["dimensions_not_evaluated"],
        },
    }


def cmd_score(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    scoring = load_json(adir / "scoring.json")
    rubric = load_json(home / "rubric" / "rubric.v1.json")
    findings_path = adir / "findings.json"
    findings_doc = load_json(findings_path) if findings_path.exists() else None
    ev_items = _load_evidence_lenient(adir / "evidence.jsonl")
    ev_map = {str(e["id"]): e for e in ev_items if isinstance(e, dict) and e.get("id") is not None}
    result = compute_scores(scoring, rubric, findings_doc, evidence=ev_map,
                            ctx={"deepchecks_present": (adir / "deepchecks.json").exists()})
    result["slug"] = slug
    result["instrument"] = _instrument_hashes(home, adir)
    write_json(adir / "scores.json", result)
    self_review = _build_self_review(home, adir, scoring, result, ev_items, findings_doc)
    write_json(adir / "self-review.json", self_review)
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


REPORT_TITLES = [
    "项目名称、类型和目标", "实际项目结构与架构概览", "工程化成熟度百分比", "产出符合度百分比",
    "工程适配度百分比", "综合评分与计算依据", "各评分项的具体证据", "证据可信度与未验证范围",
    "当前做得好的地方", "真实存在的问题", "问题对业务的影响", "优化优先级",
    "最小必要优化方案", "优化成本、Token 成本和风险", "可以保持不变的部分", "本次涉及的新术语及其解释",
    "尚未解决的问题", "下一阶段验收标准",
]


def _load_evidence(path: Path, errors: list, warnings: list) -> dict:
    ev = {}
    if not path.exists():
        errors.append("缺少 evidence.jsonl")
        return ev
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"evidence.jsonl 第 {i} 行 JSON 解析失败: {exc}")
            continue
        eid = item.get("id")
        if not eid:
            errors.append(f"evidence.jsonl 第 {i} 行缺少 id")
            continue
        if eid in ev:
            errors.append(f"证据 id 重复: {eid}")
        tier = item.get("tier")
        if isinstance(tier, bool) or not isinstance(tier, int) or tier not in {0, 1, 2, 3, 4}:
            errors.append(f"证据 {eid} 的 tier 必须是 0-4 整数")
        conf = item.get("confidence")
        if conf not in {"high", "medium", "low"}:
            errors.append(f"证据 {eid} 的 confidence 必须是 high / medium / low")
        for req in ("claim", "kind", "locator", "status"):
            if not item.get(req):
                warnings.append(f"证据 {eid} 建议补充字段 {req}")
        ev[eid] = item
    return ev


def _iter_scoring_items(scoring: dict, rubric: dict):
    dims_in = scoring.get("dimensions") or {}
    for dim in rubric["dimensions"]:
        spec = dims_in.get(dim["id"]) or {}
        for it in spec.get("items") or []:
            yield "dimension", dim["id"], it
    out = scoring.get("output") or {}
    for c in out.get("criteria") or []:
        yield "criterion", "output", c


def _check_evidence_links(kind: str, owner: str, item: dict, ev: dict, errors: list, warnings: list):
    iid = item.get("id", "?")
    state = item.get("state")
    level = item.get("level")
    if state is None:
        state = "scored" if level is not None else "not_checked"
    if state != "scored":
        if level is not None:
            errors.append(f"{iid}: 状态为 {state} 时不得设置 level")
        return
    if isinstance(level, bool) or not isinstance(level, int) or level not in LEVEL_SCORE:
        errors.append(f"{iid}: scored 状态必须有 0-4 整数 level")
        return
    refs = item.get("evidence") or []
    if not refs:
        errors.append(f"{iid}: 已评项必须关联至少 1 条证据 ID")
        return
    cited = []
    for ref in refs:
        if ref not in ev:
            errors.append(f"{iid}: 引用了不存在的证据 ID {ref}")
        else:
            cited.append(ev[ref])
    if not cited:
        return
    need_tier = REQUIRED_TIER[level]
    if level >= 1:
        ok = False
        for e in cited:
            t = e.get("tier")
            c = e.get("confidence")
            if isinstance(t, int) and t >= need_tier and (level < 2 or c != "low"):
                ok = True
                break
        if not ok:
            extra = "且可信度不为 low" if level >= 2 else ""
            errors.append(f"{iid}: 等级 L{level} 需要至少一条 E{need_tier}+ {extra}的证据支撑")
    if level == 0:
        if not any(e.get("status") == "confirmed_absent" or e.get("kind") in {"defect", "search_record"} for e in cited):
            warnings.append(f"{iid}: L0 建议引用 confirmed_absent 搜索记录或 defect 类证据")


def _validate_structure(scoring: dict, rubric: dict, acceptance: dict, profile: dict, errors: list) -> None:
    """强制校验 scoring 与 rubric / 冻结验收标准一致，防止删减或改写检查项、准则与权重影响得分。"""
    if scoring.get("rubric_version") != rubric.get("version"):
        errors.append(f"scoring.rubric_version={scoring.get('rubric_version')} 与 rubric 当前版本 {rubric.get('version')} 不一致")
    dims_in = scoring.get("dimensions") or {}
    rubric_dim_ids = {dv["id"] for dv in rubric["dimensions"]}
    for extra_dim in sorted(set(dims_in) - rubric_dim_ids):
        errors.append(f"scoring.json 包含 rubric 中不存在的维度: {extra_dim}")
    active = _active_flags(profile or {})
    for dim in rubric["dimensions"]:
        did = dim["id"]
        spec = dims_in.get(did)
        if spec is None:
            errors.append(f"scoring.json 缺少维度: {did}")
            continue
        items_in = spec.get("items") or []
        by_id = {}
        for it in items_in:
            iid = it.get("id")
            if not iid:
                errors.append(f"维度 {did} 存在缺少 id 的检查项")
                continue
            if iid in by_id:
                errors.append(f"维度 {did} 检查项 id 重复: {iid}")
            by_id[iid] = it
        expected = {}
        all_rubric = {}
        for it in dim["items"]:
            all_rubric[it["id"]] = it
            trig = it.get("trigger") or []
            if (not trig) or any(t in active for t in trig):
                expected[it["id"]] = it
        for iid in by_id:
            if iid not in all_rubric:
                errors.append(f"检查项 {did}/{iid} 不在 rubric v{rubric.get('version')} 中（禁止添加 rubric 之外的检查项）")
            elif iid not in expected:
                errors.append(f"检查项 {did}/{iid} 未被当前项目 flags 触发，不应计入评分")
        for iid, rit in expected.items():
            got = by_id.get(iid)
            if got is None:
                errors.append(f"缺少 rubric 要求的检查项: {did}/{iid}（禁止删减检查项影响得分）")
                continue
            w = got.get("weight")
            if isinstance(w, bool) or not isinstance(w, (int, float)) or abs(float(w) - float(rit["weight"])) > 1e-9:
                errors.append(f"检查项 {did}/{iid} 的权重被修改: {w}，rubric 为 {rit['weight']}")
    out = scoring.get("output") or {}
    if out.get("acceptance_hash") != acceptance.get("frozen_hash"):
        errors.append("scoring.output.acceptance_hash 与冻结验收标准 acceptance.json 不一致（请重新运行 checklist 或恢复原验收标准）")
    if out.get("template") != acceptance.get("template"):
        errors.append(f"scoring.output.template={out.get('template')} 与冻结验收模板 {acceptance.get('template')} 不一致")
    crits_in = out.get("criteria") or []
    c_by = {}
    for c in crits_in:
        cid = c.get("id")
        if not cid:
            errors.append("scoring.output.criteria 存在缺少 id 的准则")
            continue
        if cid in c_by:
            errors.append(f"验收准则 id 重复: {cid}")
        c_by[cid] = c
    acc_ids = set()
    for ac in acceptance.get("criteria") or []:
        cid = ac["id"]
        acc_ids.add(cid)
        got = c_by.get(cid)
        if got is None:
            errors.append(f"缺少冻结验收标准中的准则: {cid}（禁止删减准则影响 B 分）")
            continue
        w = got.get("weight")
        if isinstance(w, bool) or not isinstance(w, (int, float)) or abs(float(w) - float(ac["weight"])) > 1e-6:
            errors.append(f"验收准则 {cid} 的权重被修改: {w}，冻结标准为 {ac['weight']}")
    for cid in c_by:
        if cid not in acc_ids:
            errors.append(f"scoring.output.criteria 包含冻结验收标准之外的准则: {cid}")


def _validate_proportionality_section(scoring: dict, ev: dict, errors: list, warnings: list) -> None:
    prop = scoring.get("proportionality") or {}
    if not isinstance(prop, dict):
        errors.append("proportionality 必须是对象")
        return
    review = prop.get("review") if isinstance(prop.get("review"), dict) else {}
    if not review:
        errors.append("scoring.proportionality.review 缺失：C 分必须完成适配性审查才能计分")
    else:
        missing = [f for f in ("overengineering_checked", "underengineering_checked", "five_questions_completed") if review.get(f) is not True]
        if missing:
            errors.append("proportionality.review 未完成必要检查: " + ", ".join(missing))
        refs = review.get("evidence") or []
        if not isinstance(refs, list) or not refs:
            errors.append("proportionality.review 必须关联至少 1 条证据 ID")
        else:
            covered = set()
            for ref in refs:
                e = ev.get(ref)
                if not isinstance(e, dict):
                    errors.append(f"proportionality.review 引用了不存在的证据 ID {ref}")
                    continue
                why = _c_evidence_problem(e, None)
                if why:
                    errors.append(f"proportionality.review 证据 {ref} 不足以支撑适配性审查结论: {why}")
                else:
                    covered |= _c_evidence_supports(e)
            for tag in C_EVIDENCE_SUPPORT_TAGS:
                if tag not in covered:
                    errors.append(f"proportionality.review 缺少已确认且 supports 包含 {tag} 的证据，不能证明适配性审查结论")
    for key, required in (("oe", "overengineering"), ("ug", "underengineering")):
        for rec in prop.get(key) or []:
            if not isinstance(rec, dict):
                errors.append(f"{key}: 适配性条目必须是对象")
                continue
            pid = rec.get("id") or key
            refs = rec.get("evidence") or []
            if not isinstance(refs, list):
                errors.append(f"{pid}: evidence 必须是数组")
                refs = []
            conf = rec.get("confidence", "medium")
            counted = conf != "low"
            missing_refs = []
            for ref in refs:
                if ref not in ev:
                    missing_refs.append(ref)
                    errors.append(f"{pid}: 引用了不存在的证据 ID {ref}")
            if counted:
                if not refs:
                    errors.append(f"{pid}: 已计入扣分必须提供证据 ID")
                if not _five_questions_valid(rec.get("five_questions")):
                    errors.append(f"{pid}: 已计入扣分必须提供完整五问记录 five_questions（problem/usage/impact_if_removed/simpler_alternative/cost）")
                if refs:
                    ok = False
                    problems = []
                    for ref in refs:
                        e = ev.get(ref)
                        if not isinstance(e, dict):
                            continue
                        why = _c_evidence_problem(e, required)
                        if why:
                            problems.append(f"{ref}: {why}")
                            errors.append(f"{pid}: 引用证据 {ref} 不能支撑适配性审查结论（需 {required}）: {why}")
                        else:
                            ok = True
                    if not ok:
                        detail = "；".join(problems) if problems else "没有可用的已确认证据"
                        errors.append(f"{pid}: 计入扣分但缺少能证明 {required} 的已确认证据: {detail}")
            elif refs and any(isinstance(ev.get(ref), dict) for ref in refs):
                # 低可信扣分不计入，但若引用证据明确无法绑定适配性结论，给出提示便于复核
                warnings.append(f"{pid}: 低可信扣分未计入 C 分，仍建议核对证据与 {required} 的关联")


def cmd_validate(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    errors: list[str] = []
    warnings: list[str] = []

    required = ["profile.json", "scoring.json", "scores.json", "evidence.jsonl", "report.md"]
    for name in required:
        if not (adir / name).exists():
            errors.append(f"缺少必要文件: {name}")
    if not (adir / "acceptance.json").exists():
        errors.append("缺少冻结验收标准 acceptance.json（请先运行 auditkit acceptance 冻结标准）")
    if not (adir / "self-review.json").exists():
        errors.append("缺少 self-review.json（请先运行 auditkit score 生成轻量自审表）")
    if errors:
        print(json.dumps({"slug": slug, "valid": False, "errors": errors, "warnings": warnings}, ensure_ascii=False, indent=2))
        return 1

    scoring = load_json(adir / "scoring.json")
    rubric = load_json(home / "rubric" / "rubric.v1.json")
    acceptance = load_json(adir / "acceptance.json")
    profile_path = adir / "profile.json"
    profile = load_json(profile_path) if profile_path.exists() else {}
    ev = _load_evidence(adir / "evidence.jsonl", errors, warnings)
    scores_file = load_json(adir / "scores.json")

    # 0) 结构与冻结口径一致性：rubric 检查项/权重/版本、冻结验收准则/权重/哈希
    _validate_structure(scoring, rubric, acceptance, profile, errors)

    # 0.5) findings 结构、严重缺陷、反驳与规则来源
    findings_path = adir / "findings.json"
    findings_doc_raw = load_json(findings_path) if findings_path.exists() else None
    if findings_doc_raw is not None:
        _validate_findings_doc(findings_doc_raw, rubric, set(ev.keys()), errors, warnings)

    # 0.55) 独立复核门槛：复核记录合法性、fixed/closed 关单记录、复核发现回流
    from .review import validate_review_gate
    validate_review_gate(adir, findings_doc_raw, set(ev.keys()), errors, warnings)

    # 0.6) 自审表与仪器哈希
    sr_path = adir / "self-review.json"
    if sr_path.exists():
        sr = load_json(sr_path)
        sr_sc_hash = (sr.get("instrument") or {}).get("scoring_hash")
        cur_sc_hash = sha256_text((adir / "scoring.json").read_text(encoding="utf-8"))
        if sr_sc_hash and sr_sc_hash != cur_sc_hash:
            errors.append("self-review.json 已过期（scoring.json 已变化），请重新运行 auditkit score")
        if (sr.get("verdict") or {}).get("code") != (scores_file.get("verdict") or {}).get("code"):
            errors.append("self-review.json 的 verdict 与 scores.json 不一致，请重新运行 auditkit score")

    # 1) 复算（带 findings 以校验严重缺陷封顶）
    try:
        recomputed = compute_scores(scoring, rubric, findings_doc_raw, evidence=ev,
                                    ctx={"deepchecks_present": (adir / "deepchecks.json").exists()})
    except AuditError as exc:
        errors.append(f"scoring.json 无法算分: {exc}")
        recomputed = None
    if recomputed is not None:
        for k in ("A", "B", "C", "S"):
            a = (recomputed["scores"].get(k) or {}).get("value")
            b = (scores_file.get("scores", {}).get(k) or {}).get("value")
            if a is None and b is None:
                continue
            if a is None or b is None or abs(float(a) - float(b)) > 1e-6:
                errors.append(f"scores.json 中 {k}={b} 与复算值 {a} 不一致，请重新运行 auditkit score")
        for did, dv in recomputed["dimensions"].items():
            sv = (scores_file.get("dimensions", {}).get(did) or {}).get("score")
            if dv.get("score") != sv:
                errors.append(f"维度 {did} 的分数与复算不一致")
        rc = recomputed.get("completeness") or {}
        sc_comp = scores_file.get("completeness") or {}
        if rc.get("status") != sc_comp.get("status"):
            errors.append("scores.json 的 completeness 与复算不一致，请重新运行 auditkit score")
        rv = recomputed.get("verdict") or {}
        sv2 = scores_file.get("verdict") or {}
        for fld in ("code", "raw_grade", "effective_grade"):
            if rv.get(fld) != sv2.get(fld):
                errors.append(f"scores.json 的 verdict.{fld}={sv2.get(fld)} 与复算值 {rv.get(fld)} 不一致，请重新运行 auditkit score")
        if [c.get("rule") for c in (rv.get("caps") or [])] != [c.get("rule") for c in (sv2.get("caps") or [])]:
            errors.append("scores.json 的 verdict.caps 与复算不一致，请重新运行 auditkit score")
        inst = scores_file.get("instrument") or {}
        cur_rubric_hash = _canonical_hash(rubric)
        if inst.get("rubric_hash") and inst.get("rubric_hash") != cur_rubric_hash:
            errors.append("scores.json 记录的 rubric_hash 与当前 rubric 不一致（规则已变更），请重新运行 score 并复核")
        if inst.get("acceptance_hash") is not None and inst.get("acceptance_hash") != acceptance.get("frozen_hash"):
            errors.append("scores.json 记录的 acceptance_hash 与冻结验收标准不一致，请重新运行 score")

    # 2) 证据引用与等级封顶
    for kind, owner, item in _iter_scoring_items(scoring, rubric):
        _check_evidence_links(kind, owner, item, ev, errors, warnings)
    _validate_proportionality_section(scoring, ev, errors, warnings)

    # 3) 报告结构与数值
    report = read_text(adir / "report.md")
    for i, title in enumerate(REPORT_TITLES, 1):
        if not re.search(r"^##\s+" + str(i) + r"\.\s*\S", report, re.MULTILINE):
            errors.append(f"报告缺少第 {i} 项内容，应包含标题: ## {i}. {title}")
    for label in ("工程化成熟度", "产出符合度", "工程适配度"):
        if label not in report:
            errors.append(f"报告必须并列呈现三个独立分数（缺少“{label}”）")
    for k, name in (("A", "工程化成熟度"), ("B", "产出符合度"), ("C", "工程适配度"), ("S", "综合评分")):
        val = (scores_file.get("scores", {}).get(k) or {}).get("value")
        if val is None:
            continue
        v = float(val)
        cands = {f"{v:.1f}", f"{v:g}", str(int(v)) if v == int(v) else f"{v:g}"}
        if not any(c in report for c in cands):
            errors.append(f"报告未出现与 scores.json 一致的{name}数值 {v:.1f}")
    if scores_file.get("scores", {}).get("S", {}).get("value") is None and "综合评分" not in report:
        warnings.append("综合分未生成（存在未评估的 A/B/C 项），报告仍需说明原因")

    # 4) 密钥泄漏检查
    secret_files = [adir / name for name in ("report.md", "evidence.jsonl", "findings.json", "reviews.jsonl")]
    if (adir / "agentchecks.json").exists():
        secret_files.append(adir / "agentchecks.json")
    reviews_dir = adir / "reviews"
    if reviews_dir.is_dir():
        secret_files.extend(sorted(reviews_dir.glob("*.json")))
    for p in secret_files:
        if p.exists():
            name = p.relative_to(adir).as_posix()
            text = read_text(p)
            hits = find_secret_matches(text, name)
            for h in hits[:20]:
                errors.append(f"疑似密钥泄漏: {h['rule']} @ {h['locator']} ({h['preview']})")

    for _kw in ((rubric.get("gates") or {}).get("single_pass") or {}).get("report_keywords") or []:
        if str(_kw) not in report:
            errors.append(f"报告缺少一次审完必填关键词「{_kw}」：须写明模块化/内聚/耦合判定与一次审完自检")

    # 5) 可选的编码 Agent 护栏专项：仅提醒，不计分、不阻断
    scan_path = adir / "scan.json"
    if scan_path.exists() and not (adir / "agentchecks.json").exists():
        try:
            scan_doc = load_json(scan_path)
        except AuditError:
            scan_doc = {}
        surface = scan_doc.get("coding_agent_surface") if isinstance(scan_doc, dict) else None
        if isinstance(surface, dict) and surface.get("applicable"):
            warnings.append("检测到编码 Agent 指示/配置面：建议运行 auditkit agentchecks --slug <slug>（只读专项线索，不计入 A/B/C）；未运行须在报告未验证范围说明")

    valid = len(errors) == 0
    _sp = (scores_file.get("single_pass") or {}) if isinstance(scores_file, dict) else {}
    print(json.dumps({"slug": slug, "valid": valid, "errors": errors, "warnings": warnings,
                      "single_pass": {"passed": _sp.get("passed"), "reasons": _sp.get("reasons") or []}},
                     ensure_ascii=False, indent=2))
    return 0 if valid else 1


def _rounds_path(adir: Path) -> Path:
    return adir / "rounds.jsonl"


def _load_rounds(adir: Path) -> list[dict]:
    p = _rounds_path(adir)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


def _delta(v_new, v_old):
    if v_new is None or v_old is None:
        return None
    return round1(d(v_new) - d(v_old))


def cmd_round(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    if args.save:
        scoring_path = adir / "scoring.json"
        scores_path = adir / "scores.json"
        if not scoring_path.exists() or not scores_path.exists():
            raise AuditError("缺少 scoring.json 或 scores.json，请先完成评分")
        scoring = load_json(scoring_path)
        scores = load_json(scores_path)
        rounds = _load_rounds(adir)
        n = max([int(r.get("round", 0)) for r in rounds], default=0) + 1
        acc = load_json(adir / "acceptance.json") if (adir / "acceptance.json").exists() else None
        s = scores.get("scores") or {}
        inst = _instrument_hashes(home, adir)
        verdict = scores.get("verdict") or {}
        rec = {
            "round": n, "saved_at": now_iso(), "note": args.note or "",
            "rubric_version": scores.get("rubric_version"),
            "rubric_hash": inst.get("rubric_hash"),
            "plan_hash": inst.get("plan_hash"),
            "template": (scoring.get("output") or {}).get("template"),
            "composite_preset": (scoring.get("project") or {}).get("composite_preset", "default"),
            "acceptance_hash": inst.get("acceptance_hash") or (acc.get("frozen_hash") if acc else None),
            "scoring_hash": sha256_text(scoring_path.read_text(encoding="utf-8")),
            "verdict_code": verdict.get("code"), "raw_grade": verdict.get("raw_grade"),
            "effective_grade": verdict.get("effective_grade"),
            "completeness_status": (scores.get("completeness") or {}).get("status"),
            "open_p0_count": (scores.get("findings_summary") or {}).get("open_p0_count", 0),
            "instrument": inst,
            "verification": _verification_summary(adir),
            "scores": {k: (s.get(k) or {}).get("value") for k in ("A", "B", "C", "S")},
            "coverage": {"A": (s.get("A") or {}).get("coverage"), "B": (s.get("B") or {}).get("coverage")},
            "confidence": {"A": (s.get("A") or {}).get("confidence"), "B": (s.get("B") or {}).get("confidence")},
            "alerts": len(scores.get("alerts") or []),
        }
        adir.mkdir(parents=True, exist_ok=True)
        with _rounds_path(adir).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        write_json(adir / "rounds" / f"round-{n}.json", scores)
        print(json.dumps({"saved": rec, "snapshot": str(adir / "rounds" / f"round-{n}.json")}, ensure_ascii=False, indent=2))
        return 0
    if getattr(args, "list_rounds", False):
        rounds = _load_rounds(adir)
        print(json.dumps({"slug": slug, "count": len(rounds), "rounds": rounds}, ensure_ascii=False, indent=2))
        return 0
    if getattr(args, "compare", None):
        n1, n2 = args.compare
        rounds = {int(r["round"]): r for r in _load_rounds(adir)}
        if n1 not in rounds or n2 not in rounds:
            raise AuditError(f"找不到轮次: {n1} 或 {n2}")
        r1, r2 = rounds[n1], rounds[n2]
        reasons = []
        for f in ("rubric_version", "rubric_hash", "template", "composite_preset", "acceptance_hash"):
            if r1.get(f) != r2.get(f):
                reasons.append({"field": f, "from": r1.get(f), "to": r2.get(f)})
        comparable = len(reasons) == 0
        score_delta = {k: _delta(r2["scores"].get(k), r1["scores"].get(k)) for k in ("A", "B", "C", "S")}
        snap1 = load_json(adir / "rounds" / f"round-{n1}.json")
        snap2 = load_json(adir / "rounds" / f"round-{n2}.json")
        dim_delta = {}
        for did in (snap2.get("dimensions") or {}):
            v2 = (snap2["dimensions"].get(did) or {}).get("score")
            v1 = ((snap1.get("dimensions") or {}).get(did) or {}).get("score")
            dim_delta[did] = {"from": v1, "to": v2, "delta": _delta(v2, v1)}
        out = {"slug": slug, "from": n1, "to": n2, "comparable": comparable, "reasons": reasons,
               "interpretation": "可直接比较" if comparable else "口径已变，仅作趋势参考",
               "score_delta": score_delta, "dimension_deltas": dim_delta}
        write_json(adir / "round-compare.json", out)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if getattr(args, "trend", False):
        rounds = _load_rounds(adir)
        out = []
        prev = None
        for r in rounds:
            row = {"round": r.get("round"), "saved_at": r.get("saved_at"), "note": r.get("note", ""),
                   "scores": r.get("scores"), "alerts": r.get("alerts"),
                   "verdict_code": r.get("verdict_code"), "effective_grade": r.get("effective_grade"),
                   "delta_from_previous": {k: _delta((r.get("scores") or {}).get(k), (prev.get("scores") or {}).get(k)) for k in ("A", "B", "C", "S")} if prev else None}
            out.append(row)
            prev = r
        print(json.dumps({"slug": slug, "count": len(out), "trend": out}, ensure_ascii=False, indent=2))
        return 0
    raise AuditError("round 需要 --save / --list / --compare N1 N2 / --trend 之一")


def cmd_consistency(args) -> int:
    home = home_dir(args)
    rubric = load_json(home / "rubric" / "rubric.v1.json")
    files = [Path(f).resolve() for f in args.files]
    if len(files) < 2:
        raise AuditError("consistency 至少需要 2 个评分文件")
    computed = []
    for f in files:
        sc = load_json(f)
        computed.append((f.name, sc, compute_scores(sc, rubric)))
    score_values = {}
    score_ranges = {}
    issues = []
    for k in ("A", "B", "C", "S"):
        vals = {name: (res["scores"].get(k) or {}).get("value") for name, sc, res in computed}
        score_values[k] = vals
        numeric = [float(v) for v in vals.values() if v is not None]
        rng = round1(max(d(v) for v in numeric) - min(d(v) for v in numeric)) if len(numeric) >= 2 else None
        score_ranges[k] = rng
        if rng is not None and rng > args.max_score_range:
            issues.append({"type": "score_range", "score": k, "range": rng, "threshold": args.max_score_range, "values": vals})
    item_levels: dict[str, dict] = {}
    for name, sc, res in computed:
        for did, dv in res["dimensions"].items():
            for it in dv["items"]:
                key = "dim:" + did + "/" + it["id"]
                item_levels.setdefault(key, {})[name] = it.get("level") if it.get("state") == "scored" else None
        for it in (res.get("output") or {}).get("criteria") or []:
            key = "out:" + it["id"]
            item_levels.setdefault(key, {})[name] = it.get("level") if it.get("state") == "scored" else None
    level_drifts = []
    for key, lv in sorted(item_levels.items()):
        nums = [x for x in lv.values() if x is not None]
        if len(nums) < 2:
            continue
        drift = max(nums) - min(nums)
        if drift > 0:
            level_drifts.append({"item": key, "levels": lv, "drift": drift})
        if drift > args.max_level_drift:
            issues.append({"type": "level_drift", "item": key, "drift": drift, "threshold": args.max_level_drift, "levels": lv})
    consistent = len(issues) == 0
    print(json.dumps({
        "files": [str(f) for f in files], "runs": len(files),
        "score_values": score_values, "score_ranges": score_ranges,
        "level_drifts": level_drifts, "issues": issues, "consistent": consistent,
    }, ensure_ascii=False, indent=2))
    return 0 if consistent else 1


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
    norm["slug"] = slug
    norm["saved_at"] = now_iso()
    # v0.5 起：findings.json 一旦经 auditkit 保存即启用独立复核关单门槛（fixed/closed 必须有 pass 复核记录）
    norm["review_gate"] = "v1"
    write_json(adir / "findings.json", norm)
    print(json.dumps({"slug": slug, "summary": norm["summary"], "anti_patterns": len(norm["anti_patterns"]),
                      "findings": [{"id": f["id"], "priority": f["priority"], "title": f["title"]} for f in norm["findings"]],
                      "file": str(adir / "findings.json")}, ensure_ascii=False, indent=2))
    return 0


def _verification_summary(adir: Path):
    """读取最近一次 verify 报告摘要，用于迭代终止规则（回归优先于持续失败）。"""
    rp = adir / "verification-report.json"
    if not rp.exists():
        return None
    try:
        rep = load_json(rp)
    except AuditError:
        return None
    comp = rep.get("comparison") if isinstance(rep.get("comparison"), dict) else None
    run = rep.get("run") if isinstance(rep.get("run"), dict) else {}
    regressions = list((comp or {}).get("regressions") or [])
    regression = bool((comp or {}).get("regression") or regressions)
    try:
        failed_steps = [s.get("name") for s in (run.get("steps") or []) if s.get("status") in {"failed", "timeout", "error"}]
    except AttributeError:
        failed_steps = []
    if regression:
        status = "regression"
    elif run and run.get("passed") is False:
        status = "failed"
    elif run and run.get("passed") is True:
        status = "passed"
    else:
        status = "unknown"
    return {"status": status, "regression": regression, "regressions": regressions,
            "passed": run.get("passed"), "label": run.get("label"), "verified": rep.get("verified"),
            "failed_steps": failed_steps, "compared_to": rep.get("compared_to")}


def _iteration_decision(rounds, target=90.0, max_rounds=5, stability=2.0, success_stable_rounds=2,
                        stability_transitions=3, override=None, verification=None):
    n = len(rounds)
    scores = []
    for r in rounds:
        s = (r.get("scores") or {}).get("S")
        scores.append(float(s) if isinstance(s, (int, float)) and not isinstance(s, bool) else None)
    ver = verification if isinstance(verification, dict) else None
    out = {"rounds": n, "scores": scores, "target_score": target, "max_rounds": max_rounds,
           "stability_band": stability, "override": override,
           "verification": ({"status": ver.get("status"), "regression": bool(ver.get("regression")),
                             "regressions": list(ver.get("regressions") or []), "passed": ver.get("passed"),
                             "label": ver.get("label")} if ver else None)}

    def finish(decision, rule, stop, message):
        out.update({"decision": decision, "rule": rule, "stop": stop, "message": message})
        return out

    def with_override(decision, rule, stop, message):
        if override and stop and decision != "stop_success":
            out.update({"decision": "continue_override", "rule": rule, "base_decision": decision, "stop": False,
                        "message": f"用户 override（{override.get('by')}）：覆盖 {rule} 规则继续迭代；原因：{override.get('reason')}"})
            return out
        return finish(decision, rule, stop, message)

    # 回归永远优先：即使分数达标且稳定，最近一次验证存在回归也不得判定成功
    if ver and ver.get("regression"):
        regs = "、".join(str(x) for x in (ver.get("regressions") or [])) or "详见验证报告"
        return with_override("rollback_recommended", "REGRESSION", True,
                             f"最近一次验证存在回归（{regs}）：回归优先于持续失败，停止迭代，先回滚或修复回归并重新验证后再继续")
    if n == 0:
        return finish("continue", "NO_ROUNDS", False, "尚无轮次记录：先完成首轮审计并 round --save")
    latest = scores[-1]
    if latest is None:
        return finish("incomplete", "NO_COMPOSITE", True, "最新轮次没有综合分（评估不完整），不能判定成功；先补齐未检查项后重新 score 并 round --save")
    deltas = [round(scores[i] - scores[i - 1], 1) for i in range(1, n)
              if scores[i] is not None and scores[i - 1] is not None]
    last = rounds[-1] or {}
    try:
        open_p0 = int(last.get("open_p0_count") or 0)
    except (TypeError, ValueError):
        open_p0 = 0
    ver_failed = bool(ver and ver.get("passed") is False)
    stable_success = len(deltas) >= success_stable_rounds and all(abs(x) <= stability for x in deltas[-success_stable_rounds:])
    if latest >= target and open_p0 == 0 and stable_success and not ver_failed:
        return finish("stop_success", "SUCCESS", True,
                      f"综合分 {latest} ≥ 目标 {target}，无开放 P0，连续 {success_stable_rounds} 轮变化 ≤ ±{stability}，且最近验证通过：通过并结束迭代")
    base = None
    if len(deltas) >= 2 and deltas[-1] < 0 and deltas[-2] < 0:
        base = ("rollback_recommended", "ROLLBACK", True,
                f"综合分连续 2 轮下降（{deltas[-2]} → {deltas[-1]}）：停止迭代，建议回滚到倒数第 2 轮（第 {max(1, n - 2)} 轮）状态后重审")
    elif len(deltas) >= stability_transitions and all(abs(x) <= stability for x in deltas[-stability_transitions:]):
        base = ("stop_stability", "STABILITY", True,
                f"连续 {stability_transitions} 次变化 ≤ ±{stability}：分数进入平台期，退出迭代，剩余问题可能需要架构级调整")
    elif n >= max_rounds:
        base = ("stop_max_rounds", "MAX_ROUNDS", True,
                f"已达最大轮次 {max_rounds}：停止迭代，剩余开放 P0 数 {open_p0}，建议人工复核")
    if base is None:
        extra = "；最近一次验证未通过（持续失败），不得判定成功，需修复验证失败项" if ver_failed else ""
        return finish("continue", "CONTINUE", False,
                      f"继续迭代：当前综合分 {latest}，目标 {target}，已进行 {n}/{max_rounds} 轮{extra}")
    decision, rule, stop, message = base
    if ver_failed:
        message += "；最近一次验证未通过（持续失败），验证失败优先于分数结论"
    return with_override(decision, rule, stop, message)


def cmd_iterate(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    rubric = load_json(home / "rubric" / "rubric.v1.json")
    cfg = ((rubric.get("gates") or {}).get("iteration") or {})
    target = float(args.target) if args.target is not None else float(cfg.get("target_score", 90.0))
    max_rounds = int(args.max_rounds) if args.max_rounds is not None else int(cfg.get("max_rounds", 5))
    stability = float(args.stability) if args.stability is not None else float(cfg.get("stability_band", 2.0))
    ssr = int(args.success_stable_rounds) if args.success_stable_rounds is not None else int(cfg.get("success_stable_rounds", 2))
    st = int(args.stability_transitions) if args.stability_transitions is not None else int(cfg.get("stability_transitions", 3))
    override = None
    if args.override:
        by = str(args.by or "").strip()
        reason = str(args.reason or "").strip()
        if not by or not reason:
            raise AuditError("--override 必须同时提供 --by 与 --reason（只有用户显式指示才可继续或跳过停止规则）")
        override = {"by": by, "reason": reason, "at": now_iso()}
    rounds = _load_rounds(adir)
    verification = _verification_summary(adir)
    decision = _iteration_decision(rounds, target=target, max_rounds=max_rounds, stability=stability,
                                   success_stable_rounds=ssr, stability_transitions=st, override=override,
                                   verification=verification)
    decision["slug"] = slug
    decision["decided_at"] = now_iso()
    write_json(adir / "iteration-decision.json", decision)
    with (adir / "iterations.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(decision, ensure_ascii=False) + "\n")
    print(json.dumps(decision, ensure_ascii=False, indent=2))
    return 0


def _fs(v):
    return "未评估" if v is None else f"{float(v):.1f}"


def cmd_report_views(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    profile = load_json(adir / "profile.json") if (adir / "profile.json").exists() else {}
    scores = load_json(adir / "scores.json")
    findings_doc = load_json(adir / "findings.json") if (adir / "findings.json").exists() else {}
    self_review = load_json(adir / "self-review.json") if (adir / "self-review.json").exists() else {}
    verification = load_json(adir / "verification-report.json") if (adir / "verification-report.json").exists() else None
    s = scores.get("scores") or {}
    verdict = scores.get("verdict") or {}
    comp = scores.get("completeness") or {}
    alerts = scores.get("alerts") or []
    flist = findings_doc.get("findings") or []
    open_high = [f for f in flist if f.get("status", "open") == "open" and f.get("priority") in {"P0", "P1"}]
    views_dir = adir / "views"
    views_dir.mkdir(parents=True, exist_ok=True)
    now = now_iso()

    ex = []
    ex.append(f"# 业务负责人摘要：{profile.get('business_goal') or slug}")
    ex.append("")
    ex.append(f"> 生成时间：{now} ｜ 完整技术报告见 ../report.md ｜ 技术负责人视图见 tech-lead.md")
    ex.append("")
    ex.append("## 一句话结论")
    ex.append("")
    ex.append(f"- 结论：{verdict.get('label') or '未评估'}")
    ex.append(f"- 完整度：{comp.get('status')}（阈值覆盖率 {comp.get('threshold')}；未检查项：{len((scores.get('unverified') or {}).get('dimension_items') or [])} 个检查项 / {len((scores.get('unverified') or {}).get('output_criteria') or [])} 个产出准则）")
    ex.append(f"- 工程化成熟度 A：{_fs((s.get('A') or {}).get('value'))} / 100")
    ex.append(f"- 产出符合度 B：{_fs((s.get('B') or {}).get('value'))} / 100")
    ex.append(f"- 工程适配度 C：{_fs((s.get('C') or {}).get('value'))} / 100")
    ex.append(f"- 综合分 S：{_fs((s.get('S') or {}).get('value'))} / 100（原始等级 {verdict.get('raw_grade') or '未评估'}，有效等级 {verdict.get('effective_grade') or '未评估'}）")
    ex.append("")
    ex.append("## 需要您关注的风险（开放 P0 / P1）")
    ex.append("")
    if open_high:
        for f in open_high:
            ex.append(f"- **[{f.get('priority')}] {f.get('title')}**：{f.get('business_impact') or f.get('description')}")
            if f.get("recommendation"):
                ex.append(f"  - 建议：{f.get('recommendation')}")
    else:
        ex.append("- 当前没有开放的 P0/P1 发现。")
    if alerts:
        ex.append("")
        ex.append("## 评分警示")
        ex.append("")
        for a in alerts:
            ex.append(f"- {a.get('message')}")
    ex.append("")
    ex.append("## 可以保持不变的部分")
    ex.append("")
    prop = scores.get("proportionality") or {}
    counted = sum(1 for k in ("oe", "ug") for x in (prop.get(k) or {}).get("items", []) if x.get("counted"))
    if counted == 0:
        ex.append("- 未记录过度工程化或欠工程化扣分：不建议为提升分数而新增技术组件，维持现有简单实现。")
    else:
        ex.append(f"- 已记录 {counted} 项适配性扣分，具体“保持不变清单”见完整报告第 15 项。")
    ex.append("")
    ex.append("## 尚未验证的范围")
    ex.append("")
    unv = scores.get("unverified") or {}
    ex.append(f"- 未检查工程项 {len(unv.get('dimension_items') or [])} 个、未检查产出准则 {len(unv.get('output_criteria') or [])} 个；细节见完整报告第 8、17 项。")
    (views_dir / "executive-summary.md").write_text("\n".join(ex) + "\n", encoding="utf-8")

    tech = []
    tech.append(f"# 技术负责人视图：{slug}")
    tech.append("")
    tech.append(f"> 生成时间：{now} ｜ 完整报告见 ../report.md ｜ 机器可读结果见 ../scores.json、../self-review.json")
    tech.append("")
    tech.append(f"- rubric 版本：{scores.get('rubric_version')} ｜ 模型通道：见 report.md 头部 ｜ 结论：{verdict.get('code')}（{verdict.get('label')}）")
    tech.append("")
    tech.append("## 三分数与综合分")
    tech.append("")
    tech.append("| 指标 | 分值 | 覆盖率 | 可信度 | 未检查/适用 | 状态 |")
    tech.append("|---|---:|---:|---|---|---|")
    for k, label in (("A", "工程化成熟度"), ("B", "产出符合度"), ("C", "工程适配度"), ("S", "综合分")):
        v = s.get(k) or {}
        cov = v.get("coverage")
        cov_s = "—" if cov is None else f"{float(cov):.1%}"
        if k == "B" and v.get("sample_coverage") is not None:
            cov_s = f"{cov_s}（样本 {float(v.get('sample_coverage')):.0%}）"
        un = ""
        if k == "A":
            un = f"{v.get('unchecked_items', 0)}/{v.get('total_applicable_items', 0)}"
        elif k == "B":
            un = f"{v.get('unchecked_criteria', 0)}/{v.get('total_applicable_criteria', 0)}"
        tech.append(f"| {label} {k} | {_fs(v.get('value'))} | {cov_s} | {v.get('confidence') or '—'} | {un or '—'} | {v.get('status')} |")
    tech.append("")
    tech.append(f"- 原始等级 {verdict.get('raw_grade')} → 有效等级 {verdict.get('effective_grade')}；封顶项：{verdict.get('caps') or '无'}")
    tech.append("")
    tech.append("## 维度得分")
    tech.append("")
    tech.append("| 维度 | 分数 | 覆盖率 | 可信度 | 状态 |")
    tech.append("|---|---:|---:|---|---|")
    for did, dv in (scores.get("dimensions") or {}).items():
        cov = dv.get("coverage")
        tech.append(f"| {dv.get('name', did)} | {_fs(dv.get('score'))} | {'—' if cov is None else f'{float(cov):.1%}'} | {dv.get('confidence') or '—'} | {dv.get('status')} |")
    tech.append("")
    tech.append("## 产出验收准则")
    tech.append("")
    tech.append("| 准则 | 等级 | 状态 | 权重 |")
    tech.append("|---|---:|---|---:|")
    for c in (scores.get("output") or {}).get("criteria") or []:
        lv = f"L{c['level']}" if c.get("level") is not None else "—"
        tech.append(f"| {c.get('name', c.get('id'))} | {lv} | {c.get('state')} | {c.get('weight')} |")
    tech.append("")
    tech.append("## 证据、完整性与适配性")
    tech.append("")
    ev = self_review.get("evidence") or {}
    tech.append(f"- 证据总数 {ev.get('total', 0)}；分级 {ev.get('tier_counts')}；低可信度 {ev.get('low_confidence', 0)} 条")
    tech.append(f"- 适配性审查：{(self_review.get('proportionality') or {})}")
    tech.append(f"- 完整度原因：{comp.get('reasons') or '无'}")
    tech.append(f"- 发现：{scores.get('findings_summary')}")
    tech.append("")
    tech.append("## 修改与验证状态")
    tech.append("")
    if verification:
        tech.append(f"- 最近验证：label={verification.get('run', {}).get('label')} ｜ passed={verification.get('run', {}).get('passed')} ｜ verified={verification.get('verified')} ｜ exit_ok={verification.get('exit_ok')} ｜ 对照={verification.get('compared_to')}")
        tech.append(f"- 仪器变化：{verification.get('instrument_changes') or '无'} ｜ 命令确认：{verification.get('command_approval')}")
    else:
        tech.append("- 尚未执行 V3 verify 修改前后验证。")
    tech.append("")
    tech.append("## 结构与未验证清单")
    tech.append("")
    tech.append(f"- 自审表：{self_review.get('item_states')}；产出准则：{self_review.get('criteria_states')}")
    tech.append(f"- 未检查工程项：{(self_review.get('unverified') or {}).get('dimension_items') or '无'}")
    tech.append(f"- 未检查产出准则：{(self_review.get('unverified') or {}).get('output_criteria') or '无'}")
    (views_dir / "tech-lead.md").write_text("\n".join(tech) + "\n", encoding="utf-8")
    print(json.dumps({"slug": slug, "views": [str(views_dir / "executive-summary.md"), str(views_dir / "tech-lead.md")]}, ensure_ascii=False, indent=2))
    return 0
