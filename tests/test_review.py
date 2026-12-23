#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立复核机制测试：复核记录校验、复核发现回流 findings、validate 关单门槛与历史档案兼容。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
TOOL = HOME / "tools" / "auditkit.py"
sys.path.insert(0, str(HOME / "tools"))
import auditkit  # noqa: E402

RUBRIC = json.loads((HOME / "rubric" / "rubric.v1.json").read_text(encoding="utf-8"))
TEMPLATE = (HOME / "templates" / "report.md").read_text(encoding="utf-8")
ACCEPTANCE = json.loads((HOME / "rubric" / "acceptance.v1.json").read_text(encoding="utf-8"))


def make_home(tmp: Path) -> Path:
    home = tmp / "home"
    (home / "rubric").mkdir(parents=True, exist_ok=True)
    shutil.copy(HOME / "rubric" / "rubric.v1.json", home / "rubric" / "rubric.v1.json")
    shutil.copy(HOME / "rubric" / "acceptance.v1.json", home / "rubric" / "acceptance.v1.json")
    (home / "learning").mkdir(exist_ok=True)
    shutil.copy(HOME / "learning" / "glossary.jsonl", home / "learning" / "glossary.jsonl")
    return home


def run_cli(home: Path, *args: str, expect: int | None = 0):
    from _cli_runner import run_cli_fast
    return run_cli_fast(home, *args, expect=expect)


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


class ReviewTests(unittest.TestCase):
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
        from _eval_fixture import bind_manual_b
        bind_manual_b(adir)
        scores = run_json(self.home, "score", "--slug", slug)
        write_report(adir, scores)
        return adir, p, scores

    def _entry(self, name: str, doc: dict) -> Path:
        f = self.tmp / name
        f.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        return f

    def _base_finding(self, **overrides) -> dict:
        f = {"id": "F-001", "title": "余额刷新失败后状态未回退", "priority": "P2", "status": "open",
             "description": "刷新失败时实际积分停在旧值", "evidence": ["E-001"], "rules": ["doc-exist"]}
        f.update(overrides)
        return f

    def _base_review(self, **overrides) -> dict:
        r = {"author": "worker（实现子代理）", "reviewer": "verifier（独立只读复核子代理）",
             "reviewer_context": "独立只读子代理，未继承作者结论", "scope": ["tidy.py"],
             "independence_level": "same_model_independent_context",
             "verdict": "pass", "notes": "逐段读完 diff 并跑了离线测试", "evidence": ["E-001"]}
        r.update(overrides)
        return r

    def _save_findings(self, adir: Path, findings: list) -> None:
        f = self._entry("findings-entry.json", {"findings": findings, "anti_patterns": []})
        run_json(self.home, "findings", "--slug", "simple", "--entry", str(f))

    def test_review_record_rejects_self_review_and_missing_fields(self):
        adir, _, _ = self._prepare_valid()
        # 评审人写成作者本人（带说明后缀也识别为同一人）→ 拒绝
        bad = self._entry("r-bad1.json", self._base_review(reviewer="worker（另一个说明）"))
        proc = run_cli(self.home, "review", "--slug", "simple", "--entry", str(bad), expect=2)
        self.assertIn("评审人不能是作者本人", proc.stderr)
        # 缺 reviewer_context
        bad = self._entry("r-bad2.json", self._base_review(reviewer_context=""))
        proc = run_cli(self.home, "review", "--slug", "simple", "--entry", str(bad), expect=2)
        self.assertIn("reviewer_context", proc.stderr)
        # 缺 scope
        bad = self._entry("r-bad3.json", self._base_review(scope=[]))
        proc = run_cli(self.home, "review", "--slug", "simple", "--entry", str(bad), expect=2)
        self.assertIn("scope", proc.stderr)
        # 缺 evidence
        bad = self._entry("r-bad4.json", self._base_review(evidence=[]))
        proc = run_cli(self.home, "review", "--slug", "simple", "--entry", str(bad), expect=2)
        self.assertIn("evidence", proc.stderr)
        # 打回修改却不列复核发现
        bad = self._entry("r-bad5.json", self._base_review(verdict="打回修改"))
        proc = run_cli(self.home, "review", "--slug", "simple", "--entry", str(bad), expect=2)
        self.assertIn("findings_found", proc.stderr)
        # 打回修改同时 verified_findings → 拒绝
        bad = self._entry("r-bad6.json", self._base_review(verdict="reject", findings_found=[self._base_finding()],
                                                           verified_findings=["F-001"]))
        proc = run_cli(self.home, "review", "--slug", "simple", "--entry", str(bad), expect=2)
        self.assertIn("不能确认", proc.stderr)
        # 正常通过初评能落盘
        ok = self._entry("r-ok.json", self._base_review())
        out = run_json(self.home, "review", "--slug", "simple", "--entry", str(ok))
        self.assertEqual(out["review_id"], "R-001")
        self.assertEqual(out["verdict"], "pass")
        self.assertTrue((adir / "reviews.jsonl").exists())
        self.assertTrue((adir / "reviews" / "R-001.json").exists())
        self.assertTrue(run_json(self.home, "validate", "--slug", "simple")["valid"])

    def test_review_findings_backflow_reopen_and_close_gate(self):
        adir, _, _ = self._prepare_valid()
        self._save_findings(adir, [self._base_finding()])
        # 复核通过并确认 F-001 已修复 → fixed + closed_by_review
        r1 = self._entry("r1.json", self._base_review(verified_findings=["F-001"]))
        out1 = run_json(self.home, "review", "--slug", "simple", "--entry", str(r1))
        self.assertEqual(out1["verified_findings"], ["F-001"])
        fdoc = json.loads((adir / "findings.json").read_text(encoding="utf-8"))
        f1 = fdoc["findings"][0]
        self.assertEqual(f1["status"], "fixed")
        self.assertEqual(f1["closed_by_review"], "R-001")
        self.assertEqual(f1["verified_by"], "verifier（独立只读复核子代理）")
        v = run_json(self.home, "validate", "--slug", "simple")
        self.assertTrue(v["valid"], msg=v["errors"])

        # 复评打回：重开 F-001 + 新增复核发现（自动编号 F-002），全部回流 findings.json
        r2 = self._entry("r2.json", self._base_review(
            verdict="reject", notes="复核发现刷新失败路径仍会每候选重查并混用估算口径",
            findings_found=["F-001", self._base_finding(id=None, title="余额刷新失败后每候选仍重查",
                                                         description="stale 状态下每次都重新查余额", rules=["doc-exist"])],
            verified_findings=[],
        ))
        # id=None 会序列化成 null；去掉 id 键让工具自动编号
        r2doc = json.loads(r2.read_text(encoding="utf-8"))
        r2doc["findings_found"][1].pop("id", None)
        r2.write_text(json.dumps(r2doc, ensure_ascii=False), encoding="utf-8")
        out2 = run_json(self.home, "review", "--slug", "simple", "--entry", str(r2))
        self.assertEqual(out2["verdict"], "reject")
        self.assertEqual(out2["reopened_finding_ids"], ["F-001"])
        self.assertEqual(out2["new_finding_ids"], ["F-002"])
        fdoc = json.loads((adir / "findings.json").read_text(encoding="utf-8"))
        by_id = {f["id"]: f for f in fdoc["findings"]}
        self.assertEqual(by_id["F-001"]["status"], "open")
        self.assertIsNone(by_id["F-001"]["closed_by_review"])
        self.assertEqual(by_id["F-001"]["reopen_history"][0]["review_id"], "R-002")
        self.assertEqual(by_id["F-002"]["status"], "open")
        self.assertEqual(by_id["F-002"]["found_by_review"], "R-002")
        self.assertEqual(fdoc["review_gate"], "v1")
        v2 = run_json(self.home, "validate", "--slug", "simple")
        self.assertTrue(v2["valid"], msg=v2["errors"])

        # 复评通过：确认 R-002 与两条 finding 关闭
        r3 = self._entry("r3.json", self._base_review(
            reviewer="verifier2（另一位独立评审人）", stage="re-review", re_review_of="R-002",
            verified_findings=["F-001", "F-002"], notes="初评打回项已修复并补了回归测试",
        ))
        out3 = run_json(self.home, "review", "--slug", "simple", "--entry", str(r3))
        self.assertEqual(out3["verdict"], "pass")
        fdoc = json.loads((adir / "findings.json").read_text(encoding="utf-8"))
        for f in fdoc["findings"]:
            self.assertEqual(f["status"], "fixed")
            self.assertEqual(f["closed_by_review"], "R-003")
        v3 = run_json(self.home, "validate", "--slug", "simple")
        self.assertTrue(v3["valid"], msg=v3["errors"])

        listed = run_json(self.home, "review", "--slug", "simple", "--list")
        self.assertEqual(listed["count"], 3)
        self.assertEqual([r["review_id"] for r in listed["reviews"]], ["R-001", "R-002", "R-003"])

        # 已被 R-003 关单的 finding 不能由新复核覆盖
        r4 = self._entry("r4.json", self._base_review(reviewer="verifier3", verified_findings=["F-001"]))
        proc = run_cli(self.home, "review", "--slug", "simple", "--entry", str(r4), expect=2)
        self.assertIn("不能由", proc.stderr)

    def test_validate_blocks_closing_without_independent_review(self):
        adir, _, _ = self._prepare_valid()
        self._save_findings(adir, [self._base_finding(status="fixed")])
        fdoc = json.loads((adir / "findings.json").read_text(encoding="utf-8"))
        self.assertEqual(fdoc["review_gate"], "v1")
        proc = run_cli(self.home, "validate", "--slug", "simple", expect=1)
        res = json.loads(proc.stdout)
        self.assertFalse(res["valid"])
        self.assertTrue(any("缺少独立复核关单记录" in e for e in res["errors"]), res["errors"])

        # 补一条独立复核通过记录后可关单
        ok = self._entry("r-close.json", self._base_review(verified_findings=["F-001"]))
        run_json(self.home, "review", "--slug", "simple", "--entry", str(ok))
        res2 = run_json(self.home, "validate", "--slug", "simple")
        self.assertTrue(res2["valid"], msg=res2["errors"])

        # 篡改 closed_by_review 指向不存在的复核记录 → validate 拦截
        fdoc = json.loads((adir / "findings.json").read_text(encoding="utf-8"))
        fdoc["findings"][0]["closed_by_review"] = "R-999"
        (adir / "findings.json").write_text(json.dumps(fdoc, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = run_cli(self.home, "validate", "--slug", "simple", expect=1)
        res3 = json.loads(proc.stdout)
        self.assertTrue(any("R-999" in e and "不存在" in e for e in res3["errors"]), res3["errors"])

    def test_validate_blocks_review_findings_not_backflowed(self):
        adir, _, _ = self._prepare_valid()
        r = self._entry("r-new.json", self._base_review(
            verdict="reject",
            findings_found=[{"title": "预算阈值误用内部估算", "priority": "P2", "status": "open",
                             "description": "扫描阶段用估算值触发 40% 预算截停", "evidence": ["E-001"], "rules": ["doc-exist"]}],
        ))
        out = run_json(self.home, "review", "--slug", "simple", "--entry", str(r))
        self.assertEqual(out["new_finding_ids"], ["F-001"])
        self.assertTrue(run_json(self.home, "validate", "--slug", "simple")["valid"])

        # 从 findings.json 删掉复核发现 → validate 报未回流
        fdoc = json.loads((adir / "findings.json").read_text(encoding="utf-8"))
        fdoc["findings"] = []
        (adir / "findings.json").write_text(json.dumps(fdoc, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = run_cli(self.home, "validate", "--slug", "simple", expect=1)
        res = json.loads(proc.stdout)
        self.assertTrue(any("未回流 findings.json" in e for e in res["errors"]), res["errors"])

    def test_self_same_context_review_cannot_close_finding(self):
        adir, _, _ = self._prepare_valid()
        self._save_findings(adir, [self._base_finding()])
        bad = self._entry("r-self.json", self._base_review(
            independence_level="self_same_context", verified_findings=["F-001"]))
        proc = run_cli(self.home, "review", "--slug", "simple", "--entry", str(bad), expect=2)
        self.assertIn("同上下文自审", proc.stderr)
        fdoc = json.loads((adir / "findings.json").read_text(encoding="utf-8"))
        self.assertEqual(fdoc["findings"][0]["status"], "open")
        self.assertIsNone(fdoc["findings"][0].get("closed_by_review"))

    def test_legacy_findings_without_gate_still_valid_with_warning(self):
        adir, _, _ = self._prepare_valid()
        legacy = {"findings": [self._base_finding(status="fixed")], "anti_patterns": [],
                  "summary": {"total": 1, "open_p0": 0, "by_priority": {"P0": 0, "P1": 0, "P2": 1, "P3": 0}},
                  "slug": "simple", "saved_at": "2026-12-18T12:00:00+08:00"}
        (adir / "findings.json").write_text(json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8")
        res = run_json(self.home, "validate", "--slug", "simple")
        self.assertTrue(res["valid"], msg=res["errors"])
        self.assertTrue(any("历史格式" in w for w in res["warnings"]), res["warnings"])


if __name__ == "__main__":
    unittest.main()
