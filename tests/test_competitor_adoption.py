#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""竞品吸收首版：OCR 导入只是候选线索；git 热点只是只读排查顺序线索。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME / "tools"))

from auditlib.core import AuditError, walk_and_hash  # noqa: E402
from auditlib.change_review_core import (  # noqa: E402
    collect_change_review, load_review, save_review,
)
from auditlib.change_external import import_opencode_review  # noqa: E402
from auditlib.change_adjudicate import adjudicate_change_review  # noqa: E402
from auditlib.change_finalize import render_markdown  # noqa: E402
from auditlib.hotspots import analyze_hotspots  # noqa: E402


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def git(repo: Path, *args: str, date: str | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    if date:
        env["GIT_AUTHOR_DATE"] = date
        env["GIT_COMMITTER_DATE"] = date
    return subprocess.run(
        ["git", "-C", str(repo), *args], env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60,
    )


def make_git_target(base: Path, name: str = "app") -> Path:
    repo = base / name
    repo.mkdir(parents=True)
    for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        p = git(repo, *args)
        assert p.returncode == 0, p.stderr
    write(repo / "calc.py", "def add(a, b):\n    return a + b\n")
    write(repo / "README.md", "# Demo\n")
    assert git(repo, "add", "-A").returncode == 0
    p = git(repo, "commit", "-qm", "init")
    assert p.returncode == 0, p.stderr
    return repo


def ocr_payload(comments=None, status="success", **extra) -> dict:
    out = {
        "status": status,
        "summary": {
            "files_reviewed": 1, "comments": len(comments or []), "total_tokens": 321,
            "input_tokens": 300, "output_tokens": 21, "elapsed": "2s",
        },
        "llm": {"provider": "demo", "model": "demo-model"},
        "comments": comments or [],
        "warnings": [],
    }
    out.update(extra)
    return out


class ExternalReviewImportTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.target = make_git_target(self.tmp)
        write(self.target / "calc.py", "def add(a, b):\n    return a - b\n")
        self.rec = collect_change_review(self.home, target_arg=str(self.target), goal="修复计算")
        self.cr_id = self.rec["cr_id"]

    def tearDown(self):
        self._tmp.cleanup()

    def _write_ocr(self, payload: dict, name: str = "ocr.json") -> Path:
        p = self.tmp / name
        p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return p

    def test_import_is_advisory_redacted_and_does_not_overwrite_verdict(self):
        rec = load_review(self.home, self.rec["slug"], self.cr_id)
        rec["rule_verdict"] = {"status": "BLOCKED", "verdict": "insufficient_evidence"}
        rec["final"] = {
            "verdict": "insufficient_evidence", "verdict_label": "证据不足",
            "basis": "diff_static_only", "verified_by_tests": False,
            "reviewer": "r", "independent_review": True, "notes": "preserve me",
        }
        save_review(self.home, self.rec["slug"], rec)
        before = load_review(self.home, self.rec["slug"], self.cr_id)
        secret = "sk-" + "A" * 32
        raw = ocr_payload([
            {"path": "calc.py", "start_line": 2, "end_line": 2, "severity": "high", "category": "bug",
             "content": "疑似回归；api_key=" + secret, "suggestion_code": "return a + b"},
            {"path": "../outside.py", "start_line": 1, "end_line": 1, "severity": "low",
             "category": "other", "content": "非法相对路径线索"},
            {"path": "untouched.py", "start_line": 0, "end_line": 0, "content": "不在本次改动里"},
        ])
        ocr_file = self._write_ocr(raw)
        payload, artifact, duplicate = import_opencode_review(
            self.home, self.rec["slug"], self.cr_id, str(ocr_file)
        )
        after = load_review(self.home, self.rec["slug"], self.cr_id)
        self.assertFalse(duplicate)
        self.assertTrue(payload["advisory_only"])
        self.assertEqual(payload["gate_effect"], "none")
        self.assertFalse(payload["verdict_is_final"])
        self.assertEqual(payload["candidate_count"], 3)
        self.assertEqual(payload["review"]["summary"]["total_tokens"], 321)
        self.assertEqual(payload["review"]["llm"]["model"], "demo-model")
        self.assertTrue(payload["diff_matches_current_at_import"])
        self.assertFalse(payload["ocr_diff_alignment_verified"])
        cands = payload["candidates"]
        self.assertNotIn(secret, json.dumps(payload, ensure_ascii=False))
        self.assertIn("[REDACTED]", cands[0]["content"])
        self.assertTrue(cands[0]["on_collected_changed_files"])
        self.assertTrue(cands[0]["location_valid"])
        self.assertFalse(cands[0]["verified"])
        self.assertFalse(cands[1]["path_valid"])
        self.assertFalse(cands[1]["on_collected_changed_files"])
        self.assertFalse(cands[2]["on_collected_changed_files"])
        self.assertEqual(after["rule_verdict"], before["rule_verdict"])
        self.assertEqual(after["final"], before["final"])
        self.assertEqual(after["verify"], before["verify"])
        self.assertEqual(len(after["external_reviews"]), 1)
        self.assertIn("external_review_imported", [h["event"] for h in after["history"]])
        self.assertTrue(artifact.is_file())
        self.assertTrue(str(artifact).startswith(str(self.home)))
        on_disk = json.loads(artifact.read_text(encoding="utf-8"))
        self.assertNotIn(secret, artifact.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["candidates"][1]["path"], "../outside.py")
        md = render_markdown(after)
        self.assertIn("可选外部审查线索（不参与裁决）", md)
        self.assertIn("gate_effect=none", md)

    def test_cli_duplicate_is_idempotent_and_adjudicate_unchanged(self):
        from _cli_runner import run_cli_fast

        before = adjudicate_change_review(self.home, self.rec["slug"], self.cr_id)
        ocr_file = self._write_ocr(ocr_payload([
            {"path": "calc.py", "start_line": 2, "end_line": 2, "content": "候选问题"}
        ]))
        p1 = run_cli_fast(self.home, "review-change", "external-review",
                          "--cr-id", self.cr_id, "--input", str(ocr_file))
        out1 = json.loads(p1.stdout)
        p2 = run_cli_fast(self.home, "review-change", "external-review",
                          "--cr-id", self.cr_id, "--input", str(ocr_file))
        out2 = json.loads(p2.stdout)
        self.assertTrue(out1["advisory_only"])
        self.assertEqual(out1["gate_effect"], "none")
        self.assertEqual(out1["candidate_count"], 1)
        self.assertFalse(out1["duplicate_import"])
        self.assertTrue(out2["duplicate_import"])
        self.assertEqual(out1["external_review_id"], out2["external_review_id"])
        rec = load_review(self.home, self.rec["slug"], self.cr_id)
        self.assertEqual(len(rec["external_reviews"]), 1)
        after = adjudicate_change_review(self.home, self.rec["slug"], self.cr_id)
        self.assertEqual(after["status"], before["status"])
        self.assertEqual(after["status"], "BLOCKED")

    def test_partial_empty_result_is_not_called_clean_and_bad_json_fails_clearly(self):
        partial = self._write_ocr(ocr_payload([], status="partial"), "partial.json")
        payload, _, _ = import_opencode_review(self.home, self.rec["slug"], self.cr_id, str(partial))
        self.assertFalse(payload["empty_success_comments"])
        self.assertEqual(payload["candidate_count"], 0)
        warned = self._write_ocr(ocr_payload([], status="success", warnings=[{"message": "partial coverage"}]),
                                "warned.json")
        warned_payload, _, _ = import_opencode_review(self.home, self.rec["slug"], self.cr_id, str(warned))
        self.assertFalse(warned_payload["empty_success_comments"])
        bad = self.tmp / "bad.json"
        bad.write_text('{"status":"success"}', encoding="utf-8")
        with self.assertRaisesRegex(AuditError, "comments"):
            import_opencode_review(self.home, self.rec["slug"], self.cr_id, str(bad))

    def test_v115_terminal_state_shapes_are_read_correctly(self):
        complete = self._write_ocr(
            ocr_payload([], status="complete", manifest={"terminal_state": "complete"}), "v115-complete.json"
        )
        payload, _, _ = import_opencode_review(self.home, self.rec["slug"], self.cr_id, str(complete))
        self.assertTrue(payload["empty_success_comments"])
        self.assertTrue(payload["review"]["run_completed"])
        self.assertEqual(payload["review"]["terminal_state"], "complete")

        partial_manifest = self._write_ocr(
            ocr_payload([], status="complete", manifest={"terminal_state": "partial"}), "v115-partial.json"
        )
        partial_payload, _, _ = import_opencode_review(self.home, self.rec["slug"], self.cr_id, str(partial_manifest))
        self.assertFalse(partial_payload["empty_success_comments"])
        self.assertFalse(partial_payload["review"]["run_completed"])

        failed = self._write_ocr(
            {"status": "failed", "comments": None, "manifest": {"terminal_state": "failed"},
             "message": "review failed: all 1 file review(s) failed"},
            "v115-failed.json",
        )
        with self.assertRaisesRegex(AuditError, "terminal_state=failed"):
            import_opencode_review(self.home, self.rec["slug"], self.cr_id, str(failed))

    def test_changed_worktree_and_proposal_are_rejected(self):
        ocr_file = self._write_ocr(ocr_payload([]), "empty.json")
        write(self.target / "calc.py", "def add(a, b):\n    return a * b\n")
        with self.assertRaisesRegex(AuditError, "已经变化"):
            import_opencode_review(self.home, self.rec["slug"], self.cr_id, str(ocr_file))
        prop = self.tmp / "proposal.md"
        prop.write_text("只改方案，还没代码。", encoding="utf-8")
        rec2 = collect_change_review(self.home, target_arg=str(self.target), proposal_file=str(prop))
        with self.assertRaisesRegex(AuditError, "方案评审"):
            import_opencode_review(self.home, rec2["slug"], rec2["cr_id"], str(ocr_file))


class HotspotLensTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
            p = git(self.repo, *args)
            assert p.returncode == 0, p.stderr

    def tearDown(self):
        self._tmp.cleanup()

    def _commit(self, message: str, date: str | None = None):
        p = git(self.repo, "add", "-A")
        self.assertEqual(p.returncode, 0, p.stderr)
        p = git(self.repo, "commit", "-qm", message, date=date)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_git_hotspots_are_read_only_hints_and_exclude_old_and_test_files(self):
        old = "2000-01-01T00:00:00+00:00"
        write(self.repo / "old.py", "print('old')\n")
        write(self.repo / "main.py", "def work():\n    return 1\n")
        write(self.repo / "small.py", "x = 1\n")
        self._commit("initial", old)
        for n in range(3):
            write(self.repo / "main.py", "def work():\n    return 1\n" + "x = 1\n" * (n + 1))
            self._commit(f"change main {n}")
        write(self.repo / "small.py", "x = 2\n")
        self._commit("change small")
        write(self.repo / "tests" / "test_main.py", "def test_x():\n    assert True\n")
        self._commit("add test")
        (self.repo / "binary.py").write_bytes(b"\x00\x01\x02\x03")
        self._commit("binary change")
        before = walk_and_hash(self.repo)[1]
        out = analyze_hotspots("demo", self.repo, days=180, limit=10)
        after = walk_and_hash(self.repo)[1]
        self.assertEqual(before, after)
        self.assertTrue(out["available"])
        self.assertTrue(out["advisory_only"])
        self.assertFalse(out["affects_scores"])
        self.assertFalse(out["affects_gate"])
        self.assertFalse(out["counts_as_shared_audit_evidence"])
        paths = [h["path"] for h in out["hotspots"]]
        self.assertNotIn("old.py", paths)
        self.assertNotIn("tests/test_main.py", paths)
        self.assertNotIn("binary.py", paths)
        top = out["hotspots"][0]
        self.assertEqual(top["path"], "main.py")
        self.assertEqual(top["commit_count"], 3)
        self.assertEqual(top["current_loc"], 5)
        self.assertGreater(top["churn_added"], 0)
        self.assertAlmostEqual(out["hotspots"][1]["hotspot_rank_index"], 1.0, places=3)
        self.assertIn("CodeScene public Hotspots guide", out["method"]["name"])
        self.assertIn("不是 CodeScene", out["note"])
        self.assertEqual(out["window"]["days"], 180)

        from _cli_runner import run_cli_fast
        p = run_cli_fast(self.home, "hotspots", "--slug", "demo", "--target", str(self.repo),
                         "--days", "180", "--limit", "2")
        view = json.loads(p.stdout)
        self.assertEqual(view["slug"], "demo")
        self.assertEqual(len(view["hotspots"]), 2)
        self.assertFalse(view["affects_scores"])
        artifact = self.home / "audits" / "demo" / "hotspots.json"
        self.assertTrue(artifact.is_file())
        saved = json.loads(artifact.read_text(encoding="utf-8"))
        self.assertEqual(saved["head"], out["head"])

    def test_non_git_is_unavailable_not_reported_as_zero_risk(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        write(plain / "a.py", "x = 1\n")
        out = analyze_hotspots("plain", plain, days=180, limit=5)
        self.assertFalse(out["available"])
        self.assertEqual(out["reason"], "not_a_git_worktree")
        self.assertEqual(out["hotspots"], [])
        self.assertFalse(out["affects_scores"])
        self.assertFalse(out["counts_as_shared_audit_evidence"])

    def test_invalid_window_or_limit_is_rejected(self):
        with self.assertRaises(AuditError):
            analyze_hotspots("demo", self.repo, days=0)
        with self.assertRaises(AuditError):
            analyze_hotspots("demo", self.repo, limit=101)


class AdoptionDocsTests(unittest.TestCase):
    def test_boundaries_and_usage_are_publicly_documented(self):
        doc = (HOME / "docs" / "竞品吸收-首版.md").read_text(encoding="utf-8")
        for phrase in ("advisory_only: true", "gate_effect", "verified", "不会安装", "Code Health",
                       "没有实测", "还没有实测", "AGPL", "a5f10efa"):
            self.assertIn(phrase, doc)
        ref = (HOME / "docs" / "命令参考.md").read_text(encoding="utf-8")
        self.assertIn("external-review", ref)
        self.assertIn("hotspots", ref)
        skill = (HOME / "skills" / "ai-audit" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("review-change external-review", skill)
        self.assertIn("auditkit hotspots", skill)
        self.assertIn("不改变 `rule_verdict`", doc)


if __name__ == "__main__":
    unittest.main()
