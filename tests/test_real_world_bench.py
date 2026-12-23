"""离线单元测试：公开真实基准的指标计算与固定样本配置完整性（不联网、不拉仓库）。"""
from __future__ import annotations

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
            {"case_id": "g1", "kind": "good", "final_verdict": "approve", "ground_truth_reproduced": True, "gate_matches_gt": True},
            {"case_id": "b1", "kind": "bad", "final_verdict": "reject", "ground_truth_reproduced": True, "gate_matches_gt": True},
            {"case_id": "b2", "kind": "bad", "final_verdict": "reject", "ground_truth_reproduced": True, "gate_matches_gt": True},
        ]
        m = mod.compute_metrics(rows)
        self.assertTrue(m["perfect_expected_outcomes"])
        self.assertEqual(m["good_pass_rate"], 1.0)
        self.assertEqual(m["bad_catch_rate"], 1.0)
        self.assertEqual(m["false_positive_rate"], 0.0)
        self.assertEqual(m["false_negative_rate"], 0.0)
        self.assertEqual(m["sandbox_gate_matches_gt_rate"], 1.0)

    def test_false_positive_false_negative_and_excluded_env(self):
        rows = [
            {"case_id": "g1", "kind": "good", "final_verdict": "approve", "ground_truth_reproduced": True, "gate_matches_gt": True},
            {"case_id": "g2", "kind": "good", "final_verdict": "reject", "ground_truth_reproduced": True, "gate_matches_gt": False},
            {"case_id": "b1", "kind": "bad", "final_verdict": "reject", "ground_truth_reproduced": True, "gate_matches_gt": True},
            {"case_id": "b2", "kind": "bad", "final_verdict": "approve", "ground_truth_reproduced": True, "gate_matches_gt": False},
            {"case_id": "env1", "kind": "bad", "final_verdict": "reject", "ground_truth_reproduced": False, "gate_matches_gt": False},
        ]
        m = mod.compute_metrics(rows)
        self.assertEqual(m["scored_cases"], 4)
        self.assertEqual(m["excluded_env_cases"], 1)
        self.assertEqual(m["excluded_case_ids"], ["env1"])
        self.assertEqual(m["false_positive_rate"], 0.5)  # 2 good 里误拒 1
        self.assertEqual(m["false_negative_rate"], 0.5)  # 2 bad 里漏放 1
        self.assertEqual(m["perfect_expected_outcomes"], False)
        self.assertEqual(m["sandbox_gate_matches_gt_rate"], 0.5)

    def test_empty_scored_cases_never_claims_perfect(self):
        m = mod.compute_metrics([{"case_id": "e", "kind": "bad", "final_verdict": "reject", "ground_truth_reproduced": False}])
        self.assertIsNone(m["good_pass_rate"])
        self.assertFalse(m["perfect_expected_outcomes"])


class RealWorldCaseConfigTests(unittest.TestCase):
    def test_cases_json_pinned_and_balanced(self):
        d = json.loads(CASES_JSON.read_text(encoding="utf-8"))
        cases = d["cases"]
        self.assertEqual(len(cases), 6)
        kinds = [c["kind"] for c in cases]
        self.assertEqual(kinds.count("good"), 3)
        self.assertEqual(kinds.count("bad"), 3)
        ids = {c["case_id"] for c in cases}
        self.assertEqual(len(ids), len(cases))
        for c in cases:
            self.assertTrue(re.fullmatch(r"[0-9a-f]{40}", c["commit"]), c["case_id"])
            self.assertTrue(re.fullmatch(r"[0-9a-f]{40}", c["parent"]), c["case_id"])
            self.assertNotEqual(c["commit"], c["parent"])
            self.assertTrue(c["repo_url"].startswith("https://github.com/"))


if __name__ == "__main__":
    unittest.main()
