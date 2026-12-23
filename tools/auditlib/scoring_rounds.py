#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轮次与迭代：round 快照/对比、一致性、verify 摘要与 iterate 终止决策。"""

from __future__ import annotations

import ast
import json
import re
import sys

from decimal import Decimal
from pathlib import Path
from .core import (
    AuditError, _active_flags, _canonical_hash, _instrument_hashes, audit_dir, d, find_secret_matches,
    home_dir, load_json, now_iso, read_text, round1, sha256_text, slug_ok_or_raise, write_json,
)
from .delivery import update_delivery_index  # noqa: F401
from .scoring_engine import compute_scores  # noqa: F401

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
        rubric = load_json(home / "rubric" / "rubric.v1.json")
        max_rounds = int(((rubric.get("gates") or {}).get("iteration") or {}).get("max_rounds", 5) or 5)
        if n > max_rounds:
            rec["max_rounds_exceeded"] = {
                "round": n, "max_rounds": max_rounds,
                "warning": f"轮次 {n} 超过 rubric max_rounds={max_rounds}：请停止迭代，或由用户明确要求继续并记录原因（保留原始轮次，不阻断保存）",
            }
        adir.mkdir(parents=True, exist_ok=True)
        with _rounds_path(adir).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        write_json(adir / "rounds" / f"round-{n}.json", scores)
        update_delivery_index(home, slug)
        if rec.get("max_rounds_exceeded"):
            print(json.dumps({"warning": rec["max_rounds_exceeded"]["warning"]}, ensure_ascii=False), file=sys.stderr)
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
