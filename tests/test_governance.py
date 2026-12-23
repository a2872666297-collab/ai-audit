#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""治理回归：画像启发式不误判、文档命令提取、round 超限提醒与交付索引。"""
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


def make_home(tmp: Path) -> Path:
    home = tmp / "home"
    (home / "rubric").mkdir(parents=True, exist_ok=True)
    for name in ("rubric.v1.json", "acceptance.v1.json"):
        shutil.copy(HOME / "rubric" / name, home / "rubric" / name)
    (home / "learning").mkdir(exist_ok=True)
    shutil.copy(HOME / "learning" / "glossary.jsonl", home / "learning" / "glossary.jsonl")
    shutil.copy(HOME / "config.json", home / "config.json")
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


class GovernanceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def test_flags_ignore_tests_fixtures_and_message_strings(self):
        p = self.tmp / "proj"
        write(p / "README.md", "# 工具\n")
        # 生产文件里出现依赖名清单/中文提示/正则定义，但并没有真的使用 LLM/内容生成
        write(p / "dep_names.py", 'LLM_DEP = ["openai", "anthropic", "chromadb"]\n'
                                  'def help_text():\n    return "改写说明文案，成本口径见文档"\n')
        # 测试夹具里真的写了 openai 调用，也不应算生产行为
        write(p / "tests" / "test_fake.py", "import openai\nclient = openai.OpenAI()\n")
        write(p / "app.py", "def add(a, b):\n    return a + b\n")
        run_json(self.home, "scan", "--target", str(p), "--slug", "p")
        out = run_json(self.home, "flags", "--slug", "p")
        flags = out["active_flags"]
        for f in ("has_llm", "has_agent", "has_multi_agent", "has_rag", "has_web", "has_db", "has_external_api", "has_generated_content"):
            self.assertNotIn(f, flags, f"{f} 不应被依赖名清单/夹具/提示字符串触发")
        # 真实生产代码 import 仍能识别
        q = self.tmp / "real"
        write(q / "app.py", "from openai import OpenAI\nclient = OpenAI()\n")
        run_json(self.home, "scan", "--target", str(q), "--slug", "real")
        out2 = run_json(self.home, "flags", "--slug", "real")
        self.assertIn("has_llm", out2["active_flags"])

    def test_documented_commands_include_module_forms_and_fenced_blocks(self):
        p = self.tmp / "doc"
        write(p / "README.md", "# demo\n\n校验：`python tools/check.py --verify`\n\n```bash\npython -m unittest discover -s tests\npython -m pytest -q\n```\n")
        write(p / "tools" / "check.py", "print('ok')\n")
        run_json(self.home, "scan", "--target", str(p), "--slug", "d")
        run_json(self.home, "flags", "--slug", "d")
        run_json(self.home, "deepchecks", "--slug", "d", "--target", str(p))
        dc = json.loads((self.home / "audits" / "d" / "deepchecks.json").read_text(encoding="utf-8"))
        cmds = " | ".join(c["command"] for c in dc["documented_commands"])
        self.assertIn("python -m unittest discover -s tests", cmds)
        self.assertIn("python -m pytest -q", cmds)
        self.assertIn("python tools/check.py --verify", cmds)

    def _fake_round_inputs(self, slug: str):
        adir = self.home / "audits" / slug
        write(adir / "scoring.json", json.dumps({"project": {"composite_preset": "default"}, "output": {"template": "T-SOFT"}}))
        write(adir / "scores.json", json.dumps({
            "rubric_version": "1.1", "scores": {"A": {"value": 60}, "B": {"value": 60}, "C": {"value": 90}, "S": {"value": 65}},
            "completeness": {"status": "complete"}, "verdict": {"code": "fail", "raw_grade": "C", "effective_grade": "C"},
            "findings_summary": {"open_p0_count": 0}, "alerts": []}))
        write(adir / "report.md", "# 报告\n")
        return adir

    def test_round_save_warns_after_max_rounds(self):
        self._fake_round_inputs("r")
        for i in range(1, 6):
            out = run_json(self.home, "round", "--slug", "r", "--save", "--note", f"round {i}")
            self.assertNotIn("max_rounds_exceeded", out["saved"])
        proc = run_cli(self.home, "round", "--slug", "r", "--save", "--note", "round 6")
        out = json.loads(proc.stdout)
        self.assertIn("max_rounds_exceeded", out["saved"])
        self.assertEqual(out["saved"]["max_rounds_exceeded"]["max_rounds"], 5)
        self.assertIn("max_rounds", proc.stderr)

    def test_delivery_index_and_deepchecks_recognition(self):
        adir = self._fake_round_inputs("idx")
        write(adir / "evidence.jsonl", '{"id":"E-001","claim":"x"}\n')
        run_json(self.home, "round", "--slug", "idx", "--save", "--note", "r1")
        idx = json.loads((self.home / "audits" / "index.json").read_text(encoding="utf-8"))
        self.assertIn("idx", idx["audits"])
        self.assertEqual(idx["topics"]["idx"]["manifestPath"], "audits/idx/manifest.json")
        manifest = json.loads((adir / "manifest.json").read_text(encoding="utf-8"))
        self.assertTrue(any(a["role"] == "report" for a in manifest["artifacts"]))
        self.assertTrue(all(len(a["sha256"]) == 64 for a in manifest["artifacts"]))
        # deepchecks 能把 audits/index.json 识别为交付索引
        write(self.home / "app.py", "def f():\n    return 1\n")
        run_json(self.home, "scan", "--target", str(self.home), "--slug", "selfcheck")
        run_json(self.home, "flags", "--slug", "selfcheck")
        run_json(self.home, "deepchecks", "--slug", "selfcheck", "--target", str(self.home))
        dc = json.loads((self.home / "audits" / "selfcheck" / "deepchecks.json").read_text(encoding="utf-8"))
        self.assertTrue(dc["delivery_index"]["index_found"])
        self.assertEqual(dc["delivery_index"]["current_index"], "audits/index.json")
        self.assertIn("audits/idx/report.md", dc["delivery_index"]["primary_deliverables"])


if __name__ == "__main__":
    unittest.main()
