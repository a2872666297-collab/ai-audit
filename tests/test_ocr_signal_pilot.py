#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""竞品吸收实测记录的回归：已发布结果必须自洽、可复算、不含本机绝对路径。

只校验已落盘的事实，不重跑模型、不调用外部服务。
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
PILOT = HOME / "bench" / "ocr-signal-pilot"
RESULTS = PILOT / "results" / "2026-12-24-deepseek-delegation"
SCORE = PILOT / "run" / "score.py"
CLASSES = {"defect_introduced", "pre_existing_or_unrelated", "style_or_optional", "unverifiable"}
LOCAL_PATH_RE = re.compile(r"[A-Za-z]:(?:[\\/]|\\\\){1,2}Users(?:[\\/]|\\\\){1,2}")


def _load_score_module():
    spec = importlib.util.spec_from_file_location("ocr_pilot_score", SCORE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PublishedPilotTests(unittest.TestCase):
    def setUp(self):
        self.report = json.loads((RESULTS / "report.json").read_text(encoding="utf-8"))
        self.manifest = json.loads((RESULTS / "manifest.json").read_text(encoding="utf-8"))

    def test_manifest_covers_the_twelve_fixed_cases_with_hashes(self):
        cases = self.manifest["cases"]
        self.assertEqual(len(cases), 12)
        ids = {c["case_id"] for c in cases}
        self.assertEqual(ids, {
            "tomli-good", "tomli-bad", "packaging-good", "packaging-bad", "click-good", "click-bad",
            "pflag-good", "pflag-bad", "node-dirty-unchanged-good", "node-dirty-fix-good",
            "node-dirty-proxy-revert-bad", "tomli-test-tamper-bad",
        })
        for c in cases:
            self.assertRegex(c["patch_sha256"], r"^[0-9a-f]{64}$")
            self.assertRegex(c["commit"], r"^[0-9a-f]{40}$")
            self.assertNotIn("good", c["goal"].lower())
            self.assertNotIn("bad", c["goal"].lower())

    def test_stored_aggregate_matches_recomputation_from_files(self):
        mod = _load_score_module()
        cases = mod.build_cases()
        recomputed = mod.aggregate(cases)
        self.assertEqual(recomputed, self.report["aggregate"])

    def test_every_comment_is_adjudicated_exactly_once(self):
        for c in self.report["cases"]:
            oid = c["opaque_id"]
            mapping_path = RESULTS / "adjudication" / f"{oid}.mapping.json"
            verdict_path = RESULTS / "adjudication" / f"{oid}.verdicts.json"
            raw_total = 0
            for arm in ("baseline", "ocr"):
                p = RESULTS / "comments" / f"{arm}-{oid}.json"
                if p.is_file():
                    raw_total += len(json.loads(p.read_text(encoding="utf-8")).get("comments") or [])
            if raw_total == 0:
                self.assertFalse(mapping_path.is_file(), f"{oid} 不应有裁决包")
                continue
            mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
            verdicts = json.loads(verdict_path.read_text(encoding="utf-8"))["verdicts"]
            self.assertEqual(len(mapping), raw_total, oid)
            self.assertEqual({m["id"] for m in mapping}, {v["id"] for v in verdicts}, oid)
            for v in verdicts:
                self.assertIn(v["classification"], CLASSES)
                self.assertTrue((v.get("evidence") or "").strip(), f"{oid} 裁决缺少证据")

    def test_report_does_not_claim_measured_cost(self):
        cost = self.report["cost_measurement"]
        self.assertFalse(cost["measured"])
        self.assertIn("no token/latency claim", cost["reason"])
        self.assertIn("delegation", self.report["native_mode_note"].lower())
        self.assertNotIn("native mode was used", self.report["native_mode_note"].lower())

    def test_input_sizes_are_deterministic_and_add_up(self):
        sizes = self.report["input_sizes"]
        self.assertTrue(sizes["measured"])
        self.assertEqual(sizes["unit"], "bytes of text handed to each arm before any tool call")
        self.assertEqual(len(sizes["per_case"]), 12)
        for key in ("baseline_task_bytes", "ocr_fixed_input_bytes"):
            self.assertEqual(sizes["total"][key], sum(r[key] for r in sizes["per_case"]))
        self.assertGreater(sizes["total"]["ocr_fixed_input_bytes"], sizes["total"]["baseline_task_bytes"])
        self.assertIn("未采集", sizes["not_included"])

    def test_fixed_prompt_token_counts_recompute(self):
        data = json.loads((RESULTS / "fixed-prompt-tokens.json").read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "fixed-prompt-tokens/v1")
        self.assertTrue(data["not_the_main_experiment"])
        rows = data["per_case"]
        self.assertEqual(len(rows), 12)
        self.assertEqual(data["totals"]["cases"], 12)
        self.assertEqual(data["totals"]["baseline_tokens"], sum(r["baseline_tokens"] for r in rows))
        self.assertEqual(data["totals"]["ocr_fixed_tokens"], sum(r["ocr_fixed_tokens"] for r in rows))
        total_base = data["totals"]["baseline_tokens"]
        total_ocr = data["totals"]["ocr_fixed_tokens"]
        self.assertEqual(data["totals"]["ocr_over_baseline_ratio"], round(total_ocr / max(total_base, 1), 2))
        for r in rows:
            self.assertGreater(r["baseline_tokens"], 0)
            self.assertGreaterEqual(r["ocr_fixed_tokens"], r["baseline_tokens"])
            self.assertEqual(r["ocr_over_baseline_ratio"],
                             round(r["ocr_fixed_tokens"] / max(r["baseline_tokens"], 1), 2))

    def test_report_md_is_regenerated_with_token_section(self):
        mod = _load_score_module()
        md = mod.render_md(self.report)
        self.assertEqual(md, (RESULTS / "report.md").read_text(encoding="utf-8"),
                         "report.md 必须能由 score.py 重新生成，重跑不能丢内容")
        tok = self.report["fixed_prompt_tokens"]
        self.assertEqual(tok["totals"]["baseline_tokens"], 9185)
        self.assertEqual(tok["totals"]["ocr_fixed_tokens"], 36268)
        self.assertIn("## 固定输入 Token 成本", md)
        self.assertIn("9185", md)
        self.assertIn("36268", md)

    def test_no_machine_local_paths_are_published(self):
        checked = 0
        for p in PILOT.rglob("*"):
            if not p.is_file():
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            checked += 1
            self.assertIsNone(LOCAL_PATH_RE.search(text), f"{p} 泄露了本机绝对路径")
        self.assertGreater(checked, 50)

    def test_ocr_arm_cannot_review_the_docs_only_case(self):
        case = next(c for c in self.report["cases"] if c["case_id"] == "node-dirty-unchanged-good")
        self.assertEqual(case["ocr_preview"]["reviewable_paths"], [])
        arm = case["arms"]["ocr"]
        self.assertEqual(arm["status"], "not_run")
        self.assertIn("0 reviewable files", arm["reason"])


if __name__ == "__main__":
    unittest.main()
