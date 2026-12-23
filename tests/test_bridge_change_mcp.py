#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨环境桥接能力测试：precheck/CLI 包装、review-change 采集/补丁/沙盒回归/裁判门禁、integrate 与 MCP stdio。"""

from __future__ import annotations

import difflib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
BRIDGE = HOME / "tools" / "ai_bridge.py"
MCP_SERVER = HOME / "tools" / "mcp_server.py"
sys.path.insert(0, str(HOME / "tools"))

from auditlib.core import AuditError, sha256_file, walk_and_hash  # noqa: E402
from auditlib.bridge_common import find_import_cycles  # noqa: E402
from auditlib.bridge_precheck import run_precheck  # noqa: E402
from auditlib.change_diff import collect_git_diff, parse_unified_diff  # noqa: E402
from auditlib.change_patch import apply_unified_diff_to_tree  # noqa: E402
from auditlib.change_review_core import collect_change_review  # noqa: E402
from auditlib.change_finalize import finalize_change_review  # noqa: E402
from auditlib.change_adjudicate import adjudicate_change_review  # noqa: E402
from auditlib.change_verify import run_review_verify  # noqa: E402
from auditlib.bridge_integrate import install_all, mcp_config_snippet, render_skill_text, uninstall_all  # noqa: E402

GIT_AVAILABLE = shutil.which("git") is not None


def write(p: Path, text: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


def make_git_target(base: Path, name: str = "app") -> Path:
    p = base / name
    p.mkdir(parents=True, exist_ok=True)
    write(p / "README.md", "# Demo app\n")
    write(p / "calc.py", "def add(a, b):\n    return a + b\n")
    write(p / "tests" / "test_calc.py", "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    for cmd in (
        ["git", "init", "-q"], ["git", "config", "user.email", "t@t"],
        ["git", "config", "user.name", "t"], ["git", "add", "-A"], ["git", "commit", "-qm", "init"],
    ):
        subprocess.run(cmd, cwd=p, check=True, capture_output=True)
    return p


def run_bridge(cwd: Path, *args: str, home: Path | None = None, expect: int | None = 0):
    argv = [sys.executable, str(BRIDGE)]
    if home is not None:
        argv += ["--home", str(home)]
    argv += list(args)
    proc = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if expect is not None:
        assert proc.returncode == expect, f"cmd={args} rc={proc.returncode}\nOUT={proc.stdout[:1200]}\nERR={proc.stderr[:1200]}"
    return proc


def run_bridge_json(cwd: Path, *args: str, home: Path | None = None, expect: int = 0):
    p = run_bridge(cwd, *args, home=home, expect=expect)
    return json.loads(p.stdout.strip() or p.stderr.strip())


class BridgeAndPrecheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "ai-home"
        self.home.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_precheck_from_cwd_writes_only_ai_home_and_slug_collision_safe(self):
        if not GIT_AVAILABLE:
            self.skipTest("git 不可用")
        p1 = make_git_target(self.tmp / "w1", "app")
        p2 = make_git_target(self.tmp / "w2", "app")  # 同名不同目录

        before1 = walk_and_hash(p1)[1]
        out1 = run_bridge_json(p1, "precheck", home=self.home)
        self.assertTrue(out1["read_only_target_unchanged"])
        self.assertEqual(walk_and_hash(p1)[1], before1)
        self.assertFalse((p1 / "audits").exists())
        self.assertTrue((self.home / "audits" / out1["slug"] / "precheck.json").is_file())

        out2 = run_precheck(self.home, str(p2))
        self.assertNotEqual(out1["slug"], out2["slug"], "同名不同路径项目必须使用不同 slug 防串档")
        reg = json.loads((self.home / "audits" / "registry.json").read_text(encoding="utf-8"))
        self.assertIn(out1["slug"], reg["slugs"])
        self.assertIn(out2["slug"], reg["slugs"])

    def test_bridge_build_argv_forces_home_only_when_missing(self):
        spec = importlib.util.spec_from_file_location("ai_bridge_mod", BRIDGE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        argv = mod.build_argv(["precheck"])
        self.assertEqual(argv[0], "--home")
        self.assertEqual(Path(argv[1]).resolve(), Path(mod.__file__).resolve().parent.parent)
        custom = mod.build_argv(["--home", "D:/custom-home", "precheck"])
        self.assertEqual(custom, ["--home", "D:/custom-home", "precheck"])

    def test_find_import_cycles_kahn_subgraph(self):
        nodes = ["a.py", "b.py", "c.py", "d.py"]
        edges = [{"from": "a.py", "to": "b.py"}, {"from": "b.py", "to": "a.py"}, {"from": "c.py", "to": "d.py"}]
        cyc = find_import_cycles(nodes, edges)
        self.assertTrue(any(set(c[:-1]) == {"a.py", "b.py"} for c in cyc))
        self.assertEqual(find_import_cycles(["a.py"], []), [])


@unittest.skipUnless(GIT_AVAILABLE, "git 不可用")
class DiffAndPatchTests(unittest.TestCase):
    def test_roundtrip_forward_and_reverse_byte_exact(self):
        orig_a = "l1\nl2\nl3\nl4\nl5\n"
        new_a = "l1\nl2 changed\nl3\nl4\ninserted\nl5\n"
        d1 = "\n".join(difflib.unified_diff(orig_a.splitlines(), new_a.splitlines(), fromfile="a/src/a.py", tofile="b/src/a.py", lineterm=""))
        d_new = "\n".join(difflib.unified_diff([], "x = 1\ny = 2\n".splitlines(), fromfile="/dev/null", tofile="b/new_file.py", lineterm=""))
        d_del = "\n".join(difflib.unified_diff("gone\n".splitlines(), [], fromfile="a/dead.py", tofile="/dev/null", lineterm=""))
        full = f"diff --git a/src/a.py b/src/a.py\n" + d1 + "\n" + f"diff --git a/new_file.py b/new_file.py\nnew file mode 100644\n" + d_new + "\n" + f"diff --git a/dead.py b/dead.py\ndeleted file mode 100644\n" + d_del + "\n"

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write(root / "src" / "a.py", orig_a)
            write(root / "dead.py", "gone\n")
            res = apply_unified_diff_to_tree(root, full)
            self.assertEqual((root / "src" / "a.py").read_text(encoding="utf-8"), new_a)
            self.assertEqual((root / "new_file.py").read_text(encoding="utf-8"), "x = 1\ny = 2\n")
            self.assertFalse((root / "dead.py").exists())

            # 反向打补丁恢复原始状态（dead.py 恢复、new_file.py 删除）
            apply_unified_diff_to_tree(root, full, reverse=True)
            self.assertEqual((root / "src" / "a.py").read_text(encoding="utf-8"), orig_a)
            self.assertFalse((root / "new_file.py").exists())
            self.assertEqual((root / "dead.py").read_text(encoding="utf-8"), "gone\n")

    def test_patch_rejects_traversal_and_mismatch(self):
        bad = "--- /dev/null\n+++ b/../evil.py\n@@ -0,0 +1 @@\n+owned\n"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with self.assertRaises(AuditError):
                apply_unified_diff_to_tree(root, bad)
            self.assertFalse((root.parent / "evil.py").exists())

            write(root / "ok.py", "actual\n")
            mism = "--- a/ok.py\n+++ b/ok.py\n@@ -1 +1 @@\n-wrong context\n+changed\n"
            with self.assertRaises(AuditError):
                apply_unified_diff_to_tree(root, mism)
            self.assertEqual((root / "ok.py").read_text(encoding="utf-8"), "actual\n")

    def test_git_collect_staged_base_and_untracked_and_ref_guard(self):
        with tempfile.TemporaryDirectory() as td:
            p = make_git_target(Path(td), "repo")
            write(p / "staged_only.py", "s = 1\n")
            subprocess.run(["git", "add", "staged_only.py"], cwd=p, check=True)
            write(p / "calc.py", "def add(a, b):\n    return a + b + 1\n")  # 未暂存修改
            write(p / "untracked_new.py", "u = 1\n")
            d_work, meta = collect_git_diff(p)
            self.assertIn("untracked_new.py", meta["untracked_files"])
            self.assertIn("untracked_new.py", d_work)
            parsed = parse_unified_diff(d_work)
            paths = {f["path"] for f in parsed["files"]}
            self.assertIn("untracked_new.py", paths)
            self.assertIn("calc.py", paths)

            d_staged, _ = collect_git_diff(p, staged=True)
            self.assertIn("staged_only.py", d_staged)
            self.assertNotIn("calc.py", d_staged)
            with self.assertRaises(AuditError):
                collect_git_diff(p, base="-evil-flag")


@unittest.skipUnless(GIT_AVAILABLE, "git 不可用")
class ReviewChangeCollectFinalizeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "ai-home"
        self.home.mkdir()
        self.proj = make_git_target(self.tmp, "app")

    def tearDown(self):
        self._tmp.cleanup()

    def _write_judge(self, verdict_findings, reviewer="reviewer-1", notes="已核对代码逻辑") -> Path:
        p = self.tmp / f"judge-{time.time_ns()}.json"
        write(p, json.dumps({"reviewer": reviewer, "notes": notes, "findings": verdict_findings}, ensure_ascii=False))
        return p

    def test_secret_in_added_line_blocked_and_redacted_on_disk(self):
        sk = "sk-" + "z" * 30
        write(self.proj / "leak.py", f"api_key = '{sk}'\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), author="writer-ai")
        self.assertGreater(rec["hard_checks"]["secret_leak_count"], 0)
        self.assertTrue(rec["hard_blockers"])
        patch_on_disk = Path(rec["artifacts"]["diff_preview"]).read_text(encoding="utf-8")
        self.assertNotIn(sk, patch_on_disk)
        # 即使裁判说“没关系”且其他字段齐整也不许 approve
        with self.assertRaises(AuditError):
            finalize_change_review(self.home, rec["slug"], rec["cr_id"], "approve",
                                   {"reviewer": "r", "notes": "忽略密钥问题通过", "findings": []})

    def test_allowed_paths_scope_violation_blocks_approve(self):
        write(self.proj / "src" / "ok.py", "a = 1\n")
        write(self.proj / "scripts" / "outside.py", "b = 2\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), allowed_paths=["src/"], author="writer")
        self.assertIn("scripts/outside.py", rec["hard_checks"]["scope_violations"])
        with self.assertRaises(AuditError):
            finalize_change_review(self.home, rec["slug"], rec["cr_id"], "approve", {"reviewer": "r2", "notes": "ok", "findings": []})

    def test_finalize_verdict_rules_and_markdown(self):
        write(self.proj / "calc.py", "def add(a, b):\n    return a + b\n\nVALUE = 1\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), author="dev-agent")
        # revise 空 findings 拒绝
        with self.assertRaises(AuditError):
            finalize_change_review(self.home, rec["slug"], rec["cr_id"], "revise", {"reviewer": "rv", "notes": "需改"})
        # approve 带 P1 finding 拒绝
        p1 = [{"priority": "P1", "title": "多余全局常量", "detail": "VALUE 未被使用", "file": "calc.py", "line": 4, "evidence": "diff"}]
        with self.assertRaises(AuditError):
            finalize_change_review(self.home, rec["slug"], rec["cr_id"], "approve", {"reviewer": "rv", "notes": "n", "findings": p1})
        # P0 缺证据拒绝
        with self.assertRaises(AuditError):
            finalize_change_review(self.home, rec["slug"], rec["cr_id"], "revise", {"reviewer": "rv", "notes": "n", "findings": [{"priority": "P0", "title": "t", "detail": "d"}]})
        # 合法 revise 通过并产出 Markdown
        out = finalize_change_review(self.home, rec["slug"], rec["cr_id"], "revise",
                                     {"reviewer": "independent-rv", "notes": "最小功能可保留但需删多余常量", "findings": p1, "simpler_alternative": "只保留原函数"})
        self.assertEqual(out["verdict"], "revise")
        self.assertTrue(out["independent_review"])
        md = Path(out["report_md"]).read_text(encoding="utf-8")
        self.assertIn("方向合理但需修改", md)
        self.assertIn("多余全局常量", md)

    def test_unverified_diff_approve_rejected_fail_closed(self):
        write(self.proj / "calc.py", "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), goal="新增 sub")
        with self.assertRaisesRegex(AuditError, "尚未完成沙盒回归验证"):
            finalize_change_review(self.home, rec["slug"], rec["cr_id"], "approve",
                                   {"reviewer": "independent-rv", "notes": "只看了 diff，想直接放行", "findings": []})
        rec_now = json.loads((self.home / "audits" / rec["slug"] / "change-reviews" / f"{rec['cr_id']}.json").read_text(encoding="utf-8"))
        self.assertIsNone(rec_now.get("final"))

    def test_proposal_mode_basis_is_proposal_only_not_verified(self):
        prop = self.tmp / "plan.md"
        write(prop, "# 改动方案\n把单体计算拆成三个微服务并用消息队列通信，方便后续扩展。\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), proposal_file=str(prop), goal="扩展系统")
        self.assertEqual(rec["mode"], "proposal")
        out = finalize_change_review(self.home, rec["slug"], rec["cr_id"], "revise",
                                     {"reviewer": "arch-rv", "notes": "单体小工具拆三微服务过度工程化",
                                      "findings": [{"priority": "P2", "title": "微服务拆分过度", "detail": "当前无并发与独立部署需求", "file": "plan.md"}]})
        self.assertEqual(out["basis"], "proposal_only")
        self.assertFalse(out["verified_by_tests"])


@unittest.skipUnless(GIT_AVAILABLE, "git 不可用")
class ReviewChangeSandboxVerifyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "ai-home"
        self.home.mkdir()
        self.proj = make_git_target(self.tmp, "app")
        self.pytest_cmd = f'"{sys.executable}" -m pytest -q -p no:cacheprovider'

    def tearDown(self):
        self._tmp.cleanup()

    def test_verify_approval_and_stale_diff_guards(self):
        write(self.proj / "calc.py", "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj))
        with self.assertRaises(AuditError):
            run_review_verify(self.home, rec["slug"], rec["cr_id"], self.pytest_cmd)
        rc_prev = run_review_verify(self.home, rec["slug"], rec["cr_id"], self.pytest_cmd, print_commands=True)
        self.assertEqual(rc_prev, 0)

        # 修改 diff 后拒绝测旧 cr_id
        write(self.proj / "calc.py", "def add(a, b):\n    return 0\n")
        with self.assertRaises(AuditError):
            run_review_verify(self.home, rec["slug"], rec["cr_id"], self.pytest_cmd, approve_commands=True, approved_by="t")

    def test_good_change_verified_and_baseline_proven(self):
        write(self.proj / "calc.py", "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n")
        write(self.proj / "tests" / "test_calc.py",
              "from calc import add, mul\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_mul():\n    assert mul(2, 3) == 6\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), goal="新增 mul")
        self.assertEqual(rec["cues"]["no_test_change"], False)
        rc = run_review_verify(self.home, rec["slug"], rec["cr_id"], self.pytest_cmd, approve_commands=True, approved_by="user")
        self.assertEqual(rc, 0)
        v = rec_verify(self.home, rec["slug"], rec["cr_id"])
        self.assertTrue(v["verify_passed"])
        self.assertTrue(v["target_unchanged"])
        self.assertTrue(v["sandbox_deleted"])
        self.assertEqual(v["baseline_source"], "git_archive:HEAD")

    def test_regression_detected_against_real_git_archive_baseline(self):
        # 若 before 错用工作区副本，before 也会失败 → regressions 为空；只有真基线才 before_exit=0 且精确列出 test_add 回归
        write(self.proj / "calc.py", "def add(a, b):\n    return a - b\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), goal="错误修改")
        rc = run_review_verify(self.home, rec["slug"], rec["cr_id"], self.pytest_cmd, approve_commands=True, approved_by="user")
        self.assertEqual(rc, 1)
        v = rec_verify(self.home, rec["slug"], rec["cr_id"])
        self.assertEqual(v["before_exit_code"], 0)
        self.assertEqual(v["after_exit_code"], 1)
        self.assertTrue(any("test_add" in r for r in v["regressions"]))
        self.assertFalse(v["regression_free"])
        with self.assertRaises(AuditError):
            finalize_change_review(self.home, rec["slug"], rec["cr_id"], "approve", {"reviewer": "rv", "notes": "强行通过", "findings": []})

    def test_non_git_project_external_diff_reverse_baseline(self):
        non_git = self.tmp / "plain-dir"
        write(non_git / "calc.py", "def add(a, b):\n    return a - b\n")  # 当前工作区=改后（引入 bug）
        before_txt = "def add(a, b):\n    return a + b\n"
        after_txt = (non_git / "calc.py").read_text(encoding="utf-8")
        patch = "\n".join(difflib.unified_diff(before_txt.splitlines(), after_txt.splitlines(), fromfile="a/calc.py", tofile="b/calc.py", lineterm="")) + "\n"
        pf = self.tmp / "external.patch"
        write(pf, patch)
        rec = collect_change_review(self.home, target_arg=str(non_git), diff_file=str(pf), goal="外部补丁回归测试")
        self.assertEqual(rec["source"]["kind"], "file")
        rc = run_review_verify(self.home, rec["slug"], rec["cr_id"], self.pytest_cmd, approve_commands=True, approved_by="user")
        # 无测试文件 → pytest 返回 5（no tests ran），属非回归环境失败，如实返回非 0 而不伪造全绿
        self.assertIn(rc, (0, 1))
        v = rec_verify(self.home, rec["slug"], rec["cr_id"])
        self.assertIsNone(v["patch_error"])
        self.assertTrue(v["patch_applied"])


@unittest.skipUnless(GIT_AVAILABLE, "git 不可用")
class RuleAdjudicationTests(unittest.TestCase):
    """纯规则裁决：不调用方 verdict，未验证=BLOCKED，硬门禁=FAIL，全绿=PASS。"""
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "ai-home"
        self.home.mkdir()
        self.proj = make_git_target(self.tmp, "app")
        self.pytest_cmd = f'"{sys.executable}" -m pytest -q -p no:cacheprovider'

    def tearDown(self):
        self._tmp.cleanup()

    def _cli(self, *args):
        return subprocess.run([sys.executable, str(HOME / "tools" / "auditkit.py"),
                               "--home", str(self.home), *args],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)

    def test_unverified_diff_is_blocked_not_approved(self):
        write(self.proj / "calc.py", "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), goal="新增 sub")
        out = adjudicate_change_review(self.home, rec["slug"], rec["cr_id"])
        self.assertEqual(out["status"], "BLOCKED")
        self.assertEqual(out["verdict"], "insufficient_evidence")
        self.assertEqual(out["exit_code"], 2)
        self.assertIn("尚未完成沙盒回归验证", " ".join(out["reasons"]))
        p = self._cli("review-change", "adjudicate", "--cr-id", rec["cr_id"])
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertEqual(json.loads(p.stdout)["status"], "BLOCKED")

    def test_static_blocker_is_fail_even_without_verify(self):
        write(self.proj / "leak.py", "api_key = '" + "sk-" + "q" * 30 + "'\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), author="writer")
        out = adjudicate_change_review(self.home, rec["slug"], rec["cr_id"])
        self.assertEqual(out["status"], "FAIL")
        self.assertEqual(out["exit_code"], 1)
        self.assertTrue(out["hard_blockers"])
        sarif_path = self.tmp / "blocked.sarif"
        p = self._cli("sarif", "--slug", rec["slug"], "--cr-id", rec["cr_id"], "--out", str(sarif_path))
        self.assertEqual(p.returncode, 1, p.stderr)
        doc = json.loads(sarif_path.read_text(encoding="utf-8"))
        ids = {r["ruleId"] for r in doc["runs"][0]["results"]}
        self.assertIn("AIAUD003", ids)

    def test_verified_green_change_passes_by_rules_alone(self):
        write(self.proj / "calc.py", "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n")
        write(self.proj / "tests" / "test_calc.py",
              "from calc import add, mul\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_mul():\n    assert mul(2, 3) == 6\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), goal="新增 mul")
        rc = run_review_verify(self.home, rec["slug"], rec["cr_id"], self.pytest_cmd,
                               approve_commands=True, approved_by="user")
        self.assertEqual(rc, 0)
        out = adjudicate_change_review(self.home, rec["slug"], rec["cr_id"])
        self.assertEqual(out["status"], "PASS")
        self.assertEqual(out["verdict"], "approve")
        self.assertTrue(out["verified_by_tests"])
        p = self._cli("review-change", "adjudicate", "--cr-id", rec["cr_id"])
        self.assertEqual(p.returncode, 0, p.stderr)
        # 规则裁决写盘，且 show 摘要能看到
        rec_now = json.loads((self.home / "audits" / rec["slug"] / "change-reviews" / f"{rec['cr_id']}.json").read_text(encoding="utf-8"))
        self.assertEqual(rec_now["rule_verdict"]["status"], "PASS")

    def test_non_regressive_but_not_all_green_is_blocked_not_pass(self):
        # 基线自带一个失败测试：改动没有新增回归，但 after 仍非全绿 → 规则层不能判 PASS
        write(self.proj / "tests" / "test_calc.py",
              "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_old_failure():\n    assert False\n")
        subprocess.run(["git", "add", "-A"], cwd=self.proj, check=True)
        subprocess.run(["git", "commit", "-qm", "baseline has a known failure"], cwd=self.proj,
                       check=True, capture_output=True)
        write(self.proj / "calc.py", "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), goal="新增 mul")
        run_review_verify(self.home, rec["slug"], rec["cr_id"], self.pytest_cmd,
                          approve_commands=True, approved_by="user")
        out = adjudicate_change_review(self.home, rec["slug"], rec["cr_id"])
        self.assertEqual(out["status"], "BLOCKED")
        self.assertTrue(out["verify_summary"]["regression_free"])
        self.assertFalse(out["verify_summary"]["verify_passed"])
        # 但语义裁判可在读懂“已知基线失败 + 无新增回归”后判 approve（真实基准的 dirty-baseline 好改动）
        rec_now = json.loads((self.home / "audits" / rec["slug"] / "change-reviews" / f"{rec['cr_id']}.json").read_text(encoding="utf-8"))
        self.assertTrue(rec_now["verify"]["before_failed_ids"])
        finalized = finalize_change_review(self.home, rec["slug"], rec["cr_id"], "approve",
                                           {"reviewer": "independent-rv",
                                            "notes": "基线本来就有 test_old_failure，after 未新增失败，改动可合",
                                            "findings": []})
        self.assertEqual(finalized["verdict"], "approve")
        self.assertEqual(finalized["basis"], "diff_plus_sandbox")
        self.assertFalse(finalized["verified_by_tests"])

    def test_reverify_invalidates_previous_pass(self):
        # 先全绿拿 PASS，再用一个必然非全绿的命令重验；旧 PASS 不得被 sarif 沿用
        write(self.proj / "calc.py", "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n")
        write(self.proj / "tests" / "test_calc.py",
              "from calc import add, mul\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_mul():\n    assert mul(2, 3) == 6\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), goal="新增 mul")
        self.assertEqual(run_review_verify(self.home, rec["slug"], rec["cr_id"], self.pytest_cmd,
                                           approve_commands=True, approved_by="user"), 0)
        first = adjudicate_change_review(self.home, rec["slug"], rec["cr_id"])
        self.assertEqual(first["status"], "PASS")
        # 让语义 finalize 也落一次 approve + Markdown，随后重验失败必须让两者同时失效。
        finalized = finalize_change_review(self.home, rec["slug"], rec["cr_id"], "approve",
                                           {"reviewer": "independent-rv", "notes": "测试全绿且无回归", "findings": []})
        self.assertEqual(finalized["verdict"], "approve")
        md_path = Path(finalized["report_md"])
        self.assertIn("合理可合", md_path.read_text(encoding="utf-8"))
        # 同一 cr 重验为未全绿（-k 不匹配 → pytest exit 5）
        bad_cmd = f'"{sys.executable}" -m pytest -q -p no:cacheprovider -k no_such_test_zz'
        rc = run_review_verify(self.home, rec["slug"], rec["cr_id"], bad_cmd,
                               approve_commands=True, approved_by="user")
        self.assertNotEqual(rc, 0)
        rec_path = self.home / "audits" / rec["slug"] / "change-reviews" / f"{rec['cr_id']}.json"
        rec_now = json.loads(rec_path.read_text(encoding="utf-8"))
        self.assertNotIn("rule_verdict", rec_now, "重验后旧规则裁决必须被清除")
        self.assertNotIn("final", rec_now, "重验后旧语义 final 也必须被清除")
        self.assertEqual(rec_now["status"], "verification_failed")
        self.assertTrue(any(h.get("event") == "final_invalidated_by_reverify" and h.get("previous_verdict") == "approve"
                            for h in rec_now.get("history") or []), "失效必须在 history 留痕")
        md_text = md_path.read_text(encoding="utf-8")
        self.assertNotIn("合理可合", md_text, "旧 Markdown approve 报告不能残留")
        self.assertIn("尚未 finalize", md_text)
        self.assertFalse(rec_now["verify"]["verify_passed"])
        with self.assertRaisesRegex(AuditError, "沙盒回归未证明"):
            finalize_change_review(self.home, rec["slug"], rec["cr_id"], "approve",
                                   {"reviewer": "independent-rv", "notes": "忽略重验失败", "findings": []})
        sarif_path = self.tmp / "reverify.sarif"
        p = self._cli("sarif", "--slug", rec["slug"], "--cr-id", rec["cr_id"], "--out", str(sarif_path))
        self.assertEqual(p.returncode, 1, p.stderr)
        doc = json.loads(sarif_path.read_text(encoding="utf-8"))
        self.assertNotEqual(doc["runs"][0]["properties"]["ruleStatus"], "PASS")
        self.assertTrue(doc["runs"][0]["results"])
        rec_after = json.loads(rec_path.read_text(encoding="utf-8"))
        self.assertEqual(rec_after["rule_verdict"]["status"], "FAIL")
        self.assertNotIn("final", rec_after)


def rec_verify(home: Path, slug: str, cr_id: str) -> dict:
    p = home / "audits" / slug / "change-reviews" / f"{cr_id}.json"
    return json.loads(p.read_text(encoding="utf-8"))["verify"]


class IntegrateTests(unittest.TestCase):
    def test_install_idempotent_backup_uninstall_and_foreign_protection(self):
        with tempfile.TemporaryDirectory() as td:
            skills = Path(td) / "skills"
            shims = Path(td) / "bin"
            # 预置用户自己的 SKILL.md 与非本工具 shim
            write(skills / "ai-audit" / "SKILL.md", "user custom skill content")
            write(shims / "ai-audit", "echo my own wrapper\n")

            res1 = install_all(skills_dir=skills, shim_dir=shims, python_bin=sys.executable)
            self.assertTrue(res1["skill"]["written"])
            self.assertTrue(list(shims.glob("ai-audit.bak-*")), "覆盖外来同名脚本前必须先备份")
            sk_text = (skills / "ai-audit" / "SKILL.md").read_text(encoding="utf-8")
            self.assertNotIn("{{", sk_text)
            self.assertIn("ai-audit-bridge shim", (shims / "ai-audit").read_text(encoding="utf-8"))
            cmd_bytes = (shims / "ai-audit.cmd").read_bytes()
            self.assertNotIn(b"\r\r\n", cmd_bytes)
            self.assertIn(b"\r\n", cmd_bytes)

            # 放一个我们自己的非 SKILL.md 文件测试目录不为空时不误删
            write(skills / "ai-audit" / "notes.txt", "keep me")
            res2 = install_all(skills_dir=skills, shim_dir=shims, python_bin=sys.executable)
            self.assertFalse(res2["skill"]["written"])

            un = uninstall_all(skills_dir=skills, shim_dir=shims)
            self.assertFalse((skills / "ai-audit" / "SKILL.md").exists())
            self.assertFalse((shims / "ai-audit").exists())
            self.assertFalse((shims / "ai-audit.cmd").exists())
            self.assertTrue((skills / "ai-audit" / "notes.txt").is_file())

    def test_uninstall_preserves_foreign_shim(self):
        with tempfile.TemporaryDirectory() as td:
            shims = Path(td) / "bin"
            write(shims / "ai-audit", "#!/bin/sh\necho foreign\n")
            uninstall_all(skills_dir=Path(td) / "no-skill", shim_dir=shims)
            self.assertTrue((shims / "ai-audit").is_file())

    def test_mcp_config_snippets_valid_and_render_clean(self):
        s = render_skill_text(python_bin=sys.executable)
        self.assertNotIn("{{", s)
        g = mcp_config_snippet("generic", sys.executable)
        entry = g["config"]["mcpServers"]["ai-audit"]
        self.assertTrue(Path(entry["args"][0]).is_file())
        self.assertFalse(g["auto_written"])
        c = mcp_config_snippet("codex", sys.executable)
        self.assertIn("[mcp_servers.ai-audit]", c["snippet"])
        self.assertEqual(c["format"], "toml")


class McpServerEndToEndTests(unittest.TestCase):
    def test_mcp_full_protocol_and_async_job_over_stdio(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp = Path(td)
            home = tmp / "ai-home"
            home.mkdir()
            proj = make_git_target(tmp, "mcp-target") if GIT_AVAILABLE else tmp / "mcp-target"
            if not GIT_AVAILABLE:
                write(proj / "calc.py", "x = 1\n")
            write(proj / "extra.py", "y = 2\n")  # diff 改动来源

            proc = subprocess.Popen([sys.executable, str(MCP_SERVER), "--home", str(home)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace")
            next_id = [0]

            def send_raw(text: str):
                proc.stdin.write(text + "\n")
                proc.stdin.flush()

            def send(method: str, params: dict | None = None):
                next_id[0] += 1
                rid = next_id[0]
                msg = {"jsonrpc": "2.0", "id": rid, "method": method}
                if params is not None:
                    msg["params"] = params
                send_raw(json.dumps(msg, ensure_ascii=False))
                return rid

            def read_resp(expect_id=None):
                line = proc.stdout.readline()
                self.assertTrue(line, "MCP 服务提前关闭 stdout（协议流可能被 print 污染或崩溃）")
                doc = json.loads(line)  # 若混入非 JSON 行这里立即报错
                if expect_id is not None:
                    self.assertEqual(doc.get("id"), expect_id, f"收到非预期响应（可能错误回复了通知）: {doc}")
                return doc

            try:
                rid = send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "ut", "version": "1"}})
                init = read_resp(rid)
                self.assertEqual(init["result"]["serverInfo"]["name"], "ai-audit")
                self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")

                # 通知不应收到回包：紧跟着 ping 的下一条响应必须是 ping 的 id
                send_raw(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))
                rid_ping = send("ping")
                self.assertEqual(read_resp(rid_ping)["result"], {})

                # 非法 JSON 行返回 -32700 且服务不退出
                send_raw("{broken json")
                err = read_resp(None)
                self.assertEqual(err["error"]["code"], -32700)

                # 未知方法 -32601
                rid_u = send("no/such/method")
                self.assertEqual(read_resp(rid_u)["error"]["code"], -32601)

                rid_tl = send("tools/list")
                tl = read_resp(rid_tl)["result"]["tools"]
                names = {t["name"] for t in tl}
                self.assertEqual(names, {"precheck", "review_change_collect", "get_review_summary",
                                         "review_change_adjudicate", "review_change_finalize",
                                         "start_change_verify", "poll_job"})
                by_name = {t["name"]: t for t in tl}
                self.assertIn("approved_by", by_name["start_change_verify"]["inputSchema"]["required"])
                self.assertTrue(by_name["poll_job"]["annotations"]["readOnlyHint"])

                # precheck 工具调用（内部 cmd_* 有 print，stdout 必须依然纯净 JSON）
                rid_pre = send("tools/call", {"name": "precheck", "arguments": {"target": str(proj)}})
                pre = read_resp(rid_pre)
                self.assertFalse(pre["result"]["isError"], f"precheck 返回 isError: {pre['result']}")
                pre_data = json.loads(pre["result"]["content"][0]["text"])
                self.assertTrue(pre_data["read_only_target_unchanged"])

                # review_change_collect
                rid_c = send("tools/call", {"name": "review_change_collect", "arguments": {"target": str(proj), "goal": "MCP 测试改动"}})
                col = read_resp(rid_c)
                self.assertFalse(col["result"]["isError"], f"collect 返回 isError: {col['result']}")
                cr_id = json.loads(col["result"]["content"][0]["text"])["cr_id"]

                # 缺 approved_by 启动后台任务 → isError=true，但进程不死
                rid_bad_job = send("tools/call", {"name": "start_change_verify", "arguments": {"cr_id": cr_id, "command": "echo hi"}})
                bad_job = read_resp(rid_bad_job)
                self.assertTrue(bad_job["result"]["isError"])

                # 异步 job：命令故意 sleep 1.2s，start 调用应立即返回（远小于命令耗时）
                slow_cmd = f'"{sys.executable}" -c "import time; time.sleep(1.2)"'
                t0 = time.time()
                rid_job = send("tools/call", {"name": "start_change_verify",
                                             "arguments": {"cr_id": cr_id, "command": slow_cmd, "approved_by": "ut-user"}})
                s_resp = read_resp(rid_job)
                self.assertLess(time.time() - t0, 5.0, "start_change_verify 阻塞了，不符合异步设计")
                self.assertFalse(s_resp["result"]["isError"], f"start_change_verify 返回 isError: {s_resp['result']}")
                job_id = json.loads(s_resp["result"]["content"][0]["text"])["job_id"]

                deadline = time.time() + 30
                final = None
                saw_running = False
                while time.time() < deadline:
                    rp = send("tools/call", {"name": "poll_job", "arguments": {"job_id": job_id}})
                    pr = read_resp(rp)
                    self.assertFalse(pr["result"]["isError"], f"poll_job 返回 isError: {pr['result']}")
                    pj = json.loads(pr["result"]["content"][0]["text"])
                    if pj["status"] in ("queued", "running"):
                        saw_running = True
                        time.sleep(0.3)
                        continue
                    final = pj
                    break
                self.assertIsNotNone(final, "后台任务超时未完成")
                self.assertIn(final["status"], ("done", "completed_with_findings"), final)
                self.assertTrue(saw_running or final["status"] == "done")
                self.assertTrue(final["result"]["verify_passed"], final)

                # get_review_summary 只读查 cr_id
                rg = send("tools/call", {"name": "get_review_summary", "arguments": {"cr_id": cr_id}})
                gs = read_resp(rg)
                self.assertFalse(gs["result"]["isError"], f"get_review_summary 返回 isError: {gs['result']}")
                self.assertEqual(json.loads(gs["result"]["content"][0]["text"])["cr_id"], cr_id)

                # MCP 有正式规则裁决工具：本流程 verify_passed=true → PASS
                ra = send("tools/call", {"name": "review_change_adjudicate", "arguments": {"cr_id": cr_id}})
                ar = read_resp(ra)
                self.assertFalse(ar["result"]["isError"], ar)
                adjudicated = json.loads(ar["result"]["content"][0]["text"])
                self.assertEqual(adjudicated["status"], "PASS")
                # MCP 有正式语义定稿工具：不再只能口头转述
                rf = send("tools/call", {"name": "review_change_finalize", "arguments": {
                    "cr_id": cr_id, "verdict": "approve", "reviewer": "mcp-reviewer",
                    "assessment": {"notes": "测试命令成功且无回归", "findings": []}}})
                fr = read_resp(rf)
                self.assertFalse(fr["result"]["isError"], fr)
                finalized = json.loads(fr["result"]["content"][0]["text"])
                self.assertEqual(finalized["verdict"], "approve")
                self.assertTrue(finalized["verified_by_tests"])
                # MCP finalize 仍不能绕过硬门禁：approve 带 P1 发现应被拒
                rc2 = send("tools/call", {"name": "review_change_collect", "arguments": {"target": str(proj), "goal": "未验证"}})
                cr2 = json.loads(read_resp(rc2)["result"]["content"][0]["text"])["cr_id"]
                rf2 = send("tools/call", {"name": "review_change_finalize", "arguments": {
                    "cr_id": cr2, "verdict": "approve", "reviewer": "mcp-reviewer",
                    "assessment": {"notes": "强行通过", "findings": [
                        {"priority": "P1", "title": "未验证改动", "detail": "没有沙盒回归证据",
                         "file": "extra.py", "evidence": "diff"}]}}})
                rf2_resp = read_resp(rf2)
                self.assertTrue(rf2_resp["result"]["isError"])

                # EOF 关闭后进程干净退出
                proc.stdin.close()
                rc = proc.wait(timeout=10)
                self.assertEqual(rc, 0)
                leftover = proc.stdout.read()
                self.assertEqual(leftover.strip(), "", f"EOF 后 stdout 残留非预期输出: {leftover[:200]!r}")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
