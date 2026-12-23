#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""benchmark 拆分模块：benchmark_cmd（由 benchmark.py 按职责拆出，经 benchmark 门面导出）。"""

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
from .bench_eval import _BENCH_BUILDERS, _bench_artifacts, _bench_eval_det, _bench_eval_judgment, _bench_pipe_repeated, _bench_pipe_upstream, _ensure_bench_home  # noqa: F401



CALIBRATION_ADJUDICATIONS = {"pass", "fail", "pending"}


def _bench_judgment_index(cases: list[dict]) -> list[dict]:
    rows = []
    for c in cases:
        for a in c.get("judgment") or []:
            rows.append({"case": c["id"], "case_name": c.get("name", ""), "slug": c.get("slug", ""),
                         "assertion": a.get("id"), "type": a.get("type")})
    return rows


def _bench_calibration_template(cases: list[dict]) -> dict:
    return {
        "version": "1.0", "created_at": now_iso(), "reviewer": "", "reviewed_at": "",
        "method": "由独立复核人（人类或独立只读 AI 复核代理，须署名并注明身份）复核真实审计产物与 bench 判定；逐条裁定 pass/fail/pending 并写明理由。",
        "decisions": [
            {"case": row["case"], "case_name": row["case_name"], "assertion": row["assertion"],
             "type": row["type"], "adjudication": "pending", "note": ""}
            for row in _bench_judgment_index(cases)
        ],
    }


def _bench_load_calibration(path: Path, cases: list[dict]) -> dict:
    cal = load_json(path)
    if not isinstance(cal, dict):
        raise AuditError("复核校准文件必须是 JSON 对象")
    reviewer = str(cal.get("reviewer") or "").strip()
    if not reviewer:
        raise AuditError("复核校准文件缺少 reviewer（必须记录独立复核人及其身份；人类或独立只读 AI 复核代理均可，不得为作者自查）")
    reviewed_at = str(cal.get("reviewed_at") or "").strip()
    if not reviewed_at:
        raise AuditError("复核校准文件缺少 reviewed_at")
    try:
        datetime.fromisoformat(reviewed_at.replace("Z", "+00:00"))
    except ValueError:
        raise AuditError("复核校准文件 reviewed_at 必须是 ISO 时间格式")
    raw = cal.get("decisions")
    if not isinstance(raw, list):
        raise AuditError("复核校准文件 decisions 必须是数组")
    known = {(row["case"], row["assertion"]) for row in _bench_judgment_index(cases)}
    decisions = {}
    for i, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise AuditError(f"复核校准第 {i} 条不是对象")
        key = (str(item.get("case") or ""), str(item.get("assertion") or ""))
        if key not in known:
            raise AuditError(f"复核校准第 {i} 条指向不存在的断言: {key[0]}/{key[1]}")
        if key in decisions:
            raise AuditError(f"复核校准存在重复断言: {key[0]}/{key[1]}")
        adj = item.get("adjudication")
        if adj not in CALIBRATION_ADJUDICATIONS:
            raise AuditError(f"复核校准 {key[0]}/{key[1]} 的 adjudication 必须是 pass / fail / pending")
        note = str(item.get("note") or "").strip()
        if adj in {"pass", "fail"} and not note:
            raise AuditError(f"复核校准 {key[0]}/{key[1]} 裁定为 {adj} 时必须填写 note 理由")
        decisions[key] = {"adjudication": adj, "note": note}
    return {"file": str(path), "reviewer": reviewer, "reviewed_at": reviewed_at,
            "method": str(cal.get("method") or "").strip(), "decisions": decisions}


def _bench_apply_calibration(cal: dict | None, results: list[dict]) -> dict:
    summary = {"status": "not_provided", "file": None, "reviewer": None, "reviewed_at": None,
               "method": "", "decisions_total": 0, "calibrated": 0, "out_of_scope": 0,
               "reviewer_passed": 0, "agreements": 0, "disagreements": 0,
               "calibrated_pass_rate": None, "agreement_rate": None, "decisions": []}
    if cal is None:
        return summary
    observed = {}
    for r in results:
        for row in r.get("judgment") or []:
            observed[(r["id"], row["id"])] = row
    out_of_scope = 0
    items = []
    calibrated = agreements = reviewer_passed = 0
    for (case_id, aid), dec in sorted(cal["decisions"].items()):
        row = observed.get((case_id, aid))
        adj = dec["adjudication"]
        if row is None:
            out_of_scope += 1
            items.append({"case": case_id, "assertion": aid, "adjudication": adj,
                          "observed": "not_in_scope", "agrees_with_observed": None,
                          "note": dec["note"]})
            continue
        if adj == "pending":
            items.append({"case": case_id, "assertion": aid, "adjudication": "pending",
                          "observed": row.get("status"), "agrees_with_observed": None,
                          "note": dec["note"]})
            continue
        if row.get("status") not in {"passed", "failed"}:
            raise AuditError(f"复核校准 {case_id}/{aid} 尚无真实审计产物（observed=pending），不能伪造复核校准结论")
        calibrated += 1
        agree = (adj == "pass") == (row.get("status") == "passed")
        if agree:
            agreements += 1
        if adj == "pass":
            reviewer_passed += 1
        row["reviewer_adjudication"] = {"adjudication": adj, "note": dec["note"], "agrees_with_observed": agree}
        items.append({"case": case_id, "assertion": aid, "adjudication": adj,
                      "observed": row.get("status"), "agrees_with_observed": agree, "note": dec["note"]})
    summary.update({
        "status": "provided", "file": cal["file"], "reviewer": cal["reviewer"],
        "reviewed_at": cal["reviewed_at"], "method": cal["method"],
        "decisions_total": len(cal["decisions"]), "calibrated": calibrated, "out_of_scope": out_of_scope,
        "reviewer_passed": reviewer_passed, "agreements": agreements, "disagreements": calibrated - agreements,
        "calibrated_pass_rate": round(reviewer_passed / calibrated, 4) if calibrated else None,
        "agreement_rate": round(agreements / calibrated, 4) if calibrated else None,
        "decisions": items,
    })
    return summary


def cmd_bench(args) -> int:
    cases_doc = load_json(TOOL_HOME / "bench" / "cases.v1.json")
    cases = cases_doc.get("cases") or []
    if getattr(args, "calibration", None) and not getattr(args, "run", None):
        raise AuditError("--calibration 只能与 --run 一起使用")
    if getattr(args, "require_calibrated", False) and not getattr(args, "run", None):
        raise AuditError("--require-calibrated 只能与 --run 一起使用")
    if getattr(args, "calibration_template", None):
        out_path = Path(args.calibration_template).resolve()
        template = _bench_calibration_template(cases)
        write_json(out_path, template)
        print(json.dumps({"file": str(out_path), "cases": len(cases),
                          "decisions": len(template["decisions"]),
                          "note": "模板中所有断言默认为 pending；须在提供真实审计产物并由独立复核人（人类或独立只读 AI 代理，须署名并注明身份）复核后填写 pass/fail 与 note"},
                         ensure_ascii=False, indent=2))
        return 0
    if getattr(args, "list", False):
        print(json.dumps({"count": len(cases), "cases": [
            {"id": c["id"], "name": c["name"], "slug": c["slug"],
             "deterministic": len(c.get("deterministic") or []), "judgment": len(c.get("judgment") or []),
             "judgment_ids": [a.get("id") for a in c.get("judgment") or []],
             "pipeline": c.get("pipeline")} for c in cases]}, ensure_ascii=False, indent=2))
        return 0
    if getattr(args, "build", None):
        root = Path(args.build).resolve()
        root.mkdir(parents=True, exist_ok=True)
        built = []
        for c in cases:
            d = root / c["id"]
            if d.exists():
                shutil.rmtree(d)
            d.mkdir(parents=True, exist_ok=True)
            builder = _BENCH_BUILDERS.get(c.get("builder"))
            if builder is None:
                raise AuditError(f"未知 bench builder: {c.get('builder')}")
            builder(d)
            built.append({"id": c["id"], "slug": c["slug"], "dir": str(d)})
        write_json(root / "bench-manifest.json", {"built_at": now_iso(), "cases": built})
        print(json.dumps({"built": len(built), "root": str(root), "cases": built}, ensure_ascii=False, indent=2))
        return 0
    if getattr(args, "run", None):
        root = Path(args.run).resolve()
        root.mkdir(parents=True, exist_ok=True)
        state_home = Path(args.state_home).resolve() if args.state_home else root / ".bench-home"
        _ensure_bench_home(state_home)
        only = {x.strip() for x in (args.only or "").split(",") if x.strip()}
        cal = _bench_load_calibration(Path(args.calibration).resolve(), cases) if getattr(args, "calibration", None) else None
        results = []
        det_total = det_passed = 0
        j_total = j_passed = j_failed = j_pending = 0
        any_failed = False
        for c in cases:
            if only and c["id"] not in only:
                continue
            d = root / c["id"]
            if d.exists():
                shutil.rmtree(d)
            d.mkdir(parents=True, exist_ok=True)
            fx = d.resolve()
            builder = _BENCH_BUILDERS.get(c.get("builder"))
            builder(fx)
            slug = c["slug"]
            adir = audit_dir(state_home, slug)
            pipeline = c.get("pipeline")
            if pipeline in {"upstream_rule_changed", "repeated_incremental"} and adir.exists():
                shutil.rmtree(adir)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    cmd_scan(argparse.Namespace(home=str(state_home), target=str(fx), slug=slug, digest_only=False))
                    cmd_flags(argparse.Namespace(home=str(state_home), slug=slug))
                profile = load_json(adir / "profile.json")
                scan = load_json(adir / "scan.json")
                glossary = load_glossary(state_home)
                pctx = {}
                if pipeline == "upstream_rule_changed":
                    pctx = _bench_pipe_upstream(state_home, adir, fx, slug)
                elif pipeline == "repeated_incremental":
                    pctx = _bench_pipe_repeated(state_home, adir, fx, slug)
                elif pipeline == "readonly_check":
                    before = scan.get("digest")
                    with contextlib.redirect_stdout(io.StringIO()):
                        cmd_checks(argparse.Namespace(home=str(state_home), target=str(fx), slug=slug))
                    _, after, _ = walk_and_hash(fx)
                    pctx = {"target_unchanged": before == after}
                ctx = {"profile": profile, "scan": scan, "pipeline": pctx,
                       "test_count": (scan.get("tests") or {}).get("count"),
                       "glossary_status": {str(g.get("en")): g.get("status") for g in glossary}}
                det_rows = []
                for a in c.get("deterministic") or []:
                    ok = bool(_bench_eval_det(a, ctx))
                    det_rows.append({"id": a.get("id"), "type": a.get("type"), "passed": ok})
                    det_total += 1
                    det_passed += 1 if ok else 0
                    if not ok:
                        any_failed = True
                art = _bench_artifacts(adir)
                j_rows = []
                for a in c.get("judgment") or []:
                    ok = _bench_eval_judgment(a, art)
                    st = "pending" if ok is None else ("passed" if ok else "failed")
                    j_rows.append({"id": a.get("id"), "type": a.get("type"), "status": st})
                    j_total += 1
                    if st == "passed":
                        j_passed += 1
                    elif st == "failed":
                        j_failed += 1
                        any_failed = True
                    else:
                        j_pending += 1
                case_passed = all(r["passed"] for r in det_rows) and not any(r["status"] == "failed" for r in j_rows)
                results.append({"id": c["id"], "name": c["name"], "slug": slug, "fixture": str(fx),
                                "passed": case_passed, "deterministic": det_rows, "judgment": j_rows,
                                "profile": {"type": profile.get("type"), "risk": profile.get("risk_level"),
                                            "template": profile.get("suggested_template")},
                                "judgment_artifacts": {k: bool(v is not None) for k, v in art.items()}})
            except AuditError as exc:
                any_failed = True
                results.append({"id": c["id"], "name": c["name"], "slug": slug, "error": str(exc), "passed": False})
        calibration = _bench_apply_calibration(cal, results)
        calibrated = calibration["calibrated"]
        evaluated = j_passed + j_failed
        judgments = j_total > 0
        calibration_complete = bool(judgments and j_pending == 0 and calibrated == j_total)
        report = {
            "generated_at": now_iso(), "root": str(root), "state_home": str(state_home),
            "cases_total": len(results), "cases_passed": sum(1 for r in results if r.get("passed")),
            "assertions": {
                "deterministic": {"total": det_total, "passed": det_passed,
                                  "pass_rate": round(det_passed / det_total, 4) if det_total else None},
                "judgment": {"total": j_total, "passed": j_passed, "failed": j_failed, "pending": j_pending,
                             "evaluated": evaluated,
                             "pass_rate": round(j_passed / evaluated, 4) if evaluated else None,
                             "calibrated": calibrated, "uncalibrated": j_total - calibrated,
                             "calibrated_pass_rate": calibration["calibrated_pass_rate"],
                             "calibration_agreement": calibration["agreement_rate"],
                             "calibration_complete": calibration_complete,
                             "calibration": calibration,
                             "note": "pending 表示尚未在 state_home/audits 下提供对应评分产物（scoring/scores/findings/report），不计入通过率；calibrated 仅统计已由独立复核人（人类或独立只读 AI 代理，须署名并注明身份）复核的断言，不伪造准确率"},
            },
            "results": results,
        }
        report_path = Path(args.report).resolve() if getattr(args, "report", None) else root / "bench-report.json"
        write_json(report_path, report)
        compact = {k: report[k] for k in ("generated_at", "cases_total", "cases_passed", "assertions")}
        compact["report"] = str(report_path)
        compact["case_summary"] = [{"id": r["id"], "passed": r.get("passed"), "error": r.get("error")} for r in results]
        print(json.dumps(compact, ensure_ascii=False, indent=2))
        if any_failed:
            return 1
        if getattr(args, "require_calibrated", False) and not calibration_complete:
            return 1
        return 0
    raise AuditError("bench 需要 --list / --build DIR / --run DIR / --calibration-template FILE 之一")
