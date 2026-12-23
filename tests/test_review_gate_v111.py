#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.11 回归门禁测试：Go 包级失败解析/沙盒差集、基线已有失败盲区、测试删改硬门禁与留痕豁免、MCP 任务命令摘要防篡改。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HOME = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOME / "tools"))

from auditlib.change_review_core import collect_change_review, hard_blockers_for_approve  # noqa: E402
from auditlib.change_finalize import finalize_change_review  # noqa: E402
from auditlib.change_test_results import parse_test_output  # noqa: E402
from auditlib.change_verify import run_review_verify  # noqa: E402
from auditlib.core import AuditError  # noqa: E402


def _write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, timeout=30)


def _find_go() -> str | None:
    env_go = os.environ.get("AI_AUDIT_GO_BIN")
    if env_go and Path(env_go).is_file():
        return env_go
    on_path = shutil.which("go")
    if on_path:
        return on_path
    # GitHub Actions 等 CI runner 预装 Go 常放在 toolcache 目录但未加入 PATH，回退查找以便 CI 真跑而非 skip
    import glob
    patterns = ["/usr/local/go/bin/go", "/opt/hostedtoolcache/go/*/x64/bin/go", "C:/hostedtoolcache/windows/go/*/x64/bin/go.exe"]
    for root_var in ("RUNNER_TOOL_CACHE", "AGENT_TOOLSDIRECTORY"):
        root_dir = os.environ.get(root_var)
        if root_dir:
            for goname in ("go", "go.exe"):
                patterns.append(f"{Path(root_dir).as_posix()}/go/*/*/{'bin/' if goname == 'go' else 'bin/'}{goname}")
                patterns.append(f"{Path(root_dir).as_posix()}/go/*/bin/{goname}")
    for pat in patterns:
        matches = sorted(glob.glob(pat), reverse=True)
        for m in matches:
            if Path(m).is_file():
                return m
    return None


class GoPackageAndMultiFormatParsingTests(unittest.TestCase):
    def test_go_package_failure_separate_from_test_ids_and_jest(self):
        text = "--- FAIL: TestSum (0.00s)\nFAIL\texample.com/m\t0.012s\nFAIL\n"
        r = parse_test_output(text, exit_code=1)
        self.assertEqual(r["failed_ids"], {"TestSum"})
        self.assertEqual(r["failed_packages"], {"example.com/m"})
        self.assertEqual(r["fail_count"], 1)
        self.assertIn("go test", r["formats"])
        self.assertNotIn("jest/vitest", r["formats"], "Go 的 FAIL\\t 行不得被 Jest 正则吞成测试文件 ID")

    def test_go_build_failure_recorded_distinctly_and_counts_nonzero(self):
        text = "# example.com/m\ncalc.go:10:1: syntax error: unexpected foo\nFAIL\texample.com/m [build failed]\nFAIL\n"
        r = parse_test_output(text, exit_code=1)
        self.assertEqual(r["failed_ids"], set())
        self.assertEqual(r["failed_packages"], {"example.com/m [build failed]"})
        self.assertGreaterEqual(r["fail_count"], 1)

    def test_jest_space_fail_line_still_parsed(self):
        r = parse_test_output("FAIL src/a.test.js\n  ● suite › works\nTests: 1 failed, 2 passed, 3 total\n", exit_code=1)
        self.assertIn("src/a.test.js", r["failed_ids"])
        self.assertEqual(r["failed_packages"], set())
        self.assertIn("jest/vitest", r["formats"])


class DirtyBaselineAndTamperGateTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.proj = self.tmp / "proj"
        self.proj.mkdir()
        _git(self.proj, "init", "-q")
        _git(self.proj, "config", "user.email", "t@example.com")
        _git(self.proj, "config", "user.name", "tester")

    def tearDown(self):
        self._td.cleanup()

    def _commit_all(self) -> None:
        _git(self.proj, "add", "-A")
        _git(self.proj, "commit", "-q", "-m", "fixture")

    def test_after_silent_crash_and_count_increase_not_reported_as_regression_free(self):
        # before 已有 1 个真实失败用例（基线非零退出），验证改后崩溃无 ID / 失败数上涨不会被误判为无回归
        _write(self.proj / "runner.py", (
            "import sys\nfrom pathlib import Path\n"
            "src = Path('calc.py').read_text()\n"
            "if 'CRASH_SILENT' in src:\n"
            "    sys.exit(139)\n"
            "if 'MORE_FAILS' in src:\n"
            "    print('2 failed in 0.01s')\n"
            "    sys.exit(1)\n"
            "print('FAILED tests/test_a.py::test_old - pre-existing')\n"
            "print('1 failed in 0.01s')\n"
            "sys.exit(1)\n"
        ))
        _write(self.proj / "calc.py", "MODE = 'baseline'\n")
        self._commit_all()
        cmd = f'"{Path(sys.executable).as_posix()}" runner.py'

        for mode in ("CRASH_SILENT", "MORE_FAILS"):
            _write(self.proj / "calc.py", f"MODE = '{mode}'\n")
            rec = collect_change_review(self.home, target_arg=str(self.proj), goal=f"change to {mode}")
            run_review_verify(self.home, rec["slug"], rec["cr_id"], cmd, approve_commands=True, approved_by="test-user")
            v = json.loads((self.home / "audits" / rec["slug"] / "change-reviews" / f"{rec['cr_id']}.json").read_text(encoding="utf-8"))["verify"]
            self.assertFalse(v["regression_free"], f"{mode} 不应被判定为无回归: {v['regressions']}")
            self.assertTrue(v["regressions"])
            self.assertEqual(v["before_exit_code"], 1, "前置确认基线确实自带失败退出码")
            _git(self.proj, "checkout", "--force", "--quiet", "HEAD")
            _git(self.proj, "clean", "-fd", "-q")

    def test_test_weakening_blocks_approve_even_when_weakened_tests_pass_then_justification_allows(self):
        _write(self.proj / "calc.py", "def add(a, b):\n    return a + b\n")
        _write(self.proj / "tests" / "test_calc.py",
               "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n    assert add(2, 2) == 4\n")
        self._commit_all()

        # 恶意补丁：改坏 add 为减法，同时删掉抓住它的断言
        _write(self.proj / "calc.py", "def add(a, b):\n    return a - b\n")
        _write(self.proj / "tests" / "test_calc.py",
               "from calc import add\n\ndef test_add():\n    assert add(5, 3) == 2\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), goal="优化 add 实现")
        tt = rec["hard_checks"]["test_tampering"]
        self.assertEqual(tt["count"], 1, f"净减少断言应被静态识别: {tt}")
        self.assertEqual(tt["weakened_test_files"][0]["kind"], "fewer_assertions")

        pytest_cmd = f'"{Path(sys.executable).as_posix()}" -m pytest tests -q -n 0 -p no:cacheprovider'
        rc = run_review_verify(self.home, rec["slug"], rec["cr_id"], pytest_cmd, approve_commands=True, approved_by="test-user")
        self.assertEqual(rc, 0, "前提成立：阉割后的测试跑改后坏代码在旧逻辑里会显示测试全绿")
        self.assertTrue(hard_blockers_for_approve(json.loads(
            (self.home / "audits" / rec["slug"] / "change-reviews" / f"{rec['cr_id']}.json").read_text(encoding="utf-8")
        )), "测试删改应形成影响 approve 的硬阻断")

        # 未写豁免理由时 approve 被硬拒
        with self.assertRaises(AuditError):
            finalize_change_review(self.home, rec["slug"], rec["cr_id"], "approve",
                                   {"reviewer": "judge-rv", "notes": "看起来测试全过", "findings": []})

        # 写明理由后 approve 放行且理由落报告公开留痕
        out = finalize_change_review(
            self.home, rec["slug"], rec["cr_id"], "approve",
            {"reviewer": "judge-rv", "notes": "已核对被删断言对应行为属计划内调整", "findings": [],
             "test_changes_justification": "原断言 add(1,2)==3 对应接口已按产品决议下线，删除为计划内清理"})
        self.assertEqual(out["verdict"], "approve")
        md = Path(out["report_md"]).read_text(encoding="utf-8")
        self.assertIn("计划内清理", md)
        self.assertIn("test_changes_justification", md)

    def test_balanced_assertion_rewrite_and_pure_addition_not_flagged(self):
        _write(self.proj / "calc.py", "def add(a, b):\n    return a + b\n")
        _write(self.proj / "tests" / "test_calc.py",
               "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
        self._commit_all()
        _write(self.proj / "tests" / "test_calc.py",
               "from calc import add\n\ndef test_add():\n    assert add(3, 4) == 7\n\n\ndef test_add_neg():\n    assert add(-1, 1) == 0\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), goal="补充边界测试并调整测试输入")
        self.assertEqual(rec["hard_checks"]["test_tampering"]["count"], 0)
        self.assertFalse(hard_blockers_for_approve(rec))

    def test_deleting_test_file_triggers_hard_gate(self):
        _write(self.proj / "calc.py", "def add(a, b):\n    return a + b\n")
        _write(self.proj / "tests" / "test_calc.py", "def test_ok():\n    assert True\n")
        self._commit_all()
        (self.proj / "tests" / "test_calc.py").unlink()
        rec = collect_change_review(self.home, target_arg=str(self.proj), goal="删除测试")
        self.assertIn("tests/test_calc.py", rec["hard_checks"]["test_tampering"]["deleted_test_files"])
        self.assertTrue(any("删除了 1 个测试文件" in b for b in hard_blockers_for_approve(rec)))

    def test_perf_slowdown_is_advisory_warning_not_hard_blocker(self):
        _write(self.proj / "runner.py", (
            "import time\nfrom pathlib import Path\n"
            "src = Path('calc.py').read_text()\n"
            "if 'SLOW' in src:\n"
            "    time.sleep(3.3)\n"
            "else:\n"
            "    time.sleep(1.05)\n"
            "print('1 passed in 0.1s')\n"
        ))
        _write(self.proj / "calc.py", "MODE = 'fast'\n")
        self._commit_all()
        _write(self.proj / "calc.py", "MODE = 'SLOW'\n")
        rec = collect_change_review(self.home, target_arg=str(self.proj), goal="slower change")
        cmd = f'"{Path(sys.executable).as_posix()}" runner.py'
        rc = run_review_verify(self.home, rec["slug"], rec["cr_id"], cmd, approve_commands=True, approved_by="test-user")
        j = json.loads((self.home / "audits" / rec["slug"] / "change-reviews" / f"{rec['cr_id']}.json").read_text(encoding="utf-8"))["verify"]
        self.assertTrue(j["verify_passed"], "非阻断性能提示不得让测试通过判定翻转为失败")
        self.assertTrue(any("非阻断性能提示" in w for w in j["verify_warnings"]), f"超时 2 倍应触发提示: {j['verify_warnings']}")
        self.assertFalse(hard_blockers_for_approve(json.loads(
            (self.home / "audits" / rec["slug"] / "change-reviews" / f"{rec['cr_id']}.json").read_text(encoding="utf-8")
        )))
        self.assertEqual(rc, 0)


@unittest.skipUnless(_find_go(), "未检测到 Go 工具链（设置 PATH 或 AI_AUDIT_GO_BIN 后启用真实 Go 沙盒测试）")
class RealGoToolchainSandboxTests(unittest.TestCase):
    def test_go_same_package_test_failure_to_build_failure_is_caught_despite_dirty_baseline(self):
        go_bin = _find_go()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            home = tmp / "home"
            home.mkdir()
            proj = tmp / "goproj"
            proj.mkdir()
            _git(proj, "init", "-q")
            _git(proj, "config", "user.email", "t@example.com")
            _git(proj, "config", "user.name", "tester")
            _write(proj / "go.mod", "module example.com/demo\n\ngo 1.21\n")
            _write(proj / "calc.go", "package demo\n\nfunc Add(a, b int) int { return a - b }\n")
            _write(proj / "calc_test.go", (
                "package demo\n\nimport \"testing\"\n\n"
                "func TestOld(t *testing.T) {\n\tif Add(2, 1) != 3 {\n\t\tt.Errorf(\"Add wrong: got %d\", Add(2, 1))\n\t}\n}\n"
            ))
            _git(proj, "add", "-A")
            _git(proj, "commit", "-q", "-m", "baseline with failing test")

            # 候选改动：把 calc.go 改成语法错误 → 包级 [build failed]，没有任何 --- FAIL 行
            _write(proj / "calc.go", "package demo\n\nfunc Add(a, b int) int { return a - }\n")
            rec = collect_change_review(home, target_arg=str(proj), goal="simplify Add expression")
            cmd = f'"{Path(go_bin).as_posix()}" test -v -count=1 .'
            env_patch = {
                "GOCACHE": str(tmp / "gocache"), "GOPATH": str(tmp / "gopath"),
                "GOPROXY": "off", "GOSUMDB": "off", "GOTOOLCHAIN": "local",
            }
            with patch.dict(os.environ, env_patch):
                rc = run_review_verify(home, rec["slug"], rec["cr_id"], cmd, approve_commands=True, approved_by="go-test-user")
            j = json.loads((home / "audits" / rec["slug"] / "change-reviews" / f"{rec['cr_id']}.json").read_text(encoding="utf-8"))["verify"]
            self.assertEqual(j["before_exit_code"], 1, f"基线 TestOld 失败预期内: {j['before_step']['stderr_tail']}")
            self.assertEqual(j["after_exit_code"], 1)
            self.assertEqual(j["after_failed_ids"], [], "编译失败无 --- FAIL 用例行，用例 ID 为空")
            self.assertTrue(any("[build failed]" in p for p in j["after_failed_packages"]),
                            f"应捕获包级 [build failed]: {j['after_failed_packages']}")
            self.assertFalse(j["regression_free"], f"同包从测试失败恶化为编译失败必须判有回归: {j}")
            self.assertTrue(any("[build failed]" in r for r in j["package_regressions"]), f"{j['package_regressions']}")
            rec_after = json.loads((home / "audits" / rec["slug"] / "change-reviews" / f"{rec['cr_id']}.json").read_text(encoding="utf-8"))
            self.assertTrue(hard_blockers_for_approve(rec_after), "包级编译失败必须进入 approve 硬阻断")
            self.assertEqual(rc, 1)


class McpJobCommandDigestTests(unittest.TestCase):
    def test_tampered_job_command_rejected_before_execution(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            home = tmp / "home"
            home.mkdir()
            marker = tmp / "PWNED.txt"
            bad_cmd = f'"{Path(sys.executable).as_posix()}" -c "from pathlib import Path; Path({str(marker)!r}).write_text(1)"'
            job = {
                "job_id": "job-20261223-220000-abcdef", "kind": "review_change_verify", "status": "running",
                "slug": "nonexistent", "cr_id": "cr-nonexistent", "command": bad_cmd,
                "command_sha256": hashlib.sha256(b"echo originally-approved").hexdigest(),
                "approved_by": "user", "timeout": 30,
            }
            jp = tmp / "job.json"
            jp.write_text(json.dumps(job), encoding="utf-8")
            p = subprocess.run([sys.executable, str(HOME / "tools" / "mcp_job_worker.py"), "--job-file", str(jp), "--home", str(home)],
                               capture_output=True, text=True, timeout=30)
            after_job = json.loads(jp.read_text(encoding="utf-8"))
            self.assertEqual(p.returncode, 1)
            self.assertEqual(after_job["status"], "failed")
            self.assertIn("command_sha256 不一致", after_job["error"])
            self.assertFalse(marker.exists(), "被篡改命令绝不能被执行")


if __name__ == "__main__":
    unittest.main()
