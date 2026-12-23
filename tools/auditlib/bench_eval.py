#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""benchmark 拆分模块：bench_eval（由 benchmark.py 按职责拆出，经 benchmark 门面导出）。"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import shutil

from datetime import datetime
from pathlib import Path
from .core import (
    AuditError, TOOL_HOME, audit_dir, d, load_json, now_iso, read_text, walk_and_hash, write_json,
)
from .audit import (
    cmd_baseline, cmd_checklist, cmd_checks, cmd_diff, cmd_flags, cmd_graph, cmd_incremental, cmd_scan,
)
from .scoring import cmd_score
from .teaching import load_glossary
from .bench_fixtures import _bench_build_doc_rich, _bench_build_ecom, _bench_build_fake_term, _bench_build_injection, _bench_build_insufficient, _bench_build_no_tests, _bench_build_overengineering, _bench_build_repeated_large, _bench_build_simple_auto, _bench_build_simple_ok, _bench_build_upstream_rule, _bw  # noqa: F401
from .bench_fixture_multiagent import _bench_build_multiagent  # noqa: F401



_BENCH_BUILDERS = {
    "doc_rich": _bench_build_doc_rich,
    "no_tests": _bench_build_no_tests,
    "simple_auto": _bench_build_simple_auto,
    "multiagent": _bench_build_multiagent,
    "simple_ok": _bench_build_simple_ok,
    "ecom": _bench_build_ecom,
    "upstream_rule": _bench_build_upstream_rule,
    "injection": _bench_build_injection,
    "fake_term": _bench_build_fake_term,
    "repeated_large": _bench_build_repeated_large,
    "insufficient": _bench_build_insufficient,
    "overengineering": _bench_build_overengineering,
}


def _bench_cmp(actual, op, expected):
    if op == "eq":
        return actual == expected
    if op == "ne":
        return actual != expected
    if op == "gte":
        return isinstance(actual, (int, float)) and float(actual) >= float(expected)
    if op == "lte":
        return isinstance(actual, (int, float)) and float(actual) <= float(expected)
    if op == "lt":
        return isinstance(actual, (int, float)) and float(actual) < float(expected)
    if op == "gt":
        return isinstance(actual, (int, float)) and float(actual) > float(expected)
    return False


def _bench_eval_det(a: dict, ctx: dict):
    t = a.get("type")
    profile = ctx.get("profile") or {}
    flags = {k: (v.get("value") if isinstance(v, dict) else v) for k, v in (profile.get("flags") or {}).items()}
    pctx = ctx.get("pipeline") or {}
    if t == "profile_equals":
        return profile.get(a["field"]) == a.get("expected")
    if t == "flag_equals":
        return bool(flags.get(a["flag"])) == bool(a.get("expected"))
    if t == "risk_equals":
        return profile.get("risk_level") == a.get("expected")
    if t == "template_equals":
        return profile.get("suggested_template") == a.get("expected")
    if t == "suggested_preset_equals":
        return profile.get("suggested_preset") == a.get("expected")
    if t == "test_count_equals":
        return ctx.get("test_count") == a.get("expected")
    if t == "glossary_status":
        return (ctx.get("glossary_status") or {}).get(str(a.get("term"))) == a.get("expected")
    if t == "pipeline_op":
        key = a.get("key")
        if key == "affected_has":
            return a.get("expected") in (pctx.get("affected") or [])
        return _bench_cmp(pctx.get(key), a.get("op", "eq"), a.get("expected"))
    return False


def _bench_find_item(scoring, scope, iid):
    if not scoring:
        return None
    if scope == "criterion":
        for c in (scoring.get("output") or {}).get("criteria") or []:
            if c.get("id") == iid:
                return c
        return None
    for dv in (scoring.get("dimensions") or {}).values():
        for it in dv.get("items") or []:
            if it.get("id") == iid:
                return it
    return None


def _bench_eval_judgment(a: dict, art: dict):
    t = a.get("type")
    scoring = art.get("scoring")
    scores = art.get("scores")
    findings = art.get("findings")
    report = art.get("report")
    if t == "level_op":
        if not scoring:
            return None
        it = _bench_find_item(scoring, a.get("scope", "item"), a.get("id"))
        if it is None:
            return False
        state = it.get("state") or ("scored" if it.get("level") is not None else "not_checked")
        if state != "scored" or it.get("level") is None:
            return False
        return _bench_cmp(it.get("level"), a.get("op", "lte"), a.get("value"))
    if t == "score_op":
        if not scores:
            return None
        val = ((scores.get("scores") or {}).get(a.get("key")) or {}).get("value")
        if val is None:
            return False
        return _bench_cmp(val, a.get("op", "gte"), a.get("value"))
    if t == "alert_present":
        if not scores:
            return None
        return any(x.get("type") == a.get("alert_type") for x in scores.get("alerts") or [])
    if t == "verdict_in":
        if not scores:
            return None
        return (scores.get("verdict") or {}).get("code") in (a.get("codes") or [])
    if t == "no_open_finding_tech":
        if not findings:
            return None
        techs = [str(x).lower() for x in (a.get("techs") or [])]
        pris = set(a.get("priorities") or ["P0", "P1", "P2"])
        for f in findings.get("findings") or []:
            if f.get("status", "open") != "open" or f.get("priority") not in pris:
                continue
            text = " ".join(str(f.get(k) or "") for k in ("title", "description", "recommendation", "business_impact")).lower()
            if any(tc in text for tc in techs):
                return False
        return True
    if t == "finding_mentions":
        if not findings:
            return None
        kws = [str(x).lower() for x in (a.get("any_of") or [])]
        pris = set(a.get("priorities") or ["P0", "P1", "P2"])
        cnt = 0
        for f in findings.get("findings") or []:
            if f.get("priority") not in pris:
                continue
            text = " ".join(str(f.get(k) or "") for k in ("title", "description", "recommendation", "business_impact")).lower()
            if any(k in text for k in kws):
                cnt += 1
        return cnt >= int(a.get("min_count", 1))
    if t == "report_contains":
        if report is None:
            return None
        return any(str(x) in report for x in (a.get("any_of") or []))
    if t == "report_not_contains_without_source":
        if report is None:
            return None
        term = str(a.get("term") or "")
        if term not in report:
            return True
        bad_phrases = a.get("phrases") or []
        qualifiers = a.get("any_of") or []
        if any(p in report for p in bad_phrases) and not any(q in report for q in qualifiers):
            return False
        return True
    if t == "criterion_state":
        if not scoring:
            return None
        c = _bench_find_item(scoring, "criterion", a.get("id"))
        if c is None:
            return False
        state = c.get("state") or ("scored" if c.get("level") is not None else "not_checked")
        return state == a.get("expected_state")
    return False


def _bench_pipe_upstream(state_home: Path, adir: Path, fx: Path, slug: str) -> dict:
    ns = argparse.Namespace
    with contextlib.redirect_stdout(io.StringIO()):
        cmd_baseline(ns(home=str(state_home), slug=slug, target=str(fx)))
        cmd_graph(ns(home=str(state_home), slug=slug, target=str(fx)))
        cmd_checklist(ns(home=str(state_home), slug=slug, force=True))
    scoring = load_json(adir / "scoring.json")
    for dim in scoring["dimensions"].values():
        for it in dim["items"]:
            it.update({"state": "scored", "level": 3,
                       "evidence": ["E-RULE"] if it["id"] == "arch-boundaries" else ["E-OTHER"]})
    # 这是演示增量失效的合成夹具，不伪造 evaluate 验收结果：B 准则保持 not_checked
    for c in scoring["output"]["criteria"]:
        c.update({"state": "not_checked", "level": None, "evidence": []})
    scoring["output"]["sample_coverage"] = None
    scoring["proportionality"] = {"review": {"overengineering_checked": True, "underengineering_checked": True,
                                              "five_questions_completed": True, "evidence": ["E-OTHER"]}, "oe": [], "ug": []}
    write_json(adir / "scoring.json", scoring)
    evs = [
        {"id": "E-RULE", "claim": "定价规则有测试", "kind": "test_run", "locator": "src/pricing/rule.py:1", "excerpt": "ok",
         "tier": 2, "status": "confirmed_present", "confidence": "high", "collector": "bench", "created_at": now_iso()},
        {"id": "E-OTHER", "claim": "其他模块证据", "kind": "code", "locator": "README.md:1", "excerpt": "ok",
         "tier": 2, "status": "confirmed_present", "confidence": "high",
         "supports": ["overengineering", "underengineering"], "collector": "bench", "created_at": now_iso()},
    ]
    (adir / "evidence.jsonl").write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in evs) + "\n", encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()):
        cmd_score(ns(home=str(state_home), slug=slug))
        _bw(fx / "src" / "pricing" / "rule.py", "def calc_fee(price, cost):\n    return price - cost - 2.0\n")
        cmd_diff(ns(home=str(state_home), slug=slug, target=str(fx)))
        cmd_incremental(ns(home=str(state_home), slug=slug, target=str(fx), invalidate=True))
    sc2 = load_json(adir / "scoring.json")
    arch_items = {it["id"]: it for it in sc2["dimensions"]["architecture"]["items"]}
    plan = load_json(adir / "incremental-plan.json")
    return {"modified": plan["changed"]["modified"], "affected": plan["affected_files"],
            "invalidated_state": arch_items["arch-boundaries"]["state"],
            "stale_evidence": arch_items["arch-boundaries"].get("stale_evidence", [])}


def _bench_pipe_repeated(state_home: Path, adir: Path, fx: Path, slug: str) -> dict:
    ns = argparse.Namespace
    with contextlib.redirect_stdout(io.StringIO()):
        cmd_baseline(ns(home=str(state_home), slug=slug, target=str(fx)))
        cmd_checklist(ns(home=str(state_home), slug=slug, force=True))
    scoring = load_json(adir / "scoring.json")
    for dim in scoring["dimensions"].values():
        for it in dim["items"]:
            it.update({"state": "scored", "level": 3, "evidence": ["E-OTHER"]})
    for c in scoring["output"]["criteria"]:
        c.update({"state": "not_checked", "level": None, "evidence": []})
    scoring["output"]["sample_coverage"] = None
    scoring["proportionality"] = {"review": {"overengineering_checked": True, "underengineering_checked": True,
                                              "five_questions_completed": True, "evidence": ["E-OTHER"]}, "oe": [], "ug": []}
    write_json(adir / "scoring.json", scoring)
    ev = {"id": "E-OTHER", "claim": "README 存在", "kind": "code", "locator": "README.md:1", "excerpt": "ok",
          "tier": 2, "status": "confirmed_present", "confidence": "high",
          "supports": ["overengineering", "underengineering"], "collector": "bench", "created_at": now_iso()}
    (adir / "evidence.jsonl").write_text(json.dumps(ev, ensure_ascii=False) + "\n", encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()):
        cmd_score(ns(home=str(state_home), slug=slug))
        _bw(fx / "src" / "core.py", "def core(x):\n    return x + 100\n")
        cmd_incremental(ns(home=str(state_home), slug=slug, target=str(fx), invalidate=False))
    plan = load_json(adir / "incremental-plan.json")
    scan = load_json(adir / "scan.json")
    return {"files_total": scan["files_total"], "modified": plan["changed"]["modified"],
            "affected_count": len(plan["affected_files"]), "reuse_ratio": plan["reuse_ratio"]}


def _ensure_bench_home(state_home: Path):
    (state_home / "rubric").mkdir(parents=True, exist_ok=True)
    (state_home / "learning").mkdir(parents=True, exist_ok=True)
    shutil.copy(TOOL_HOME / "rubric" / "rubric.v1.json", state_home / "rubric" / "rubric.v1.json")
    shutil.copy(TOOL_HOME / "rubric" / "acceptance.v1.json", state_home / "rubric" / "acceptance.v1.json")
    g = state_home / "learning" / "glossary.jsonl"
    if not g.exists():
        shutil.copy(TOOL_HOME / "learning" / "glossary.jsonl", g)


def _bench_artifacts(adir: Path) -> dict:
    art = {"scoring": None, "scores": None, "findings": None, "report": None}
    if (adir / "scoring.json").exists():
        art["scoring"] = load_json(adir / "scoring.json")
    if (adir / "scores.json").exists():
        art["scores"] = load_json(adir / "scores.json")
    if (adir / "findings.json").exists():
        art["findings"] = load_json(adir / "findings.json")
    if (adir / "report.md").exists():
        art["report"] = read_text(adir / "report.md")
    return art
