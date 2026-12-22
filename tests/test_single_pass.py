#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.1 一次审完硬门槛测试：deepchecks 深水区线索、证据反稀释、缺 deepchecks 判 incomplete、报告必填关键词。"""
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


def make_home(tmp: Path) -> Path:
    home = tmp / "home"
    (home / "rubric").mkdir(parents=True, exist_ok=True)
    shutil.copy(HOME / "rubric" / "rubric.v1.json", home / "rubric" / "rubric.v1.json")
    shutil.copy(HOME / "rubric" / "acceptance.v1.json", home / "rubric" / "acceptance.v1.json")
    (home / "learning").mkdir(exist_ok=True)
    shutil.copy(HOME / "learning" / "glossary.jsonl", home / "learning" / "glossary.jsonl")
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
    write(p / "out" / "2026-12-18" / "run1" / "report.html", "<html><body>" + "内容" * 300 + "</body></html>")
    write(p / "runs" / "r1" / "manifest.json", json.dumps({"artifacts": [{"path": "out/2026-12-18/run1/report.md"}]}))
    write(p / "runs" / "current.json", json.dumps({"topics": {"t": {"manifestPath": "runs/r1/manifest.json"}}}))
    write(p / "out" / "2026-12-19" / "repair" / "report.md", "# 未登记报告\n" + "未" * 1200)
    return p


class SinglePassTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)
        self.proj = make_repo(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def _prepare(self, slug="proj", dilute=False):
        run_json(self.home, "scan", "--target", str(self.proj), "--slug", slug)
        run_json(self.home, "flags", "--slug", slug)
        run_json(self.home, "acceptance", "--slug", slug)
        run_json(self.home, "checklist", "--slug", slug)
        adir = self.home / "audits" / slug
        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        k = 0
        for dim in sc["dimensions"].values():
            for it in dim["items"]:
                it.update({"state": "scored", "level": 3, "evidence": ["E-001" if dilute else "E-%03d" % (k % 12 + 1)]})
                k += 1
        for c in sc["output"]["criteria"]:
            c.update({"state": "scored", "level": 3, "evidence": ["E-001" if dilute else "E-%03d" % (k % 12 + 1)]})
            k += 1
        sc["output"]["sample_coverage"] = 1.0
        sc["proportionality"] = {"review": {"overengineering_checked": True, "underengineering_checked": True,
                                            "five_questions_completed": True, "evidence": ["E-001"]}, "oe": [], "ug": []}
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        evs = [{"id": "E-%03d" % i, "claim": "检查结果 #%d" % i, "kind": "test_run", "locator": "src/god.mjs:%d" % i,
                "excerpt": "ok", "tier": 2, "status": "confirmed_present", "confidence": "high",
                "supports": ["overengineering", "underengineering"], "collector": "unit",
                "created_at": "2026-12-18T10:00:00+08:00"} for i in range(1, 13)]
        (adir / "evidence.jsonl").write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in evs) + "\n", encoding="utf-8")
        return adir, sc

    def _write_report(self, adir, scores, remove_keywords=False):
        s = scores["scores"]
        repl = {"{{PROJECT_NAME}}": "demo", "{{DATE}}": "2026-12-18", "{{MODE}}": "AUDIT", "{{SLUG}}": "proj",
                "{{RUBRIC_VERSION}}": RUBRIC["version"], "{{MODEL_CHANNEL}}": "unit", "{{DATA_EGRESS}}": "剪裁脱敏",
                "{{A}}": f"{s['A']['value']:.1f}", "{{B}}": f"{s['B']['value']:.1f}", "{{C}}": f"{s['C']['value']:.1f}",
                "{{S}}": f"{s['S']['value']:.1f}", "{{A_COVERAGE}}": "100%", "{{B_COVERAGE}}": "100%",
                "{{A_CONFIDENCE}}": "high", "{{B_CONFIDENCE}}": "high", "{{PRESET}}": "default",
                "{{ALERTS}}": "无", "{{TOP_RECOMMENDATIONS}}": "保持", "{{UNVERIFIED_SUMMARY}}": "无"}
        text = TEMPLATE
        for k, v in repl.items():
            text = text.replace(k, v)
        if remove_keywords:
            for kw in ("内聚", "耦合", "一次审完"):
                text = text.replace(kw, "词")
        (adir / "report.md").write_text(text, encoding="utf-8")

    def test_deepchecks_surfaces_god_file_unindexed_siblings_and_doc_commands(self):
        run_json(self.home, "scan", "--target", str(self.proj), "--slug", "proj")
        run_json(self.home, "flags", "--slug", "proj")
        out = run_json(self.home, "deepchecks", "--slug", "proj", "--target", str(self.proj))
        dc = json.loads((self.home / "audits" / "proj" / "deepchecks.json").read_text(encoding="utf-8"))
        self.assertTrue(any(m["path"].endswith("src/god.mjs") for m in dc["modules"]["god_modules"]))
        self.assertGreaterEqual(dc["modules"]["god_count"], 1)
        self.assertEqual(dc["delivery_index"]["current_index"], "runs/current.json")
        self.assertTrue(any("out/2026-12-19/repair/report.md" == x["path"] for x in dc["delivery_index"]["unindexed_outputs"]))
        self.assertTrue(any(g["dir"] == "out/2026-12-18/run1" for g in dc["sibling_deliverable_groups"]))
        self.assertTrue(any("npm run verify" in c["command"] for c in dc["documented_commands"]))
        self.assertIn("module_cohesion", out["required_deep_checks"])
        self.assertEqual(len(dc["required_deep_checks"]), 10)

    def test_missing_deepchecks_makes_audit_incomplete(self):
        adir, _ = self._prepare()
        scores = run_json(self.home, "score", "--slug", "proj")
        self.assertEqual(scores["completeness"]["status"], "incomplete")
        self.assertTrue(any("deepchecks.json" in r for r in scores["completeness"]["reasons"]))
        self.assertEqual(scores["single_pass"]["passed"], False)
        self.assertTrue(any("缺少 deepchecks.json" in r for r in scores["single_pass"]["reasons"]))

    def test_evidence_dilution_blocks_complete(self):
        adir, _ = self._prepare(dilute=True)
        run_json(self.home, "deepchecks", "--slug", "proj", "--target", str(self.proj))
        scores = run_json(self.home, "score", "--slug", "proj")
        self.assertEqual(scores["completeness"]["status"], "incomplete")
        self.assertTrue(any("证据稀释" in r for r in scores["completeness"]["reasons"]))
        self.assertGreater(scores["evidence_quality"]["diluted_item_count"], 0)

    def test_full_pass_requires_report_keywords_and_deepchecks(self):
        adir, _ = self._prepare()
        run_json(self.home, "deepchecks", "--slug", "proj", "--target", str(self.proj))
        scores = run_json(self.home, "score", "--slug", "proj")
        self.assertEqual(scores["completeness"]["status"], "complete")
        self.assertEqual(scores["single_pass"]["passed"], True)
        self._write_report(adir, scores)
        self.assertTrue(run_json(self.home, "validate", "--slug", "proj")["valid"])
        self._write_report(adir, scores, remove_keywords=True)
        res = run_json(self.home, "validate", "--slug", "proj", expect=1)
        self.assertFalse(res["valid"])
        self.assertTrue(any("一次审完必填关键词" in e for e in res["errors"]))



if __name__ == "__main__":
    unittest.main()
