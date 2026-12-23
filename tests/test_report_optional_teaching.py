#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""教学默认旁路：不主动开课时第 16 节可写「本次未触发教学」，标题兼容 validate 仍通过。"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent


class ReportOptionalTeachingTests(unittest.TestCase):
    def test_template_and_agents_default_to_no_unsolicited_teaching(self):
        tpl = (HOME / "templates" / "report.md").read_text(encoding="utf-8")
        self.assertIn("## 16. 本次涉及的新术语及其解释", tpl)
        self.assertIn("本次未触发教学", tpl)
        agents = (HOME / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("默认不主动开课", agents)
        self.assertIn("本次未触发教学", agents)

    def test_validate_accepts_not_triggered_teaching_section(self):
        from test_auditkit import ToolIntegrationTests, run_json
        fixture = ToolIntegrationTests("test_score_and_validate_full_flow_then_tamper")
        fixture.setUp()
        try:
            adir, _, _ = fixture._prepare_valid_audit()
            report = (adir / "report.md").read_text(encoding="utf-8")
            new_report, n = re.subn(
                r"(## 16\. 本次涉及的新术语及其解释\n)(.*?)(?=\n## 17\.)",
                r"\1\n本次未触发教学（默认只审计；用户可点名术语再讲）。\n",
                report, count=1, flags=re.S)
            self.assertEqual(n, 1)
            (adir / "report.md").write_text(new_report, encoding="utf-8")
            res = run_json(fixture.home, "validate", "--slug", "simple")
            self.assertTrue(res["valid"], res["errors"])
        finally:
            fixture.tearDown()


if __name__ == "__main__":
    unittest.main()
