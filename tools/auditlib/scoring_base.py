#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评分基础：常量、权重、证据/反驳校验、算分结果封装与自评表。"""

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
# 复杂度成本口径（OE 扣分分类）：不只盯 >400 行文件，也覆盖模块数/门禁数/验证耗时/指令面体量。
OE_CATEGORIES = ("module_count", "gate_count", "verify_wall_sec", "instruction_chars", "other")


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
        "independence": {
            "level": "self_same_context",
            "label": "同上下文自审",
            "independent": False,
            "note": "本表由作者上下文自动生成，只是轻量自审，不是独立复核；不能替代 auditkit review 的独立复核与关单记录。",
        },
        "unverified": {
            "dimension_items": [f"{u['dimension']}/{u['item']}" for u in result["unverified"]["dimension_items"]],
            "output_criteria": [u["criterion"] for u in result["unverified"]["output_criteria"]],
            "dimensions_not_evaluated": result["unverified"]["dimensions_not_evaluated"],
        },
    }
