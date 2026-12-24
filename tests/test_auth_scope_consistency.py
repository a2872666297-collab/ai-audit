#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""授权有效期两路径一致性、gitignore 不豁免源码范围、IMPLEMENT 复核排除自审的 CLI 回归。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME / "tools"))
sys.path.insert(0, str(HOME / "tests"))

from auditlib.verification_rollback import _authorization_state  # noqa: E402
import test_self_slimming as _tsl  # noqa: E402
from test_self_slimming import authorize, git, make_git_target, run_cli, write_json  # noqa: E402


def _set_expires(adir: Path, value) -> None:
    ap = adir / "authorization.json"
    auth = json.loads(ap.read_text(encoding="utf-8"))
    if value is None:
        auth.pop("expires_at", None)
    else:
        auth["expires_at"] = value
    ap.write_text(json.dumps(auth, ensure_ascii=False, indent=2), encoding="utf-8")


class ExpiresAtConsistencyTests(unittest.TestCase):
    def test_invalid_expires_at_rejected_by_both_paths_real_cli(self):
        with tempfile.TemporaryDirectory() as td:
            proj = make_git_target(Path(td))
            home = Path(td) / "home-out"
            authorize(home, "app", ["src/app.py"], target=proj)
            adir = home / "audits" / "app"
            for bad in ("this-is-not-a-date", "2026/12/25", "2026-13-40"):
                _set_expires(adir, bad)
                _a, _r, problems = _authorization_state(adir, "app")
                self.assertTrue(any("expires_at 不是合法 ISO 时间" in x for x in problems), (bad, problems))
                p = run_cli(home, "apply-check", "--slug", "app", "--target", proj)
                self.assertNotEqual(p.returncode, 0, f"{bad} 在 apply-check 中被错误放行: {p.stdout[:300]}")
                self.assertIn("expires_at", p.stderr)

    def test_valid_future_missing_and_expired_dates_behave_consistently(self):
        with tempfile.TemporaryDirectory() as td:
            proj = make_git_target(Path(td))
            home = Path(td) / "home-out"
            authorize(home, "app", ["src/app.py"], target=proj)
            adir = home / "audits" / "app"
            _set_expires(adir, "2999-12-31T23:59:59+08:00")
            p1 = run_cli(home, "apply-check", "--slug", "app", "--target", proj)
            self.assertEqual(p1.returncode, 0, p1.stderr)
            self.assertTrue(json.loads(p1.stdout)["within_scope"])

            _set_expires(adir, None)
            p2 = run_cli(home, "apply-check", "--slug", "app", "--target", proj)
            self.assertEqual(p2.returncode, 0, p2.stderr)

            _set_expires(adir, "2020-01-01T00:00:00+00:00")
            _a, _r, problems = _authorization_state(adir, "app")
            self.assertTrue(any("授权已过期" in x for x in problems))
            p3 = run_cli(home, "apply-check", "--slug", "app", "--target", proj)
            self.assertNotEqual(p3.returncode, 0)
            self.assertIn("授权已过期", p3.stderr)

    def test_validate_implement_rejects_invalid_expires_at_via_live_scope_recheck(self):
        with tempfile.TemporaryDirectory() as td:
            helper = _tsl.ValidateImplementKindTests()
            home, _t, adir = helper._build_archive(Path(td), slug="vbad", close_all=True)
            ok = run_cli(home, "validate", "--slug", "vbad", "--kind", "implement")
            self.assertEqual(ok.returncode, 0, ok.stdout)

            _set_expires(adir, "not-an-iso-date")
            p = run_cli(home, "validate", "--slug", "vbad", "--kind", "implement")
            self.assertEqual(p.returncode, 1, p.stdout)
            doc = json.loads(p.stdout)
            self.assertFalse(doc["valid"])
            self.assertTrue(any("expires_at" in e for e in doc["errors"]), doc["errors"])


class GitignoreNoSourceHidingTests(unittest.TestCase):
    def _setup_gitignored_target(self, root: Path):
        proj = make_git_target(root)
        (proj / ".gitignore").write_text("audits/\n*.gen.py\ngenerated/\n", encoding="utf-8")
        git(proj, "add", ".gitignore")
        git(proj, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "ignore patterns")
        home = root / "home-out"
        authorize(home, "app", ["src/app.py"], target=proj)
        (proj / "src" / "app.py").write_text("v = 2\n", encoding="utf-8")
        (proj / "foo.gen.py").write_text("hidden = True\n", encoding="utf-8")
        (proj / "generated").mkdir()
        (proj / "generated" / "hidden_tool.py").write_text("hidden2 = True\n", encoding="utf-8")
        return home, proj

    def test_untracked_gitignored_source_files_are_flagged(self):
        with tempfile.TemporaryDirectory() as td:
            home, proj = self._setup_gitignored_target(Path(td))
            p = run_cli(home, "apply-check", "--slug", "app", "--target", proj)
            self.assertEqual(p.returncode, 1, p.stdout)
            doc = json.loads(p.stdout)
            self.assertFalse(doc["within_scope"])
            self.assertIn("foo.gen.py", doc["added"])
            self.assertIn("foo.gen.py", doc["violations"])
            self.assertIn("generated/hidden_tool.py", doc["violations"])
            self.assertNotIn("foo.gen.py", doc["ignored_paths"])

    def test_explicit_exclude_records_ignored_transparently_and_adir_exempt(self):
        with tempfile.TemporaryDirectory() as td:
            home, proj = self._setup_gitignored_target(Path(td))
            for _ in range(2):
                p = run_cli(home, "apply-check", "--slug", "app", "--target", proj,
                            "--exclude", "*.gen.py", "--exclude", "generated/*")
                self.assertEqual(p.returncode, 0, p.stdout)
                doc = json.loads(p.stdout)
                self.assertTrue(doc["within_scope"])
                self.assertEqual(doc["violations"], [])
                self.assertIn("foo.gen.py", doc["ignored_paths"])
                self.assertIn("generated/hidden_tool.py", doc["ignored_paths"])


class SelfSameContextNotIndependentPassTests(unittest.TestCase):
    def _submit_self_review(self, home: Path, root: Path, slug: str, level: str) -> None:
        rent = {
            "stage": "initial", "author": "author-main", "reviewer": f"self-review-{level}",
            "reviewer_context": "作者在同一对话上下文里的自审检查", "independence_level": level,
            "scope": ["src/app.py"], "verdict": "pass",
            "notes": "同上下文自审通过（明确不能冒充独立复核）。", "evidence": ["E-1"],
            "verified_findings": [], "findings_found": [],
        }
        rp = root / f"self-rev-{slug}-{abs(hash(level)) % 100000}.json"
        write_json(rp, rent)
        p = run_cli(home, "review", "--slug", slug, "--entry", rp)
        self.assertEqual(p.returncode, 0, f"官方 review 写入 {level} 记录应成功: {p.stderr}")

    def test_self_same_context_and_alias_not_accepted_as_pass_review(self):
        for idx, level in enumerate(("self_same_context", "同上下文自审")):
            with self.subTest(level=level), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                helper = _tsl.ValidateImplementKindTests()
                home, _t, _adir = helper._build_archive(root, slug=f"s{idx}", close_all=False)
                self._submit_self_review(home, root, f"s{idx}", level)
                p = run_cli(home, "validate", "--slug", f"s{idx}", "--kind", "implement")
                self.assertEqual(p.returncode, 1, p.stdout)
                doc = json.loads(p.stdout)
                self.assertFalse(doc["valid"])
                self.assertTrue(any("自审" in e or "独立复核" in e for e in doc["errors"]), doc["errors"])

    def test_independent_levels_pass_review_accepted(self):
        for idx, level in enumerate(("same_model_independent_context", "同模型独立上下文")):
            with self.subTest(level=level), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                helper = _tsl.ValidateImplementKindTests()
                home, _t, _adir = helper._build_archive(root, slug=f"i{idx}", close_all=False)
                self._submit_self_review(home, root, f"i{idx}", level)
                p = run_cli(home, "validate", "--slug", f"i{idx}", "--kind", "implement")
                self.assertEqual(p.returncode, 0, p.stdout)
                self.assertTrue(json.loads(p.stdout)["valid"])


class ValidateExcludePassthroughTests(unittest.TestCase):
    def test_validate_implement_forwards_explicit_exclude_transparently(self):
        with tempfile.TemporaryDirectory() as td:
            helper = _tsl.ValidateImplementKindTests()
            home, target, _adir = helper._build_archive(Path(td), slug="vex", close_all=True)
            # 未授权位置放本地产物（模拟本地 agent 记忆文件改动）：不传 --exclude 应拒绝，显式 --exclude 后通过
            (target / "local_runtime.md").write_text("local agent note\n", encoding="utf-8")
            p0 = run_cli(home, "validate", "--slug", "vex", "--kind", "implement")
            self.assertEqual(p0.returncode, 1, p0.stdout)
            self.assertFalse(json.loads(p0.stdout)["valid"])

            p1 = run_cli(home, "validate", "--slug", "vex", "--kind", "implement", "--exclude", "local_runtime.md")
            self.assertEqual(p1.returncode, 0, p1.stdout)
            self.assertTrue(json.loads(p1.stdout)["valid"])

            # --exclude 不能掩盖其他未排除的源码越界
            (target / "README.md").write_text("# still out of scope\n", encoding="utf-8")
            p2 = run_cli(home, "validate", "--slug", "vex", "--kind", "implement", "--exclude", "local_runtime.md")
            self.assertEqual(p2.returncode, 1)
            self.assertFalse(json.loads(p2.stdout)["valid"])


if __name__ == "__main__":
    unittest.main()
