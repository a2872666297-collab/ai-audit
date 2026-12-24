#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轻量 AST 函数复杂度/嵌套指标回归：口径准确、只作线索不扣分、目标目录只读。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME / "tools"))
sys.path.insert(0, str(HOME / "tests"))

from _cli_runner import run_cli_fast  # noqa: E402
from auditlib.core import walk_and_hash  # noqa: E402
from auditlib.func_complexity import (  # noqa: E402
    FUNCTION_COMPLEXITY_THRESHOLDS,
    analyze_python_source,
    scan_function_complexity,
)


def _func_by_name(res: dict, name: str) -> dict:
    hits = [f for f in res["functions"] if f["name"] == name]
    assert len(hits) == 1, f"expected 1 function {name}, got {hits}"
    return hits[0]


class FunctionComplexityUnitTests(unittest.TestCase):
    def test_basic_if_counts_body_lines_nesting_and_cyclomatic(self):
        src = "def f(x):\n    if x > 0:\n        return 1\n    return 0\n"
        res = analyze_python_source(src, "a.py")
        self.assertTrue(res["ok"])
        f = _func_by_name(res, "f")
        self.assertEqual(f["body_lines"], 3)
        self.assertEqual(f["max_nesting"], 1)
        self.assertEqual(f["cyclomatic"], 2)  # 1 + 1 个 If

    def test_elif_chain_does_not_inflate_nesting(self):
        src = (
            "def classify(x):\n"
            "    if x == 1:\n        return 'a'\n"
            "    elif x == 2:\n        return 'b'\n"
            "    elif x == 3:\n        return 'c'\n"
            "    else:\n        return 'd'\n"
        )
        f = _func_by_name(analyze_python_source(src), "classify")
        self.assertEqual(f["max_nesting"], 1, "elif 不应被当成更深的 if 嵌套")
        self.assertEqual(f["cyclomatic"], 4)  # 1 + 3 个 If（elif 也是 If 节点）

    def test_nested_function_does_not_inflate_outer_function(self):
        src = (
            "def outer():\n"
            "    def inner(a, b, c, d):\n"
            "        for x in a:\n"
            "            for y in b:\n"
            "                while y:\n"
            "                    if x:\n"
            "                        y -= 1\n"
            "        return inner\n"
            "    return 0\n"
        )
        res = analyze_python_source(src)
        outer = _func_by_name(res, "outer")
        inner = _func_by_name(res, "outer.inner")
        self.assertEqual(outer["max_nesting"], 0, "内层函数的循环嵌套不得算进外层函数")
        self.assertEqual(outer["cyclomatic"], 1, "内层函数的分支不得算进外层圈复杂度")
        self.assertEqual(inner["max_nesting"], 4)
        self.assertEqual(inner["cyclomatic"], 5)  # 1 + for + for + while + if = 5

    def test_boolop_and_comprehension_filters_in_cyclomatic(self):
        src = (
            "def f(a, b, c, xs):\n"
            "    flag = a and b or c\n"
            "    vals = [x for x in xs if x > 0 and x < 10]\n"
            "    return flag and vals\n"
        )
        f = _func_by_name(analyze_python_source(src), "f")
        # base 1 + (or +1 与 and +1，共 +2) + 推导式 if 过滤 +1 + 过滤内 and +1 + return and +1 = 6
        self.assertEqual(f["cyclomatic"], 6)

    def test_decorators_not_counted_in_body_lines(self):
        src = "@dec1\n@dec2\ndef f():\n    'doc'\n    x = 1\n    return x\n"
        f = _func_by_name(analyze_python_source(src), "f")
        self.assertEqual(f["lineno"], 3)
        self.assertEqual(f["body_lines"], 3)  # doc / x = 1 / return x

    def test_async_function_and_syntax_error_handled(self):
        ok = analyze_python_source("async def af(items):\n    async for i in items:\n        pass\n")
        self.assertTrue(ok["ok"])
        f = _func_by_name(ok, "af")
        self.assertEqual(f["max_nesting"], 1)
        self.assertEqual(f["cyclomatic"], 2)

        bad = analyze_python_source("def broken(:\n    pass\n", "bad.py")
        self.assertFalse(bad["ok"])
        self.assertTrue(bad["error"])
        self.assertEqual(bad["functions"], [])


class FunctionComplexityScanTests(unittest.TestCase):
    def test_thresholds_and_exclusions(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            # 构造超过 body_lines=80 阈值的长函数
            long_src = "def long_fn():\n" + "".join(f"    x{i} = {i}\n" for i in range(90))
            (t / "long_fn.py").write_text(long_src, encoding="utf-8")
            (t / "helper.js").write_text("function f() { return 1; }\n", encoding="utf-8")
            (t / "broken.py").write_text("def (\n", encoding="utf-8")
            (t / "test_long.py").write_text(long_src, encoding="utf-8")  # 测试文件应排除

            out = scan_function_complexity(
                t, ["long_fn.py", "helper.js", "broken.py", "test_long.py", "tests/test_x.py"]
            )
            self.assertEqual(out["python_files_listed"], 2)
            self.assertEqual(out["python_files_scanned"], 1)
            self.assertEqual(out["syntax_error_count"], 1)
            self.assertEqual(out["syntax_error_files"][0]["path"], "broken.py")
            self.assertEqual(out["non_python_code_files_not_covered"], 1)
            self.assertEqual(out["long_function_count"], 1)
            self.assertEqual(out["long_functions"][0]["path"], "long_fn.py")
            self.assertIn("long_function", out["long_functions"][0]["reasons"])
            self.assertIn("非行业标准", out["thresholds_note"])

    def test_cli_checks_and_deepchecks_integration_readonly(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            proj = root / "proj"
            (proj / "src").mkdir(parents=True)
            deep_src = (
                "def deeply_nested(a):\n"
                "    if a:\n"
                "        for x in range(3):\n"
                "            while x > 0:\n"
                "                try:\n"
                "                    x -= 1\n"
                "                except Exception:\n"
                "                    pass\n"
                "    return a\n"
            )
            (proj / "src" / "logic.py").write_text(deep_src, encoding="utf-8")
            (proj / "src" / "other.js").write_text("const x = 1;\n", encoding="utf-8")
            # 测试文件里的高嵌套函数不得进入非测试源码指标
            (proj / "tests").mkdir(parents=True)
            (proj / "tests" / "test_logic.py").write_text(deep_src, encoding="utf-8")

            before = walk_and_hash(proj)[1]
            p1 = run_cli_fast(home, "checks", "--target", str(proj))
            checks_out = json.loads(p1.stdout)
            fc_checks = checks_out["function_complexity"]
            self.assertEqual(fc_checks["deep_nesting_count"], 1)
            self.assertEqual(fc_checks["deep_nesting_functions"][0]["path"], "src/logic.py")
            self.assertGreaterEqual(fc_checks["non_python_code_files_not_covered"], 1)
            # 不混入 overengineering_candidates（不触发 OE 扣分候选语义）
            self.assertNotIn("deep_nesting", str(checks_out["overengineering_candidate_kinds"]))

            run_cli_fast(home, "scan", "--target", str(proj), "--slug", "fcproj")
            run_cli_fast(home, "deepchecks", "--slug", "fcproj", "--target", str(proj))
            dc = json.loads((home / "audits" / "fcproj" / "deepchecks.json").read_text(encoding="utf-8"))
            fc_dc = dc["modules"]["function_complexity"]
            self.assertEqual(fc_dc["deep_nesting_count"], 1)
            self.assertEqual(fc_dc["python_files_scanned"], 1)
            self.assertEqual(fc_dc["thresholds"], FUNCTION_COMPLEXITY_THRESHOLDS)

            after = walk_and_hash(proj)[1]
            self.assertEqual(before, after, "checks 与 deepchecks 必须对被检查目录零写入")


if __name__ == "__main__":
    unittest.main()
