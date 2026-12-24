#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""产出验收业务边界冻结样本回归：冻结哈希、漏配 incomplete、防手改绑定、旧项目完全兼容。"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME / "tools"))
sys.path.insert(0, str(HOME / "tests"))

from _cli_runner import run_cli_fast  # noqa: E402
from auditlib.core import _canonical_hash  # noqa: E402


def run_json(home: Path, *args: str, expect: int = 0) -> dict:
    return json.loads(run_cli_fast(home, *args, expect=expect).stdout)


class BoundaryEvalsetTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.home = self.tmp / "home"
        (self.home / "rubric").mkdir(parents=True)
        for name in ("rubric.v1.json", "acceptance.v1.json"):
            shutil.copy(HOME / "rubric" / name, self.home / "rubric" / name)
        self.proj = self.tmp / "app"
        (self.proj / "outputs").mkdir(parents=True)
        (self.proj / "README.md").write_text("# 报告生成工具\n", encoding="utf-8")
        (self.proj / "tidy.py").write_text("def run(x):\n    return x\n", encoding="utf-8")
        for name, content in (
            ("main.md", "整理报告：正常结果\n"),
            ("empty.md", "整理报告：空目录结果（0 项）\n"),
            ("max_size.md", "整理报告：超大批量结果\n"),
            ("invalid_input.md", "整理报告：非法输入被拒绝\n"),
        ):
            (self.proj / "outputs" / name).write_text(content, encoding="utf-8")
        run_json(self.home, "scan", "--target", str(self.proj), "--slug", "app")
        run_json(self.home, "flags", "--slug", "app")

    def tearDown(self):
        self._td.cleanup()

    def _adir(self) -> Path:
        return self.home / "audits" / "app"

    def _write_results(self, evalset_name: str, verdict_for=None) -> Path:
        acc = json.loads((self._adir() / "acceptance.json").read_text(encoding="utf-8"))
        es = json.loads((self._adir() / "evalsets" / f"{evalset_name}.json").read_text(encoding="utf-8"))
        results = []
        for s in es["samples"]:
            for c in acc["criteria"]:
                v = verdict_for(s["rel"], c["id"]) if verdict_for else "pass"
                results.append({"sample": s["rel"], "criterion": c["id"], "verdict": v,
                                "evidence": ["E-001"], "note": "boundary-test"})
        doc = {"results": results}
        rp = self.tmp / "eval-results.json"
        rp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        return rp

    def _score(self) -> dict:
        adir = self._adir()
        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        for dim in sc["dimensions"].values():
            for it in dim["items"]:
                it.update({"state": "scored", "level": 3, "evidence": ["E-001"]})
        sc["proportionality"] = {
            "review": {"overengineering_checked": True, "underengineering_checked": True,
                       "five_questions_completed": True, "evidence": ["E-001"]},
            "oe": [], "ug": [],
        }
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        ev = {"id": "E-001", "claim": "存在可运行测试并已执行", "kind": "test_run", "locator": "tidy.py:1",
              "excerpt": "1 passed", "tier": 2, "status": "confirmed_present", "confidence": "high",
              "supports": ["overengineering", "underengineering"],
              "collector": "tool:unittest", "created_at": "2026-12-24T17:00:00+08:00"}
        (adir / "evidence.jsonl").write_text(json.dumps(ev, ensure_ascii=False) + "\n", encoding="utf-8")
        return run_json(self.home, "score", "--slug", "app")

    def test_undeclared_boundaries_keeps_legacy_hash_and_behavior(self):
        acc = run_json(self.home, "acceptance", "--slug", "app")
        disk_acc = json.loads((self._adir() / "acceptance.json").read_text(encoding="utf-8"))
        # 旧版 frozen_core 不含 boundary_requirements，哈希必须与旧公式逐字节一致
        legacy_core = {
            "template": disk_acc["template"], "template_name": disk_acc["template_name"],
            "criteria": disk_acc["criteria"], "level_anchors": disk_acc["level_anchors"],
            "sampling": disk_acc["sampling"],
        }
        self.assertEqual(acc["frozen_hash"], _canonical_hash(legacy_core))
        self.assertEqual(acc["boundary_requirements"], [])

        run_json(self.home, "checklist", "--slug", "app", "--force")
        es = run_json(self.home, "evalset", "--slug", "app", "--name", "main",
                      "--files", "outputs/main.md", "--dir", str(self.proj))
        self.assertEqual(es["boundary_labels"], [])
        self.assertEqual(es["missing_boundary_requirements"], [])

        rp = self._write_results("main")
        ev = run_json(self.home, "evaluate", "--slug", "app", "--evalset", "main", "--results", str(rp), "--apply")
        self.assertEqual(ev["boundary_coverage"]["status"], "not_declared")
        for c in ev["criteria"].values():
            self.assertEqual(c["suggested_level"], 3)
        sc = json.loads((self._adir() / "scoring.json").read_text(encoding="utf-8"))
        self.assertNotIn("boundary_coverage", sc["output"])

        scored = self._score()
        self.assertEqual(scored["scores"]["B"]["value"], 75.0)  # s = 25 × L，L3 = 75
        self.assertFalse(any("业务边界" in r for r in scored["completeness"]["reasons"]))

    def test_missing_boundary_makes_score_incomplete_and_tamper_rejected(self):
        run_json(self.home, "acceptance", "--slug", "app", "--boundaries", "empty_input", "max_size", "invalid_input")
        disk_acc = json.loads((self._adir() / "acceptance.json").read_text(encoding="utf-8"))
        self.assertEqual(disk_acc["boundary_requirements"], ["empty_input", "max_size", "invalid_input"])
        core_with_b = {k: disk_acc[k] for k in ("template", "template_name", "criteria", "level_anchors", "sampling")}
        core_with_b["boundary_requirements"] = disk_acc["boundary_requirements"]
        self.assertEqual(disk_acc["frozen_hash"], _canonical_hash(core_with_b), "边界要求必须纳入冻结哈希")

        run_json(self.home, "checklist", "--slug", "app", "--force")
        es = run_json(self.home, "evalset", "--slug", "app", "--name", "main",
                      "--files", "outputs/main.md",
                      "--boundary", f"empty_input={self.proj / 'outputs' / 'empty.md'}",
                      "--dir", str(self.proj))
        self.assertEqual(es["missing_boundary_requirements"], ["max_size", "invalid_input"])

        rp = self._write_results("main")
        ev = run_json(self.home, "evaluate", "--slug", "app", "--evalset", "main", "--results", str(rp), "--apply")
        self.assertEqual(ev["boundary_coverage"]["status"], "missing_samples")
        # 已抽样本全 pass → B 等级本身仍是 L3，但样本集不完整必须让完整度 incomplete
        for c in ev["criteria"].values():
            self.assertEqual(c["suggested_level"], 3)

        scored = self._score()
        self.assertEqual(scored["completeness"]["status"], "incomplete")
        self.assertEqual(scored["verdict"]["code"], "incomplete")
        self.assertTrue(any("max_size" in r and "invalid_input" in r and "业务边界" in r
                            for r in scored["completeness"]["reasons"]), scored["completeness"])

        # 手改 1：把 scoring.json 的 missing 清空 → score 拒绝
        sc_p = self._adir() / "scoring.json"
        orig_sc = sc_p.read_text(encoding="utf-8")
        sc = json.loads(orig_sc)
        sc["output"]["boundary_coverage"]["missing"] = []
        sc_p.write_text(json.dumps(sc, ensure_ascii=False), encoding="utf-8")
        proc = run_cli_fast(self.home, "score", "--slug", "app", expect=None)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("boundary_coverage", proc.stderr)

        # 手改 2：删掉 scoring.json 整个 boundary_coverage 字段 → score 拒绝
        sc = json.loads(orig_sc)
        del sc["output"]["boundary_coverage"]
        sc_p.write_text(json.dumps(sc, ensure_ascii=False), encoding="utf-8")
        proc2 = run_cli_fast(self.home, "score", "--slug", "app", expect=None)
        self.assertNotEqual(proc2.returncode, 0)

        # 手改 3：恢复原 scoring.json，手改 evaluation.json 的 missing → score 拒绝
        sc_p.write_text(orig_sc, encoding="utf-8")
        ev_p = self._adir() / "evaluation.json"
        orig_ev = ev_p.read_text(encoding="utf-8")
        evd = json.loads(orig_ev)
        evd["boundary_coverage"]["missing"] = []
        ev_p.write_text(json.dumps(evd, ensure_ascii=False), encoding="utf-8")
        proc3 = run_cli_fast(self.home, "score", "--slug", "app", expect=None)
        self.assertNotEqual(proc3.returncode, 0)
        ev_p.write_text(orig_ev, encoding="utf-8")

    def test_full_boundary_coverage_and_boundary_fail_caps_level(self):
        run_json(self.home, "acceptance", "--slug", "app", "--boundaries", "empty_input", "max_size")
        run_json(self.home, "checklist", "--slug", "app", "--force")
        # 同一文件同时出现在 --files 与 --boundary 时应合并且记录标签
        es = run_json(
            self.home, "evalset", "--slug", "app", "--name", "main",
            "--files", "outputs/empty.md",
            "--boundary", f"empty_input={self.proj / 'outputs' / 'empty.md'}",
            "--boundary", f"max_size={self.proj / 'outputs' / 'max_size.md'}",
            "--dir", str(self.proj),
        )
        self.assertEqual(es["missing_boundary_requirements"], [])
        self.assertEqual(es["count"], 2)
        es_doc = json.loads((self._adir() / "evalsets" / "main.json").read_text(encoding="utf-8"))
        empty_sample = [s for s in es_doc["samples"] if s["rel"].endswith("empty.md")][0]
        self.assertEqual(empty_sample["role"], "explicit")
        self.assertEqual(empty_sample["boundaries"], ["empty_input"])

        # 全部 pass 时 boundary_coverage=covered
        rp_ok = self._write_results("main")
        ev_ok = run_json(self.home, "evaluate", "--slug", "app", "--evalset", "main", "--results", str(rp_ok), "--apply")
        self.assertEqual(ev_ok["boundary_coverage"]["status"], "covered")
        self.assertTrue(all(c["suggested_level"] == 3 for c in ev_ok["criteria"].values()))

        # 边界样本 max_size 失败 → 对应准则不能得 L3（降为 L2）
        rp_fail = self._write_results(
            "main", lambda rel, cid: "fail" if (rel.endswith("max_size.md")) else "pass"
        )
        ev_fail = run_json(self.home, "evaluate", "--slug", "app", "--evalset", "main", "--results", str(rp_fail), "--apply")
        self.assertTrue(all(c["suggested_level"] == 2 for c in ev_fail["criteria"].values()))
        scored = self._score()
        # 边界覆盖完整（missing 为空）→ 不因边界缺失判 incomplete；B 等级如实反映 fail
        self.assertFalse(any("业务边界样本未覆盖" in r for r in scored["completeness"]["reasons"]))
        self.assertEqual(scored["scores"]["B"]["value"], 50.0)  # 边界样本 fail → L2 = 50 分，而非 L3 的 75 分

    def test_invalid_boundary_inputs_rejected(self):
        # 未先 freeze 成功，验证非法标签直接 exit 2 且不产生 acceptance.json
        p = run_cli_fast(self.home, "acceptance", "--slug", "app", "--boundaries", "bad label", expect=None)
        self.assertEqual(p.returncode, 2)
        self.assertFalse((self._adir() / "acceptance.json").exists())
        p2 = run_cli_fast(self.home, "acceptance", "--slug", "app", "--boundaries", "a=b", expect=None)
        self.assertEqual(p2.returncode, 2)

        run_json(self.home, "acceptance", "--slug", "app", "--boundaries", "empty_input")
        p3 = run_cli_fast(self.home, "evalset", "--slug", "app", "--name", "b1",
                          "--boundary", "no_equal_sign", expect=None)
        self.assertEqual(p3.returncode, 2)
        p4 = run_cli_fast(self.home, "evalset", "--slug", "app", "--name", "b2",
                          "--boundary", "empty_input=does_not_exist.md", expect=None)
        self.assertEqual(p4.returncode, 2)


if __name__ == "__main__":
    unittest.main()
