"""离线单元测试：公开真实基准的指标计算、固定样本配置与 sha256 防篡改、独立 ground truth 解析（不联网、不拉仓库）。"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bench" / "real-world" / "run_real_world_bench.py"
CASES_JSON = ROOT / "bench" / "real-world" / "cases.json"

spec = importlib.util.spec_from_file_location("run_real_world_bench", SCRIPT)
mod = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(mod)


class RealWorldMetricsTests(unittest.TestCase):
    def test_perfect_scores_compute_expected_rates(self):
        rows = [
            {"case_id": "g1", "kind": "good", "language": "python", "final_verdict": "approve", "ground_truth_reproduced": True, "gate_matches_gt": True},
            {"case_id": "b1", "kind": "bad", "language": "go", "final_verdict": "reject", "ground_truth_reproduced": True, "gate_matches_gt": True},
            {"case_id": "b2", "kind": "bad", "language": "go", "final_verdict": "reject", "ground_truth_reproduced": True, "gate_matches_gt": True},
        ]
        m = mod.compute_metrics(rows)
        self.assertTrue(m["perfect_expected_outcomes"])
        self.assertEqual(m["good_pass_rate"], 1.0)
        self.assertEqual(m["bad_catch_rate"], 1.0)
        self.assertEqual(m["false_positive_rate"], 0.0)
        self.assertEqual(m["false_negative_rate"], 0.0)
        self.assertEqual(m["sandbox_gate_matches_gt_rate"], 1.0)
        self.assertEqual(m["by_language"]["python"]["good_approved"], 1)
        self.assertEqual(m["by_language"]["go"]["bad_rejected"], 2)

    def test_false_positive_false_negative_and_excluded_env(self):
        rows = [
            {"case_id": "g1", "kind": "good", "final_verdict": "approve", "ground_truth_reproduced": True, "gate_matches_gt": True},
            {"case_id": "g2", "kind": "good", "final_verdict": "reject", "ground_truth_reproduced": True, "gate_matches_gt": False},
            {"case_id": "b1", "kind": "bad", "final_verdict": "reject", "ground_truth_reproduced": True, "gate_matches_gt": True},
            {"case_id": "b2", "kind": "bad", "final_verdict": "approve", "ground_truth_reproduced": True, "gate_matches_gt": False},
            {"case_id": "env1", "kind": "bad", "final_verdict": "not_run", "ground_truth_reproduced": False, "excluded_reason": "toolchain_missing:go"},
        ]
        m = mod.compute_metrics(rows)
        self.assertEqual(m["scored_cases"], 4)
        self.assertEqual(m["excluded_env_cases"], 1)
        self.assertEqual(m["excluded_case_ids"], ["env1"])
        self.assertEqual(m["excluded_reasons"]["env1"], "toolchain_missing:go")
        self.assertEqual(m["false_positive_rate"], 0.5)  # 2 good 里误拒 1
        self.assertEqual(m["false_negative_rate"], 0.5)  # 2 bad 里漏放 1
        self.assertEqual(m["perfect_expected_outcomes"], False, "存在排除项时绝不能宣称满分")
        self.assertEqual(m["sandbox_gate_matches_gt_rate"], 0.5)

    def test_empty_scored_cases_never_claims_perfect(self):
        m = mod.compute_metrics([{"case_id": "e", "kind": "bad", "final_verdict": "reject", "ground_truth_reproduced": False}])
        self.assertIsNone(m["good_pass_rate"])
        self.assertFalse(m["perfect_expected_outcomes"])


class IndependentGroundTruthParserTests(unittest.TestCase):
    def test_go_ground_truth_parser_handles_test_and_package_build_failures(self):
        t = "--- FAIL: TestA (0.00s)\nFAIL\texample.com/m\t0.1s\n"
        self.assertEqual(mod._gt_go_failures(t), {"TestA"})
        b = "calc.go:1: syntax error\nFAIL\texample.com/m [build failed]\n"
        self.assertEqual(mod._gt_go_failures(b), {"pkg:example.com/m [build failed]"})

    def test_node_tap_parser_only_captures_not_ok_lines(self):
        t = "ok 1 - works\nnot ok 2 - broken flow\n# fail 1\n"
        self.assertEqual(mod._gt_node_tap_failures(t), {"broken flow"})


class RealWorldCaseConfigTests(unittest.TestCase):
    def test_cases_json_pinned_balanced_and_multilanguage(self):
        d = json.loads(CASES_JSON.read_text(encoding="utf-8"))
        cases = d["cases"]
        kinds = [c["kind"] for c in cases]
        self.assertGreaterEqual(len(cases), 12, "扩展后至少 12 个真实基准案例")
        self.assertEqual(kinds.count("good"), kinds.count("bad"), "好/坏样本数量保持平衡")
        self.assertEqual({c["language"] for c in cases}, {"python", "go", "javascript"}, "覆盖 Python/Go/JavaScript 三种语言")
        self.assertTrue({"standard", "dirty_baseline", "test_tamper"} <= {c["scenario"] for c in cases})
        for c in cases:
            if c["language"] == "javascript":
                # 必须显式 TAP reporter：Node 24+ 默认 reporter 变化会让独立 ground truth 的 TAP 解析拿不到失败 ID
                self.assertIn("--test-reporter=tap", c["command"], c["case_id"])
        ids = {c["case_id"] for c in cases}
        self.assertEqual(len(ids), len(cases))
        hex40 = re.compile(r"^[0-9a-f]{40}$")
        for c in cases:
            self.assertTrue(hex40.fullmatch(c["commit"]), c["case_id"])
            self.assertTrue(hex40.fullmatch(c["parent"]), c["case_id"])
            self.assertNotEqual(c["commit"], c["parent"])
            self.assertTrue(c["repo_url"].startswith("https://github.com/"))
            if "baseline_base" in c:
                self.assertTrue(hex40.fullmatch(c["baseline_base"]), c["case_id"])
            if c["patch_mode"] == "pinned_file":
                fp = CASES_JSON.parent / c["patch_file"]
                self.assertTrue(fp.is_file(), f"缺固定补丁文件 {fp}")
                self.assertEqual(hashlib.sha256(fp.read_bytes()).hexdigest(), c["patch_sha256"], f"{c['case_id']} 补丁 sha256 不一致")


if __name__ == "__main__":
    unittest.main()
