#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.15.1 复核非阻塞建议加固回归：quoted 路径去重、TryStar 嵌套、lambda/超限文件口径披露。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
IS_IN_SANDBOX = os.environ.get("AUDITKIT_INTAKE_SANDBOX") == "1"
sys.path.insert(0, str(HOME / "tools"))
sys.path.insert(0, str(HOME / "tests"))

from _cli_runner import run_cli_fast  # noqa: E402
from auditlib.change_diff import collect_git_diff, parse_unified_diff  # noqa: E402
from auditlib.change_review_core import collect_change_review  # noqa: E402
from auditlib.core import walk_and_hash  # noqa: E402
from auditlib.func_complexity import analyze_python_source, scan_function_complexity  # noqa: E402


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
    _git(repo, "config", "core.quotepath", "true")


class CollectQuotedPathDedupTests(unittest.TestCase):
    def test_rm_cached_chinese_path_modified_worktree_not_duplicated(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            _init_repo(repo)
            name = "中文 测试.py"
            (repo / name).write_text("v = 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-qm", "init")

            # 触发场景：tracked 文件被 git rm --cached，且工作区内容相对 HEAD 又有变化
            _git(repo, "rm", "--cached", name)
            (repo / name).write_text("v = 2\n", encoding="utf-8")

            diff_text, meta = collect_git_diff(repo, base="HEAD")
            self.assertEqual(meta["mode"], "base")
            # 该路径已在 git diff 中（删除条目），不应再作为未跟踪新文件重复注入
            self.assertEqual(meta["untracked_files"], [])
            parsed = parse_unified_diff(diff_text)
            matching = [f for f in parsed["files"] if f["path"] == name]
            self.assertEqual(len(matching), 1, f"同名路径不得重复出现: {parsed['files']}")
            self.assertTrue(matching[0]["is_deleted"])
            self.assertFalse(matching[0]["is_new"])
            self.assertEqual(parsed["files_count"], 1)

    def test_untracked_path_with_space_and_b_slash_still_collected_once(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            _init_repo(repo)
            (repo / "tracked.py").write_text("a = 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-qm", "init")

            special_rel = "dir b/子 目录/新 文件.py"
            sp = repo / special_rel
            sp.parent.mkdir(parents=True)
            sp.write_text("x = 10\ny = 20\n", encoding="utf-8")
            (repo / "plain_new.py").write_text("z = 1\n", encoding="utf-8")

            diff_text, meta = collect_git_diff(repo, base="HEAD")
            self.assertEqual(meta["untracked_files"], [special_rel, "plain_new.py"])
            parsed = parse_unified_diff(diff_text)
            by_path = {}
            for f in parsed["files"]:
                self.assertNotIn(f["path"], by_path, f"重复解析出同一路径: {f['path']}")
                by_path[f["path"]] = f
            self.assertEqual(sorted(by_path.keys()), sorted([special_rel, "plain_new.py"]))
            self.assertTrue(by_path[special_rel]["is_new"])
            self.assertEqual(by_path[special_rel]["added"], 2)
            self.assertEqual(by_path["plain_new.py"]["added"], 1)

    def test_collect_change_review_no_duplicate_files_for_quoted_rm_cached(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            home = root / "home"
            _init_repo(repo)
            name = "中文测试.py"
            (repo / name).write_text("x = 1\n", encoding="utf-8")
            (repo / "keep.py").write_text("k = 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-qm", "init")

            _git(repo, "rm", "--cached", name)
            (repo / name).write_text("x = 2\n", encoding="utf-8")
            (repo / "test_new_extra.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")

            rec = collect_change_review(
                home, target_arg=str(repo), slug_arg="proj", base="HEAD",
                goal="验证 quoted rm --cached 路径不重复计数且未跟踪测试仍计入",
                allowed_paths=[name, "keep.py", "test_new_extra.py"], author="tester",
            )
            paths = [f["path"] for f in rec["files"]]
            self.assertEqual(len(paths), len(set(paths)), f"rec.files 出现重复路径: {paths}")
            self.assertEqual(rec["summary"]["files_count"], len(set(paths)))
            self.assertIn("test_new_extra.py", paths)
            self.assertEqual(rec["hard_blockers"], [])
            self.assertEqual(rec["hard_checks"]["scope_violations"], [])


class FunctionComplexityCaliberTests(unittest.TestCase):
    def test_trystar_except_star_counts_nesting_and_cyclomatic(self):
        src = (
            "def f(x):\n"
            "    try:\n"
            "        raise ValueError('x')\n"
            "    except* ValueError:\n"
            "        if x == 1:\n"
            "            return 1\n"
            "        elif x == 2:\n"
            "            return 2\n"
            "    return 0\n"
        )
        res = analyze_python_source(src, "t.py")
        self.assertTrue(res["ok"])
        f = [row for row in res["functions"] if row["name"] == "f"][0]
        self.assertEqual(f["max_nesting"], 2, "TryStar 与内部 if 应为 2 层嵌套（elif 不虚增）")
        self.assertEqual(f["cyclomatic"], 4)  # 1 + ExceptHandler(1) + If(1) + elif If(1)

    def test_lambda_individually_measured_and_listed_separately(self):
        # 构造一个圈复杂度 > 10 的复杂 lambda（多重 IfExp + and）与一个简单 lambda
        complex_lam = ("lambda a, b, c: (a if a and b else 0) if (b and c) else "
                       "((b if a or b else 0) if (a or c) else (c if a and c else b))")
        src = (
            "def outer(x):\n"
            f"    g = {complex_lam}\n"
            "    return g(x)\n"
            "\n"
            "def outer2():\n"
            "    return lambda a: a\n"
        )
        res = analyze_python_source(src, "lam.py")
        self.assertTrue(res["ok"])
        self.assertEqual(res["lambdas_count"], 2)
        self.assertEqual(len(res["lambdas"]), 2, "每个 lambda 必须单独逐个输出指标")
        self.assertEqual(sorted(f["name"] for f in res["functions"]), ["outer", "outer2"])
        outer = [f for f in res["functions"] if f["name"] == "outer"][0]
        self.assertEqual(outer["max_nesting"], 0)
        self.assertEqual(outer["cyclomatic"], 1, "lambda 内 IfExp/BoolOp 不得并入外层函数")

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            (t / "lam.py").write_text(src, encoding="utf-8")
            out = scan_function_complexity(t, ["lam.py"])
            self.assertEqual(out["functions_total"], 2)
            self.assertEqual(out["lambdas_total"], 2)
            self.assertEqual(out["lambdas_listed"], 2)
            self.assertEqual(len(out["lambda_functions"]), 2)
            top_lam = out["lambda_functions"][0]
            self.assertEqual(top_lam["kind"], "lambda")
            self.assertGreater(top_lam["cyclomatic"], 10, "复杂 lambda 应单独算出高圈复杂度并排在首位")
            self.assertIn("high_cyclomatic", top_lam["reasons"])
            self.assertIn("outer.<lambda@", top_lam["name"])
            self.assertGreaterEqual(out["lambdas_flagged_count"], 1)
            self.assertIn("不并入 functions_total", out["lambda_policy"])

    def test_oversize_python_counted_in_both_checks_and_deepchecks_readonly(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            proj = root / "proj"
            proj.mkdir()
            # 构造 >600KB 的合法 .py（注释填充 + 一个若被解析就会出现的函数）
            big_text = "# pad " + "x" * 601_000 + "\ndef hidden_fn():\n    return 1\n"
            (proj / "big.py").write_text(big_text, encoding="utf-8")
            (proj / "normal.py").write_text("def small():\n    return 1\n", encoding="utf-8")
            (proj / "tool.js").write_text("const x = 1;\n", encoding="utf-8")
            (proj / "test_big.py").write_text(big_text, encoding="utf-8")  # 测试文件仍排除

            before = walk_and_hash(proj)[1]

            checks = json.loads(run_cli_fast(home, "checks", "--target", str(proj)).stdout)
            fc = checks["function_complexity"]
            self.assertEqual(fc["python_files_listed"], 2)
            self.assertEqual(fc["python_files_scanned"], 1)
            self.assertEqual(fc["max_file_bytes"], 600_000)
            self.assertEqual(fc["oversize_python_files_count"], 1)
            self.assertEqual(fc["unreadable_or_oversize_count"], 1)
            self.assertEqual(fc["unreadable_or_oversize_files"], ["big.py"])
            self.assertEqual(fc["functions_total"], 1)  # big.py 未解析，hidden_fn 不计入
            self.assertEqual(fc["non_python_code_files_not_covered"], 1)

            run_cli_fast(home, "scan", "--target", str(proj), "--slug", "overs")
            run_cli_fast(home, "deepchecks", "--slug", "overs", "--target", str(proj))
            dc = json.loads((home / "audits" / "overs" / "deepchecks.json").read_text(encoding="utf-8"))
            fc_dc = dc["modules"]["function_complexity"]
            self.assertEqual(fc_dc["python_files_listed"], 2)
            self.assertEqual(fc_dc["python_files_scanned"], 1)
            self.assertEqual(fc_dc["oversize_python_files_count"], 1)
            self.assertEqual(fc_dc["unreadable_or_oversize_count"], 1)
            self.assertEqual(fc_dc["functions_total"], 1)
            # 模块规模统计（code_rels，含 .py 与 .js）仍保持原有 <=600KB 口径：big.py 不进入（仍为 normal.py + tool.js 共 2）
            self.assertEqual(dc["modules"]["code_files"], 2)

            after = walk_and_hash(proj)[1]
            self.assertEqual(before, after, "checks 与 deepchecks 对目标目录必须零写入")


class PatchByteFidelityAndIsolationTests(unittest.TestCase):
    def test_untracked_and_noeol_patch_git_apply_and_internal_roundtrip(self):
        from auditlib.change_patch import apply_unified_diff_to_tree

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            _init_repo(repo)
            (repo / "base.py").write_text("b = 1\n", encoding="utf-8")
            (repo / "old_noeol.txt").write_bytes(b"old no eol")
            _git(repo, "add", ".")
            _git(repo, "commit", "-qm", "init")

            # 修改已跟踪无尾换行文件为另一个无尾换行内容（git diff 产生双侧 \ No newline 标记）
            (repo / "old_noeol.txt").write_bytes(b"new no eol")
            sources = {
                "empty.txt": b"",
                "noeol.txt": b"last line no newline",
                "dir b/中文 文件.txt": "第一行\n第二行\n".encode("utf-8"),
            }
            for rel, data in sources.items():
                fp = repo / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(data)

            patch_text, meta = collect_git_diff(repo, base="HEAD")
            self.assertEqual(len(meta["untracked_files"]), 3)
            parsed = parse_unified_diff(patch_text)
            self.assertEqual(sorted(f["path"] for f in parsed["files"]),
                             sorted(list(sources.keys()) + ["old_noeol.txt"]))

            # 1) 真实 git apply 到干净 checkout：必须 rc=0 且所有文件字节完全一致
            clone_git = root / "clone_git"
            subprocess.run(["git", "clone", "-q", str(repo), str(clone_git)], check=True, capture_output=True)
            _git(clone_git, "config", "core.autocrlf", "false")
            pf = root / "untracked.patch"
            pf.write_bytes(patch_text.encode("utf-8"))
            ap = subprocess.run(["git", "-C", str(clone_git), "apply", str(pf)],
                                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(ap.returncode, 0, f"git apply 失败: {ap.stderr}")
            for rel, data in sources.items():
                self.assertEqual((clone_git / rel).read_bytes(), data, f"git apply 后字节不符: {rel!r}")
            self.assertEqual((clone_git / "old_noeol.txt").read_bytes(), b"new no eol")

            # 2) 项目内部 apply_unified_diff_to_tree 正向 + 反向还原：字节完全一致、仓库状态回到原样
            tree = root / "clone_tree"
            subprocess.run(["git", "clone", "-q", str(repo), str(tree)], check=True, capture_output=True)
            before_digest = walk_and_hash(tree)[1]
            info = apply_unified_diff_to_tree(tree, patch_text)
            self.assertEqual(info["applied_count"], 4)
            for rel, data in sources.items():
                self.assertEqual((tree / rel).read_bytes(), data, f"内部应用后字节不符: {rel!r}")
            self.assertEqual((tree / "old_noeol.txt").read_bytes(), b"new no eol")

            apply_unified_diff_to_tree(tree, patch_text, reverse=True)
            self.assertEqual(walk_and_hash(tree)[1], before_digest, "反向应用必须完整恢复原工作树字节")
            self.assertEqual((tree / "old_noeol.txt").read_bytes(), b"old no eol")

    def test_clean_git_path_preserves_real_tab_and_strips_timestamp(self):
        from auditlib.change_diff import _clean_git_path
        self.assertEqual(_clean_git_path('"b/a\\tb.txt"'), "a\tb.txt")
        self.assertEqual(_clean_git_path("a/foo\tbar.py"), "foo\tbar.py")
        self.assertEqual(_clean_git_path("a/x.py\t2026-12-24 10:00:00"), "x.py")
        # Windows 磁盘禁止创建 tab 文件名，但 Linux 仓库补丁可能含 tab 路径：解析层跨平台必须保真
        patch = (
            'diff --git "a/tab\\tname.txt" "b/tab\\tname.txt"\n'
            "new file mode 100644\nindex 0000000..1234567\n"
            '--- /dev/null\n+++ "b/tab\\tname.txt"\n@@ -0,0 +1 @@\n+x\n'
        )
        files = parse_unified_diff(patch)["files"]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["path"], "tab\tname.txt")

    def test_checks_and_deepchecks_function_complexity_excluded_tops_aligned(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            proj = root / "proj"
            (proj / "docs").mkdir(parents=True)
            (proj / "runs").mkdir(parents=True)
            (proj / "normal.py").write_text("def normal_f():\n    return 1\n", encoding="utf-8")
            (proj / "docs" / "helper.py").write_text("def doc_f():\n    return 1\n", encoding="utf-8")
            (proj / "runs" / "r.py").write_text("def run_f():\n    return 1\n", encoding="utf-8")

            checks = json.loads(run_cli_fast(home, "checks", "--target", str(proj)).stdout)
            fc_c = checks["function_complexity"]
            self.assertEqual(fc_c["python_files_scanned"], 1, "checks 的 function_complexity 不应统计 docs/runs 下代码")
            self.assertEqual(fc_c["functions_total"], 1)

            run_cli_fast(home, "scan", "--target", str(proj), "--slug", "excl")
            run_cli_fast(home, "deepchecks", "--slug", "excl", "--target", str(proj))
            dc = json.loads((home / "audits" / "excl" / "deepchecks.json").read_text(encoding="utf-8"))
            fc_d = dc["modules"]["function_complexity"]
            self.assertEqual(fc_d["python_files_scanned"], 1)
            self.assertEqual(fc_d["functions_total"], fc_c["functions_total"])

    @unittest.skipIf(IS_IN_SANDBOX, "沙盒内部跳过会嵌套启动沙盒与 MCP 子进程的 soak 压测（由 AUDITKIT_INTAKE_SANDBOX 触发，与 test_intake 一致）")
    def test_soak_smoke_does_not_pollute_repo_default_audits(self):
        sys.path.insert(0, str(HOME / "tools"))
        from bridge_soak import run_soak
        audits_dir = HOME / "audits"
        reg_p = audits_dir / "registry.json"
        before_entries = {p.name for p in audits_dir.iterdir()} if audits_dir.exists() else set()
        before_reg = reg_p.read_bytes() if reg_p.exists() else None

        rep = run_soak(rounds=1, concurrency=2)
        self.assertTrue(rep["passed"], f"soak 自身失败: {rep['errors']}")

        after_entries = {p.name for p in audits_dir.iterdir()} if audits_dir.exists() else set()
        after_reg = reg_p.read_bytes() if reg_p.exists() else None
        self.assertEqual(after_entries, before_entries, "soak 不得往仓库默认 audits/ 写 app-* 或夹具目录")
        self.assertEqual(after_reg, before_reg, "soak 不得改动仓库默认 audits/registry.json")


if __name__ == "__main__":
    unittest.main()
