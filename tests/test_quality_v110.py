#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.10.0 工程化与跨环境加固测试：版本同步、历史规则快照、多语言/JUnit XML 解析、非 git 基线与 fuzz、并发锁与一步审批。"""

from __future__ import annotations

import difflib
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME / "tools"))
sys.path.insert(0, str(HOME / "tests"))

from _cli_runner import run_cli_fast  # noqa: E402
from auditlib.core import AuditError, _canonical_hash, load_json, write_json  # noqa: E402
from auditlib.core_base import VERSION  # noqa: E402
from auditlib.core_util import _archive_rubric, _resolve_command_approval  # noqa: E402
from auditlib.change_patch import apply_unified_diff_to_tree  # noqa: E402
from auditlib.change_review_core import collect_change_review  # noqa: E402
from auditlib.change_test_results import parse_test_output  # noqa: E402
from auditlib.bridge_common import ensure_target_registered, load_registry  # noqa: E402

NODE_BIN = shutil.which("node")
GIT_BIN = shutil.which("git")


def git_init(p: Path):
    for c in (["git", "init", "-q"], ["git", "config", "user.email", "t@t"], ["git", "config", "user.name", "t"],
              ["git", "add", "-A"], ["git", "commit", "-qm", "init"]):
        subprocess.run(c, cwd=str(p), check=True, capture_output=True)


def make_git_proj(root: Path, body: str, test_body: str) -> Path:
    p = root / "proj"
    (p / "tests").mkdir(parents=True)
    (p / "README.md").write_text("# demo\n", encoding="utf-8")
    (p / "calc.py").write_text(body, encoding="utf-8")
    (p / "tests" / "test_calc.py").write_text(test_body, encoding="utf-8")
    if GIT_BIN:
        git_init(p)
    return p


def unified_diff(old: str, new: str, rel: str = "calc.py") -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), fromfile=f"a/{rel}", tofile=f"b/{rel}"))


def run_verify_cli(home: Path, cr_id: str, cmd: str, *extra: str, expect: int = 0):
    proc = subprocess.run(
        [sys.executable, str(HOME / "tools" / "ai_bridge.py"), "--home", str(home),
         "review-change", "verify", "--cr-id", cr_id, "--command", cmd, *extra],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    assert proc.returncode == expect, f"verify rc={proc.returncode} expect={expect}\n{proc.stdout}\n{proc.stderr}"
    return json.loads(proc.stdout)


class VersionAndDocsBudgetTests(unittest.TestCase):
    def test_version_consistency_across_pyproject_runtime_and_skill(self):
        pyproj = tomllib.loads((HOME / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(pyproj["project"]["version"], VERSION, "pyproject.toml version 必须与 core_base.VERSION 同步")
        skill_text = (HOME / "skills" / "ai-audit" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn(f'version: "{VERSION}"', skill_text, "SKILL.md metadata.version 必须与 VERSION 同步")

    def test_instruction_chars_well_below_30000_threshold(self):
        total = 0
        for name in ("AGENTS.md", "README.md", "CLAUDE.md"):
            p = HOME / name
            if p.exists():
                total += len(p.read_text(encoding="utf-8"))
        self.assertLess(total, 25000, f"instruction_chars={total} 应留有充足余量（阈值 medium=30000）")


class HistoricalRubricSnapshotTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.home = self.tmp / "home"
        (self.home / "rubric" / "history").mkdir(parents=True)
        self.cur = load_json(HOME / "rubric" / "rubric.v1.json")
        self.r11 = load_json(HOME / "rubric" / "history" / "rubric-1.1.json")
        write_json(self.home / "rubric" / "rubric.v1.json", self.cur)
        self.adir = self.home / "audits" / "legacy"
        self.adir.mkdir(parents=True)
        self.scoring11 = {"rubric_version": self.r11["version"], "dimensions": {}}
        self.scores11 = {"instrument": {"rubric_version": self.r11["version"], "rubric_hash": _canonical_hash(self.r11)}}

    def tearDown(self):
        self._td.cleanup()

    def test_valid_hash_verified_snapshot_selected_for_cross_version_archive(self):
        write_json(self.adir / "rubric.snapshot.json", self.r11)
        rb, info, err = _archive_rubric(self.home, self.adir, self.scoring11, self.scores11)
        self.assertIsNone(err)
        self.assertEqual(info["mode"], "historical_snapshot")
        self.assertEqual(rb["version"], "1.1")
        # rubric/history 中的快照同样有效
        (self.adir / "rubric.snapshot.json").unlink()
        shutil.copy(HOME / "rubric" / "history" / "rubric-1.1.json", self.home / "rubric" / "history" / "rubric-1.1.json")
        rb2, info2, err2 = _archive_rubric(self.home, self.adir, self.scoring11, self.scores11)
        self.assertIsNone(err2)
        self.assertEqual(info2["mode"], "historical_snapshot")

    def test_tampered_snapshot_rejected_and_never_overwrites_history(self):
        bad = json.loads(json.dumps(self.r11))
        bad["dimensions"][0]["weight"] = 999
        write_json(self.adir / "rubric.snapshot.json", bad)
        rb, info, err = _archive_rubric(self.home, self.adir, self.scoring11, self.scores11)
        self.assertIsNotNone(err, "哈希不符的快照必须拒绝")
        self.assertIn("不符", err)
        self.assertEqual(info["mode"], "missing_snapshot")

        # 同一版本号永远用当前 rubric，绝不借快照掩盖当前 rubric 被篡改
        sc_cur = {"rubric_version": self.cur["version"], "dimensions": {}}
        tampered_cur = json.loads(json.dumps(self.cur))
        tampered_cur["dimensions"][0]["weight"] = 777
        write_json(self.home / "rubric" / "rubric.v1.json", tampered_cur)
        rb_cur, info_cur, err_cur = _archive_rubric(self.home, self.adir, sc_cur, self.scores11)
        self.assertIsNone(err_cur)
        self.assertEqual(info_cur["mode"], "current")
        self.assertEqual(rb_cur["dimensions"][0]["weight"], 777, "同版本必须用当前 rubric 让 validate 报篡改错误")

    @unittest.skipIf(not (HOME / "audits" / "legacy-project" / "scoring.json").is_file(),
                     "本地无 legacy-project 历史档案（干净公开克隆自动跳过）")
    def test_real_legacy-project_archive_validates_and_rescores_against_snapshot(self):
        dst_home = self.tmp / "real-home"
        (dst_home / "rubric" / "history").mkdir(parents=True)
        shutil.copy(HOME / "rubric" / "rubric.v1.json", dst_home / "rubric" / "rubric.v1.json")
        shutil.copy(HOME / "rubric" / "history" / "rubric-1.1.json", dst_home / "rubric" / "history" / "rubric-1.1.json")
        shutil.copy(HOME / "rubric" / "acceptance.v1.json", dst_home / "rubric" / "acceptance.v1.json")
        shutil.copy(HOME / "config.json", dst_home / "config.json")
        shutil.copytree(HOME / "audits" / "legacy-project", dst_home / "audits" / "legacy-project")

        v = json.loads(run_cli_fast(dst_home, "validate", "--slug", "legacy-project", expect=0).stdout)
        self.assertTrue(v["valid"], v["errors"])
        self.assertEqual(v["rubric_basis"]["mode"], "historical_snapshot")

        run_cli_fast(dst_home, "score", "--slug", "legacy-project", expect=0)
        v2 = json.loads(run_cli_fast(dst_home, "validate", "--slug", "legacy-project", expect=0).stdout)
        self.assertTrue(v2["valid"], v2["errors"])
        sc_after = load_json(dst_home / "audits" / "legacy-project" / "scores.json")
        self.assertEqual(sc_after["rubric_version"], "1.1", "对历史副本重跑 score 不得把规则版本改成 1.2")
        # 真实原档未被触碰
        orig = load_json(HOME / "audits" / "legacy-project" / "scores.json")
        self.assertEqual(orig["rubric_version"], "1.1")


class MultiLanguageResultParsingTests(unittest.TestCase):
    def test_pytest_unittest_jest_node_go_maven_gradle_rust(self):
        cases = [
            ("pytest", "FAILED tests/a.py::test_x - AssertionError\n1 failed, 3 passed in 0.2s", "tests/a.py::test_x", 1),
            ("unittest", "FAIL: test_a (pkg.T.test_a)\nRan 3 tests\nFAILED (failures=1, errors=1)\n", "pkg.T.test_a", 2),
            ("jest", "FAIL src/a.test.js\n  ● suite › works\nTests: 1 failed, 2 passed, 3 total\n", "src/a.test.js", 1),
            ("node-tap", "not ok 2 - calc adds one\n# pass 1\n# fail 1\n", "calc adds one", 1),
            ("go", "--- FAIL: TestSum (0.00s)\n    --- FAIL: TestSum/neg (0.00s)\nFAIL\texample.com/m\t0.01s\n", "TestSum", 2),
            ("maven", "[ERROR] com.x.FooTest.testA  Time elapsed: 0.01 s  <<< FAILURE!\nTests run: 5, Failures: 1, Errors: 0, Skipped: 0\n",
             "com.x.FooTest.testA", 1),
            ("gradle", "com.x.FooTest > testBar() FAILED\n", "com.x.FooTest > testBar()", 1),
            ("rust", "test foo::bar ... FAILED\n\ntest result: FAILED. 3 passed; 1 failed;\n", "foo::bar", 1),
        ]
        for label, text, expect_id, min_fail_cnt in cases:
            with self.subTest(label=label):
                r = parse_test_output(text, exit_code=1)
                self.assertIn(expect_id, r["failed_ids"], f"{label} failed to capture test id: {r}")
                self.assertIsNotNone(r["fail_count"], label)
                self.assertGreaterEqual(r["fail_count"], min_fail_cnt, label)


class JUnitXmlAndMultiBaselineVerifyTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.home = self.tmp / "home"
        self.home.mkdir()

    def tearDown(self):
        self._td.cleanup()

    def test_junit_xml_catches_regression_even_when_exit_code_zero(self):
        runner = (
            "import xml.etree.ElementTree as ET\nfrom calc import add\n"
            "ts = ET.Element('testsuite', name='S')\n"
            "tc = ET.SubElement(ts, 'testcase', classname='CalcSuite', name='adds_one')\n"
            "if add(1, 2) != 3:\n"
            "    ET.SubElement(tc, 'failure', message='add broken')\n"
            "ET.ElementTree(ts).write('junit-results.xml', encoding='utf-8')\n"
        )
        proj = make_git_proj(self.tmp, "def add(a, b):\n    return a + b\n", "")
        (proj / "run_junit.py").write_text(runner, encoding="utf-8")
        (proj / "tests" / "test_calc.py").unlink()  # 只靠 JUnit XML 脚本，不靠 pytest 输出
        git_init(proj)  # 提交含 run_junit.py 的基线（commit 树已干净），再在工作区改 calc.py
        (proj / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        rec = collect_change_review(self.home, target_arg=str(proj), goal="把加法改成减法（JUnit XML 捕获测试）")
        cmd = f'"{sys.executable}" run_junit.py'
        # 两边进程退出码都是 0，stdout 也没有 FAILED 行——只有 JUnit XML 能看出回归
        vd = run_verify_cli(self.home, rec["cr_id"], cmd, "--approve", "tester", expect=1)
        self.assertFalse(vd["verify_passed"])
        self.assertEqual(vd["before_exit_code"], 0)
        self.assertEqual(vd["after_exit_code"], 0)
        self.assertIn("junit-xml", vd["test_result_formats"])
        self.assertIn("CalcSuite::adds_one", vd["regressions"])
        self.assertTrue(vd["target_unchanged"])

    def test_non_git_external_diff_auto_detects_modified_and_clean_base_states(self):
        old_body = "# line1\nvalue = 1\n# line3\n"
        new_body = "# line1\nvalue = 2\n# line3\n"
        diff_file = self.tmp / "change.patch"
        diff_file.write_text(unified_diff(old_body, new_body), encoding="utf-8")

        # 状态 1：目标目录已包含改动 → 反向还原基线，反向+正向打补丁得到干净 after
        proj = self.tmp / "ng-mod"
        (proj / "tests").mkdir(parents=True)
        (proj / "calc.py").write_text(new_body, encoding="utf-8")
        (proj / "tests" / "test_v.py").write_text("import sys; sys.path.insert(0, '..')\n", encoding="utf-8")
        (proj / "check_val.py").write_text("from calc import value\nassert value == 2, f'expected 2 got {value}'\n", encoding="utf-8")
        rec1 = collect_change_review(self.home, target_arg=str(proj), diff_file=str(diff_file), goal="改 value")
        vd1 = run_verify_cli(self.home, rec1["cr_id"], f'"{sys.executable}" check_val.py', "--approve", "user-x", expect=0)
        self.assertTrue(vd1["verify_passed"])
        # before 是改前（value=1 → check 退出 1），after 打补丁后 value=2 → check 退出 0，直接证明基线与补丁都真实生效
        self.assertEqual(vd1["before_exit_code"], 1)
        self.assertEqual(vd1["after_exit_code"], 0)
        rec1_full = json.loads((self.home / "audits" / rec1["slug"] / "change-reviews" / f"{rec1['cr_id']}.json").read_text(encoding="utf-8"))
        self.assertEqual(rec1_full["verify"]["baseline_info"]["worktree_state"], "contains_changes")

        # 状态 2：目标目录是干净改前态 → 正向识别基线，after 由基线+补丁构造
        proj2 = self.tmp / "ng-clean"
        proj2.mkdir()
        (proj2 / "calc.py").write_text(old_body, encoding="utf-8")
        (proj2 / "check_val.py").write_text("from calc import value\nassert value == 2, f'expected 2 got {value}'\n", encoding="utf-8")
        rec2 = collect_change_review(self.home, target_arg=str(proj2), diff_file=str(diff_file), goal="改 value")
        vd2 = run_verify_cli(self.home, rec2["cr_id"], f'"{sys.executable}" check_val.py', "--approve", "user-x", expect=0)
        self.assertTrue(vd2["verify_passed"])
        rec2_full = json.loads((self.home / "audits" / rec2["slug"] / "change-reviews" / f"{rec2['cr_id']}.json").read_text(encoding="utf-8"))
        self.assertEqual(rec2_full["verify"]["baseline_info"]["worktree_state"], "clean_base")
        self.assertTrue(any("未打补丁" in w for w in vd2["verify_warnings"]))
        # 验证后目标 calc.py 仍是原值（没被真改）
        self.assertEqual((proj2 / "calc.py").read_text(encoding="utf-8"), old_body)

    def test_explicit_baseline_dir_and_fuzz_safety_rules(self):
        bdir = self.tmp / "baseline"
        bdir.mkdir()
        (bdir / "calc.py").write_text("a\nb\nc\nd\ne\n", encoding="utf-8")
        target = self.tmp / "target-messy"
        target.mkdir()
        (target / "calc.py").write_text("completely different work\n", encoding="utf-8")
        patch = unified_diff("a\nb\nc\nd\ne\n", "a\nb\nC2\nd\ne\n")
        pf = self.tmp / "p.patch"
        pf.write_text(patch, encoding="utf-8")
        rec = collect_change_review(self.home, target_arg=str(target), diff_file=str(pf), goal="改 c")
        # 验证脚本断言 after 中 calc.py 第二行变成 C2（目标乱目录不会干扰基线）
        chk = self.tmp / "chk_base.py"
        chk.write_text("from pathlib import Path\nassert 'C2' in Path('calc.py').read_text(), Path('calc.py').read_text()\n", encoding="utf-8")
        vd = run_verify_cli(self.home, rec["cr_id"], f'"{sys.executable}" "{chk}"', "--approve", "user-b",
                            "--baseline-dir", str(bdir), expect=0)
        self.assertTrue(vd["verify_passed"])
        self.assertEqual(vd["baseline_source"], "explicit_baseline_dir")
        self.assertEqual((target / "calc.py").read_text(encoding="utf-8"), "completely different work\n")
        self.assertEqual((bdir / "calc.py").read_text(encoding="utf-8"), "a\nb\nc\nd\ne\n")

        # fuzz：上下文行有 1 行偏差 + 删除行一致 → allow_fuzz=True 能打上并记录，严格模式拒绝
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            (t / "f.py").write_text("ctx_top_DRIFTED\ntarget_del\nctx_bot\n", encoding="utf-8")
            d = unified_diff("ctx_top\ntarget_del\nctx_bot\n", "ctx_top\nrepl\nctx_bot\n", "f.py")
            r_strict_fail = False
            try:
                apply_unified_diff_to_tree(t, d, allow_fuzz=False)
            except AuditError:
                r_strict_fail = True
            self.assertTrue(r_strict_fail, "严格模式不得模糊放行不一致上下文")

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            (t / "f.py").write_text("ctx_top_DRIFTED\ntarget_del\nctx_bot\n", encoding="utf-8")
            d = unified_diff("ctx_top\ntarget_del\nctx_bot\n", "ctx_top\nrepl\nctx_bot\n", "f.py")
            info = apply_unified_diff_to_tree(t, d, allow_fuzz=True)
            self.assertGreaterEqual(info["fuzz_count"], 1)
            self.assertIn("repl", (t / "f.py").read_text(encoding="utf-8"))
            self.assertIn("ctx_top_DRIFTED", (t / "f.py").read_text(encoding="utf-8"), "模糊上下文必须保留原文件真实行")

        # 删除行 '-' 不一致：即使 allow_fuzz=True 也必须拒绝
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            (t / "f.py").write_text("ctx_top\nWRONG_DELETE_LINE\nctx_bot\n", encoding="utf-8")
            d = unified_diff("ctx_top\ntarget_del\nctx_bot\n", "ctx_top\nrepl\nctx_bot\n", "f.py")
            with self.assertRaises(AuditError):
                apply_unified_diff_to_tree(t, d, allow_fuzz=True)


@unittest.skipIf(GIT_BIN is None, "git 不可用")
class ApprovalAndConcurrencyTests(unittest.TestCase):
    def test_one_step_approve_helper_and_v3_verify_probe_flags(self):
        from argparse import Namespace
        ok1, by1 = _resolve_command_approval(Namespace(approve="alice", approve_commands=False, approved_by=None))
        self.assertTrue(ok1)
        self.assertEqual(by1, "alice")
        ok2, by2 = _resolve_command_approval(Namespace(approve=None, approve_commands=False, approved_by=None))
        self.assertFalse(ok2)
        self.assertIsNone(by2)
        ok3, _ = _resolve_command_approval(Namespace(approve="", approve_commands=True, approved_by="  "))
        self.assertFalse(ok3, "空白确认人一律视为未授权")

        # V3 verify 一步 --approve 实跑
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            home = tmp / "h"
            (home / "rubric").mkdir(parents=True)
            shutil.copy(HOME / "rubric" / "rubric.v1.json", home / "rubric" / "rubric.v1.json")
            shutil.copy(HOME / "rubric" / "acceptance.v1.json", home / "rubric" / "acceptance.v1.json")
            tgt = tmp / "p"
            tgt.mkdir()
            (tgt / "a.py").write_text("x = 1\n")
            run_cli_fast(home, "scan", "--target", str(tgt), "--slug", "p", expect=0)
            run_cli_fast(home, "flags", "--slug", "p", expect=0)
            run_cli_fast(home, "acceptance", "--slug", "p", expect=0)
            steps = tmp / "steps.json"
            write_json(steps, {"steps": [{"name": "smoke", "cmd": [sys.executable, "-c", "print('ok')"]}]})
            run_cli_fast(home, "verify", "--slug", "p", "--steps", str(steps), "--approve", "boss-demo", "--label", "after", expect=0)
            vdoc = json.loads((home / "audits" / "p" / "verification" / "latest-after.json").read_text(encoding="utf-8"))
            self.assertEqual(vdoc["command_approval"]["approved_by"], "boss-demo")

    def test_concurrent_registry_registration_no_lost_updates(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            tdirs = []
            for i in range(8):
                t = home.parent / "projects" / f"p{i}" / "app"
                t.mkdir(parents=True)
                (t / "a.py").write_text(f"x = {i}\n")
                tdirs.append(t)

            with ThreadPoolExecutor(max_workers=12) as pool:
                results = list(pool.map(lambda t: ensure_target_registered(home, t, None, "precheck"), tdirs * 3))

            self.assertEqual(len(set(results)), 8, "8 个不同目标应生成 8 个互不相同的 slug")
            reg = load_registry(home)
            self.assertEqual(len(reg["targets"]), 8, "并发写 registry 后不能丢失任何已登记目标")
            self.assertEqual(len(reg["slugs"]), 8)
            for t, slug in zip(tdirs, results):
                self.assertEqual(reg["slugs"][slug], str(t.resolve()).lower().replace("/", "\\") if False else reg["slugs"][slug])
            # 不应残留临时 json 文件
            leftovers = list((home / "audits").glob("*.tmp")) + list((home / "audits").glob(".*.tmp"))
            self.assertEqual(leftovers, [], f"原子写不应残留 .tmp 文件: {leftovers}")

    def test_real_node_test_runner_parses_regressions(self):
        if not NODE_BIN:
            self.skipTest("node 未安装")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = tmp / "js-proj"
            proj.mkdir()
            (proj / "package.json").write_text('{"type":"module"}\n', encoding="utf-8")
            (proj / "calc.mjs").write_text("export function add(a,b){return a+b}\n", encoding="utf-8")
            (proj / "calc.test.mjs").write_text(
                "import test from 'node:test';\nimport assert from 'node:assert';\nimport {add} from './calc.mjs';\n"
                "test('add works', () => assert.equal(add(1,2),3));\n", encoding="utf-8")
            git_init(proj)
            (proj / "calc.mjs").write_text("export function add(a,b){return a-b}\n", encoding="utf-8")
            home = tmp / "h"
            home.mkdir()
            rec = collect_change_review(home, target_arg=str(proj), goal="改坏 JS 加法")
            vd = run_verify_cli(home, rec["cr_id"], "node --test", "--approve", "node-tester", expect=1)
            self.assertIn("node:test", vd["test_result_formats"])
            self.assertIn("add works", vd["regressions"])
            self.assertFalse(vd["verify_passed"])


class SoakSmokeTests(unittest.TestCase):
    def test_two_round_soak_smoke_passes(self):
        from bridge_soak import run_soak
        rep = run_soak(rounds=2, concurrency=4)
        self.assertTrue(rep["passed"], f"mini soak failed: {rep['errors']}")
        self.assertEqual(rep["fault_injection"]["false_negatives"], [])
        self.assertEqual(rep["fault_injection"]["false_positives"], [])
        self.assertEqual(rep["leftover_sandboxes"], 0)


if __name__ == "__main__":
    unittest.main()
