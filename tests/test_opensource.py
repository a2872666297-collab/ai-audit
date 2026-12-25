#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""auditkit opensource 测试：只读演练、敏感命中、脱敏、放行、git 初始化与 zip。"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HOME = Path(__file__).resolve().parent.parent
TOOL = HOME / "tools" / "auditkit.py"
WRAPPER = HOME / "tools" / "make_open_source.py"

if str(HOME / "tools") not in sys.path:
    sys.path.insert(0, str(HOME / "tools"))

# 运行时拼接，避免本测试文件本身看起来像含真实密钥/真实用户路径
FAKE_KEY = "sk-" + "abcdefghijklmnopqrstuvwx123456"
FAKE_PATH = "C:" + "\\Users\\" + "alice\\proj"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


def run_kit(*args: str, expect: int | None = None, cwd: Path | None = None):
    proc = subprocess.run(
        [sys.executable, str(TOOL), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        cwd=str(cwd) if cwd else None,
    )
    if expect is not None:
        assert proc.returncode == expect, (
            f"rc={proc.returncode} args={args}\nSTDOUT={proc.stdout[:1200]}\nSTDERR={proc.stderr[:1200]}")
    return proc


class OpenSourceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.proj = self.tmp / "proj"
        write(self.proj / "README.md", "# Demo project\n\nA demo.\n")
        write(self.proj / "src" / "app.py", "print('ok')\n")
        write(self.proj / ".env", "TOKEN=supersecretvalue\n")
        write(self.proj / "src" / "creds.py", "API_KEY = '" + FAKE_KEY + "'\n")
        write(self.proj / "notes.txt", "data at " + FAKE_PATH + "\n")
        write(self.proj / "__pycache__" / "x.pyc", "junk")
        write(self.proj / "node_modules" / "pkg" / "index.js", "x")
        write(self.proj / ".pytest_cache" / "v" / "x", "x")
        write(self.proj / ".workbuddy" / "memory" / "log.md", "internal notes\n")
        write(self.proj / ".git" / "config", "[core]\n\trepositoryformatversion = 0\n")
        write(self.proj / ".gitignore", "ignored/\n*.tmp\n!important.tmp\n")
        write(self.proj / "ignored" / "x.txt", "x")
        write(self.proj / "debug.log", "log")
        write(self.proj / "cache.tmp", "tmp")
        write(self.proj / "important.tmp", "keep me\n")

    def tearDown(self):
        self._tmp.cleanup()

    def test_dry_run_is_read_only_and_reports_findings(self):
        before = snapshot(self.proj)
        out = self.tmp / "out"
        proc = run_kit("opensource", "--target", str(self.proj), "--out", str(out), expect=0)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["mode"], "dry-run")
        self.assertFalse(payload["applied"])
        self.assertFalse(out.exists())
        self.assertEqual(snapshot(self.proj), before, "dry-run 不得改动源目录")

        excluded = {e["path"]: e["reason"] for e in payload["excluded"]}
        self.assertEqual(excluded.get(".env"), "sensitive_name")
        self.assertEqual(excluded.get(".git"), "default_exclude_dir")
        self.assertEqual(excluded.get("node_modules"), "default_exclude_dir")
        self.assertEqual(excluded.get(".workbuddy"), "default_exclude_dir")
        self.assertEqual(excluded.get("ignored"), "gitignore")
        self.assertEqual(excluded.get("cache.tmp"), "gitignore")
        self.assertEqual(excluded.get("debug.log"), "default_exclude_file")
        included = {r["path"] for r in payload["included"]}
        self.assertIn("important.tmp", included)       # .gitignore 的 ! 取反生效
        self.assertNotIn(".env", included)
        self.assertNotIn("src/creds.py", {e["path"] for e in payload["excluded"]})

        kinds = {(f["path"], f["kind"]) for f in payload["findings"]}
        self.assertIn(("src/creds.py", "secret"), kinds)
        self.assertIn(("notes.txt", "local_path"), kinds)
        self.assertGreater(payload["summary"]["blocking"], 0)
        # 报告只给打码预览，不得泄漏完整密钥/用户名
        self.assertNotIn(FAKE_KEY, proc.stdout)
        self.assertNotIn("alice", proc.stdout)

    def test_exclude_patterns_only_drop_matching_paths(self):
        write(self.proj / "docs" / "keep.md", "keep\n")
        write(self.proj / "docs" / "drop.md", "drop\n")
        write(self.proj / "archive" / "old.txt", "old\n")
        write(self.proj / "src" / "skip" / "a.py", "a\n")
        proc = run_kit("opensource", "--target", str(self.proj),
                       "--exclude", "archive", "--exclude", "docs/drop.md", "--exclude", "src/skip",
                       expect=0)
        payload = json.loads(proc.stdout)
        included = {r["path"] for r in payload["included"]}
        excluded = {e["path"]: e["reason"] for e in payload["excluded"]}
        self.assertIn("README.md", included, "无 glob 的 --exclude 不应误伤根目录其他文件")
        self.assertIn("src/app.py", included)
        self.assertIn("docs/keep.md", included)
        self.assertNotIn("docs/drop.md", included)
        self.assertEqual(excluded.get("docs/drop.md"), "exclude")
        self.assertEqual(excluded.get("archive"), "exclude")
        self.assertEqual(excluded.get("src/skip"), "exclude")

    def test_include_reincludes_default_or_ignored_dirs_but_never_sensitive_names(self):
        write(self.proj / "coverage" / "app.py", "print('coverage source')\n")
        write(self.proj / "coverage" / ".env", "TOKEN=supersecretvalue\n")
        write(self.proj / "legacy" / "src" / "keep.py", "print('legacy source')\n")
        write(self.proj / ".gitignore", "ignored/\n*.tmp\n!important.tmp\nlegacy/\n")
        plain = json.loads(run_kit("opensource", "--target", str(self.proj), expect=0).stdout)
        included = {r["path"] for r in plain["included"]}
        excluded = {e["path"]: e["reason"] for e in plain["excluded"]}
        self.assertNotIn("coverage/app.py", included)
        self.assertEqual(excluded.get("coverage"), "default_exclude_dir")
        self.assertNotIn("legacy/src/keep.py", included)
        self.assertEqual(excluded.get("legacy"), "gitignore")

        proc = run_kit("opensource", "--target", str(self.proj),
                       "--include", "coverage", "--include", "legacy/src/keep.py", expect=0)
        payload = json.loads(proc.stdout)
        included2 = {r["path"] for r in payload["included"]}
        excluded2 = {e["path"]: e["reason"] for e in payload["excluded"]}
        self.assertIn("coverage/app.py", included2, "源码目录名恰为 coverage 时应可用 --include 找回")
        self.assertIn("legacy/src/keep.py", included2)
        self.assertNotIn("coverage/.env", included2, "敏感文件名即使被 --include 覆盖目录也仍排除")
        self.assertEqual(excluded2.get("coverage/.env"), "sensitive_name")

    def test_utf16_text_files_are_scanned_and_redacted(self):
        p = self.tmp / "utf16-proj"
        write(p / "README.md", "# Demo\n")
        body = "notes\nlocation: " + FAKE_PATH + "\nAPI_KEY = '" + FAKE_KEY + "'\n"
        (p / "notes-utf16.txt").write_bytes(body.encode("utf-16"))  # UTF-16LE + BOM
        dry = json.loads(run_kit("opensource", "--target", str(p), expect=0).stdout)
        kinds = {(f["path"], f["kind"]) for f in dry["findings"]}
        self.assertIn(("notes-utf16.txt", "local_path"), kinds, "UTF-16 文本不得被当二进制跳过")
        self.assertIn(("notes-utf16.txt", "secret"), kinds)
        out = self.tmp / "utf16-out"
        proc = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply",
                       "--redact-secrets", "--redact-local-paths", expect=0)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["applied"])
        self.assertEqual(payload["post_scan"]["summary"]["blocking"], 0)
        fixed = (out / "notes-utf16.txt").read_text(encoding="utf-8")
        self.assertNotIn("alice", fixed)
        self.assertNotIn(FAKE_KEY, fixed)
        self.assertIn("<USER_HOME>", fixed)
        self.assertIn("[REDACTED]", fixed)

    def test_review_cues_flag_internal_process_wording_without_blocking(self):
        p = self.tmp / "cue-proj"
        write(p / "README.md", "# Demo\n\n> 开源版说明：这是清洗后的工程版，原内部仓库内容未随开源版发布。\n")
        write(p / "app.py", "print('ok')\n")
        payload = json.loads(run_kit("opensource", "--target", str(p), expect=0).stdout)
        terms = {c["term"] for c in payload["review_cues"]}
        self.assertIn("开源版说明", terms)
        self.assertIn("清洗后的工程版", terms)
        self.assertIn("内部仓库", terms)
        self.assertEqual(payload["summary"]["blocking"], 0, "review_cues 只提示，不阻断")
        self.assertEqual(payload["summary"]["review_cues"], len(payload["review_cues"]))
        out = self.tmp / "cue-out"
        proc = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply", expect=0)
        payload2 = json.loads(proc.stdout)
        self.assertTrue(payload2["applied"])
        self.assertGreaterEqual(payload2["post_scan"]["summary"]["review_cues"], 1)
        self.assertTrue(any("review_cues" in s for s in payload2["next_steps"]))

    def test_commit_message_default_is_neutral_and_cues_are_flagged(self):
        p = self.tmp / "commit-proj"
        write(p / "README.md", "# Demo\n")
        out = self.tmp / "commit-out"
        proc = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply",
                       "--git-init", "--git-name", "Test", "--git-email", "t@example.invalid", expect=0)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["git"]["initialized"])
        log = subprocess.run(["git", "-C", str(out), "log", "-1", "--pretty=%s"],
                             capture_output=True, text=True, encoding="utf-8").stdout.strip()
        self.assertEqual(log, "Initial commit", "默认提交信息应保持中性")
        out2 = self.tmp / "commit-out2"
        proc2 = run_kit("opensource", "--target", str(p), "--out", str(out2), "--apply",
                        "--git-init", "--git-name", "Test", "--git-email", "t@example.invalid",
                        "--commit-message", "Banner 改用 GPT-Image-2.5 主视觉 + 编辑排版合成", expect=0)
        payload2 = json.loads(proc2.stdout)
        self.assertTrue(any(c["path"] == "<commit-message>" and c["term"] == "GPT-Image"
                            for c in payload2["review_cues"]))

    def test_apply_blocks_until_redacted_then_builds_clean_copy(self):
        out = self.tmp / "out"
        blocked = run_kit("opensource", "--target", str(self.proj), "--out", str(out),
                          "--apply", "--license", "mit", expect=1)
        payload = json.loads(blocked.stdout)
        self.assertFalse(payload["applied"])
        self.assertFalse(out.exists(), "有 blocking 命中时不应写入 --out")

        proc = run_kit("opensource", "--target", str(self.proj), "--out", str(out),
                       "--apply", "--license", "mit", "--license-holder", "Test Holder",
                       "--license-year", "2026", "--redact-secrets", "--redact-local-paths",
                       expect=0)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["applied"])
        self.assertEqual(payload["post_scan"]["summary"]["blocking"], 0)
        self.assertGreater(payload["summary"]["redacted"], 0)
        self.assertEqual(payload["readiness"]["will_create_license"], "mit")

        self.assertTrue(out.is_dir())
        self.assertIn("[REDACTED]", (out / "src" / "creds.py").read_text(encoding="utf-8"))
        self.assertNotIn(FAKE_KEY, (out / "src" / "creds.py").read_text(encoding="utf-8"))
        self.assertIn("<USER_HOME>", (out / "notes.txt").read_text(encoding="utf-8"))
        self.assertNotIn("alice", (out / "notes.txt").read_text(encoding="utf-8"))
        self.assertFalse((out / ".env").exists())
        self.assertFalse((out / "node_modules").exists())
        self.assertFalse((out / ".git").exists(), "不得导入源 .git 历史")
        license_text = (out / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("MIT License", license_text)
        self.assertIn("2026 Test Holder", license_text)
        self.assertTrue((out / "important.tmp").exists())
        self.assertFalse((out / "debug.log").exists())
        self.assertFalse((out / "cache.tmp").exists())
        # 源目录全程未变
        self.assertIn(FAKE_KEY, (self.proj / "src" / "creds.py").read_text(encoding="utf-8"))
        self.assertFalse((self.proj / "LICENSE").exists())

    def test_allow_hit_explicitly_passes_fixture(self):
        p = self.tmp / "fixture-proj"
        write(p / "README.md", "# Fixture\n")
        write(p / "tests" / "test_fake.py", "FAKE = '" + FAKE_KEY + "'\n")
        out = self.tmp / "fixture-out"
        # 不加规则时不放行
        blocked = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply", expect=1)
        self.assertGreater(json.loads(blocked.stdout)["summary"]["blocking"], 0)
        # 裸路径（无 ::RULE）必须被拒绝
        bare = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply",
                       "--allow-hit", "tests/test_fake.py", expect=2)
        self.assertIn("PATH::RULE", bare.stderr)
        wildcard = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply",
                           "--allow-hit", "tests/test_fake.py::openai_*", expect=2)
        self.assertIn("RULE", wildcard.stderr)
        proc = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply",
                       "--allow-hit", "tests/test_fake.py::openai_style_key", expect=0)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["applied"])
        self.assertTrue(any(f["action"] == "allowed" for f in payload["findings"]))
        self.assertIn(FAKE_KEY, (out / "tests" / "test_fake.py").read_text(encoding="utf-8"))

    def test_refuses_non_empty_output(self):
        out = self.tmp / "occupied"
        write(out / "keep.txt", "do not overwrite")
        proc = run_kit("opensource", "--target", str(self.proj), "--out", str(out),
                       "--apply", "--redact-secrets", "--redact-local-paths", expect=2)
        self.assertIn("非空", proc.stderr)
        self.assertEqual((out / "keep.txt").read_text(encoding="utf-8"), "do not overwrite")

    def test_git_init_single_commit_and_zip(self):
        p = self.tmp / "git-proj"
        write(p / "README.md", "# Git demo\n")
        write(p / "main.py", "print('hello')\n")
        out = self.tmp / "git-out"
        zpath = self.tmp / "git-out.zip"
        proc = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply",
                       "--git-init", "--git-name", "Test Bot", "--git-email", "bot@example.invalid",
                       "--zip", str(zpath), expect=0)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["applied"])
        self.assertTrue(payload["git"]["initialized"])
        self.assertEqual(payload["git"]["branch"], "main")
        self.assertEqual(len(payload["git"]["commit"]), 40)
        self.assertTrue((out / ".git").is_dir())
        self.assertTrue(zpath.exists())
        with zipfile.ZipFile(zpath) as zf:
            names = zf.namelist()
        self.assertTrue(any(n.endswith("README.md") for n in names))
        self.assertFalse(any("/.git/" in n for n in names), "zip 不应带 .git")

        log = subprocess.run(["git", "-C", str(out), "log", "--oneline", "--all"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(log.returncode, 0, msg=log.stderr)
        self.assertEqual(len(log.stdout.strip().splitlines()), 1)
        self.assertFalse((p / ".git").exists(), "不得改动源目录")

    def test_large_file_is_blocking(self):
        p = self.tmp / "big-proj"
        write(p / "README.md", "# Big\n")
        write(p / "big.txt", "x" * 5000)
        proc = run_kit("opensource", "--target", str(p), "--out", str(self.tmp / "big-out"),
                       "--max-file-mb", "0.001", expect=0)
        payload = json.loads(proc.stdout)
        rules = {f["rule"] for f in payload["findings"]}
        self.assertIn("large_file", rules)
        self.assertGreater(payload["summary"]["blocking"], 0)

    def test_bom_gitignore_and_report_file(self):
        p = self.tmp / "bom-proj"
        write(p / "README.md", "# BOM\n")
        (p / ".gitignore").write_text("\ufeffignored/\n", encoding="utf-8")
        write(p / "ignored" / "x.txt", "x")
        write(p / "keep.txt", "k")
        out = self.tmp / "bom-out"
        report = self.tmp / "bom-report.json"
        proc = run_kit("opensource", "--target", str(p), "--out", str(out),
                       "--apply", "--report", str(report), expect=0)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["applied"])
        self.assertTrue(any(e["path"] == "ignored" and e["reason"] == "gitignore"
                            for e in payload["excluded"]))
        self.assertTrue(report.exists())
        saved = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(saved["summary"], payload["summary"])
        self.assertEqual(saved["next_steps"], payload["next_steps"])
        self.assertTrue(saved["next_steps"])

    def test_preset_enables_zero_config_one_command(self):
        p = self.tmp / "preset-proj"
        write(p / "README.md", "# Preset demo\n")
        write(p / "app.py", "print('ok')\n")
        write(p / "tests" / "test_fake.py", "FAKE = '" + FAKE_KEY + "'\n")
        write(p / ".opensource.json", json.dumps({
            "license": "mit", "license_holder": "金科", "license_year": "2026",
            "out": "dist/oss-out", "zip": "dist/oss-out.zip", "report": "dist/oss-report.json",
            "git_init": True, "git_name": "金科", "git_email": "test@example.invalid",
            "allow_hits": ["tests/test_fake.py::openai_style_key"],
        }, ensure_ascii=False))
        # 只给 --apply：target 默认当前目录，其余全部来自 .opensource.json
        proc = run_kit("opensource", "--apply", cwd=p, expect=0)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["applied"])
        out = p / "dist" / "oss-out"
        self.assertTrue((out / ".git").is_dir())
        self.assertTrue((p / "dist" / "oss-out.zip").exists())
        self.assertTrue((p / "dist" / "oss-report.json").exists())
        self.assertIn("金科", (out / "LICENSE").read_text(encoding="utf-8"))
        self.assertEqual(payload["summary"]["blocking"], 0)
        self.assertEqual(payload["summary"]["allowed"], 1)

        unknown = json.loads((p / "dist" / "oss-report.json").read_text(encoding="utf-8"))
        self.assertEqual(unknown["summary"], payload["summary"])

    def test_preset_rejects_unknown_key(self):
        p = self.tmp / "bad-preset"
        write(p / "README.md", "# Bad\n")
        write(p / ".opensource.json", '{"licence": "mit"}')
        proc = run_kit("opensource", cwd=p, expect=2)
        self.assertIn("未知字段", proc.stderr)

    def test_preset_dry_run_writes_nothing(self):
        p = self.tmp / "preset-dry"
        write(p / "README.md", "# dry\n")
        write(p / "a.py", "x = 1\n")
        write(p / ".opensource.json", json.dumps({
            "out": "out", "zip": "out.zip", "report": "report.json",
            "license": "mit", "license_holder": "金科",
        }, ensure_ascii=False))
        before = snapshot(p)
        proc = run_kit("opensource", cwd=p, expect=0)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["mode"], "dry-run")
        self.assertFalse(payload["applied"])
        self.assertEqual(snapshot(p), before)
        self.assertFalse((p / "out").exists())
        self.assertFalse((p / "out.zip").exists())
        self.assertFalse((p / "report.json").exists())

        cli_report = self.tmp / "cli-dry-report.json"
        proc = run_kit("opensource", "--target", str(p), "--out", str(self.tmp / "pout"),
                       "--report", str(cli_report), expect=0)
        self.assertEqual(json.loads(proc.stdout)["mode"], "dry-run")
        self.assertFalse(cli_report.exists(), "dry-run 即使显式 --report 也不写文件")
        self.assertEqual(snapshot(p), before)

    def test_preset_paths_must_stay_relative_and_inside_target(self):
        p = self.tmp / "bad-path-proj"
        write(p / "README.md", "# bad path\n")
        write(p / ".opensource.json", json.dumps({"out": "out", "report": str(self.tmp / "evil.json")}))
        proc = run_kit("opensource", "--apply", cwd=p, expect=2)
        self.assertIn("绝对路径", proc.stderr)
        self.assertFalse((self.tmp / "evil.json").exists())
        self.assertFalse((p / "out").exists())

        write(p / ".opensource.json", json.dumps({"out": "../escape"}))
        proc = run_kit("opensource", "--apply", cwd=p, expect=2)
        self.assertIn("越出 target", proc.stderr)
        self.assertFalse((self.tmp / "escape").exists())

    def test_invalid_preset_license_rejected_before_any_write(self):
        p = self.tmp / "bad-license-proj"
        write(p / "README.md", "# bad license\n")
        write(p / ".opensource.json", json.dumps({"out": "out", "license": "gpl-3.0"}))
        proc = run_kit("opensource", "--apply", cwd=p, expect=2)
        self.assertIn("license", proc.stderr)
        self.assertFalse((p / "out").exists())

    def test_invalid_branch_is_rejected_before_any_write(self):
        p = self.tmp / "bad-branch-proj"
        write(p / "README.md", "# bad branch\n")
        write(p / "app.py", "x = 1\n")
        out = self.tmp / "bad-branch-out"
        proc = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply",
                       "--git-init", "--git-name", "x", "--git-email", "x@example.invalid",
                       "--branch", "bad branch", expect=2)
        self.assertIn("branch", proc.stderr)
        self.assertFalse(out.exists(), "校验失败不得留下半成品 staging")
        proc = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply",
                       "--git-init", "--git-name", "x", "--git-email", "x@example.invalid",
                       "--branch", "bad:branch", expect=2)
        self.assertIn("branch", proc.stderr)
        self.assertFalse(out.exists(), "git check-ref-format 不通过时不得留下半成品 staging")
        # dry-run 也对 git 判定非法的 branch 一致报错
        proc = run_kit("opensource", "--target", str(p), "--out", str(out),
                       "--git-init", "--git-name", "x", "--git-email", "x@example.invalid",
                       "--branch", "bad:branch", expect=2)
        self.assertIn("branch", proc.stderr)
        self.assertFalse(out.exists())

    def test_artifact_paths_cannot_overwrite_source(self):
        p = self.tmp / "artifact-proj"
        write(p / "README.md", "# artifact\n")
        write(p / "important.txt", "do not overwrite")
        out = self.tmp / "artifact-out"
        proc = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply",
                       "--report", str(p / "important.txt"), expect=2)
        self.assertIn("已存在", proc.stderr)
        self.assertEqual((p / "important.txt").read_text(encoding="utf-8"), "do not overwrite")
        self.assertFalse(out.exists())

        proc = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply",
                       "--report", str(p / "new-report.json"), expect=2)
        self.assertIn("目标源目录", proc.stderr)
        self.assertFalse((p / "new-report.json").exists())
        self.assertFalse(out.exists())

        z = self.tmp / "existing.zip"
        write(z, "old zip")
        proc = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply",
                       "--zip", str(z), expect=2)
        self.assertIn("已存在", proc.stderr)
        self.assertEqual(z.read_text(encoding="utf-8"), "old zip")
        self.assertFalse(out.exists())

        blocker = self.tmp / "not-a-dir"
        write(blocker, "x")
        proc = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply",
                       "--report", str(blocker / "report.json"), expect=2)
        self.assertIn("父路径", proc.stderr)
        self.assertFalse(out.exists())
        self.assertFalse((blocker / "report.json").exists())

        newparent = self.tmp / "collide-parent"
        proc = run_kit("opensource", "--target", str(p), "--out", str(newparent / "out"),
                       "--apply", "--report", str(newparent), expect=2)
        self.assertIn("父目录", proc.stderr)
        self.assertFalse(newparent.exists())

    def test_windows_junction_is_excluded(self):
        if os.name != "nt":
            self.skipTest("Windows junction test")
        p = self.tmp / "junction-proj"
        write(p / "README.md", "# junction\n")
        write(p / "app.py", "x = 1\n")
        outside = self.tmp / "outside-dir"
        write(outside / "outside.txt", "OUTSIDE DATA")
        link = p / "linked"
        r = subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            self.skipTest("could not create junction: " + (r.stderr or r.stdout)[:200])
        try:
            out = self.tmp / "junction-out"
            proc = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply", expect=0)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["applied"])
            reasons = {e["path"]: e["reason"] for e in payload["excluded"]}
            self.assertEqual(reasons.get("linked"), "junction")
            self.assertFalse(any(x["path"].startswith("linked/") for x in payload["included"]))
            self.assertFalse((out / "linked").exists())
            self.assertFalse(any("OUTSIDE DATA" in x.read_text(encoding="utf-8", errors="ignore")
                                 for x in out.rglob("*") if x.is_file()))
        finally:
            try:
                link.rmdir()
            except OSError:
                pass

    def test_all_hits_are_scanned_beyond_old_300_cap(self):
        p = self.tmp / "many-proj"
        write(p / "README.md", "# many\n")
        late = "pass" + 'word = "LateSecretValue123"'
        lines = ["x = '" + FAKE_KEY + "'"] * 300 + [late]
        write(p / "fixture.py", "\n".join(lines) + "\n")
        out = self.tmp / "many-out"
        proc = run_kit("opensource", "--target", str(p), "--out", str(out), "--apply",
                       "--allow-hit", "fixture.py::openai_style_key", expect=1)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["applied"])
        self.assertFalse(out.exists())
        self.assertEqual(payload["summary"]["allowed"], 300)
        self.assertGreaterEqual(payload["summary"]["blocking"], 1)
        self.assertTrue(any(f["path"] == "fixture.py" and f["rule"] == "generic_assignment"
                            and f["action"] == "blocking" for f in payload["findings"]))

    def test_secret_hit_limit_emits_blocking_sentinel(self):
        from auditlib.opensource_scan import _secret_hits
        hits = _secret_hits(("x = '" + FAKE_KEY + "'\n") * 3, "f.py", limit=2)
        self.assertEqual(hits[-1]["rule"], "scan_limit_exceeded")

    def test_post_scan_failure_discards_staging(self):
        from auditlib import opensource as om
        from auditlib.cli import build_parser
        p = self.tmp / "postfail-proj"
        write(p / "README.md", "# postfail\n")
        write(p / "app.py", "x = 1\n")
        out = self.tmp / "postfail-out"
        z = self.tmp / "postfail.zip"
        args = build_parser().parse_args(["opensource", "--target", str(p), "--out", str(out),
                                          "--apply", "--zip", str(z)])
        real = om.build_plan
        calls = {"n": 0}

        def fake(*a, **kw):
            r = real(*a, **kw)
            calls["n"] += 1
            if calls["n"] == 2:
                r["included"].append({"path": "late.py", "size": 1, "sha256": "0" * 64})
                r["findings"] = list(r["findings"]) + [{
                    "kind": "secret", "rule": "generic_assignment", "path": "late.py",
                    "line": 1, "preview": "…[MASKED]", "action": "blocking",
                }]
            return r

        buf = io.StringIO()
        with mock.patch.object(om, "build_plan", side_effect=fake), redirect_stdout(buf):
            rc = om.cmd_opensource(args)
        payload = json.loads(buf.getvalue())
        self.assertEqual(rc, 1)
        self.assertFalse(payload["applied"])
        self.assertTrue(payload.get("post_scan"))
        self.assertGreater(payload["post_scan"]["summary"]["blocking"], 0)
        self.assertFalse(out.exists(), "post-scan 失败必须清掉 staging")
        self.assertFalse(z.exists(), "post-scan 失败不得生成 zip")
        self.assertIsNone(payload["git"])

    def test_report_write_oserror_is_structured_not_traceback(self):
        from auditlib import opensource as om
        from auditlib.cli import build_parser
        p = self.tmp / "rerr-proj"
        write(p / "README.md", "# report error\n")
        write(p / "app.py", "x = 1\n")
        out = self.tmp / "rerr-out"
        report_path = self.tmp / "rerr-report.json"
        args = build_parser().parse_args(["opensource", "--target", str(p), "--out", str(out),
                                          "--apply", "--report", str(report_path)])
        orig_open = Path.open
        target_report = report_path.resolve()

        def fake_open(self, *a, **kw):
            if self.resolve() == target_report:
                raise PermissionError("simulated report write failure")
            return orig_open(self, *a, **kw)

        buf = io.StringIO()
        with mock.patch.object(Path, "open", fake_open), redirect_stdout(buf):
            rc = om.cmd_opensource(args)
        payload = json.loads(buf.getvalue())
        self.assertEqual(rc, 1)
        self.assertTrue(payload["applied"])
        self.assertIn("report_write_error", payload)
        self.assertTrue(out.exists(), "报告写失败不应丢掉已成功的 staging")
        self.assertFalse(report_path.exists())

    def test_standalone_wrapper_help(self):
        proc = subprocess.run([sys.executable, str(WRAPPER), "--help"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, msg=proc.stderr[:500])
        self.assertIn("--target", proc.stdout)


if __name__ == "__main__":
    unittest.main()
