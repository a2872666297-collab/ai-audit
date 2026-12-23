#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.5 Agent 工程实践线索测试：命中/未命中/脱敏/映射有效/不改门槛。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest

from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME / "tools"))

from auditlib.agent_practice import CUE_SPECS, agent_practice_payload  # noqa: E402
from auditlib.audit_deepchecks import _deepchecks_payload  # noqa: E402

RUBRIC = json.loads((HOME / "rubric" / "rubric.v1.json").read_text(encoding="utf-8"))


class AgentPracticeCueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = Path(self.tmp.name)

    def _write(self, rel: str, text: str):
        p = self.target / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def test_clean_project_has_no_cue(self):
        self._write("hello.py", "def add(a, b):\n    return a + b\n")
        d = agent_practice_payload(self.target)
        self.assertEqual(d["cue_found_count"], 0)
        self.assertTrue(all(c["status"] == "no_cue" for c in d["cues"]))
        self.assertIn("线索不是结论", d["note"])

    def test_cues_detected_with_files_and_lines(self):
        self._write("agent.py", "max_iterations = 5\ndef run_tool(payload):\n    params = {'input_schema': {'type': 'object'}}\n    return params\n")
        self._write("evals/eval_agent.py", "def test_trajectory():\n    assert tool_calls[0]['name'] == 'search'\n    held_out = True\n")
        self._write(".github/workflows/ci.yml", "steps:\n  - run: ruff check .\n  - run: pytest\n")
        d = agent_practice_payload(self.target)
        by = {c["id"]: c for c in d["cues"]}
        for cid in ("bounded_loop", "tool_contract", "trajectory_eval", "eval_isolation", "deterministic_gate"):
            self.assertEqual(by[cid]["status"], "cue_found", cid)
        hit = by["bounded_loop"]["hits"][0]
        self.assertEqual(hit["path"], "agent.py")
        self.assertEqual(hit["line"], 1)
        self.assertEqual(by["human_approval"]["status"], "no_cue")

    def test_snippets_are_redacted(self):
        self._write("agent.py", 'max_iterations = 3  # api_key = "sk-abcdefghijklmnopqrstuvwxyz123456"\n')
        d = agent_practice_payload(self.target)
        by = {c["id"]: c for c in d["cues"]}
        snippet = by["bounded_loop"]["hits"][0]["snippet"]
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz", snippet)

    def test_maps_to_existing_rubric_items(self):
        ids = {it["id"] for d in RUBRIC["dimensions"] for it in d["items"]}
        for spec in CUE_SPECS:
            self.assertTrue(spec["maps_to"], spec["id"])
            for mid in spec["maps_to"]:
                self.assertIn(mid, ids, f"{spec['id']} maps_to 未知检查项 {mid}")

    def test_deepchecks_keeps_required_and_threshold(self):
        self._write("app.py", "print('hi')\n")
        payload = _deepchecks_payload(self.target, "demo")
        self.assertIn("agent_practice", payload)
        self.assertEqual(len(payload["required_deep_checks"]), 10)
        req_ids = {x["id"] for x in payload["required_deep_checks"]}
        self.assertNotIn("agent_practice", req_ids)
        self.assertNotIn("tool_contract", req_ids)


if __name__ == "__main__":
    unittest.main()
