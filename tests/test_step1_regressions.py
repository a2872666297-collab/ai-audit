"""回归测试：第一步真实走查/基准测试捕获的解析与报告误导缺陷（F-013 / F-014 等）。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from auditlib.change_diff import parse_unified_diff
from auditlib.change_finalize import render_markdown
from auditlib.change_patch import apply_unified_diff_to_tree
from auditlib.change_test_results import combine_step_result, xml_fingerprints


class ReverseDiffHeaderTests(unittest.TestCase):
    def test_git_diff_dash_r_headers_apply_as_modification_not_new_file(self):
        diff = (
            "diff --git b/src/pkg/mod.py a/src/pkg/mod.py\n"
            "index 1111111..2222222 100644\n"
            "--- b/src/pkg/mod.py\n"
            "+++ a/src/pkg/mod.py\n"
            "@@ -1,3 +1,2 @@\n"
            " line_a = 1\n"
            "-line_b = 2\n"
            " line_c = 3\n"
        )
        parsed = parse_unified_diff(diff)
        f = parsed["files"][0]
        self.assertEqual(f["old_path"], "src/pkg/mod.py")
        self.assertEqual(f["path"], "src/pkg/mod.py")
        self.assertFalse(f["is_new"])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src" / "pkg").mkdir(parents=True)
            target = root / "src" / "pkg" / "mod.py"
            target.write_text("line_a = 1\nline_b = 2\nline_c = 3\n", encoding="utf-8")
            apply_unified_diff_to_tree(root, diff)
            self.assertEqual(target.read_text(encoding="utf-8"), "line_a = 1\nline_c = 3\n")

    def test_dash_header_updates_old_path_after_diff_git_and_dev_null_flags(self):
        # diff --git 与 --- 不一致时以 --- 为准；/dev/null 即使无 new/deleted file mode 也正确识别
        diff_new = (
            "diff --git a/src/new.py b/src/new.py\n"
            "--- /dev/null\n"
            "+++ b/src/new.py\n"
            "@@ -0,0 +1,2 @@\n"
            "+x = 1\n"
            "+y = 2\n"
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            apply_unified_diff_to_tree(root, diff_new)
            self.assertEqual((root / "src" / "new.py").read_text(encoding="utf-8"), "x = 1\ny = 2\n")

        diff_del = (
            "diff --git a/src/gone.py b/src/gone.py\n"
            "--- a/src/gone.py\n"
            "+++ /dev/null\n"
            "@@ -1,1 +0,0 @@\n"
            "-bye = True\n"
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src" / "gone.py").write_text("bye = True\n", encoding="utf-8")
            apply_unified_diff_to_tree(root, diff_del)
            self.assertFalse((root / "src" / "gone.py").exists())


class CrossFormatFailedIdsTests(unittest.TestCase):
    def test_pytest_text_and_junit_same_failure_deduped(self):
        text_out = (
            "F\nFAILED tests/test_misc.py::TestMiscellaneous::test_key_recursion_limit - RecursionError\n"
            "1 failed in 0.05s\n"
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fp_before = xml_fingerprints(root)  # 快照必须在写 JUnit 之前采集
            (root / "junit.xml").write_text(
                '<?xml version="1.0"?><testsuite name="pytest" tests="1" failures="1">'
                '<testcase classname="tests.test_misc.TestMiscellaneous" name="test_key_recursion_limit">'
                '<failure message="RecursionError">t</failure></testcase></testsuite>',
                encoding="utf-8",
            )
            res = combine_step_result(text_out, 1, root, fp_before)
            self.assertEqual(len(res["failed_ids"]), 1)
            self.assertEqual(res["fail_count"], 1)
            self.assertEqual(res["failed_ids"], {"tests.test_misc.TestMiscellaneous::test_key_recursion_limit"})

    def test_root_level_module_without_dot_in_classname_deduped(self):
        # 复核员 R-003 捕获：根目录 test_root.py 的 JUnit classname="test_root" 不含点号，也必须归一
        text_out = "FAILED test_root.py::test_fail - AssertionError: boom\n1 failed in 0.01s\n"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fp = xml_fingerprints(root)
            (root / "junit.xml").write_text(
                '<testsuite tests="1" failures="1"><testcase classname="test_root" name="test_fail">'
                '<failure message="boom">t</failure></testcase></testsuite>',
                encoding="utf-8",
            )
            res = combine_step_result(text_out, 1, root, fp)
            self.assertEqual(res["failed_ids"], {"test_root::test_fail"})
            self.assertEqual(res["fail_count"], 1)

    def test_root_level_cross_format_and_nested_class_ids(self):
        with tempfile.TemporaryDirectory() as td:
            root_b = Path(td) / "b"
            root_a = Path(td) / "a"
            root_b.mkdir()
            root_a.mkdir()
            rb = combine_step_result("FAILED test_root.py::test_fail - e\n1 failed in 0.01s\n", 1, root_b, xml_fingerprints(root_b))
            fp_a = xml_fingerprints(root_a)
            (root_a / "j.xml").write_text(
                '<testsuite tests="1" failures="1"><testcase classname="test_root" name="test_fail">'
                '<failure message="e">t</failure></testcase></testsuite>',
                encoding="utf-8",
            )
            ra = combine_step_result("", 1, root_a, fp_a)
            self.assertEqual(ra["failed_ids"] - rb["failed_ids"], set())
            # 嵌套类 JUnit classname 含多层点号时与 pytest 多级 :: 一致（使用独立干净目录避免串扫父目录 XML）
            root_c = Path(td) / "c"
            root_c.mkdir()
            rn_text = combine_step_result("FAILED test_root.py::Outer::Inner::test_x - e\n1 failed\n", 1, root_c, xml_fingerprints(root_c))
            fp_c = xml_fingerprints(root_b)
            (root_b / "n.xml").write_text(
                '<testsuite tests="1" failures="1"><testcase classname="test_root.Outer.Inner" name="test_x">'
                '<failure>e</failure></testcase></testsuite>',
                encoding="utf-8",
            )
            rn_junit = combine_step_result("", 1, root_b, fp_c)
            self.assertEqual(rn_text["failed_ids"], rn_junit["failed_ids"])

    def test_cross_format_same_failure_in_before_and_after_is_not_false_regression(self):
        text_fail = "FAILED tests/test_misc.py::TestMiscellaneous::test_key_recursion_limit - err\n1 failed in 0.05s\n"
        with tempfile.TemporaryDirectory() as td:
            root_b = Path(td) / "b"
            root_a = Path(td) / "a"
            root_b.mkdir()
            root_a.mkdir()
            # before 只有 pytest 文本失败 ID；after 只有 JUnit XML 同一失败 ID
            rb = combine_step_result(text_fail, 1, root_b, xml_fingerprints(root_b))
            fp_a = xml_fingerprints(root_a)
            (root_a / "r.xml").write_text(
                '<testsuite tests="1" failures="1"><testcase classname="tests.test_misc.TestMiscellaneous" '
                'name="test_key_recursion_limit"><failure message="e">t</failure></testcase></testsuite>',
                encoding="utf-8",
            )
            ra = combine_step_result("", 1, root_a, fp_a)
            self.assertEqual(ra["failed_ids"] - rb["failed_ids"], set())
            # after 下一次运行覆盖同一 JUnit 文件（before_fp 在写入前采集）：同名用例仍归一去重，恰好新增 1 个回归
            fp_a2 = xml_fingerprints(root_a)
            import time as _t
            _t.sleep(0.02)  # 确保 mtime 变化可被识别
            (root_a / "r.xml").write_text(
                '<testsuite tests="2" failures="2">'
                '<testcase classname="tests.test_misc.TestMiscellaneous" name="test_key_recursion_limit"><failure>t</failure></testcase>'
                '<testcase classname="tests.test_misc.TestMiscellaneous" name="test_other"><failure>t</failure></testcase>'
                '</testsuite>',
                encoding="utf-8",
            )
            ra2 = combine_step_result("", 1, root_a, fp_a2)
            self.assertEqual(len(ra2["failed_ids"]), 2)
            self.assertEqual(ra2["failed_ids"] - rb["failed_ids"], {"tests.test_misc.TestMiscellaneous::test_other"})


class FinalizeMarkdownClarityTests(unittest.TestCase):
    def _base_rec(self) -> dict:
        return {
            "cr_id": "cr-test", "slug": "s", "target": "/tmp/t", "mode": "diff",
            "goal": "g", "status": "finalized", "created_at": "2026-12-23T20:00:00+08:00",
            "summary": {"files_count": 1, "lines_added": 1, "lines_removed": 1, "code_files_changed_count": 1, "test_files_changed_count": 0},
            "files": [], "hard_checks": {},
            "final": {
                "verdict": "reject", "verdict_label": "不合理，拒绝（reject）", "basis": "diff_plus_sandbox",
                "verified_by_tests": False, "reviewer": "r", "independent_review": True,
                "notes": "捕获回归", "findings": [], "recommendation": "别合",
            },
            "verify": {
                "verify_passed": False, "ran_after": True, "target_unchanged": True, "sandbox_deleted": True,
                "command": ["pytest"], "before_exit_code": 0, "after_exit_code": 1, "command_status": "failed",
                "regressions": ["tests/test_misc.py::T::t1"], "fixed": [], "arch_hard_issues": [],
                "verify_warnings": ["基线补丁应用使用了受限上下文模糊匹配（1 处，详见 apply_info.fuzz_hunks）"],
            },
        }

    def test_rejected_regression_report_distinguishes_executed_vs_passed_and_shows_warnings(self):
        md = render_markdown(self._base_rec())
        self.assertIn("沙盒测试已执行：`True`；测试验证通过：`False`", md)
        self.assertIn("受限上下文模糊匹配（1 处", md)
        self.assertNotIn("经测试验证：`False`", md)

    def test_patch_error_surfaced_in_markdown(self):
        rec = self._base_rec()
        rec["verify"].update({"ran_after": False, "patch_error": "补丁无法应用到基线副本 after: demo", "verify_warnings": []})
        md = render_markdown(rec)
        self.assertIn("补丁应用失败原因（patch_error）：补丁无法应用到基线副本 after: demo", md)


if __name__ == "__main__":
    unittest.main()
