#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨环境桥接与改动评审长跑压测（Soak Test）。

用法：python tools/bridge_soak.py [--rounds 12] [--concurrency 6] [--out report.json]

在系统临时目录创建 4 类真实外部工作区（Python git、Node JS git、非 git Python、纯方案目录），
在并发多轮负载下执行 precheck、review-change collect/verify/finalize、多 MCP stdio 客户端并发握手与调用、
后台异步 verify job 并发执行；核心机制是**间歇性注入已知真 bug 作为真值（ground truth）**，检验长跑下
是否漏判（坏改动判过）或误判（好改动判不过），并核验目标目录零工具垃圾写入、slug 零串档、临时沙盒零残留。
"""

from __future__ import annotations

import argparse
import difflib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from auditlib.core import AuditError, now_iso  # noqa: E402
from auditlib.change_review_core import collect_change_review  # noqa: E402
from auditlib.change_finalize import finalize_change_review  # noqa: E402
from auditlib.change_verify import run_review_verify  # noqa: E402
from auditlib.mcp_jobs import read_job, start_verify_job  # noqa: E402


def _collect(home: Path, **kw) -> tuple[int, dict]:
    try:
        return 0, collect_change_review(home, **kw)
    except AuditError as exc:
        return 2, {"error": str(exc)}


def _quiet(fn, *a, **kw):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = fn(*a, **kw)
    text = buf.getvalue().strip()
    return rc, (json.loads(text[text.find("{"):]) if text.startswith("{") else {})


def _git_init(p: Path) -> None:
    for c in (["git", "init", "-q"], ["git", "config", "user.email", "soak@test"],
              ["git", "config", "user.name", "soak"], ["git", "add", "-A"], ["git", "commit", "-qm", "init"]):
        subprocess.run(c, cwd=str(p), check=True, capture_output=True)


def _py_src(val: int, broken: bool) -> str:
    return f"TAG = {val}\n\ndef calc(x):\n    return x + {('99' if broken else '1')}\n"


PY_TEST = "from calc import calc\n\ndef test_calc_add_one():\n    assert calc(10) == 11\n"
JS_TEST = ("import test from 'node:test';\nimport assert from 'node:assert';\nimport { calc } from './calc.mjs';\n"
           "test('calc adds one', () => assert.equal(calc(10), 11));\n")


def _js_src(val: int, broken: bool) -> str:
    return f"export const TAG = {val};\nexport function calc(x) {{ return x + {('99' if broken else '1')}; }}\n"


def _build_targets(base: Path) -> tuple[dict, Path]:
    py_git = base / "alpha-py" / "app"
    py_git.mkdir(parents=True)
    (py_git / "README.md").write_text("# py app\n", encoding="utf-8")
    (py_git / "calc.py").write_text(_py_src(0, False), encoding="utf-8")
    (py_git / "tests").mkdir()
    (py_git / "tests" / "test_calc.py").write_text(PY_TEST, encoding="utf-8")
    _git_init(py_git)

    js_git = base / "beta-js" / "app"
    js_git.mkdir(parents=True)
    (js_git / "package.json").write_text('{"name":"beta-js","type":"module"}\n', encoding="utf-8")
    (js_git / "calc.mjs").write_text(_js_src(0, False), encoding="utf-8")
    (js_git / "calc.test.mjs").write_text(JS_TEST, encoding="utf-8")
    _git_init(js_git)

    non_git_base = base / "non-git-baseline"
    non_git_base.mkdir(parents=True)
    (non_git_base / "calc.py").write_text(_py_src(0, False), encoding="utf-8")
    (non_git_base / "tests").mkdir()
    (non_git_base / "tests" / "test_calc.py").write_text(PY_TEST, encoding="utf-8")

    non_git = base / "gamma-non-git" / "app"
    shutil.copytree(non_git_base, non_git)
    (non_git / "README.md").write_text("# non git py\n", encoding="utf-8")

    prop_dir = base / "delta-docs" / "app"
    prop_dir.mkdir(parents=True)
    (prop_dir / "README.md").write_text("# docs project\n", encoding="utf-8")

    return {"py_git": py_git, "js_git": js_git, "non_git": non_git, "prop": prop_dir}, non_git_base


def _mcp_client_session(home: Path, target: Path, req_seed: int) -> dict:
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "tools" / "mcp_server.py"), "--home", str(home)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
    )
    try:
        def rpc(rid, method, params):
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
            msg = json.loads(line)
            assert msg.get("id") == rid, f"RPC id mismatch: {msg}"
            return msg

        rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": f"soak-{req_seed}", "version": "1"}})
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()
        tl = rpc(2, "tools/list", {})
        n_tools = len(tl["result"]["tools"])
        c1 = rpc(3, "tools/call", {"name": "precheck", "arguments": {"target": str(target)}})
        pre = json.loads(c1["result"]["content"][0]["text"])
        rpc(4, "tools/call", {"name": "get_review_summary", "arguments": {"target": str(target)}})
        proc.stdin.close()
        rc = proc.wait(timeout=20)
        return {"ok": rc == 0 and n_tools >= 5 and pre.get("read_only_target_unchanged") is True, "rc": rc, "slug": pre.get("slug")}
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def _slug_for(home: Path, cr_id: str) -> str:
    for p in (home / "audits").glob(f"*/change-reviews/{cr_id}.json"):
        return p.parent.parent.name
    raise RuntimeError(f"cannot locate slug for {cr_id}")


def run_soak(rounds: int = 12, concurrency: int = 6) -> dict:
    started = now_iso()
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="ai-soak-work-") as td:
        work = Path(td)
        home = work / "ai-home"
        home.mkdir()
        targets, non_git_base = _build_targets(work)

        import os as _os
        # 使用压测专属临时父目录，避免把并行运行的其他测试正在使用中的临时沙盒误判为“压测残留”
        sbx_parent = work / "cr-sbx-tmp"
        sbx_parent.mkdir()
        old_env_tmp = _os.environ.get("AI_AUDIT_CR_TMP_ROOT")
        _os.environ["AI_AUDIT_CR_TMP_ROOT"] = str(sbx_parent)
        temp_root = sbx_parent
        pre_existing_sbx = set(temp_root.glob("ai-cr-verify-*"))
        errors: list[str] = []
        metrics = {"precheck_runs": 0, "collect_runs": 0, "finalize_runs": 0, "verify_runs": 0, "mcp_sessions": 0, "async_jobs": 0}
        fault_stats = {"clean_total": 0, "clean_passed": 0, "injected_total": 0, "injected_caught": 0, "false_negatives": [], "false_positives": []}
        slugs_seen: dict[str, set[str]] = {k: set() for k in targets}

        py_cmd = f'"{sys.executable}" -m pytest -q -p no:cacheprovider tests/test_calc.py'

        for r in range(1, rounds + 1):
            broken_py = (r % 2 == 0)
            broken_js = (r % 3 == 0)
            broken_ng = (r % 4 == 1)
            (targets["py_git"] / "calc.py").write_text(_py_src(r, broken_py), encoding="utf-8")
            (targets["js_git"] / "calc.mjs").write_text(_js_src(r, broken_js), encoding="utf-8")

            (targets["non_git"] / "calc.py").write_text(_py_src(r, broken_ng), encoding="utf-8")
            diff_ng = "".join(difflib.unified_diff(
                (non_git_base / "calc.py").read_text(encoding="utf-8").splitlines(True),
                _py_src(r, broken_ng).splitlines(True), fromfile="a/calc.py", tofile="b/calc.py"))
            ng_patch_file = work / f"non-git-r{r}.patch"
            ng_patch_file.write_text(diff_ng, encoding="utf-8")
            ng_use_baseline_dir = (r % 2 == 1)  # 奇数轮显式 --baseline-dir，偶数轮换用外部 diff 自动反向还原基线

            prop_md = work / f"proposal-r{r}.md"
            prop_md.write_text(f"# 第 {r} 轮方案\n\n增加定时缓存清理任务以减少内存占用。\n", encoding="utf-8")

            tasks = []
            def do_precheck_subproc(k, tgt):
                p = subprocess.run([sys.executable, str(ROOT / "tools" / "ai_bridge.py"), "--home", str(home), "precheck"],
                                   cwd=str(tgt), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
                if p.returncode != 0:
                    return (k, None, f"rc={p.returncode}: {p.stderr[:200]}")
                return (k, json.loads(p.stdout), None)

            def do_collect(k):
                rc, d = _collect(home, target_arg=str(targets[k]), goal=f"soak round {r}",
                                 proposal_file=str(prop_md) if k == "prop" else None,
                                 diff_file=str(ng_patch_file) if k == "non_git" else None)
                return (k, d if rc == 0 else None, None if rc == 0 else str(d))

            def do_verify(k, cmd, expect_clean, bdir=None):
                rc, d = _collect(home, target_arg=str(targets[k]), goal=f"soak verify {r}",
                                 diff_file=str(ng_patch_file) if k == "non_git" else None)
                if rc != 0:
                    return (k, None, f"collect for verify failed: {d}")
                argv = [sys.executable, str(ROOT / "tools" / "ai_bridge.py"),
                        "--home", str(home), "review-change", "verify",
                        "--cr-id", d["cr_id"], "--command", cmd, "--approve", "soak-user"]
                if bdir:
                    argv += ["--baseline-dir", bdir]
                cp = subprocess.run(argv, cwd=str(work), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
                if cp.returncode not in (0, 1):
                    return (k, None, f"verify CLI unexpected rc={cp.returncode}: {(cp.stdout + cp.stderr)[:300]}")
                vd = json.loads(cp.stdout)
                return (k, {"vd": vd, "slug": d["slug"], "cr_id": d["cr_id"], "expect_clean": expect_clean}, None)

            for k in targets:
                tasks.append((f"precheck:{k}", lambda k=k, fn=do_precheck_subproc: fn(k, targets[k])))
                tasks.append((f"collect:{k}", do_collect, k))
            tasks.append(("verify:py_git", do_verify, "py_git", py_cmd, not broken_py, None))
            if shutil.which("node"):
                tasks.append(("verify:js_git", do_verify, "js_git", "node --test", not broken_js, None))
            tasks.append(("verify:non_git", do_verify, "non_git", py_cmd, not broken_ng,
                          str(non_git_base) if ng_use_baseline_dir else None))

            results = {}
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                futs = [(label, pool.submit(fn, *args)) for label, fn, *args in tasks]
                for label, fut in futs:
                    try:
                        key, payload, err = fut.result()
                    except Exception as exc:
                        payload, err = None, f"{type(exc).__name__}: {exc}"
                    if err:
                        errors.append(f"round {r} {label}: {err}")
                    else:
                        results[label] = payload

            for k in targets:
                d = results.get(f"precheck:{k}")
                if d:
                    metrics["precheck_runs"] += 1
                    if not d.get("read_only_target_unchanged"):
                        errors.append(f"round {r} precheck target changed: {k}")
                    slugs_seen[k].add(d["slug"])
                cd = results.get(f"collect:{k}")
                if cd:
                    metrics["collect_runs"] += 1
                    slugs_seen[k].add(cd["slug"])

            for k in ("py_git", "js_git", "non_git"):
                info = results.get(f"verify:{k}")
                if not info:
                    continue
                metrics["verify_runs"] += 1
                vd, is_clean, exp_clean = info["vd"], bool(info["vd"].get("verify_passed")), info["expect_clean"]
                if exp_clean:
                    fault_stats["clean_total"] += 1
                    if is_clean:
                        fault_stats["clean_passed"] += 1
                    else:
                        fault_stats["false_negatives"].append({"round": r, "target": k, "note": vd.get("note"), "patch_error": vd.get("patch_error")})
                else:
                    fault_stats["injected_total"] += 1
                    if not is_clean:
                        fault_stats["injected_caught"] += 1
                    else:
                        fault_stats["false_positives"].append({"round": r, "target": k})
                judge = {"reviewer": "soak-judge", "notes": f"soak r{r} verify_passed={is_clean}", "findings": []}
                if not is_clean:
                    judge["findings"] = [{"priority": "P1", "title": "沙盒验证未过", "detail": f"新增回归: {vd.get('regressions')}",
                                          "file": "calc.py", "evidence": str(vd.get("regressions"))}]
                jfile = work / f"judge-{k}-r{r}.json"
                jfile.write_text(json.dumps(judge, ensure_ascii=False), encoding="utf-8")
                cpf = subprocess.run([sys.executable, str(ROOT / "tools" / "ai_bridge.py"), "--home", str(home),
                                      "review-change", "finalize", "--cr-id", info["cr_id"],
                                      "--verdict", "approve" if is_clean else "revise",
                                      "--assessment", str(jfile), "--reviewer", "soak-judge"],
                                     capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
                if cpf.returncode == 0:
                    metrics["finalize_runs"] += 1
                else:
                    errors.append(f"round {r} finalize {k} rc={cpf.returncode}: {(cpf.stdout + cpf.stderr)[:300]}")

            # 并发多 MCP stdio 客户端（模拟 6 个不同宿主会话同时打开）
            if r % 4 == 0:
                mcp_targets = [targets["py_git"], targets["js_git"], targets["non_git"], targets["prop"], targets["py_git"], targets["js_git"]]
                with ThreadPoolExecutor(max_workers=6) as pool:
                    mres = list(pool.map(lambda x: _mcp_client_session(home, x[1], x[0]), enumerate(mcp_targets)))
                for idx, mr in enumerate(mres):
                    metrics["mcp_sessions"] += 1
                    if not mr.get("ok"):
                        errors.append(f"round {r} MCP session {idx} failed: {mr}")

            # 并发后台异步 verify jobs（3 个不同 cr_id × 各 2 个并发任务，均为干净代码）
            if r in (2, 10):
                (targets["py_git"] / "calc.py").write_text(_py_src(r, False), encoding="utf-8")
                (targets["js_git"] / "calc.mjs").write_text(_js_src(r, False), encoding="utf-8")
                (targets["non_git"] / "calc.py").write_text(_py_src(r, False), encoding="utf-8")
                job_ids = []
                diff_async = "".join(difflib.unified_diff(
                    (non_git_base / "calc.py").read_text(encoding="utf-8").splitlines(True),
                    _py_src(r, False).splitlines(True), fromfile="a/calc.py", tofile="b/calc.py"))
                ng_async_patch = work / f"ng-async-r{r}.patch"
                ng_async_patch.write_text(diff_async, encoding="utf-8")
                for k, cmd in (("py_git", py_cmd), ("js_git", "node --test"), ("non_git", py_cmd)):
                    if k == "js_git" and not shutil.which("node"):
                        continue
                    rc, cd = _collect(home, target_arg=str(targets[k]), goal=f"async {r} {k}",
                                      diff_file=str(ng_async_patch) if k == "non_git" else None)
                    if rc != 0:
                        errors.append(f"round {r} async collect {k} failed: {cd}")
                        continue
                    for _ in range(2):
                        bdir = str(non_git_base) if k == "non_git" else None
                        jinfo = start_verify_job(home, cd["cr_id"], cmd, "soak-async-user", slug=cd["slug"], timeout=60, baseline_dir=bdir)
                        job_ids.append(jinfo["job_id"])
                deadline = time.time() + 120
                pending = set(job_ids)
                while pending and time.time() < deadline:
                    time.sleep(0.8)
                    for jid in list(pending):
                        st = read_job(home, jid)
                        if st["status"] not in ("queued", "running"):
                            pending.discard(jid)
                            metrics["async_jobs"] += 1
                            if st["status"] != "done":
                                errors.append(f"async job {jid} ended with {st['status']}: {json.dumps(st.get('error') or st.get('result'), ensure_ascii=False)[:240]}")
                if pending:
                    errors.append(f"async jobs timed out: {sorted(pending)}")

            print(f"[soak] round {r}/{rounds} done, errors_so_far={len(errors)}", file=sys.stderr, flush=True)

        all_slugs_flat = []
        for k, sset in slugs_seen.items():
            if len(sset) != 1:
                errors.append(f"target {k} saw multiple slugs: {sset}")
            all_slugs_flat.extend(sset)
        if len(all_slugs_flat) != len(set(all_slugs_flat)):
            errors.append(f"slug collision across different targets: {slugs_seen}")

        for k, tgt in targets.items():
            entries = [p.relative_to(tgt).as_posix() for p in tgt.rglob("*") if p.is_file()]
            forbidden = [e for e in entries if any(seg in e for seg in ("__pycache__", ".pytest_cache", "audits/"))]
            if forbidden:
                errors.append(f"target {k} polluted by audit tool artifacts: {forbidden[:5]}")

        leftover_sbx = [p for p in temp_root.glob("ai-cr-verify-*") if p not in pre_existing_sbx]
        if leftover_sbx:
            errors.append(f"leftover sandbox temp dirs after soak: {[str(p) for p in leftover_sbx[:5]]}")
        if old_env_tmp is None:
            _os.environ.pop("AI_AUDIT_CR_TMP_ROOT", None)
        else:
            _os.environ["AI_AUDIT_CR_TMP_ROOT"] = old_env_tmp

        return {
            "started_at": started, "finished_at": now_iso(), "wall_sec": round(time.time() - t0, 2),
            "rounds_requested": rounds, "concurrency": concurrency,
            "metrics": metrics, "fault_injection": fault_stats,
            "slugs_per_target": {k: sorted(s) for k, s in slugs_seen.items()},
            "leftover_sandboxes": len(leftover_sbx), "errors": errors, "passed": len(errors) == 0,
        }


def main() -> int:
    ap = argparse.ArgumentParser(description="ai-audit 跨环境长跑压测")
    ap.add_argument("--rounds", type=int, default=12)
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument("--out")
    args = ap.parse_args()
    rep = run_soak(args.rounds, args.concurrency)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: rep[k] for k in ("passed", "wall_sec", "rounds_requested", "concurrency", "metrics", "fault_injection", "leftover_sandboxes", "errors")},
                     ensure_ascii=False, indent=2))
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
