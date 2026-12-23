#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rubric 1.2 测试：新增 3 个 Agent/LLM 专项检查项、结构合法性与按 flags 激活。"""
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
NEW_ITEMS = {"test-trajectory": ("testing_evals", 2, {"has_agent", "has_llm"}),
             "test-eval-isolation": ("testing_evals", 1, {"has_llm", "has_agent"}),
             "data-memory-governance": ("data_state", 1, {"has_agent", "has_rag"})}
TRIGGER_POOL = {"has_llm", "has_agent", "has_multi_agent", "has_rag", "has_web", "has_db",
                "has_external_api", "has_batch_outputs", "has_generated_content", "has_financial_calc", "has_untrusted_input"}


def make_home(tmp: Path) -> Path:
    home = tmp / "home"
    (home / "rubric").mkdir(parents=True, exist_ok=True)
    shutil.copy(HOME / "rubric" / "rubric.v1.json", home / "rubric" / "rubric.v1.json")
    shutil.copy(HOME / "rubric" / "acceptance.v1.json", home / "rubric" / "acceptance.v1.json")
    (home / "learning").mkdir(exist_ok=True)
    shutil.copy(HOME / "learning" / "glossary.jsonl", home / "learning" / "glossary.jsonl")
    return home


def run_cli(home: Path, *args: str, expect: int = 0):
    proc = subprocess.run([sys.executable, str(TOOL), "--home", str(home), *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert proc.returncode == expect, f"cmd={args} rc={proc.returncode}\n{proc.stdout[:600]}\n{proc.stderr[:600]}"
    return proc


class RubricV12Tests(unittest.TestCase):
    def test_version_and_new_items(self):
        self.assertEqual(RUBRIC["version"], "1.2")
        all_items = {}
        for dim in RUBRIC["dimensions"]:
            for it in dim["items"]:
                all_items[it["id"]] = (dim["id"], it)
        for iid, (dim_id, weight, triggers) in NEW_ITEMS.items():
            self.assertIn(iid, all_items, iid)
            got_dim, it = all_items[iid]
            self.assertEqual(got_dim, dim_id)
            self.assertEqual(it["weight"], weight)
            self.assertEqual(set(it["trigger"]), triggers)
            self.assertTrue(it["title"].strip())

    def test_all_items_have_valid_source_trigger_and_unique_id(self):
        catalog = set(RUBRIC["sources_catalog"].keys())
        seen = set()
        for dim in RUBRIC["dimensions"]:
            for it in dim["items"]:
                self.assertNotIn(it["id"], seen, f"重复 id: {it['id']}")
                seen.add(it["id"])
                self.assertIn(it["source"], catalog, f"{it['id']} source 不在 sources_catalog")
                self.assertGreater(it["weight"], 0, it["id"])
                for t in (it.get("trigger") or []):
                    self.assertIn(t, TRIGGER_POOL, f"{it['id']} 触发值未知: {t}")

    def test_checklist_activates_new_items_for_agent_project(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            home = make_home(tmp)
            adir = home / "audits" / "demo"
            adir.mkdir(parents=True)
            profile = {"slug": "demo", "type": "agent-system", "business_goal": "demo",
                       "flags": {"has_agent": {"value": True}, "has_llm": {"value": True}}, "suggested_template": "T-SOFT",
                       "suggested_preset": "default"}
            (adir / "profile.json").write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")
            run_cli(home, "checklist", "--slug", "demo")
            scoring = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
            self.assertEqual(scoring["rubric_version"], "1.2")
            ids = {it["id"] for dim in scoring["dimensions"].values() for it in dim["items"]}
            for iid in NEW_ITEMS:
                self.assertIn(iid, ids, f"has_agent/has_llm 项目应激活 {iid}")
            plain = {"slug": "plain", "type": "general-software", "business_goal": "plain",
                     "flags": {}, "suggested_template": "T-SOFT", "suggested_preset": "default"}
            adir2 = home / "audits" / "plain"
            adir2.mkdir(parents=True)
            (adir2 / "profile.json").write_text(json.dumps(plain, ensure_ascii=False), encoding="utf-8")
            run_cli(home, "checklist", "--slug", "plain")
            scoring2 = json.loads((adir2 / "scoring.json").read_text(encoding="utf-8"))
            ids2 = {it["id"] for dim in scoring2["dimensions"].values() for it in dim["items"]}
            for iid in NEW_ITEMS:
                self.assertNotIn(iid, ids2, f"无相关 flags 的项目不应激活 {iid}")


if __name__ == "__main__":
    unittest.main()
