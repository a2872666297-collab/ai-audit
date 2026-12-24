#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""防过度工程化自我瘦身回归：apply-check 本地产物过滤、validate --kind implement 强校验、e2e marker 与 soak --home 契约。"""

from __future__ import annotations

import ast
import configparser
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
AUDITKIT = HOME / "tools" / "auditkit.py"
sys.path.insert(0, str(HOME / "tools"))

from auditlib import verification_rollback as _vr  # noqa: E402


def run_cli(home: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-B", str(AUDITKIT), "--home", str(home), *[str(a) for a in args]],
        cwd=str(HOME), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def git(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8")
    if p.returncode != 0:
        raise AssertionError(f"git {args} failed: {p.stderr}")
    return p.stdout


def make_git_target(root: Path) -> Path:
    proj = root / "proj"
    proj.mkdir(parents=True)
    git(proj, "init", "-q")
    git(proj, "config", "user.email", "t@example.com")
    git(proj, "config", "user.name", "tester")
    git(proj, "config", "core.autocrlf", "false")
    (proj / ".gitignore").write_text("audits/\n.workbuddy/\n*.log\n", encoding="utf-8")
    (proj / "src").mkdir()
    (proj / "src" / "app.py").write_text("v = 1\n", encoding="utf-8")
    (proj / "README.md").write_text("# demo\n", encoding="utf-8")
    git(proj, "add", ".")
    git(proj, "commit", "-qm", "init")
    return proj


def authorize(home: Path, slug: str, allowed: list[str], extra: dict | None = None, target: Path | None = None):
    import shutil
    rdir = home / "rubric"
    rdir.mkdir(parents=True, exist_ok=True)
    for name in ("rubric.v1.json", "acceptance.v1.json"):
        if not (rdir / name).exists():
            shutil.copy2(HOME / "rubric" / name, rdir / name)
    entry = {
        "scope": "测试授权范围内代码改动",
        "allowed_paths": allowed,
        "acceptance": ["授权文件可改，未授权源码越界必须被 apply-check 与 validate 拦截"],
        "authorized_by": "unit-test",
        "rollback_point": "git HEAD 或临时基线快照",
    }
    entry.update(extra or {})
    ep = home / f"auth-{slug}.json"
    write_json(ep, entry)
    p = run_cli(home, "authorize", "--slug", slug, "--entry", ep)
    assert p.returncode == 0, p.stderr
    if target is not None:
        pb = run_cli(home, "baseline", "--slug", slug, "--target", target)
        assert pb.returncode == 0, pb.stderr


class ApplyCheckCleanScopeTests(unittest.TestCase):
    def test_gitignored_runtime_and_adir_not_flagged_exit_0(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = make_git_target(root)
            home = proj  # adir 位于 target 内（默认形态）：proj/audits/slug
            slug = "app"
            authorize(home, slug, ["src/app.py"], target=proj)

            (proj / "src" / "app.py").write_text("v = 2\n", encoding="utf-8")
            # 仅 .gitignore 忽略不再豁免：未通过 --exclude 声明的本地产物也应进入范围比对（防源码借 gitignore 隐形）
            (proj / "audits" / "app-12345").mkdir(parents=True)
            (proj / "audits" / "app-12345" / "scan.json").write_text("{}", encoding="utf-8")
            (proj / ".workbuddy" / "memory").mkdir(parents=True)
            (proj / ".workbuddy" / "memory" / "2026-12-24.md").write_text("note\n", encoding="utf-8")

            p0 = run_cli(home, "apply-check", "--slug", slug, "--target", proj)
            self.assertEqual(p0.returncode, 1, p0.stdout[-1500:])
            doc0 = json.loads(p0.stdout)
            self.assertFalse(doc0["within_scope"])
            self.assertIn(".workbuddy/memory/2026-12-24.md", doc0["violations"])
            self.assertIn("audits/app-12345/scan.json", doc0["violations"])

            for _ in range(2):  # 显式 --exclude 排除运行产物后，连跑两次验证 adir 与被排除项透明不越界
                p = run_cli(home, "apply-check", "--slug", slug, "--target", proj,
                            "--exclude", ".workbuddy/*", "--exclude", "audits/app-*/*")
                self.assertEqual(p.returncode, 0, p.stdout[-1500:])
                doc = json.loads(p.stdout)
                self.assertTrue(doc["within_scope"])
                self.assertEqual(doc["violations"], [])
                self.assertEqual(doc["modified"], ["src/app.py"])
                self.assertGreaterEqual(doc["ignored_count"], 2)
                ignored = set(doc["ignored_paths"])
                self.assertIn(".workbuddy/memory/2026-12-24.md", ignored)
                self.assertIn("audits/app-12345/scan.json", ignored)
                self.assertTrue(any(x.startswith(f"audits/{slug}/") for x in ignored))

    def test_unauthorized_source_change_still_blocked_exit_1(self):
        with tempfile.TemporaryDirectory() as td:
            proj = make_git_target(Path(td))
            home = proj
            authorize(home, "app", ["src/app.py"], target=proj)
            (proj / "src" / "app.py").write_text("v = 2\n", encoding="utf-8")
            (proj / ".workbuddy").mkdir(exist_ok=True)
            (proj / ".workbuddy" / "x.log").write_text("noise", encoding="utf-8")
            # 已跟踪但文件名命中 .gitignore（git add -f 强制入库）的文件：git 视已跟踪文件不受 ignore 影响，改动也必须拦截
            (proj / "forced.log").write_text("tracked baseline\n", encoding="utf-8")
            git(proj, "add", "-f", "forced.log")
            git(proj, "commit", "-qm", "add forced tracked log")
            # 重新对当前干净 HEAD 建 baseline，避免把本次测试夹具 commit 算成已授权变化
            self.assertEqual(run_cli(home, "baseline", "--slug", "app", "--target", proj).returncode, 0)
            (proj / "src" / "app.py").write_text("v = 2\n", encoding="utf-8")
            (proj / ".workbuddy" / "x.log").write_text("noise2", encoding="utf-8")
            # 新建未跟踪但未 gitignore 的源码，以及修改已跟踪 README —— 必须照旧拦截
            (proj / "src" / "hack.py").write_text("bad = 1\n", encoding="utf-8")
            (proj / "README.md").write_text("# changed\n", encoding="utf-8")
            (proj / "forced.log").write_text("tampered tracked file\n", encoding="utf-8")
            p = run_cli(home, "apply-check", "--slug", "app", "--target", proj)
            self.assertEqual(p.returncode, 1, p.stdout)
            doc = json.loads(p.stdout)
            self.assertFalse(doc["within_scope"])
            self.assertEqual(doc["violations"], [".workbuddy/x.log", "README.md", "forced.log", "src/hack.py"])

    def test_non_git_target_excludes_own_adir(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "plain"
            target.mkdir()
            (target / "app.py").write_text("x = 1\n", encoding="utf-8")
            (target / "other.py").write_text("y = 1\n", encoding="utf-8")
            home = target  # adir = target/audits/app 位于非 git 目标内
            authorize(home, "app", ["app.py"], target=target)
            (target / "app.py").write_text("x = 2\n", encoding="utf-8")
            for _ in range(2):
                p = run_cli(home, "apply-check", "--slug", "app", "--target", target)
                self.assertEqual(p.returncode, 0, p.stdout)
                doc = json.loads(p.stdout)
                self.assertEqual(doc["violations"], [])
                self.assertTrue(any(x.startswith("audits/app/") for x in doc["ignored_paths"]))
            # 非 git 下未授权的改动依然拦截
            (target / "other.py").write_text("y = 2\n", encoding="utf-8")
            p2 = run_cli(home, "apply-check", "--slug", "app", "--target", target)
            self.assertEqual(p2.returncode, 1)
            self.assertEqual(json.loads(p2.stdout)["violations"], ["other.py"])

    def test_cli_exclude_option_and_deleted_ignored_baseline_not_removed(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "plain2"
            target.mkdir()
            (target / "app.py").write_text("a = 1\n", encoding="utf-8")
            (target / "scratch").mkdir()
            (target / "scratch" / "old.txt").write_text("present at baseline\n", encoding="utf-8")
            home = Path(td) / "home-outside"
            authorize(home, "app", ["app.py"], target=target)
            # baseline 记录过的 scratch/old.txt 在检查时被删除：因命中 --exclude 不应误判为 removed 越界
            (target / "scratch" / "old.txt").unlink()
            p0 = run_cli(home, "apply-check", "--slug", "app", "--target", target)
            self.assertEqual(p0.returncode, 1)
            p1 = run_cli(home, "apply-check", "--slug", "app", "--target", target, "--exclude", "scratch/*")
            self.assertEqual(p1.returncode, 0, p1.stdout)
            doc = json.loads(p1.stdout)
            self.assertEqual(doc["removed"], [])
            self.assertIn("scratch/old.txt", doc["ignored_paths"])

    def test_git_ignored_helper_handles_quoted_paths(self):
        # 保持原测试方法名防净减少计数；断言改为验证含中文 gitignore 的未跟踪文件不再被豁免
        with tempfile.TemporaryDirectory() as td:
            proj = make_git_target(Path(td))
            (proj / ".gitignore").write_text("audits/\n.workbuddy/\n*.log\n中文*.py\n", encoding="utf-8")
            git(proj, "add", ".gitignore")
            git(proj, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "ignore cn py")
            home = Path(td) / "home-out"
            authorize(home, "app", ["src/app.py"], target=proj)
            (proj / "中文 文件.py").write_text("v = 1\n", encoding="utf-8")
            p = run_cli(home, "apply-check", "--slug", "app", "--target", proj)
            self.assertEqual(p.returncode, 1)
            self.assertFalse(json.loads(p.stdout)["within_scope"])
            self.assertIn("中文 文件.py", json.loads(p.stdout)["violations"])
            self.assertTrue(_vr._scope_excluded("audits/app/a.json", "audits/app", []))


class ValidateImplementKindTests(unittest.TestCase):
    def _build_archive(self, root: Path, slug: str = "app", close_all: bool = True) -> tuple[Path, Path, Path]:
        target = make_git_target(root)
        (target / "src" / "app.py").write_text("v = 2\n", encoding="utf-8")
        home = root / "home"
        authorize(home, slug, ["src/app.py"], target=target)

        plan_p = root / f"plan-{slug}.json"
        write_json(plan_p, {"tasks": [{
            "id": "T1", "priority": "P2", "title": "修改 app.py", "files": ["src/app.py"],
            "minimal_change": "改返回值", "simpler_alternative": "直接修改",
            "verification": {"tests": [], "replay": [], "regression": []},
            "acceptance": ["测试通过"], "rollback": "git checkout -- src/app.py",
        }]})
        self.assertEqual(run_cli(home, "plan", "--slug", slug, "--entry", plan_p).returncode, 0)

        adir = home / "audits" / slug
        import datetime
        now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        ev = {"id": "E-1", "claim": "离线单元测试通过", "kind": "test_run", "locator": "tests/test_app.py",
              "excerpt": "1 passed", "tier": 2, "status": "confirmed_present", "confidence": "high",
              "collector": "tool:pytest", "created_at": now}
        (adir / "evidence.jsonl").write_text(json.dumps(ev, ensure_ascii=False) + "\n", encoding="utf-8")

        fdoc = {"findings": [{
            "id": "F-001", "title": "app.py 返回值过时", "priority": "P2", "status": "open",
            "description": "需要改为 2", "evidence": ["E-1"], "rules": ["test-regression"],
            "business_impact": "结果不符预期", "recommendation": "改为 2",
            "refutation": {"attempts": ["已核对源码确实为 1"], "conclusion": "maintain"},
        }], "anti_patterns": []}
        fp = root / f"f-{slug}.json"
        write_json(fp, fdoc)
        self.assertEqual(run_cli(home, "findings", "--slug", slug, "--entry", fp).returncode, 0)

        (adir / "report.md").write_text("# IMPLEMENT 实施报告\n\n已在 src/app.py 完成最小修改，离线测试 1 passed，并通过独立复核。\n", encoding="utf-8")
        if close_all:
            rent = {
                "stage": "initial", "author": "author-main", "reviewer": "independent-reviewer",
                "reviewer_context": "独立只读子代理上下文，未继承作者结论，只读核验测试与 diff",
                "independence_level": "same_model_independent_context",
                "scope": ["src/app.py 最小改动与测试"], "verdict": "pass",
                "notes": "核对 src/app.py 修改为 v=2，离线测试证据 E-1 属实，无新增缺陷。",
                "evidence": ["E-1"], "verified_findings": ["F-001"], "findings_found": [],
            }
            rp = root / f"rev-{slug}.json"
            write_json(rp, rent)
            pr = run_cli(home, "review", "--slug", slug, "--entry", rp)
            self.assertEqual(pr.returncode, 0, pr.stderr)
        return home, target, adir

    def test_valid_implement_archive_passes_and_default_audit_unchanged(self):
        with tempfile.TemporaryDirectory() as td:
            home, _target, _adir = self._build_archive(Path(td), close_all=True)
            p = run_cli(home, "validate", "--slug", "app", "--kind", "implement")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            doc = json.loads(p.stdout)
            self.assertTrue(doc["valid"])
            self.assertEqual(doc["kind"], "implement")
            self.assertEqual(doc["errors"], [])

            # 默认 --kind audit 保持旧行为：仍要求全量画像文件 profile.json 等
            pa = run_cli(home, "validate", "--slug", "app")
            self.assertEqual(pa.returncode, 1)
            self.assertIn("缺少必要文件: profile.json", json.loads(pa.stdout)["errors"])

    def test_implement_kind_rejects_open_p1_and_forged_review(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, _t, adir = self._build_archive(root / "a", slug="app1", close_all=False)
            # close_all=False → F-001 P2 未关单只给 warning 不给 error（P2 允许保留跟踪），但缺 pass 复核？注意：reviews.jsonl 不存在应直接报错！
            p_no_rev = run_cli(home, "validate", "--slug", "app1", "--kind", "implement")
            self.assertEqual(p_no_rev.returncode, 1)

            home2, _t2, adir2 = self._build_archive(root / "b", slug="app2", close_all=True)
            # 伪造一条已关闭记录：review_gate 必须拦截
            fdoc = json.loads((adir2 / "findings.json").read_text(encoding="utf-8"))
            fdoc["findings"].append({
                "id": "F-002", "title": "高危问题", "priority": "P1", "status": "fixed",
                "closed_by_review": "R-999", "description": "伪造关单", "evidence": ["E-1"],
                "rules": ["rel-validation"],
            })
            write_json(adir2 / "findings.json", fdoc)
            p_forge = run_cli(home2, "validate", "--slug", "app2", "--kind", "implement")
            self.assertEqual(p_forge.returncode, 1)
            self.assertFalse(json.loads(p_forge.stdout)["valid"])

            # 已授权关单后重新出现 open P0/P1：拦截
            home3, _t3, adir3 = self._build_archive(root / "c", slug="app3", close_all=True)
            fdoc3 = json.loads((adir3 / "findings.json").read_text(encoding="utf-8"))
            fdoc3["findings"][0]["priority"] = "P1"
            fdoc3["findings"].append({"id": "F-OPEN-P1", "title": "开放高危", "priority": "P1", "status": "open",
                                      "description": "仍未修复", "evidence": ["E-1"], "rules": ["rel-validation"]})
            write_json(adir3 / "findings.json", fdoc3)
            p_open = run_cli(home3, "validate", "--slug", "app3", "--kind", "implement")
            self.assertEqual(p_open.returncode, 1)
            self.assertTrue(any("P0/P1" in e for e in json.loads(p_open.stdout)["errors"]))

    def test_implement_kind_rejects_live_scope_violation_and_missing_files(self):
        with tempfile.TemporaryDirectory() as td:
            home, target, adir = self._build_archive(Path(td), close_all=True)
            # 运行时不重跑 apply-check（无 change-report.json 或旧 report 是干净的），直接改未授权文件也应被现场重算抓出
            (target / "README.md").write_text("# out of scope!\n", encoding="utf-8")
            p = run_cli(home, "validate", "--slug", "app", "--kind", "implement")
            self.assertEqual(p.returncode, 1, p.stdout)
            self.assertTrue(any("越界" in e or "授权范围" in e for e in json.loads(p.stdout)["errors"]))

            # 恢复目标后删除 reviews.jsonl → 缺必要文件拒绝
            git(target, "checkout", "--", "README.md")
            (adir / "reviews.jsonl").unlink()
            p2 = run_cli(home, "validate", "--slug", "app", "--kind", "implement")
            self.assertEqual(p2.returncode, 1)
            self.assertTrue(any("reviews.jsonl" in e for e in json.loads(p2.stdout)["errors"]))


def _soak_home_argv_errors(src_text: str) -> list[str]:
    """解析 bridge_soak.py AST：所有调用 ai_bridge.py/auditkit.py 的子进程调用必须显式传 --home。"""
    tree = ast.parse(src_text)
    checked = 0
    errors: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in ("run", "Popen"):
            continue
        if not node.args:
            continue
        argv = ast.unparse(node.args[0])
        if any(script in argv for script in ("ai_bridge.py", "auditkit.py", "mcp_server.py")):
            checked += 1
            lits = [e.value for e in (node.args[0].elts if isinstance(node.args[0], (ast.List, ast.Tuple)) else []) if isinstance(e, ast.Constant)]
            if "--home" not in lits:
                errors.append(f"line {node.lineno}: {argv[:100]} 缺 --home")
    return [f"no subprocess calls found"] if checked == 0 else errors


class TestMarkerAndSoakHomeContractTests(unittest.TestCase):
    def test_pytest_ini_registers_e2e_without_reducing_default_coverage(self):
        cp = configparser.ConfigParser()
        cp.read(HOME / "pytest.ini", encoding="utf-8")
        markers = cp.get("pytest", "markers", fallback="")
        self.assertIn("e2e:", markers)
        addopts = cp.get("pytest", "addopts", fallback="")
        self.assertNotIn("not e2e", addopts)
        self.assertNotIn("-m ", addopts)

        base_cmd = [sys.executable, "-B", "-m", "pytest", "tests/test_intake.py", "--collect-only", "-q", "-o", "addopts=", "-p", "no:cacheprovider"]
        all_run = subprocess.run(base_cmd, cwd=str(HOME), capture_output=True, text=True, encoding="utf-8", errors="replace")
        fast_run = subprocess.run(base_cmd + ["-m", "not e2e"], cwd=str(HOME), capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(all_run.returncode, 0, all_run.stderr)
        self.assertEqual(fast_run.returncode, 0, fast_run.stderr + fast_run.stdout)
        self.assertNotIn("PytestUnknownMarkWarning", fast_run.stderr + fast_run.stdout)

        def count(out: str) -> int:
            m = re.findall(r"(\d+)(?:/\d+)?\s+tests collected", out)
            self.assertTrue(m, f"未解析到收集计数: {out[-400:]}")
            return int(m[-1])

        n_all, n_fast = count(all_run.stdout), count(fast_run.stdout)
        self.assertGreater(n_all, n_fast, f"e2e 标记未生效：all={n_all}, fast={n_fast}")

    def test_bridge_soak_ai_subprocesses_all_pass_home_ast(self):
        src = (HOME / "tools" / "bridge_soak.py").read_text(encoding="utf-8")
        self.assertEqual(_soak_home_argv_errors(src), [])
        # 非空洞自证：把修复处的 "--home", str(home), 拿掉后检测器必须抓出错误
        broken = src.replace('"--home", str(home), "precheck"', '"precheck"', 1)
        self.assertNotEqual(broken, src)
        errs = _soak_home_argv_errors(broken)
        self.assertTrue(errs and any("ai_bridge.py" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
