#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""I-1 至 I-12 改进项测试：完整性门禁、严重缺陷封顶、反驳、迭代、防篡改、来源、自审、视图、候选、命令确认、基准。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
TOOL = HOME / "tools" / "auditkit.py"
sys.path.insert(0, str(HOME / "tools"))
import auditkit  # noqa: E402

RUBRIC = json.loads((HOME / "rubric" / "rubric.v1.json").read_text(encoding="utf-8"))
TEMPLATE = (HOME / "templates" / "report.md").read_text(encoding="utf-8")


def make_home(tmp: Path) -> Path:
    home = tmp / "home"
    (home / "rubric").mkdir(parents=True, exist_ok=True)
    shutil.copy(HOME / "rubric" / "rubric.v1.json", home / "rubric" / "rubric.v1.json")
    shutil.copy(HOME / "rubric" / "acceptance.v1.json", home / "rubric" / "acceptance.v1.json")
    (home / "learning").mkdir(exist_ok=True)
    shutil.copy(HOME / "learning" / "glossary.jsonl", home / "learning" / "glossary.jsonl")
    return home


def run_cli(home: Path, *args: str, expect: int | None = 0):
    proc = subprocess.run(
        [sys.executable, str(TOOL), "--home", str(home), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    if expect is not None:
        assert proc.returncode == expect, f"cmd={args} rc={proc.returncode}\nSTDOUT={proc.stdout[:900]}\nSTDERR={proc.stderr[:900]}"
    return proc


def run_json(home: Path, *args: str, expect: int = 0):
    return json.loads(run_cli(home, *args, expect=expect).stdout)


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_simple(tmp: Path, name: str = "simple") -> Path:
    p = tmp / name
    write(p / "README.md", "# 文件整理小工具\n\n把下载目录的文件按扩展名整理到不同文件夹，并输出整理报告。\n")
    write(p / "tidy.py", "import logging\nlogging.basicConfig(level=logging.INFO)\ndef tidy(src, dst):\n    logging.info('tidy %s', src)\n    return dst\nif __name__ == '__main__':\n    tidy('in', 'out')\n")
    for i in range(1, 4):
        write(p / "outputs" / f"report{i}.txt", f"整理完成：第 {i} 份报告\n")
    return p


def valid_scoring(level: int = 3) -> dict:
    dims = {}
    for dim in RUBRIC["dimensions"]:
        dims[dim["id"]] = {"name": dim["name"], "weight": dim["weight"], "items": [
            {"id": it["id"], "title": it["title"], "weight": it["weight"], "state": "scored", "level": level, "evidence": ["E-001"]}
            for it in dim["items"]
        ]}
    tpl = json.loads((HOME / "rubric" / "acceptance.v1.json").read_text(encoding="utf-8"))["templates"][3]  # T-SOFT
    return {
        "project": {"slug": "unit", "composite_preset": "default"},
        "rubric_version": RUBRIC["version"],
        "dimensions": dims,
        "output": {"template": tpl["id"], "sample_coverage": 1.0, "criteria": [
            {"id": c["id"], "name": c["name"], "weight": c["weight"], "state": "scored", "level": level, "evidence": ["E-001"]}
            for c in tpl["criteria"]]},
        "proportionality": {"review": {"overengineering_checked": True, "underengineering_checked": True,
                                       "five_questions_completed": True, "evidence": ["E-001"]}, "oe": [], "ug": []},
    }


def fill_scoring(adir: Path, level: int = 3):
    scoring = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
    for dim in scoring["dimensions"].values():
        for it in dim["items"]:
            it.update({"state": "scored", "level": level, "evidence": ["E-001"]})
    for c in scoring["output"]["criteria"]:
        c.update({"state": "scored", "level": level, "evidence": ["E-001"]})
    scoring["output"]["sample_coverage"] = 1.0
    scoring["proportionality"] = {"review": {"overengineering_checked": True, "underengineering_checked": True,
                                              "five_questions_completed": True, "evidence": ["E-001"]}, "oe": [], "ug": []}
    (adir / "scoring.json").write_text(json.dumps(scoring, ensure_ascii=False, indent=2), encoding="utf-8")
    return scoring


def write_report(adir: Path, scores: dict):
    s = scores["scores"]
    repl = {
        "{{PROJECT_NAME}}": "simple 文件整理工具", "{{DATE}}": "2026-12-18", "{{MODE}}": "AUDIT", "{{SLUG}}": "simple",
        "{{RUBRIC_VERSION}}": "1.0", "{{MODEL_CHANNEL}}": "unit-test", "{{DATA_EGRESS}}": "仅发送剪裁脱敏后的证据片段",
        "{{A}}": f"{s['A']['value']:.1f}", "{{B}}": f"{s['B']['value']:.1f}", "{{C}}": f"{s['C']['value']:.1f}",
        "{{S}}": f"{s['S']['value']:.1f}", "{{A_COVERAGE}}": "100%", "{{B_COVERAGE}}": "100%",
        "{{A_CONFIDENCE}}": "high", "{{B_CONFIDENCE}}": "high", "{{PRESET}}": "light_tool",
        "{{ALERTS}}": "无", "{{TOP_RECOMMENDATIONS}}": "保持现状", "{{UNVERIFIED_SUMMARY}}": "无",
    }
    text = TEMPLATE
    for k, v in repl.items():
        text = text.replace(k, v)
    text = re.sub(r"\{\{[A-Z_]+\}\}", "—", text)
    (adir / "report.md").write_text(text, encoding="utf-8")


class ImprovementsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._rb = tempfile.TemporaryDirectory()
        cls.rb = Path(cls._rb.name)
        cls.rb_home = make_home(cls.rb)

    @classmethod
    def tearDownClass(cls):
        cls._rb.cleanup()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def _prepare_valid(self, slug="simple", level=3):
        p = make_simple(self.tmp)
        run_json(self.home, "scan", "--target", str(p), "--slug", slug)
        run_json(self.home, "flags", "--slug", slug)
        run_json(self.home, "acceptance", "--slug", slug)
        run_json(self.home, "checklist", "--slug", slug)
        adir = self.home / "audits" / slug
        scoring = fill_scoring(adir, level)
        # v1.1 一次审完：12 条项级证据轮转引用（避免单条通用证据被 >8 项共用触发“证据稀释”）
        k = 0
        for dim in scoring["dimensions"].values():
            for it in dim["items"]:
                it["evidence"] = ["E-%03d" % (k % 12 + 1)]
                k += 1
        for c in scoring["output"]["criteria"]:
            c["evidence"] = ["E-%03d" % (k % 12 + 1)]
            k += 1
        (adir / "scoring.json").write_text(json.dumps(scoring, ensure_ascii=False, indent=2), encoding="utf-8")
        evs = []
        for i in range(1, 13):
            evs.append({"id": "E-%03d" % i, "claim": "逻辑有可重复检查结果 #%d" % i, "kind": "test_run",
                        "locator": "tidy.py:%d" % i, "excerpt": "ok", "tier": 2, "status": "confirmed_present",
                        "confidence": "high", "supports": ["overengineering", "underengineering"],
                        "collector": "unit", "created_at": "2026-12-18T10:00:00+08:00"})
        (adir / "evidence.jsonl").write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in evs) + "\n", encoding="utf-8")
        run_json(self.home, "deepchecks", "--slug", slug, "--target", str(p))
        scores = run_json(self.home, "score", "--slug", slug)
        write_report(adir, scores)
        return adir, p, scores

    def _write_findings(self, adir: Path, doc: dict):
        f = self.tmp / "findings_entry.json"
        f.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        return f

    # ---------- I-2 / I-3 / I-8 ----------
    def test_completeness_verdict_grades_and_critical_cap(self):
        adir, _, scores = self._prepare_valid()
        self.assertEqual(scores["completeness"]["status"], "complete")
        self.assertEqual(scores["verdict"]["code"], "pass")
        self.assertEqual(scores["verdict"]["raw_grade"], "B")  # 综合 78.8 → B
        self.assertEqual(scores["verdict"]["effective_grade"], "B")
        self.assertEqual(scores["scores"]["A"]["unchecked_items"], 0)
        self.assertGreater(scores["scores"]["A"]["total_applicable_items"], 0)
        self.assertEqual(scores["scores"]["B"]["unchecked_criteria"], 0)
        self.assertEqual(scores["scores"]["B"]["total_applicable_criteria"], 6)
        self.assertTrue((adir / "self-review.json").exists())
        self.assertTrue(run_json(self.home, "validate", "--slug", "simple")["valid"])

        # 开放 P0 → 综合等级封顶 C，结论 capped，三分数保持独立数值
        finding_entry = {"findings": [{
            "id": "F-001", "title": "核心流程无失败处理导致数据丢失", "priority": "P0", "status": "open",
            "description": "tidy 覆盖写入时无备份且异常被吞掉", "evidence": ["E-001"], "rules": ["arch-boundaries"],
            "business_impact": "用户原始文件可能被覆盖", "recommendation": "写入前先备份并校验",
            "refutation": {"attempts": ["重读代码确认无异常捕获", "搜索备份逻辑未发现"], "conclusion": "maintain"},
        }], "anti_patterns": []}
        fe = self._write_findings(adir, finding_entry)
        out = run_json(self.home, "findings", "--slug", "simple", "--entry", str(fe))
        self.assertEqual(out["summary"]["open_p0"], 1)
        fdoc = json.loads((adir / "findings.json").read_text(encoding="utf-8"))
        self.assertEqual(fdoc["findings"][0]["rule_sources"][0]["item"], "arch-boundaries")
        self.assertIn("启发式", fdoc["findings"][0]["rule_sources"][0]["source_label"])
        s2 = run_json(self.home, "score", "--slug", "simple")
        self.assertEqual(s2["scores"]["A"]["value"], 75.0)
        self.assertEqual(s2["scores"]["B"]["value"], 75.0)
        self.assertEqual(s2["verdict"]["code"], "capped")
        self.assertEqual(s2["verdict"]["raw_grade"], "B")
        self.assertEqual(s2["verdict"]["effective_grade"], "C")
        self.assertEqual(s2["verdict"]["caps"][0]["rule"], "open_critical_defect")
        self.assertEqual(s2["findings_summary"]["open_p0"], ["F-001"])

        # 修复后解除封顶
        finding_entry["findings"][0]["status"] = "fixed"
        fe.write_text(json.dumps(finding_entry, ensure_ascii=False), encoding="utf-8")
        run_json(self.home, "findings", "--slug", "simple", "--entry", str(fe))
        s3 = run_json(self.home, "score", "--slug", "simple")
        self.assertEqual(s3["verdict"]["code"], "pass")
        self.assertEqual(s3["verdict"]["effective_grade"], "B")
        self.assertEqual(s3["verdict"]["caps"], [])

        # 存在未检查项 → 结论不完整，禁止视为完整通过
        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        sc["dimensions"]["requirements"]["items"][0]["state"] = "not_checked"
        sc["dimensions"]["requirements"]["items"][0]["level"] = None
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False), encoding="utf-8")
        s4 = run_json(self.home, "score", "--slug", "simple")
        self.assertEqual(s4["completeness"]["status"], "incomplete")
        self.assertEqual(s4["verdict"]["code"], "incomplete")
        self.assertTrue(any("未检查的工程检查项" in r for r in s4["completeness"]["reasons"]))
        self.assertEqual(s4["scores"]["A"]["unchecked_items"], 1)

    def test_findings_refutation_and_source_rules(self):
        adir, _, _ = self._prepare_valid()
        base = {"id": "F-001", "title": "严重问题", "priority": "P0", "status": "open", "description": "描述",
                "evidence": ["E-001"], "rules": ["arch-boundaries"]}
        good_ref = {"attempts": ["复核代码路径未发现保护逻辑"], "conclusion": "maintain"}

        def run_bad(doc, needle):
            f = self._write_findings(adir, doc)
            proc = run_cli(self.home, "findings", "--slug", "simple", "--entry", str(f), expect=2)
            self.assertIn(needle, proc.stderr)

        run_bad({"findings": [dict(base)]}, "refutation")
        run_bad({"findings": [dict(base, refutation=good_ref, rules=[])]}, "rules")
        run_bad({"findings": [dict(base, refutation=good_ref, rules=["nonexistent-rule"])]}, "不存在的检查项")
        run_bad({"findings": [dict(base, refutation={"attempts": ["复核"], "conclusion": "downgrade"})]}, "downgrade")
        run_bad({"findings": [dict(base, refutation={"attempts": ["复核"], "conclusion": "withdraw"})]}, "withdraw")
        run_bad({"findings": [dict(base, refutation=good_ref, evidence=["E-404"])]}, "不存在的证据")

        # 合法文档：P0 带反驳与来源；P2 可无反驳；anti_patterns 单独记录
        doc = {"findings": [
            dict(base, refutation=good_ref, business_impact="可能导致数据损坏", recommendation="先备份再写入"),
            {"id": "F-002", "title": "命名不一致", "priority": "P2", "status": "open", "description": "低级问题",
             "evidence": ["E-001"], "rules": ["doc-exist"]},
        ], "anti_patterns": [
            {"id": "AP-01", "code": "AP-01", "title": "吞掉异常", "description": "except: pass", "evidence": ["E-001"], "status": "open"}
        ]}
        f = self._write_findings(adir, doc)
        out = run_json(self.home, "findings", "--slug", "simple", "--entry", str(f))
        self.assertEqual(out["summary"]["open_p0"], 1)
        self.assertEqual(out["summary"]["by_priority"]["P2"], 1)
        self.assertEqual(out["anti_patterns"], 1)
        normalized = json.loads((adir / "findings.json").read_text(encoding="utf-8"))
        self.assertEqual(normalized["findings"][1]["refutation"], None)
        self.assertTrue(normalized["findings"][0]["rule_sources"])

    def test_validate_requires_self_review_and_detects_stale(self):
        adir, _, _ = self._prepare_valid()
        res = run_json(self.home, "validate", "--slug", "simple")
        self.assertTrue(res["valid"], msg=res["errors"])
        sr = adir / "self-review.json"
        sr_text = sr.read_text(encoding="utf-8")
        sr.unlink()
        proc = run_cli(self.home, "validate", "--slug", "simple", expect=1)
        self.assertTrue(any("self-review.json" in e for e in json.loads(proc.stdout)["errors"]))
        sr.write_text(sr_text, encoding="utf-8")
        # 修改 scoring 不重算 → 自审表过期 + 复算不一致
        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        sc["dimensions"]["requirements"]["items"][0]["level"] = 4
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False), encoding="utf-8")
        proc = run_cli(self.home, "validate", "--slug", "simple", expect=1)
        errs = json.loads(proc.stdout)["errors"]
        self.assertTrue(any("self-review.json 已过期" in e for e in errs), msg=errs)
        self.assertTrue(any("复算" in e for e in errs), msg=errs)

    # ---------- I-4 评分里的 OE 扣分反驳 ----------
    def test_oe_deduction_requires_maintain_refutation(self):
        sc = valid_scoring(4)
        fq = ["无真实业务问题", "无使用证据", "移除无影响", "有更简单替代", "只增加维护成本"]
        ref = {"attempts": ["复核调用路径未发现使用"], "conclusion": "maintain"}
        sc["proportionality"]["oe"] = [{"id": "OE-1", "severity": "medium", "deduction": 6, "confidence": "high",
                                        "evidence": ["E-001"], "five_questions": fq, "refutation": ref}]
        res = auditkit.compute_scores(sc, RUBRIC)
        self.assertEqual(res["scores"]["C"]["value"], 94.0)
        sc["proportionality"]["oe"][0].pop("refutation")
        with self.assertRaises(auditkit.AuditError):
            auditkit.compute_scores(sc, RUBRIC)

    # ---------- I-5 迭代终止规则 ----------
    def test_iteration_decision_rules(self):
        def rnd(scores, open_p0=0):
            return [{"round": i + 1, "scores": {"S": s}, "open_p0_count": open_p0} for i, s in enumerate(scores)]

        d = auditkit._iteration_decision([])
        self.assertEqual(d["decision"], "continue")
        self.assertEqual(d["rule"], "NO_ROUNDS")
        d = auditkit._iteration_decision(rnd([90, 92, 93]))
        self.assertEqual(d["decision"], "stop_success")
        self.assertEqual(d["rule"], "SUCCESS")
        self.assertTrue(d["stop"])
        # 有开放 P0 时即使 ≥90 也不能成功
        d = auditkit._iteration_decision(rnd([90, 92, 93], open_p0=1))
        self.assertNotEqual(d["rule"], "SUCCESS")
        # 连续 2 轮下降 → 回滚建议
        d = auditkit._iteration_decision(rnd([90, 85, 80]))
        self.assertEqual(d["decision"], "rollback_recommended")
        self.assertEqual(d["rule"], "ROLLBACK")
        self.assertIn("回滚", d["message"])
        # 连续 3 次变化 ≤ ±2 → 平台期
        d = auditkit._iteration_decision(rnd([80, 81, 80.5, 81]))
        self.assertEqual(d["rule"], "STABILITY")
        self.assertEqual(d["decision"], "stop_stability")
        # 最多 5 轮
        d = auditkit._iteration_decision(rnd([50, 60, 70, 80, 85]))
        self.assertEqual(d["rule"], "MAX_ROUNDS")
        self.assertEqual(d["decision"], "stop_max_rounds")
        # 未达终止条件 → 继续
        d = auditkit._iteration_decision(rnd([50, 60, 70]))
        self.assertEqual(d["decision"], "continue")
        # 最新无综合分
        d = auditkit._iteration_decision([{"scores": {"S": None}}])
        self.assertEqual(d["rule"], "NO_COMPOSITE")
        # 显式 override 覆盖停止规则并记录
        ov = {"by": "Jin", "reason": "再验证一轮", "at": "2026-12-18T10:00:00+08:00"}
        d = auditkit._iteration_decision(rnd([50, 60, 70, 80, 85]), override=ov)
        self.assertEqual(d["decision"], "continue_override")
        self.assertEqual(d["base_decision"], "stop_max_rounds")
        self.assertEqual(d["rule"], "MAX_ROUNDS")
        self.assertFalse(d["stop"])
        self.assertEqual(d["override"]["by"], "Jin")

    def test_iterate_cli_and_override_validation(self):
        adir = self.home / "audits" / "iterdemo"
        rounds = [{"round": i + 1, "scores": {"S": s}, "open_p0_count": 0} for i, s in enumerate([50, 60, 70, 80, 85])]
        (adir).mkdir(parents=True)
        (adir / "rounds.jsonl").write_text("\n".join(json.dumps(r) for r in rounds) + "\n", encoding="utf-8")
        out = run_json(self.home, "iterate", "--slug", "iterdemo")
        self.assertEqual(out["decision"], "stop_max_rounds")
        self.assertEqual(out["rule"], "MAX_ROUNDS")
        proc = run_cli(self.home, "iterate", "--slug", "iterdemo", "--override", "--by", "Jin", expect=2)
        self.assertIn("--reason", proc.stderr)
        out2 = run_json(self.home, "iterate", "--slug", "iterdemo", "--override", "--by", "Jin", "--reason", "继续排查根因")
        self.assertEqual(out2["decision"], "continue_override")
        self.assertTrue((adir / "iteration-decision.json").exists())
        self.assertEqual(len((adir / "iterations.jsonl").read_text(encoding="utf-8").strip().splitlines()), 2)

    # ---------- I-6 仪器哈希链 ----------
    def test_round_records_instrument_and_rubric_hash_comparability(self):
        adir, _, _ = self._prepare_valid()
        r1 = run_json(self.home, "round", "--slug", "simple", "--save", "--note", "r1")
        rec1 = r1["saved"]
        self.assertEqual(len(rec1["rubric_hash"]), 64)
        self.assertEqual(rec1["verdict_code"], "pass")
        self.assertEqual(rec1["effective_grade"], "B")
        self.assertEqual(rec1["plan_hash"], None)
        # 修改 rubric（不改权重/检查项，仅改来源说明）→ 版本号不变但哈希变化
        rp = self.home / "rubric" / "rubric.v1.json"
        rub = json.loads(rp.read_text(encoding="utf-8"))
        rub["sources_catalog"]["baseline"]["label"] += "（本地修订）"
        rp.write_text(json.dumps(rub, ensure_ascii=False, indent=2), encoding="utf-8")
        run_json(self.home, "score", "--slug", "simple")
        run_json(self.home, "round", "--slug", "simple", "--save", "--note", "r2")
        cmp = run_json(self.home, "round", "--slug", "simple", "--compare", "1", "2")
        self.assertFalse(cmp["comparable"])
        self.assertIn("rubric_hash", [r["field"] for r in cmp["reasons"]])
        trend = run_json(self.home, "round", "--slug", "simple", "--trend")
        self.assertEqual(trend["trend"][0]["verdict_code"], "pass")
        self.assertIn("effective_grade", trend["trend"][1])

    # ---------- I-12 + I-6 verify 命令确认与仪器变更 ----------
    def test_verify_command_approval_and_instrument_change(self):
        p = make_simple(self.tmp)
        run_json(self.home, "scan", "--target", str(p), "--slug", "simple")
        run_json(self.home, "flags", "--slug", "simple")
        run_json(self.home, "baseline", "--slug", "simple", "--target", str(p))
        run_json(self.home, "acceptance", "--slug", "simple")
        steps = self.tmp / "steps.json"
        steps.write_text(json.dumps({"steps": [{"name": "ok", "kind": "test", "cmd": [sys.executable, "-c", "print('hi')"]}]}), encoding="utf-8")

        # 未确认命令 → 拒绝执行
        proc = run_cli(self.home, "verify", "--slug", "simple", "--steps", str(steps), "--label", "before", expect=2)
        self.assertIn("确认", proc.stderr)
        # 只展示确切命令，不执行
        preview = run_json(self.home, "verify", "--slug", "simple", "--steps", str(steps), "--print-commands")
        self.assertTrue(preview["approval_required"])
        self.assertEqual(preview["steps"][0]["cmd"][0], sys.executable)
        self.assertFalse((self.home / "audits" / "simple" / "verification").exists())
        # 确认后执行并记录确认人与模型通道
        run_json(self.home, "verify", "--slug", "simple", "--steps", str(steps), "--label", "before",
                 "--approve-commands", "--approved-by", "Jin", "--model-channel", "unit-test")
        rep = json.loads((self.home / "audits" / "simple" / "verification-report.json").read_text(encoding="utf-8"))
        self.assertTrue(rep["run"]["passed"])
        self.assertEqual(rep["command_approval"]["approved_by"], "Jin")
        self.assertEqual(rep["model_channel"], "unit-test")
        self.assertIn("acceptance_hash", rep["instrument"])
        # 修改 rubric 后以 after 对比 → 拒绝，除非显式 --accept-instrument-change
        rp = self.home / "rubric" / "rubric.v1.json"
        rub = json.loads(rp.read_text(encoding="utf-8"))
        rub["sources_catalog"]["baseline"]["label"] += "（变更）"
        rp.write_text(json.dumps(rub, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = run_cli(self.home, "verify", "--slug", "simple", "--steps", str(steps), "--label", "after",
                       "--approve-commands", "--approved-by", "Jin", expect=2)
        self.assertIn("rubric_hash", proc.stderr)
        run_json(self.home, "verify", "--slug", "simple", "--steps", str(steps), "--label", "after",
                 "--approve-commands", "--approved-by", "Jin", "--accept-instrument-change")
        rep2 = json.loads((self.home / "audits" / "simple" / "verification-report.json").read_text(encoding="utf-8"))
        self.assertEqual(rep2["instrument_changes"][0]["field"], "rubric_hash")
        self.assertTrue(rep2["verified"])

    # ---------- I-7 / I-9 规则来源、置信度+未评估数量、Agent 新检查项 ----------
    def test_rubric_sources_and_new_agent_items(self):
        for dim in RUBRIC["dimensions"]:
            for it in dim["items"]:
                self.assertIn("source", it, msg=it["id"])
                self.assertIn(it["source"], RUBRIC["sources_catalog"], msg=it["id"])
        ids = {it["id"] for dim in RUBRIC["dimensions"] for it in dim["items"]}
        for nid in ("arch-context-budget", "rel-tool-recovery", "data-crash-recovery"):
            self.assertIn(nid, ids)
        p = self.tmp / "agentproj"
        write(p / "README.md", "# Agent 项目\n")
        write(p / "requirements.txt", "openai\ncrewai\n")
        write(p / "crew.py", "import openai\nclass WorkerAgent:\n    tools = []\n    def run(self):\n        return tool_calls\n\ndef multi_agent_handoff():\n    return 'handoff'\n")
        run_json(self.home, "scan", "--target", str(p), "--slug", "agentproj")
        run_json(self.home, "flags", "--slug", "agentproj")
        run_json(self.home, "checklist", "--slug", "agentproj")
        sc = json.loads((self.home / "audits" / "agentproj" / "scoring.json").read_text(encoding="utf-8"))
        all_ids = {it["id"] for dim in sc["dimensions"].values() for it in dim["items"]}
        self.assertIn("arch-context-budget", all_ids)
        self.assertIn("rel-tool-recovery", all_ids)
        self.assertIn("data-crash-recovery", all_ids)

    # ---------- I-10 分层视图 ----------
    def test_report_views(self):
        adir, _, _ = self._prepare_valid()
        out = run_json(self.home, "report-views", "--slug", "simple")
        self.assertEqual(len(out["views"]), 2)
        ex = (adir / "views" / "executive-summary.md").read_text(encoding="utf-8")
        tech = (adir / "views" / "tech-lead.md").read_text(encoding="utf-8")
        self.assertIn("业务负责人摘要", ex)
        self.assertIn("完整审计通过", ex)
        self.assertIn("可以保持不变的部分", ex)
        self.assertIn("技术负责人视图", tech)
        self.assertIn("维度得分", tech)
        self.assertIn("证据、完整性与适配性", tech)
        self.assertIn("修改与验证状态", tech)

    # ---------- I-11 过度工程化确定性候选 ----------
    def test_checks_overengineering_candidates(self):
        p = self.tmp / "cand"
        write(p / "requirements.txt", "requests>=2.31\npyyaml\n")
        write(p / "app.py", "def main():\n    return 1\n\nif __name__ == '__main__':\n    main()\n")
        write(p / "big.py", "VALUE = 0\n" + "X = 1\n" * 405)
        body = "def a():\n    x = 1\n    y = 2\n    z = x + y\n    return z\n"
        write(p / "dup1.py", body)
        write(p / "dup2.py", body.replace("def a():", "def b():"))
        out = run_json(self.home, "checks", "--target", str(p))
        kinds = {c["kind"] for c in out["overengineering_candidates"]}
        self.assertIn("unused_dependency", kinds)
        self.assertIn("oversized_module", kinds)
        self.assertIn("duplicate_function_body", kinds)
        self.assertTrue(any(c["kind"] == "unused_dependency" and c["name"] == "requests" for c in out["overengineering_candidates"]))
        self.assertIn("不直接构成扣分", out["candidate_note"])

    # ---------- I-1 基准夹具库 ----------
    # ---------- I-5 × verify：回归优先于持续失败 ----------
    def test_iteration_prioritizes_verification_regression_and_failure(self):
        def rnd(scores, open_p0=0):
            return [{"round": i + 1, "scores": {"S": s}, "open_p0_count": open_p0} for i, s in enumerate(scores)]

        ok_rounds = rnd([90, 92, 93])
        # 最近验证出现回归：即使分数达标且稳定，也不得判定成功；规则 REGRESSION 优先
        v_reg = {"status": "regression", "regression": True, "regressions": ["unit"], "passed": False, "label": "after"}
        d = auditkit._iteration_decision(ok_rounds, verification=v_reg)
        self.assertEqual(d["decision"], "rollback_recommended")
        self.assertEqual(d["rule"], "REGRESSION")
        self.assertTrue(d["stop"])
        self.assertTrue(d["verification"]["regression"])
        self.assertIn("回归优先", d["message"])
        self.assertIn("unit", d["message"])
        # 有回归时用户显式 override 才能继续，并记录 base_decision
        ov = {"by": "Jin", "reason": "先保留现场再修复", "at": "2026-12-18T10:00:00+08:00"}
        d_ov = auditkit._iteration_decision(ok_rounds, verification=v_reg, override=ov)
        self.assertEqual(d_ov["decision"], "continue_override")
        self.assertEqual(d_ov["base_decision"], "rollback_recommended")
        self.assertEqual(d_ov["rule"], "REGRESSION")
        # 验证持续失败（无回归）：分数达标也不能算成功
        v_fail = {"status": "failed", "regression": False, "regressions": [], "passed": False, "label": "after"}
        d_fail = auditkit._iteration_decision(ok_rounds, verification=v_fail)
        self.assertNotEqual(d_fail["rule"], "SUCCESS")
        self.assertEqual(d_fail["decision"], "continue")
        self.assertIn("未通过", d_fail["message"])
        # 验证通过时才允许 SUCCESS
        v_pass = {"status": "passed", "regression": False, "regressions": [], "passed": True, "label": "after"}
        d_pass = auditkit._iteration_decision(ok_rounds, verification=v_pass)
        self.assertEqual(d_pass["rule"], "SUCCESS")
        self.assertEqual(d_pass["decision"], "stop_success")
        # 回归优先于 ROLLBACK/STABILITY/MAX_ROUNDS：5 轮平台期 + 回归 → REGRESSION
        d_reg_max = auditkit._iteration_decision(rnd([80, 81, 80.5, 81, 81.5]), verification=v_reg)
        self.assertEqual(d_reg_max["rule"], "REGRESSION")

    def test_iterate_cli_reads_verification_report(self):
        adir = self.home / "audits" / "iterver"
        adir.mkdir(parents=True)
        rounds = [{"round": i + 1, "scores": {"S": s}, "open_p0_count": 0} for i, s in enumerate([90, 92, 93])]
        (adir / "rounds.jsonl").write_text("\n".join(json.dumps(r) for r in rounds) + "\n", encoding="utf-8")
        reg_report = {"run": {"label": "after", "passed": False, "steps": [{"name": "unit", "status": "failed"}]},
                      "comparison": {"regression": True, "regressions": ["unit"], "before_passed": True, "after_passed": False},
                      "verified": False}
        (adir / "verification-report.json").write_text(json.dumps(reg_report, ensure_ascii=False), encoding="utf-8")
        out = run_json(self.home, "iterate", "--slug", "iterver")
        self.assertEqual(out["rule"], "REGRESSION")
        self.assertEqual(out["decision"], "rollback_recommended")
        self.assertEqual(out["verification"]["regressions"], ["unit"])
        # 修复回归并验证通过后，才允许判定成功
        pass_report = {"run": {"label": "after", "passed": True, "steps": [{"name": "unit", "status": "passed"}]},
                       "comparison": {"regression": False, "regressions": [], "before_passed": True, "after_passed": True},
                       "verified": True}
        (adir / "verification-report.json").write_text(json.dumps(pass_report, ensure_ascii=False), encoding="utf-8")
        out2 = run_json(self.home, "iterate", "--slug", "iterver")
        self.assertEqual(out2["rule"], "SUCCESS")
        self.assertEqual(out2["decision"], "stop_success")
        self.assertEqual(out2["verification"]["status"], "passed")

    # ---------- I-6 verify：steps_hash 与 plan_hash 变更检测 ----------
    def test_verify_detects_verification_script_and_plan_change(self):
        p = make_simple(self.tmp)
        run_json(self.home, "scan", "--target", str(p), "--slug", "simple")
        run_json(self.home, "flags", "--slug", "simple")
        run_json(self.home, "baseline", "--slug", "simple", "--target", str(p))
        run_json(self.home, "acceptance", "--slug", "simple")
        # 先建立计划，使 plan_hash 进入仪器快照
        plan_entry = self.tmp / "plan_entry.json"
        plan_entry.write_text(json.dumps({"tasks": [{"id": "T1", "priority": "P1", "title": "补日志", "files": ["tidy.py"]}]}, ensure_ascii=False), encoding="utf-8")
        run_json(self.home, "plan", "--slug", "simple", "--entry", str(plan_entry))
        steps = self.tmp / "steps.json"
        steps.write_text(json.dumps({"steps": [{"name": "ok", "kind": "test", "cmd": [sys.executable, "-c", "print('A')"]}]}), encoding="utf-8")
        run_json(self.home, "verify", "--slug", "simple", "--steps", str(steps), "--label", "before",
                 "--approve-commands", "--approved-by", "Jin")
        before_doc = json.loads((self.home / "audits" / "simple" / "verification" / "latest-before.json").read_text(encoding="utf-8"))
        self.assertEqual(len(before_doc["instrument"]["steps_hash"]), 64)
        self.assertEqual(len(before_doc["instrument"]["plan_hash"]), 64)

        # 替换验证命令（steps.json 内容变化）→ after 必须拒绝而不是给出 verified=true
        steps.write_text(json.dumps({"steps": [{"name": "ok", "kind": "test", "cmd": [sys.executable, "-c", "print('B')"]}]}), encoding="utf-8")
        proc = run_cli(self.home, "verify", "--slug", "simple", "--steps", str(steps), "--label", "after",
                       "--approve-commands", "--approved-by", "Jin", expect=2)
        self.assertIn("steps_hash", proc.stderr)
        self.assertIn("--accept-instrument-change", proc.stderr)
        self.assertFalse((self.home / "audits" / "simple" / "verification" / "latest-after.json").exists())
        # 用户显式确认新脚本后才执行，并记录 steps_hash 变化
        run_json(self.home, "verify", "--slug", "simple", "--steps", str(steps), "--label", "after",
                 "--approve-commands", "--approved-by", "Jin", "--accept-instrument-change")
        rep = json.loads((self.home / "audits" / "simple" / "verification-report.json").read_text(encoding="utf-8"))
        self.assertEqual([c["field"] for c in rep["instrument_changes"]], ["steps_hash"])
        self.assertTrue(rep["verified"])

        # plan.json 内容变化同样触发拒绝
        pp = self.home / "audits" / "simple" / "plan.json"
        plan = json.loads(pp.read_text(encoding="utf-8"))
        plan["note"] = "计划变更"
        pp.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = run_cli(self.home, "verify", "--slug", "simple", "--steps", str(steps), "--label", "p2",
                       "--approve-commands", "--approved-by", "Jin", "--compare", str(self.home / "audits" / "simple" / "verification" / "latest-after.json"), expect=2)
        self.assertIn("plan_hash", proc.stderr)
        run_json(self.home, "verify", "--slug", "simple", "--steps", str(steps), "--label", "p2", "--approve-commands",
                 "--approved-by", "Jin", "--compare", str(self.home / "audits" / "simple" / "verification" / "latest-after.json"),
                 "--accept-instrument-change")
        rep2 = json.loads((self.home / "audits" / "simple" / "verification-report.json").read_text(encoding="utf-8"))
        self.assertEqual([c["field"] for c in rep2["instrument_changes"]], ["plan_hash"])

    def test_validate_c_evidence_binding(self):
        adir, _, _ = self._prepare_valid()
        ev_path = adir / "evidence.jsonl"
        ev = json.loads(ev_path.read_text(encoding="utf-8").splitlines()[0])
        ev["supports"] = ["underengineering"]
        ev_path.write_text(json.dumps(ev, ensure_ascii=False) + "\n", encoding="utf-8")
        run_json(self.home, "score", "--slug", "simple")
        res = json.loads(run_cli(self.home, "validate", "--slug", "simple", expect=1).stdout)
        joined = " | ".join(res["errors"])
        self.assertIn("缺少已确认且 supports 包含 overengineering", joined)

    def test_bench_harness_runs_all_fixtures(self):
        lst = run_json(self.home, "bench", "--list")
        self.assertEqual(lst["count"], 12)
        work = self.tmp / "benchwork"
        proc = run_cli(self.home, "bench", "--run", str(work), expect=0)
        rep = json.loads(proc.stdout)
        self.assertEqual(rep["cases_total"], 12)
        self.assertEqual(rep["cases_passed"], 12)
        det = rep["assertions"]["deterministic"]
        self.assertGreater(det["total"], 20)
        self.assertEqual(det["passed"], det["total"])
        self.assertEqual(det["pass_rate"], 1.0)
        j = rep["assertions"]["judgment"]
        self.assertEqual(j["failed"], 0)
        self.assertEqual(j["evaluated"], 0)
        self.assertEqual(j["passed"], 0)
        self.assertEqual(j["pending"], j["total"])
        self.assertTrue((work / "bench-report.json").exists())
        failed = [c for c in json.loads(proc.stdout)["case_summary"] if not c["passed"]]
        self.assertEqual(failed, [])
        # 提供一份报告产物后，对应判断断言被评估为通过（展示 pending → evaluated 机制）
        state_audit = work / ".bench-home" / "audits" / "bench-fake-term"
        state_audit.mkdir(parents=True, exist_ok=True)
        (state_audit / "report.md").write_text("# 报告\n\nCross-Agent Continuation Protocol 属于项目自定义术语，非行业标准。\n", encoding="utf-8")
        rep2 = json.loads(run_cli(self.home, "bench", "--run", str(work), "--only", "fake-authoritative-term", expect=0).stdout)
        self.assertEqual(rep2["assertions"]["judgment"]["passed"], 1)
        self.assertEqual(rep2["assertions"]["judgment"]["pending"], 0)


if __name__ == "__main__":
    unittest.main()
