#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""intake 知识摄入闭环测试：摄入/核验、独立复核门槛、合并与回滚、自动回滚保护、patrol、真实沙盒端到端。"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import pytest

HOME = Path(__file__).resolve().parent.parent
TOOL = HOME / "tools" / "auditkit.py"
sys.path.insert(0, str(HOME / "tools"))

import auditkit  # noqa: E402
from auditlib.intake_base import candidate_hash, save_record  # noqa: E402
from auditlib.intake_sandbox import run_sandbox  # noqa: E402

IS_IN_SANDBOX = os.environ.get("AUDITKIT_INTAKE_SANDBOX") == "1"

CB_SOURCE = "https://learn.microsoft.com/azure/architecture/patterns/circuit-breaker"


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _build_synthetic_self_audit(home: Path, tmp: Path):
    """在干净公开克隆（无 audits/ai-audit 本地档案）下，用真实 CLI 搭一个可通过 validate 的自审档案。"""
    p = tmp / "self-fixture"
    write(p / "README.md", "# 文件整理小工具\n\n把下载目录的文件按扩展名整理到不同文件夹，并输出整理报告。\n")
    write(p / "tidy.py", "def tidy(src, dst):\n    return dst\n")
    for i in range(1, 4):
        write(p / f"outputs/report{i}.txt", f"整理完成：第 {i} 份报告\n")
    run_json(home, "scan", "--target", str(p), "--slug", "ai-audit")
    run_json(home, "flags", "--slug", "ai-audit")
    run_json(home, "acceptance", "--slug", "ai-audit")
    run_json(home, "checklist", "--slug", "ai-audit")
    adir = home / "audits" / "ai-audit"
    scoring = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
    k = 0
    for dim in scoring["dimensions"].values():
        for it in dim["items"]:
            it.update({"state": "scored", "level": 3, "evidence": ["E-%03d" % (k % 12 + 1)]})
            k += 1
    for c in scoring["output"]["criteria"]:
        c.update({"state": "scored", "level": 3, "evidence": ["E-%03d" % (k % 12 + 1)]})
        k += 1
    scoring["output"]["sample_coverage"] = 1.0
    scoring["proportionality"] = {
        "review": {"overengineering_checked": True, "underengineering_checked": True,
                   "five_questions_completed": True, "evidence": ["E-001", "E-002"]},
        "oe": [], "ug": [],
    }
    write(adir / "scoring.json", json.dumps(scoring, ensure_ascii=False, indent=2))
    evs = [{"id": "E-%03d" % i, "claim": "可重复测试结果 #%d" % i, "kind": "test_run",
            "locator": "tidy.py:%d" % i, "excerpt": "ok", "tier": 2, "status": "confirmed_present",
            "confidence": "high", "supports": ["overengineering", "underengineering"],
            "collector": "unit", "created_at": "2026-12-18T10:00:00+08:00"} for i in range(1, 13)]
    write(adir / "evidence.jsonl", "\n".join(json.dumps(e, ensure_ascii=False) for e in evs) + "\n")
    run_json(home, "deepchecks", "--slug", "ai-audit", "--target", str(p))
    from _eval_fixture import bind_manual_b
    bind_manual_b(adir)
    sc = run_json(home, "score", "--slug", "ai-audit")
    template = (HOME / "templates" / "report.md").read_text(encoding="utf-8")
    s = sc["scores"]
    repl = {
        "{{PROJECT_NAME}}": "ai-audit synthetic fixture", "{{DATE}}": "2026-12-23", "{{MODE}}": "AUDIT",
        "{{SLUG}}": "ai-audit", "{{RUBRIC_VERSION}}": sc.get("rubric_version") or "1.2",
        "{{MODEL_CHANNEL}}": "unit-test", "{{DATA_EGRESS}}": "不发送源码",
        "{{A}}": f"{s['A']['value']:.1f}", "{{B}}": f"{s['B']['value']:.1f}",
        "{{C}}": f"{s['C']['value']:.1f}", "{{S}}": f"{s['S']['value']:.1f}",
        "{{A_COVERAGE}}": "100%", "{{B_COVERAGE}}": "100%", "{{A_CONFIDENCE}}": "high",
        "{{B_CONFIDENCE}}": "high", "{{PRESET}}": "default", "{{ALERTS}}": "无",
        "{{TOP_RECOMMENDATIONS}}": "保持现状", "{{UNVERIFIED_SUMMARY}}": "无",
    }
    for k_, v_ in repl.items():
        template = template.replace(k_, v_)
    import re as _re
    template = _re.sub(r"\{\{[A-Z_]+\}\}", "—", template)
    write(adir / "report.md", template)
    run_json(home, "baseline", "--slug", "ai-audit", "--target", str(home))
    run_json(home, "score", "--slug", "ai-audit")
    # 构建期自检：夹具初始状态必须真实通过 validate，不依赖外部仓库实时档案是否处于审计中间态
    import json as _json
    vp = run_cli(home, "validate", "--slug", "ai-audit", expect=None)
    vdoc = _json.loads(vp.stdout)
    assert vdoc.get("valid") is True, f"synthetic self-audit fixture invalid at build: {vdoc.get('errors')}"


def make_home(tmp: Path, with_self_audit: bool = False) -> Path:
    home = tmp / "home"
    (home / "rubric").mkdir(parents=True, exist_ok=True)
    for name in ("rubric.v1.json", "acceptance.v1.json"):
        shutil.copy(HOME / "rubric" / name, home / "rubric" / name)
    (home / "learning").mkdir(parents=True, exist_ok=True)
    shutil.copy(HOME / "learning" / "glossary.jsonl", home / "learning" / "glossary.jsonl")
    if (HOME / "learning" / "lessons.jsonl").is_file():
        shutil.copy(HOME / "learning" / "lessons.jsonl", home / "learning" / "lessons.jsonl")
    else:
        write(home / "learning" / "lessons.jsonl", "")
    shutil.copy(HOME / "config.json", home / "config.json")
    if with_self_audit:
        _build_synthetic_self_audit(home, tmp)
    return home


def run_cli(home: Path, *args: str, expect: int | None = 0, extra_env: dict | None = None, in_process: bool = True):
    from _cli_runner import run_cli_fast
    if in_process:
        return run_cli_fast(home, *args, expect=expect, extra_env=extra_env)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", **(extra_env or {})}
    proc = subprocess.run([sys.executable, str(TOOL), "--home", str(home), *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    if expect is not None:
        assert proc.returncode == expect, f"cmd={args} rc={proc.returncode}\nSTDOUT={proc.stdout[:1500]}\nSTDERR={proc.stderr[:1500]}"
    return proc


def run_json(home: Path, *args: str, expect: int = 0):
    proc = run_cli(home, *args, expect=expect)
    text = proc.stdout.strip() or proc.stderr.strip()
    return json.loads(text)


def sha(p: Path) -> str | None:
    return auditkit.sha256_file(p) if p.is_file() else None


def cb_item(en: str = "Circuit Breaker") -> dict:
    return {
        "kind": "glossary", "en": en, "ipa": "/ˈsɜːrkɪt ˈbreɪkər/", "zh": "熔断器",
        "plain": "连续出错时先跳闸拒绝请求，给下游恢复时间，过一阵再试探放行。",
        "technical": "通过闭合/断开/半开状态机隔离下游故障，避免重试放大与级联失败。",
        "domain": "分布式系统 / 可靠性工程", "purpose": "防止故障依赖拖垮整个系统",
        "scenarios": ["下游 API 持续超时时切断调用并周期性探测恢复"],
        "status": "common_practice",
        "sources": [f"Microsoft Azure Architecture Center, Circuit Breaker pattern, {CB_SOURCE}"],
        "depth": "deep",
    }


def lesson_item(title: str = "跨进程调用未隔离超时时长导致级联阻塞") -> dict:
    return {
        "kind": "lesson", "category": "reliability", "title": title,
        "symptom": "所有下游调用共用一个很长的超时且无限重试，下游变慢时上游线程池被占满。",
        "recommendation": "按依赖设置独立超时与熔断器，限制并发舱壁，重试加指数退避与抖动。",
        "verification": "对模拟慢下游做压测，确认在阈值内失败、上游线程池不耗尽，并在下游恢复后自动闭合熔断器。",
        "applicable_flags": ["has_external_api"], "applicable_types": [],
        "sources": [f"Microsoft Azure Architecture Center, Circuit Breaker pattern, {CB_SOURCE}"],
    }


def rubric_item(rid: str = "rel-cb-demo", trigger=None) -> dict:
    return {
        "kind": "rubric", "dimension": "reliability_ops", "id": rid,
        "title": "外部依赖调用具备超时与熔断隔离（摄入测试示例）",
        "weight": 1, "trigger": trigger if trigger is not None else ["has_external_api"],
        "source": "circuit_breaker_spec",
        "source_citation": f"Microsoft Azure Circuit Breaker pattern, {CB_SOURCE}",
        "sources": [CB_SOURCE],
    }


def rubric_dim_for_test(home: Path) -> str:
    r = json.loads((home / "rubric" / "rubric.v1.json").read_text(encoding="utf-8"))
    for d in r["dimensions"]:
        if d["id"] in {"reliability", "reliability_ops", "architecture"} or "rel" in d["id"]:
            return d["id"]
    return r["dimensions"][0]["id"]


def ingest_payload(items, source=None, quote=None, **extra) -> dict:
    doc = {
        "author": "author-agent",
        "source": source if source is not None else {"url": CB_SOURCE},
        "quote": quote if quote is not None else "Handle faults that might take a variable amount of time to recover from when connecting to a remote service.",
        "claimed_status": "common_practice",
        "items": items,
    }
    doc.update(extra)
    return doc


def ingest(home: Path, payload: dict, entry_name="entry.json", expect: int = 0, intake_id: str | None = None):
    p = home / "inbox" / entry_name
    write(p, json.dumps(payload, ensure_ascii=False, indent=2))
    args = ["intake", "ingest", "--entry", str(p)]
    if intake_id:
        args += ["--id", intake_id]
    return run_json(home, *args, expect=expect)


def review_payload(verdict="pass", reviewer="independent-reviewer", author="author-agent") -> dict:
    doc = {
        "author": author, "reviewer": reviewer,
        "reviewer_context": "独立只读测试复核上下文，未继承作者结论（测试夹具）",
        "scope": ["learning/intake 候选条目", "source 与 quote", "sandbox 报告"],
        "verdict": verdict,
        "notes": "逐条核对出处片段与候选字段，确认来源可核查且未夹带自定义术语",
        "evidence": ["sandbox:pytest:passed", "sandbox:bench:passed"],
    }
    if verdict == "reject":
        doc["findings_found"] = ["候选把单一博客经验当成通用标准，缺少标准或官方文档支撑"]
    return doc


def submit_review(home: Path, iid: str, payload: dict, expect: int = 0):
    p = home / "inbox" / f"review-{iid}-{len(list((home / 'inbox').glob('review-*')))}.json"
    write(p, json.dumps(payload, ensure_ascii=False, indent=2))
    return run_json(home, "intake", "review", "--id", iid, "--entry", str(p), expect=expect)


def simulate_sandbox_pass(home: Path, iid: str):
    p = home / "learning" / "intake" / f"{iid}.json"
    rec = json.loads(p.read_text(encoding="utf-8"))
    rec["sandbox"] = {
        "passed": True, "candidate_hash": candidate_hash(rec["items"]),
        "finished_at": "2026-12-23T18:00:00+08:00", "duration_ms": 12340, "test_wall_sec": 12.34,
        "target_unchanged": True, "sandbox_deleted": True, "simulated_in_unit_test": True,
    }
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")


class IntakeIngestTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def test_ingest_valid_becomes_candidate_with_record_fields(self):
        out = ingest(self.home, ingest_payload([cb_item()], claimed_status="industry_standard"), intake_id="IN-valid-1")
        self.assertEqual(out["status"], "candidate")
        self.assertTrue(out["checks_passed"])
        rec = json.loads((self.home / "learning" / "intake" / "IN-valid-1.json").read_text(encoding="utf-8"))
        for k in ("source", "quote", "claimed_status", "created_at"):
            self.assertIn(k, rec)
        self.assertEqual(rec["claimed_status"], "industry_standard")
        self.assertEqual(rec["status"], "candidate")
        self.assertEqual(rec["items"][0]["kind"], "glossary")
        # 摄入本身不写知识库（按 en 精确匹配，避免与已有近义词子串混淆）
        terms = [json.loads(l) for l in (self.home / "learning" / "glossary.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertFalse(any(x.get("en") == "Circuit Breaker" for x in terms))

    def test_missing_source_or_quote_immediately_rejected(self):
        out1 = ingest(self.home, ingest_payload([cb_item()], source={}), entry_name="e1.json", expect=1)
        self.assertEqual(out1["status"], "rejected")
        out2 = ingest(self.home, ingest_payload([cb_item()], source={"url": "https://arxiv.org/abs/2301.00001"}, quote=""), entry_name="e2.json", expect=1)
        self.assertEqual(out2["status"], "rejected")
        files = list((self.home / "learning" / "intake").glob("IN-*.json"))
        self.assertEqual(len(files), 2)
        for fp in files:
            doc = json.loads(fp.read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "rejected")
            self.assertEqual(doc["reject"]["stage"], "check")

    def test_unverifiable_citation_and_project_custom_status_rejected(self):
        bad_src_item = cb_item("Circuit Breaker Custom")
        bad_src_item["sources"] = ["听某某老师课上说的"]
        ingest(self.home, ingest_payload([bad_src_item]), entry_name="badsrc.json", expect=1)

        custom_item = cb_item("My Own Madeup Framework Term")
        custom_item["status"] = "project_custom"
        out = ingest(self.home, ingest_payload([custom_item]), entry_name="custom.json", expect=1)
        self.assertTrue(any("project_custom" in e or "status" in e for e in out["errors"]))

    def test_duplicates_blocked_and_rejected_frees_slot(self):
        ingest(self.home, ingest_payload([cb_item("Agent")]), entry_name="d1.json", expect=1)
        li = lesson_item("Agent 循环缺少硬上限与重复失败停机")
        # 显式预置同名经验条目，使查重测试不依赖本地运行态 lessons.jsonl 是否预置 L001（公开包该文件为空）
        lp = self.home / "learning" / "lessons.jsonl"
        lp.write_text(json.dumps({"id": "L900", "title": li["title"], "category": "reliability"}) + "\n", encoding="utf-8")
        ingest(self.home, ingest_payload([li]), entry_name="d2.json", expect=1)
        ri = rubric_item("req-goal")
        ri["dimension"] = rubric_dim_for_test(self.home)
        ingest(self.home, ingest_payload([ri]), entry_name="d3.json", expect=1)

        # 与其他 candidate 状态摄入记录查重；reject 后允许重新摄入修正版
        first = ingest(self.home, ingest_payload([cb_item("Tool Context Isolation")]), intake_id="IN-dup-a")
        self.assertEqual(first["status"], "candidate")
        out2 = ingest(self.home, ingest_payload([cb_item("Tool Context Isolation")]), entry_name="d4.json", expect=1)
        self.assertTrue(any("IN-dup-a" in e for e in out2["errors"]))
        run_json(self.home, "intake", "reject", "--id", "IN-dup-a", "--reason", "测试手动拒绝释放查重位")
        again = ingest(self.home, ingest_payload([cb_item("Tool Context Isolation")]), entry_name="d5.json")
        self.assertEqual(again["status"], "candidate")

    def test_secret_in_candidate_never_lands_in_plaintext(self):
        secret = "sk-" + "a" * 32
        out = ingest(self.home, ingest_payload([cb_item()], quote=f"Set api_key='{secret}' and password='hunter2secret' to continue"), expect=1)
        self.assertEqual(out["status"], "rejected")
        fp = Path(out["file"])
        raw = fp.read_text(encoding="utf-8")
        self.assertNotIn(secret, raw)
        self.assertNotIn("hunter2secret", raw)
        self.assertIn("[REDACTED]", raw)


class IntakeReviewAndMergeGuardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp, with_self_audit=True)

    def tearDown(self):
        self._tmp.cleanup()

    def _candidate(self, iid="IN-g1", en: str = "Circuit Breaker"):
        return ingest(self.home, ingest_payload([cb_item(en)]), intake_id=iid)["id"]

    def test_sandbox_print_commands_and_approval_gate(self):
        iid = self._candidate("IN-sb-gate")
        fp = self.home / "learning" / "intake" / f"{iid}.json"
        before = fp.read_text(encoding="utf-8")
        plan = run_json(self.home, "intake", "sandbox", "--id", iid, "--print-commands")
        self.assertTrue(plan["approval_required"])
        self.assertFalse(plan["executed"])
        self.assertEqual(plan["steps"][0]["name"], "pytest")
        self.assertEqual(plan["steps"][1]["name"], "bench")
        self.assertEqual(fp.read_text(encoding="utf-8"), before)

        run_cli(self.home, "intake", "sandbox", "--id", iid, expect=2)
        self.assertEqual(fp.read_text(encoding="utf-8"), before)

    def test_sandbox_recursion_guard(self):
        iid = self._candidate("IN-rec")
        proc = run_cli(self.home, "intake", "sandbox", "--id", iid, "--approve-commands", "--approved-by", "user",
                       expect=2, extra_env={"AUDITKIT_INTAKE_SANDBOX": "1"})
        self.assertIn("嵌套", proc.stderr)

    def test_review_identity_and_common_fields_enforced(self):
        iid = self._candidate("IN-id")
        simulate_sandbox_pass(self.home, iid)
        # reviewer 归一化后等于 author（括号备注被剥离）
        submit_review(self.home, iid, review_payload("pass", reviewer="Author-Agent（主代理）", author="author-agent"), expect=2)
        bad_ctx = review_payload("pass")
        bad_ctx["reviewer_context"] = ""
        submit_review(self.home, iid, bad_ctx, expect=2)
        bad_scope = review_payload("pass")
        bad_scope["scope"] = []
        submit_review(self.home, iid, bad_scope, expect=2)
        rec = json.loads((self.home / "learning" / "intake" / f"{iid}.json").read_text(encoding="utf-8"))
        self.assertEqual(rec["reviews"], [])
        self.assertEqual(rec["status"], "candidate")

    def test_review_reject_requires_findings_and_marks_rejected(self):
        iid = self._candidate("IN-rj")
        no_ff = review_payload("reject")
        no_ff["findings_found"] = []
        submit_review(self.home, iid, no_ff, expect=2)

        out = submit_review(self.home, iid, review_payload("reject"))
        self.assertEqual(out["status"], "rejected")
        self.assertEqual(out["verdict"], "reject")
        self.assertTrue((self.home / "learning" / "intake" / "reviews.jsonl").is_file())
        # 终态后不能再合并或复核
        run_json(self.home, "intake", "merge", "--id", iid, expect=1)
        submit_review(self.home, iid, review_payload("pass"), expect=2)

    def test_review_pass_requires_sandbox_and_rejects_tampered_items(self):
        iid = self._candidate("IN-hash")
        submit_review(self.home, iid, review_payload("pass"), expect=2)  # 未过沙盒不能 pass
        simulate_sandbox_pass(self.home, iid)
        fp = self.home / "learning" / "intake" / f"{iid}.json"
        rec = json.loads(fp.read_text(encoding="utf-8"))
        rec["items"][0]["plain"] = "沙盒后被偷偷改掉的说明"
        fp.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = run_cli(self.home, "intake", "review", "--id", iid, "--entry", self._write_json("tamper.json", review_payload("pass")), expect=2)
        self.assertIn("candidate_hash", proc.stderr)

    def _write_json(self, name: str, doc: dict) -> str:
        p = self.home / "inbox" / name
        write(p, json.dumps(doc, ensure_ascii=False, indent=2))
        return str(p)

    def test_merge_blocks_without_gates_and_catches_forged_review(self):
        g_before = sha(self.home / "learning" / "glossary.jsonl")
        iid1 = self._candidate("IN-m1")
        out1 = run_json(self.home, "intake", "merge", "--id", iid1, expect=1)
        self.assertTrue(out1["blockers"])

        iid2 = self._candidate("IN-m2", en="Circuit Breaker Secondary Case")
        simulate_sandbox_pass(self.home, iid2)
        out2 = run_json(self.home, "intake", "merge", "--id", iid2, expect=1)
        self.assertTrue(any("独立复核" in b for b in out2["blockers"]))

        # 手写伪造复核记录（reviewer == author）到 JSON 中，merge 仍须拒绝
        fp = self.home / "learning" / "intake" / f"{iid2}.json"
        rec = json.loads(fp.read_text(encoding="utf-8"))
        forged = review_payload("pass", reviewer="author-agent")
        forged["review_id"] = "IR-001"
        forged["candidate_hash"] = candidate_hash(rec["items"])
        rec["reviews"] = [forged]
        fp.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        out3 = run_json(self.home, "intake", "merge", "--id", iid2, expect=1)
        self.assertTrue(any("作者" in b for b in out3["blockers"]))
        self.assertEqual(sha(self.home / "learning" / "glossary.jsonl"), g_before)


class IntakeMergeAndRollbackTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp, with_self_audit=True)

    def tearDown(self):
        self._tmp.cleanup()

    def test_multi_target_merge_then_rollback_restores_exact_snapshot(self):
        tracked = [self.home / "learning" / "glossary.jsonl", self.home / "learning" / "lessons.jsonl",
                   self.home / "rubric" / "rubric.v1.json", self.home / "audits" / "ai-audit" / "scores.json",
                   self.home / "audits" / "ai-audit" / "baseline.json"]
        before = {p: sha(p) for p in tracked}

        ri = rubric_item(rid="rel-cb-intake-demo", trigger=["has_rag"])
        ri["dimension"] = rubric_dim_for_test(self.home)
        iid = "IN-merge-ok"
        ingest(self.home, ingest_payload([cb_item(), lesson_item(), ri]), intake_id=iid)
        simulate_sandbox_pass(self.home, iid)
        rv = submit_review(self.home, iid, review_payload("pass"))
        self.assertEqual(rv["status"], "candidate")

        m = run_json(self.home, "intake", "merge", "--id", iid)
        self.assertEqual(m["status"], "merged")
        self.assertTrue(m["post_merge_verify"]["ok"])

        g = [json.loads(l) for l in (self.home / "learning" / "glossary.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        added_g = [x for x in g if x.get("en") == "Circuit Breaker"]
        self.assertEqual(len(added_g), 1)
        self.assertEqual(added_g[0]["status"], "common_practice")
        self.assertEqual(added_g[0]["intake_id"], iid)

        ls = [json.loads(l) for l in (self.home / "learning" / "lessons.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        added_l = [x for x in ls if x["title"] == "跨进程调用未隔离超时时长导致级联阻塞"]
        self.assertEqual(len(added_l), 1)
        self.assertEqual(added_l[0]["status"], "candidate")  # 经验库强制 candidate

        rub = json.loads((self.home / "rubric" / "rubric.v1.json").read_text(encoding="utf-8"))
        all_r_items = {it["id"]: it for d in rub["dimensions"] for it in d["items"]}
        self.assertIn("rel-cb-intake-demo", all_r_items)
        self.assertIn("circuit_breaker_spec", rub["sources_catalog"])

        ledger_txt = (self.home / "audits" / "ai-audit" / "ledger.jsonl").read_text(encoding="utf-8")
        self.assertIn(iid, ledger_txt)
        self.assertTrue((self.home / "audits" / "ai-audit" / "baseline.json").is_file())
        v = run_json(self.home, "validate", "--slug", "ai-audit")
        self.assertTrue(v["valid"], v)

        # 回滚演练不改文件；--confirm 缺 approved-by 拒绝；确认后逐字节恢复
        dry = run_json(self.home, "intake", "rollback", "--id", iid)
        self.assertTrue(dry["dry_run"])
        self.assertIsNotNone(sha(self.home / "learning" / "glossary.jsonl"))
        self.assertNotEqual(sha(self.home / "learning" / "glossary.jsonl"), before[self.home / "learning" / "glossary.jsonl"])
        run_cli(self.home, "intake", "rollback", "--id", iid, "--confirm", expect=2)

        rb = run_json(self.home, "intake", "rollback", "--id", iid, "--confirm", "--approved-by", "user-demo", "--reason", "测试回滚")
        self.assertEqual(rb["status"], "rolled_back")
        self.assertTrue(rb["snapshot_restored_exact"])
        for p, h in before.items():
            self.assertEqual(sha(p), h, f"回滚后文件未逐字节恢复: {p}")
        v2 = run_json(self.home, "validate", "--slug", "ai-audit")
        self.assertTrue(v2["valid"], v2)

    def test_merge_post_validate_failure_auto_rolls_back(self):
        rub_path = self.home / "rubric" / "rubric.v1.json"
        sc_path = self.home / "audits" / "ai-audit" / "scores.json"
        before_rub, before_sc = sha(rub_path), sha(sc_path)

        # trigger=[]（无条件触发）会进入 scoring 必填集但 scoring.json 尚未包含 → validate 失败 → 自动回滚
        ri = rubric_item(rid="rel-ut-demo", trigger=[])
        ri["dimension"] = rubric_dim_for_test(self.home)
        iid = "IN-merge-autorb"
        ingest(self.home, ingest_payload([ri]), intake_id=iid)
        simulate_sandbox_pass(self.home, iid)
        submit_review(self.home, iid, review_payload("pass"))

        out = run_json(self.home, "intake", "merge", "--id", iid, expect=1)
        self.assertFalse(out["merged"])
        self.assertTrue(out["auto_rolled_back"])
        self.assertEqual(out["status"], "candidate")
        self.assertEqual(sha(rub_path), before_rub)
        self.assertEqual(sha(sc_path), before_sc)
        self.assertTrue(run_json(self.home, "validate", "--slug", "ai-audit")["valid"])

    def test_merge_refuses_duplicate_added_after_review(self):
        iid = "IN-dup-after"
        ingest(self.home, ingest_payload([cb_item("Retry Storm Guard")]), intake_id=iid)
        simulate_sandbox_pass(self.home, iid)
        submit_review(self.home, iid, review_payload("pass"))
        # 模拟复核之后有人手工把同名术语加进了库
        gp = self.home / "learning" / "glossary.jsonl"
        gp.write_text(gp.read_text(encoding="utf-8") + json.dumps({"id": "T999", "en": "retry storm guard", "zh": "重试风暴护栏"}) + "\n", encoding="utf-8")
        out = run_json(self.home, "intake", "merge", "--id", iid, expect=1)
        self.assertFalse(out["merged"])
        self.assertTrue(any("重复" in b for b in out["blockers"]))


class IntakePatrolAndHygieneTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def test_patrol_offline_replay_detects_new_changed_unchanged_without_rule_writes(self):
        rub_before = sha(self.home / "rubric" / "rubric.v1.json")
        g_before = sha(self.home / "learning" / "glossary.jsonl")
        feed = self.home / "inbox" / "feed.json"
        for text, expected_key in (("version one content", "new"), ("version two content", "changed"), ("version two content", "unchanged")):
            write(feed, json.dumps({"ok": True, "items": [{"url": "https://example.org/spec", "title": "Spec", "text": text}]}, ensure_ascii=False))
            out = run_json(self.home, "intake", "patrol", "--from-file", str(feed))
            self.assertEqual(out[expected_key], 1)
            self.assertFalse(out["auto_merge"])
            self.assertFalse(out["rule_modified"])
        self.assertEqual(sha(self.home / "rubric" / "rubric.v1.json"), rub_before)
        self.assertEqual(sha(self.home / "learning" / "glossary.jsonl"), g_before)
        self.assertEqual(run_json(self.home, "intake", "list")["count"], 0)

    def test_patrol_live_web_blocked_when_switch_off_without_consent(self):
        cfg_p = self.home / "config.json"
        cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
        cfg["knowledge_update"]["allow_web_verification"] = False
        cfg_p.write_text(json.dumps(cfg), encoding="utf-8")
        proc = run_cli(self.home, "intake", "patrol", "--url", "https://example.org", expect=2)
        self.assertIn("allow_web_verification=false", proc.stderr)

    def test_intake_modules_stay_under_400_lines(self):
        files = list((HOME / "tools" / "auditlib").glob("intake*.py")) + [HOME / "tools" / "auditlib" / "cli.py"]
        for fp in files:
            lines = len(fp.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(lines, 400, f"{fp.name} 超过 400 行: {lines}")


@pytest.mark.xdist_group(name="intake_real_sandbox")
@pytest.mark.e2e
@unittest.skipIf(IS_IN_SANDBOX, "沙盒内部跳过会嵌套启动沙盒的测试（由环境变量 AUDITKIT_INTAKE_SANDBOX 触发）")
class IntakeRealSandboxEndToEndTests(unittest.TestCase):
    """真实临时副本沙盒测试：跑全量 pytest 与 bench --require-calibrated；不设 mock。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp, with_self_audit=True)

    def tearDown(self):
        self._tmp.cleanup()

    def test_full_happy_path_ingest_sandbox_review_merge(self):
        item = cb_item("Circuit Breaker Pattern")
        iid = "IN-e2e-happy"
        ing = ingest(self.home, ingest_payload([item]), intake_id=iid)
        self.assertEqual(ing["status"], "candidate")

        sb = run_json(self.home, "intake", "sandbox", "--id", iid, "--timeout", "300",
                      "--pytest-workers", "4", "--approve", "user-demo")
        self.assertTrue(sb["sandbox_passed"], json.dumps(sb, ensure_ascii=False)[:1500])
        self.assertTrue(sb["target_unchanged"])
        self.assertTrue(sb["steps"][0]["status"] == "passed" and sb["steps"][1]["status"] == "passed")
        bsum = sb["steps"][1]["summary"]
        self.assertEqual(bsum["cases_passed"], 12)
        if sb.get("bench_mode") == "calibrated_baseline":
            self.assertEqual(bsum["calibrated"], 26)
            self.assertTrue(bsum["calibration_complete"])
        else:
            # 干净公开包无本地 gitignored 校准基线：只跑确定性 bench，绝不伪造 calibrated
            self.assertEqual(bsum["det_passed"], 37)
            self.assertEqual(bsum["calibrated"], 0)

        rv = submit_review(self.home, iid, review_payload("pass", reviewer="independent-readonly-agent"))
        self.assertEqual(rv["verdict"], "pass")
        m = run_json(self.home, "intake", "merge", "--id", iid)
        self.assertEqual(m["status"], "merged")
        self.assertTrue(m["post_merge_verify"]["valid"])
        g_txt = (self.home / "learning" / "glossary.jsonl").read_text(encoding="utf-8")
        self.assertIn("Circuit Breaker Pattern", g_txt)
        # 记录 candidate → 沙盒 → 复核 → 合并完整历史
        rec = run_json(self.home, "intake", "show", "--id", iid)
        events = [h["event"] for h in rec["history"]]
        self.assertIn("ingested", events)
        self.assertIn("sandbox_passed", events)
        self.assertIn("review_pass", events)
        self.assertIn("merged", events)

    def test_sandbox_real_failure_rejects_and_does_not_pollute(self):
        # 自定义词即使在候选里填了 common_practice 与 URL（通过 check 格式校验），
        # 也会在真实临时副本中被现有 pytest 的 bench 案例9 断言拦截 → 沙盒失败 → rejected，且 bench 被短路。
        bad = cb_item("Cross-Agent Continuation Protocol")
        bad["zh"] = "跨 Agent 续接协议（测试自定义词）"
        bad["sources"] = ["https://example.com/internal-custom-spec"]
        iid = "IN-e2e-testfail"
        ing = ingest(self.home, ingest_payload([bad], source={"url": "https://example.com/internal-custom-spec"}), intake_id=iid)
        self.assertEqual(ing["status"], "candidate", ing.get("errors"))

        proc = run_cli(self.home, "intake", "sandbox", "--id", iid, "--timeout", "300",
                       "--pytest-workers", "4", "--approve", "user-demo", expect=1)
        sb = json.loads(proc.stdout)
        self.assertEqual(sb["status"], "rejected")
        self.assertFalse(sb["sandbox_passed"])
        self.assertEqual(sb["reject"]["stage"], "sandbox")
        self.assertEqual(sb["steps"][0]["name"], "pytest")
        self.assertEqual(sb["steps"][0]["status"], "failed")
        # pytest 普通失败为 1；pytest-xdist 在 -x 遇首败中断（xdist.dsession.Interrupted）时按设计返回 2，均为失败非 0
        self.assertIn(sb["steps"][0]["exit_code"], (1, 2), sb["steps"][0].get("stdout_tail"))
        self.assertEqual(sb["steps"][1]["status"], "skipped")
        self.assertTrue(sb["target_unchanged"])
        self.assertTrue(sb["sandbox_deleted"])

        self.assertNotIn("Cross-Agent Continuation Protocol", (self.home / "learning" / "glossary.jsonl").read_text(encoding="utf-8"))
        run_json(self.home, "intake", "merge", "--id", iid, expect=1)


@unittest.skipIf(IS_IN_SANDBOX, "沙盒内部不测试沙盒启动器本身")
class IntakeSandboxShortCircuitUnitTests(unittest.TestCase):
    def test_pytest_failure_short_circuits_bench(self):
        with tempfile.TemporaryDirectory() as td:
            home = make_home(Path(td))
            p = home / "inbox" / "e.json"
            write(p, json.dumps(ingest_payload([cb_item("Short Circuit Demo Term")]), ensure_ascii=False))
            proc = subprocess.run([sys.executable, str(TOOL), "--home", str(home), "intake", "ingest", "--entry", str(p), "--id", "IN-sc"],
                                  capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rec = json.loads((home / "learning" / "intake" / "IN-sc.json").read_text(encoding="utf-8"))

            calls = []

            def fake_run(argv, **kwargs):
                calls.append(argv)
                return subprocess.CompletedProcess(argv, returncode=1, stdout="1 failed, 1 passed\n", stderr="")

            with mock.patch("auditlib.intake_sandbox.subprocess.run", side_effect=fake_run):
                rc = run_sandbox(home, rec, timeout=30, pytest_workers=2, approve_commands=True, approved_by="unit-test")

            self.assertEqual(rc, 1)
            self.assertEqual(len(calls), 1)  # pytest 失败即短路，未调用 bench
            saved = json.loads((home / "learning" / "intake" / "IN-sc.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "rejected")
            self.assertEqual(saved["reject"]["stage"], "sandbox")
            self.assertEqual(saved["sandbox"]["steps"][1]["status"], "skipped")
            self.assertTrue(saved["sandbox"]["target_unchanged"])

    def test_bench_failure_branch_rejects_candidate_and_records_summary(self):
        with tempfile.TemporaryDirectory() as td:
            home = make_home(Path(td))
            p = home / "inbox" / "e.json"
            write(p, json.dumps(ingest_payload([cb_item("Bench Fail Branch Term")]), ensure_ascii=False))
            proc = subprocess.run([sys.executable, str(TOOL), "--home", str(home), "intake", "ingest", "--entry", str(p), "--id", "IN-bf"],
                                  capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rec = json.loads((home / "learning" / "intake" / "IN-bf.json").read_text(encoding="utf-8"))

            def fake_run(argv, **kwargs):
                if "bench" in argv[2]:
                    cwd = Path(kwargs["cwd"])
                    (cwd / "bench_work").mkdir(parents=True, exist_ok=True)
                    (cwd / "bench_work" / "bench-report.json").write_text(json.dumps({
                        "cases_total": 12, "cases_passed": 11,
                        "assertions": {"deterministic": {"total": 37, "passed": 36},
                                       "judgment": {"total": 26, "passed": 26, "calibrated": 26, "calibration_complete": True}},
                    }), encoding="utf-8")
                    return subprocess.CompletedProcess(argv, returncode=1, stdout='{"case_summary": [{"id": "fake-authoritative-term", "passed": false}]}', stderr="")
                return subprocess.CompletedProcess(argv, returncode=0, stdout="145 passed in 20.0s\n", stderr="")

            with mock.patch("auditlib.intake_sandbox.subprocess.run", side_effect=fake_run):
                rc = run_sandbox(home, rec, timeout=30, pytest_workers=2, approve_commands=True, approved_by="unit-test")

            self.assertEqual(rc, 1)
            saved = json.loads((home / "learning" / "intake" / "IN-bf.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "rejected")
            self.assertEqual(saved["reject"]["stage"], "sandbox")
            steps = saved["sandbox"]["steps"]
            self.assertEqual(steps[0]["status"], "passed")
            self.assertEqual(steps[1]["status"], "failed")
            self.assertEqual(steps[1]["summary"]["cases_passed"], 11)
            self.assertEqual(steps[1]["summary"]["calibrated"], 26)
            self.assertIn("bench failed", " ".join(saved["reject"]["reasons"]))


if __name__ == "__main__":
    unittest.main()
