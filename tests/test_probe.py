#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""闭环探针 probe：临时副本可逆注释 + 验证命令，不写目标目录；批准门禁与失败如实记录。"""
from __future__ import annotations

import json
import os
import shlex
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


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)
        self.proj = self.tmp / "proj"
        write(self.proj / "app.py", "def add(a, b):\n    return a + b\n")
        write(self.proj / "tests" / "test_app.py",
              "import unittest\nfrom app import add\n\n"
              "class T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n\n"
              "if __name__ == '__main__':\n    unittest.main()\n")
        self.good = shlex.join([sys.executable, "-m", "unittest", "discover", "-s", "tests"])
        self.bad = shlex.join([sys.executable, "-c", "import sys; sys.exit(3)"])
        self.before = (self.proj / "app.py").read_text(encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_print_commands_shows_plan_without_writing_or_running(self):
        out = json.loads(run_cli(self.home, "probe", "--slug", "p", "--target", str(self.proj),
                                 "--command", self.good, "--print-commands").stdout)
        self.assertTrue(out["approval_required"])
        self.assertEqual(out["file"], "app.py")
        self.assertEqual(out["comment"], "# auditkit probe")
        self.assertIn("unittest", " ".join(out["command"]))
        self.assertFalse((self.home / "audits" / "p" / "probe.json").exists())
        self.assertEqual((self.proj / "app.py").read_text(encoding="utf-8"), self.before)

    def test_unapproved_run_is_rejected(self):
        proc = run_cli(self.home, "probe", "--slug", "p", "--target", str(self.proj),
                       "--command", self.good, expect=2)
        self.assertIn("必须确认", proc.stderr)
        self.assertFalse((self.home / "audits" / "p" / "probe.json").exists())
        self.assertEqual((self.proj / "app.py").read_text(encoding="utf-8"), self.before)

    def test_probe_passes_and_target_untouched(self):
        out = json.loads(run_cli(self.home, "probe", "--slug", "p", "--target", str(self.proj),
                                 "--command", self.good, "--approve-commands", "--approved-by", "tester").stdout)
        self.assertTrue(out["probe_passed"])
        self.assertEqual(out["verdict"], "loop_proven")
        self.assertEqual(out["command"]["status"], "passed")
        self.assertEqual(out["command"]["exit_code"], 0)
        self.assertEqual(out["probe"]["file"], "app.py")
        self.assertTrue(out["probe"]["target_file_unchanged"])
        self.assertNotEqual(out["probe"]["original_sha256"], out["probe"]["modified_sha256_in_copy"])
        self.assertGreater(out["probe"]["copy"]["files"], 0)
        self.assertEqual(out["command_approval"]["approved_by"], "tester")
        # 目标文件未被修改；报告与归档已写入 audits/<slug>/
        self.assertEqual((self.proj / "app.py").read_text(encoding="utf-8"), self.before)
        adir = self.home / "audits" / "p"
        self.assertTrue((adir / "probe.json").exists())
        self.assertTrue((adir / "probes" / f"probe-{out['run_id']}.json").exists())

    def test_probe_failure_is_reported_honestly(self):
        proc = run_cli(self.home, "probe", "--slug", "p", "--target", str(self.proj),
                       "--command", self.bad, "--approve-commands", "--approved-by", "tester", expect=1)
        out = json.loads(proc.stdout)
        self.assertFalse(out["probe_passed"])
        self.assertEqual(out["verdict"], "loop_failed")
        self.assertEqual(out["command"]["status"], "failed")
        self.assertEqual(out["command"]["exit_code"], 3)
        self.assertTrue(out["probe"]["target_file_unchanged"])
        self.assertEqual((self.proj / "app.py").read_text(encoding="utf-8"), self.before)

    def test_probe_explicit_file_and_path_traversal_rejected(self):
        out = json.loads(run_cli(self.home, "probe", "--slug", "p", "--target", str(self.proj),
                                 "--command", self.good, "--file", "tests/test_app.py",
                                 "--approve-commands", "--approved-by", "tester").stdout)
        self.assertTrue(out["probe_passed"])
        self.assertEqual(out["probe"]["file"], "tests/test_app.py")
        self.assertEqual(out["probe"]["comment"], "# auditkit probe")
        proc = run_cli(self.home, "probe", "--slug", "trav", "--target", str(self.proj),
                       "--command", self.good, "--file", "../evil.py",
                       "--approve-commands", "--approved-by", "tester", expect=2)
        self.assertIn("探针文件", proc.stderr)

    def test_probe_timeout_is_recorded(self):
        slow = shlex.join([sys.executable, "-c", "import time; time.sleep(5)"])
        proc = run_cli(self.home, "probe", "--slug", "p", "--target", str(self.proj),
                       "--command", slow, "--timeout", "1",
                       "--approve-commands", "--approved-by", "tester", expect=1)
        out = json.loads(proc.stdout)
        self.assertFalse(out["probe_passed"])
        self.assertEqual(out["command"]["status"], "timeout")


if __name__ == "__main__":
    unittest.main()
