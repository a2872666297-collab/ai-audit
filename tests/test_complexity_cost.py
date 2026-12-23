#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""复杂度成本口径与流程成本账本字段测试（自审后增补）。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
TOOL = HOME / "tools" / "auditkit.py"
RUBRIC = json.loads((HOME / "rubric" / "rubric.v1.json").read_text(encoding="utf-8"))
TEMPLATE = (HOME / "templates" / "report.md").read_text(encoding="utf-8")


def make_home(tmp: Path, thresholds: dict | None = None) -> Path:
    home = tmp / "home"
    (home / "rubric").mkdir(parents=True, exist_ok=True)
    shutil.copy(HOME / "rubric" / "rubric.v1.json", home / "rubric" / "rubric.v1.json")
    shutil.copy(HOME / "rubric" / "acceptance.v1.json", home / "rubric" / "acceptance.v1.json")
    (home / "learning").mkdir(exist_ok=True)
    shutil.copy(HOME / "learning" / "glossary.jsonl", home / "learning" / "glossary.jsonl")
    if thresholds is not None:
        cfg = json.loads((HOME / "config.json").read_text(encoding="utf-8"))
        cfg["complexity_cost"]["thresholds"] = thresholds
        (home / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return home


def run_cli(home: Path, *args: str, expect: int | None = 0):
    proc = subprocess.run([sys.executable, str(TOOL), "--home", str(home), *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if expect is not None:
        assert proc.returncode == expect, f"cmd={args} rc={proc.returncode}\n{proc.stdout[:800]}\n{proc.stderr[:800]}"
    return proc


def run_json(home: Path, *args: str, expect: int = 0):
    return json.loads(run_cli(home, *args, expect=expect).stdout)


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_repo(tmp: Path) -> Path:
    p = tmp / "proj"
    write(p / "README.md", "# demo\n\n运行 \x60npm run verify\x60 检查交付。\n")
    write(p / "package.json", json.dumps({"name": "demo", "scripts": {"verify": "node verify.mjs"}}))
    body = "\n".join("export const x%d = %d;" % (i, i) for i in range(900))
    write(p / "src" / "god.mjs", body + "\n")
    write(p / "out" / "2026-12-18" / "run1" / "report.md", "# 报告\n" + "内容" * 400)
    write(p / "runs" / "r1" / "manifest.json", json.dumps({"artifacts": [{"path": "out/2026-12-18/run1/report.md"}]}))
    write(p / "runs" / "current.json", json.dumps({"topics": {"t": {"manifestPath": "runs/r1/manifest.json"}}}))
    return p


class ProcessCostLedgerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def test_ledger_process_cost_fields_and_summary(self):
        entry = self.tmp / "entry.json"
        entry.write_text(json.dumps({"mode": "IMPLEMENT", "change_commands": 4, "test_wall_sec": 82.5,
                                     "process_rounds": 1, "change_tokens": 15000,
                                     "process_cost_accuracy": "measured"}), encoding="utf-8")
        out = run_json(self.home, "ledger", "--slug", "demo", "--entry", str(entry))
        self.assertTrue(out["run_id"].startswith("r-"))
        summary = run_json(self.home, "ledger", "--slug", "demo", "--summary")
        pc = summary["process_cost"]
        self.assertEqual(pc["fields"]["change_commands"]["total"], 4)
        self.assertEqual(pc["fields"]["test_wall_sec"]["total"], 82.5)
        self.assertEqual(pc["fields"]["process_rounds"]["total"], 1)
        self.assertEqual(pc["fields"]["change_tokens"]["total"], 15000)
        self.assertEqual(pc["runs_with_process_cost"], 1)
        self.assertEqual(pc["fields"]["change_commands"]["avg_per_known_run"], 4.0)
        self.assertEqual(summary["accuracy_counts"]["process_cost_accuracy"]["measured"], 1)
        rec = json.loads((self.home / "audits" / "demo" / "ledger.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(rec["test_wall_sec"], 82.5)
        self.assertEqual(rec["process_cost_accuracy"], "measured")

    def test_ledger_rejects_bad_process_cost_values(self):
        bad = [
            {"mode": "AUDIT", "change_commands": -1},
            {"mode": "AUDIT", "change_commands": 2.5},
            {"mode": "AUDIT", "test_wall_sec": "fast"},
            {"mode": "AUDIT", "test_wall_sec": True},
            {"mode": "AUDIT", "process_cost_accuracy": "guess"},
        ]
        for i, obj in enumerate(bad):
            f = self.tmp / f"bad{i}.json"
            f.write_text(json.dumps(obj), encoding="utf-8")
            run_cli(self.home, "ledger", "--slug", "demo", "--entry", str(f), expect=2)
        self.assertFalse((self.home / "audits" / "demo" / "ledger.jsonl").exists())


class ComplexityCostDeepchecksTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _make_proj(self) -> Path:
        p = self.tmp / "p"
        write(p / "README.md", "# demo\n\n运行 \x60python tools/verify.py --check\x60 校验。\n" + "说明" * 40)
        write(p / "AGENTS.md", "# rules\n" + "规则" * 40)
        write(p / "tools" / "verify.py", "print('ok')\n")
        for i in range(3):
            write(p / "src" / f"m{i}.py", "def f%d():\n    return %d\n" % (i, i))
        write(p / ".github" / "workflows" / "ci.yml",
              "jobs:\n  t:\n    steps:\n      - run: python -m pip install pytest\n"
              "      - run: python -m pytest -q\n")
        return p

    def test_complexity_cost_metrics_cues_and_verify_wall_from_ledger(self):
        thresholds = {"module_count": {"medium": 3, "heavy": 6}, "gate_count": {"medium": 2, "heavy": 4},
                      "verify_wall_sec": {"medium": 30, "heavy": 60}, "instruction_chars": {"medium": 50, "heavy": 100}}
        home = make_home(self.tmp, thresholds)
        proj = self._make_proj()
        run_json(home, "scan", "--target", str(proj), "--slug", "p")
        run_json(home, "flags", "--slug", "p")
        entry = self.tmp / "ledger-entry.json"
        entry.write_text(json.dumps({"mode": "AUDIT", "test_wall_sec": 45}), encoding="utf-8")
        run_json(home, "ledger", "--slug", "p", "--entry", str(entry))
        run_json(home, "deepchecks", "--slug", "p", "--target", str(proj))
        cc = json.loads((home / "audits" / "p" / "deepchecks.json").read_text(encoding="utf-8"))["complexity_cost"]
        # ledger 已写入 test_wall_sec=45 → medium（阈值 30）
        self.assertEqual(cc["metrics"]["verify_wall_sec"]["value"], 45)
        self.assertEqual(cc["metrics"]["verify_wall_sec"]["level"], "medium")
        self.assertIn("ledger.jsonl", cc["metrics"]["verify_wall_sec"]["source"])
        self.assertGreaterEqual(cc["metrics"]["module_count"]["value"], 4)
        self.assertIn(cc["metrics"]["module_count"]["level"], {"medium", "heavy"})
        # CI 只统计非安装类 run 步骤（pip install 被排除） + 文档 1 条验真命令 = 2
        gc = cc["metrics"]["gate_count"]
        self.assertEqual(gc["value"], 2)
        self.assertEqual(gc["components"], {"ci_gate_steps": 1, "documented_gate_commands": 1})
        self.assertEqual(gc["level"], "medium")
        self.assertIn(cc["metrics"]["instruction_chars"]["level"], {"medium", "heavy"})
        kinds = {c["kind"] for c in cc["cues"]}
        self.assertTrue({"module_count", "gate_count", "verify_wall_sec", "instruction_chars"} <= kinds)
        self.assertTrue(all("不直接扣分" in c["note"] for c in cc["cues"]))

    def test_default_thresholds_do_not_flag_tiny_project(self):
        home = make_home(self.tmp)
        proj = self._make_proj()
        run_json(home, "scan", "--target", str(proj), "--slug", "p")
        run_json(home, "flags", "--slug", "p")
        run_json(home, "deepchecks", "--slug", "p", "--target", str(proj))
        cc = json.loads((home / "audits" / "p" / "deepchecks.json").read_text(encoding="utf-8"))["complexity_cost"]
        self.assertEqual(cc["cues"], [])
        self.assertIn("verify_wall_sec", cc["not_measured"])
        self.assertIsNone(cc["metrics"]["verify_wall_sec"]["value"])


class ComplexityCategoryScoringTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        # 把小项目的复杂度阈值调到会触发 module_count 线索，用于验证 validate 提醒
        thresholds = {"module_count": {"medium": 1, "heavy": 99}, "gate_count": {"medium": 99, "heavy": 999},
                      "verify_wall_sec": {"medium": 99999, "heavy": 999999},
                      "instruction_chars": {"medium": 99999, "heavy": 999999}}
        self.home = make_home(self.tmp, thresholds)
        self.proj = make_repo(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def _prepare(self, category: str | None = "module_count"):
        run_json(self.home, "scan", "--target", str(self.proj), "--slug", "proj")
        run_json(self.home, "flags", "--slug", "proj")
        run_json(self.home, "acceptance", "--slug", "proj")
        run_json(self.home, "checklist", "--slug", "proj")
        run_json(self.home, "deepchecks", "--slug", "proj", "--target", str(self.proj))
        adir = self.home / "audits" / "proj"
        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        k = 0
        for dim in sc["dimensions"].values():
            for it in dim["items"]:
                it.update({"state": "scored", "level": 2, "evidence": ["E-%03d" % (k % 12 + 1)]})
                k += 1
        for c in sc["output"]["criteria"]:
            c.update({"state": "scored", "level": 2, "evidence": ["E-%03d" % (k % 12 + 1)]})
            k += 1
        sc["output"]["sample_coverage"] = 1.0
        fq = {"problem": "p", "usage": "u", "impact_if_removed": "i", "simpler_alternative": "s", "cost": "c"}
        oe = [{"id": "OE-1", "severity": "light", "deduction": 3, "confidence": "high",
               "evidence": ["E-001"], "five_questions": fq,
               "refutation": {"attempts": ["复核调用链后确认长期维护成本真实存在"], "conclusion": "maintain"}}]
        if category is not None:
            oe[0]["category"] = category
        sc["proportionality"] = {"review": {"overengineering_checked": True, "underengineering_checked": True,
                                            "five_questions_completed": True, "evidence": ["E-001"]},
                                 "oe": oe, "ug": []}
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        evs = [{"id": "E-%03d" % i, "claim": "检查结果 #%d" % i, "kind": "test_run", "locator": "src/god.mjs:%d" % i,
                "excerpt": "ok", "tier": 2, "status": "confirmed_present", "confidence": "high",
                "supports": ["overengineering", "underengineering"], "collector": "unit",
                "created_at": "2026-12-23T10:00:00+08:00"} for i in range(1, 13)]
        (adir / "evidence.jsonl").write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in evs) + "\n", encoding="utf-8")
        return adir

    def _write_report(self, adir, scores):
        s = scores["scores"]
        repl = {"{{PROJECT_NAME}}": "demo", "{{DATE}}": "2026-12-23", "{{MODE}}": "AUDIT", "{{SLUG}}": "proj",
                "{{RUBRIC_VERSION}}": RUBRIC["version"], "{{MODEL_CHANNEL}}": "unit", "{{DATA_EGRESS}}": "剪裁脱敏",
                "{{A}}": f"{s['A']['value']:.1f}", "{{B}}": f"{s['B']['value']:.1f}", "{{C}}": f"{s['C']['value']:.1f}",
                "{{S}}": f"{s['S']['value']:.1f}", "{{A_COVERAGE}}": "100%", "{{B_COVERAGE}}": "100%",
                "{{A_CONFIDENCE}}": "high", "{{B_CONFIDENCE}}": "high", "{{PRESET}}": "default",
                "{{ALERTS}}": "无", "{{TOP_RECOMMENDATIONS}}": "保持", "{{UNVERIFIED_SUMMARY}}": "无"}
        text = TEMPLATE
        for k, v in repl.items():
            text = text.replace(k, v)
        (adir / "report.md").write_text(text, encoding="utf-8")

    def test_oe_category_is_recorded_and_validated(self):
        adir = self._prepare(category="module_count")
        scores = run_json(self.home, "score", "--slug", "proj")
        prop = json.loads((adir / "scores.json").read_text(encoding="utf-8"))["proportionality"]
        self.assertEqual(prop["oe"]["items"][0]["category"], "module_count")
        self.assertEqual(prop["oe"]["category_counts"], {"module_count": 1})
        self._write_report(adir, scores)
        res = run_json(self.home, "validate", "--slug", "proj")
        self.assertTrue(res["valid"], res["errors"])
        self.assertFalse(any("复杂度成本" in w for w in res["warnings"]), res["warnings"])

    def test_unknown_category_rejected_by_score_and_validate(self):
        adir = self._prepare(category="module_count")
        scores = run_json(self.home, "score", "--slug", "proj")
        self._write_report(adir, scores)
        sc_path = adir / "scoring.json"
        sc = json.loads(sc_path.read_text(encoding="utf-8"))
        sc["proportionality"]["oe"][0]["category"] = "bogus"
        sc_path.write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = run_cli(self.home, "score", "--slug", "proj", expect=2)
        self.assertIn("category", proc.stderr)
        proc2 = run_cli(self.home, "validate", "--slug", "proj", expect=1)
        out = json.loads(proc2.stdout)
        self.assertFalse(out["valid"])
        self.assertTrue(any("category" in e for e in out["errors"]))

    def test_validate_warns_when_complexity_cue_unaddressed(self):
        adir = self._prepare(category=None)
        scores = run_json(self.home, "score", "--slug", "proj")
        self._write_report(adir, scores)
        res = run_json(self.home, "validate", "--slug", "proj")
        self.assertTrue(res["valid"], res["errors"])
        self.assertTrue(any("复杂度成本" in w and "module_count" in w for w in res["warnings"]), res["warnings"])


if __name__ == "__main__":
    unittest.main()
