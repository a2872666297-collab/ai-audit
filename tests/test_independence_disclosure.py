#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立性分档披露：新复核记录必须声明档位；自审表如实标同上下文自审；旧档案仅告警。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME / "tools"))

from auditlib.review_common import (  # noqa: E402
    INDEPENDENCE_LABELS, _norm_independence, _validate_common,
)
from auditlib.review_gate import validate_review_gate  # noqa: E402
from auditlib.scoring_base import _build_self_review  # noqa: E402


def _review(**over):
    r = {"author": "worker", "reviewer": "verifier", "reviewer_context": "独立只读子代理，未继承作者结论",
         "scope": ["tidy.py"], "verdict": "pass", "notes": "逐段读完 diff", "evidence": ["E-001"],
         "stage": "initial", "independence_level": "same_model_independent_context"}
    r.update(over)
    return r


class IndependenceDisclosureTests(unittest.TestCase):
    def test_new_review_requires_explicit_level(self):
        errors: list[str] = []
        _validate_common(_review(), {"E-001"}, errors, "复核记录 R-100", require_independence=True)
        self.assertEqual(errors, [])
        errors = []
        missing = _review()
        missing.pop("independence_level")
        _validate_common(missing, {"E-001"}, errors, "复核记录 R-101", require_independence=True)
        self.assertTrue(any("independence_level" in e for e in errors), errors)
        errors = []
        _validate_common(_review(independence_level="totally_independent"), {"E-001"}, errors,
                         "复核记录 R-102", require_independence=True)
        self.assertTrue(any("不在允许档位" in e for e in errors), errors)

    def test_labels_and_chinese_alias(self):
        self.assertIn("self_same_context", INDEPENDENCE_LABELS)
        self.assertIn("same_model_independent_context", INDEPENDENCE_LABELS)
        self.assertIn("cross_model_external", INDEPENDENCE_LABELS)
        self.assertEqual(_norm_independence("同模型独立上下文"), "same_model_independent_context")

    def test_legacy_record_without_level_warns_not_errors(self):
        with tempfile.TemporaryDirectory() as td:
            adir = Path(td)
            legacy = _review()
            legacy.pop("independence_level")
            legacy.update({"review_id": "R-001", "reviewed_at": "2026-12-18T10:00:00+08:00",
                           "findings_found_ids": [], "verified_findings": []})
            (adir / "reviews.jsonl").write_text(json.dumps(legacy, ensure_ascii=False) + "\n", encoding="utf-8")
            errors: list[str] = []
            warnings: list[str] = []
            validate_review_gate(adir, {"findings": [], "anti_patterns": [], "review_gate": "v1"},
                                 {"E-001"}, errors, warnings)
            self.assertEqual(errors, [], errors)
            self.assertTrue(any("缺少 independence_level" in w for w in warnings), warnings)

    def test_self_review_discloses_same_context_self_audit(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            home = tmp / "home"
            (home / "rubric").mkdir(parents=True)
            (home / "rubric" / "rubric.v1.json").write_text(
                (HOME / "rubric" / "rubric.v1.json").read_text(encoding="utf-8"), encoding="utf-8")
            adir = home / "audits" / "app"
            adir.mkdir(parents=True)
            result = {
                "slug": "app", "rubric_version": "1.2",
                "scores": {"A": {"coverage": 1.0}, "B": {"coverage": 1.0, "sample_coverage": 1.0},
                           "C": {"coverage": 1.0}, "S": {"value": 78.8}},
                "dimensions": {}, "output": {"criteria": []},
                "proportionality": {"review": {}, "oe": {"items": []}, "ug": {"items": []}},
                "findings_summary": {}, "completeness": {"status": "complete"},
                "verdict": {"code": "pass"}, "evidence_quality": {},
                "unverified": {"dimension_items": [], "output_criteria": [], "dimensions_not_evaluated": []},
            }
            sr = _build_self_review(home, adir, {}, result, [], None)
            self.assertEqual(sr["independence"]["level"], "self_same_context")
            self.assertFalse(sr["independence"]["independent"])
            self.assertIn("不是独立复核", sr["independence"]["note"])


if __name__ == "__main__":
    unittest.main()
