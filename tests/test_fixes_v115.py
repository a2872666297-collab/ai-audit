#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.15 缺陷修复回归：F-001 backup 自递归、F-002 collect --base 漏未跟踪新文件。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME / "tools"))
sys.path.insert(0, str(HOME / "tests"))

from _cli_runner import run_cli_fast  # noqa: E402
from auditlib.change_diff import _untracked_diffs, collect_git_diff, parse_unified_diff  # noqa: E402
from auditlib.change_review_core import collect_change_review  # noqa: E402


def _run_json(home: Path, *args: str, expect: int = 0) -> dict:
    return json.loads(run_cli_fast(home, *args, expect=expect).stdout)


def _git(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert p.returncode == 0, f"git {args} failed: {p.stderr}"
    return p.stdout


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "tester@example.com")
    _git(repo, "config", "user.name", "Tester")
    _git(repo, "config", "core.autocrlf", "false")


class BackupSelfRecursionFixTests(unittest.TestCase):
    def test_backup_with_home_inside_target_does_not_recurse(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "proj"
            (proj / "src").mkdir(parents=True)
            (proj / "README.md").write_text("# demo\n", encoding="utf-8")
            (proj / "src" / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
            # 模拟默认 home 位于被备份目标内：home = proj => adir = proj/audits/demo
            out = _run_json(proj, "backup", "--slug", "demo", "--target", str(proj), "--tag", "before-implement")
            self.assertEqual(out["files_total"], 2)
            broot = proj / "audits" / "demo" / "backups" / "before-implement"
            manifest = json.loads((broot / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(sorted(manifest["files"].keys()), ["README.md", "src/app.py"])
            self.assertFalse(any(k.startswith("audits/") for k in manifest["files"]),
                             "备份清单不得包含正在写入的备份目录或审计档案")
            self.assertTrue((broot / "files" / "src" / "app.py").is_file())
            self.assertFalse((broot / "files" / "audits").exists(), "不得出现备份目录自复制的嵌套 audits")

    def test_backup_with_external_home_still_backs_up_all_target_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            home = root / "home"
            (proj / "src").mkdir(parents=True)
            (proj / "README.md").write_text("# demo\n", encoding="utf-8")
            (proj / "src" / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
            out = _run_json(home, "backup", "--slug", "demo", "--target", str(proj), "--tag", "t1")
            self.assertEqual(out["files_total"], 2)
            manifest = json.loads((home / "audits" / "demo" / "backups" / "t1" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(sorted(manifest["files"].keys()), ["README.md", "src/app.py"])


class CollectBaseUntrackedFixTests(unittest.TestCase):
    def test_collect_git_diff_base_includes_untracked_new_files(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            _init_repo(repo)
            (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            _git(repo, "add", "calc.py")
            _git(repo, "commit", "-q", "-m", "init")

            (repo / "calc.py").write_text("def add(a, b):\n    return b + a\n", encoding="utf-8")
            (repo / "tests").mkdir()
            (repo / "tests" / "test_new.py").write_text("from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n", encoding="utf-8")

            diff_text, meta = collect_git_diff(repo, base="HEAD")
            self.assertEqual(meta["mode"], "base")
            self.assertEqual(meta["untracked_files"], ["tests/test_new.py"])
            self.assertIn("b/tests/test_new.py", diff_text)
            self.assertIn("calc.py", diff_text)
            parsed = parse_unified_diff(diff_text)
            paths = sorted(f["path"] for f in parsed["files"])
            self.assertEqual(paths, ["calc.py", "tests/test_new.py"])

    def test_untracked_diffs_exclude_paths_prevents_duplicates(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            _init_repo(repo)
            (repo / "new_a.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "new_b.py").write_text("y = 2\n", encoding="utf-8")
            diff_text, names = _untracked_diffs(repo, exclude={"new_a.py"})
            self.assertEqual(names, ["new_b.py"])
            self.assertNotIn("new_a.py", diff_text)
            self.assertIn("new_b.py", diff_text)

    def test_collect_change_review_base_counts_untracked_test_file(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            home = root / "home"
            _init_repo(repo)
            (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            _git(repo, "add", "calc.py")
            _git(repo, "commit", "-q", "-m", "init")

            (repo / "calc.py").write_text("def add(a, b):\n    return b + a\n", encoding="utf-8")
            (repo / "test_new.py").write_text("from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n", encoding="utf-8")

            rec = collect_change_review(
                home, target_arg=str(repo), slug_arg="proj", base="HEAD", goal="验证 --base 采集未跟踪新测试",
                allowed_paths=["calc.py", "test_new.py"], author="tester",
            )
            self.assertEqual(rec["summary"]["files_count"], 2)
            self.assertEqual(rec["summary"]["test_files_changed_count"], 1)
            self.assertEqual(rec["summary"]["code_files_changed_count"], 1)
            self.assertEqual(rec["cues"]["no_test_change"], False)
            self.assertEqual(rec["hard_blockers"], [])
            paths = sorted(f["path"] for f in rec["files"])
            self.assertEqual(paths, ["calc.py", "test_new.py"])


if __name__ == "__main__":
    unittest.main()
