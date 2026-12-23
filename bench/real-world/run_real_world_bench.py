#!/usr/bin/env python3
"""Public reproducible real-world benchmark for ai-audit's deterministic change gate.

Measures (no LLM semantic judge inside scoring):
  1. Sandbox before/after gate (verify_passed / regression_free) vs. independent ground truth.
  2. Deterministic finalize policy (approve iff sandbox verify_passed and no hard blockers, else reject).

What this does NOT prove: LLM semantic judgment accuracy on subjective audits, or human-calibrated
scoring accuracy. It proves the deterministic sandbox gate and declared policy reproduce on real OSS cases.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
AUDITKIT = REPO_ROOT / "tools" / "auditkit.py"
sys.path.insert(0, str(REPO_ROOT / "tools"))
from auditlib.change_patch import apply_unified_diff_to_tree  # noqa: E402


def now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat()


def run_cmd(cmd: list[str], cwd: Path, env: dict | None = None, timeout: int = 180) -> tuple[int, str, str, float]:
    t0 = time.time()
    p = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    return p.returncode, p.stdout or "", p.stderr or "", round(time.time() - t0, 3)


def git(repo: Path, *args: str) -> str:
    rc, out, err, _ = run_cmd(["git", *args], repo, timeout=60)
    if rc != 0:
        raise RuntimeError(f"git {' '.join(args)} failed ({rc}): {err[-300:]}")
    return out.strip()


def extract_git_tree(repo: Path, ref: str, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", ref],
                          capture_output=True, timeout=90, check=True)
    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tf:
        tf.extractall(str(dst), filter="data")


def junit_failed_ids(junit_path: Path) -> list[str]:
    if not junit_path.exists():
        return []
    ids = set()
    for tc in ET.parse(str(junit_path)).getroot().iter("testcase"):
        if any(ch.tag in ("failure", "error") for ch in tc):
            cn, nm = tc.attrib.get("classname", "").strip(), tc.attrib.get("name", "").strip()
            ids.add(f"{cn}::{nm}" if cn and nm else (nm or cn))
    return sorted(ids)


def compute_metrics(case_results: list[dict]) -> dict:
    """Pure metric calculation: only cases whose independent ground truth reproduced are scored."""
    scored = [c for c in case_results if c.get("ground_truth_reproduced")]
    excluded = [c for c in case_results if not c.get("ground_truth_reproduced")]
    good = [c for c in scored if c["kind"] == "good"]
    bad = [c for c in scored if c["kind"] == "bad"]

    def ratio(a: int, b: int) -> float | None:
        return round(a / b, 4) if b else None

    good_ok = sum(1 for c in good if c["final_verdict"] == "approve")
    bad_ok = sum(1 for c in bad if c["final_verdict"] in ("reject", "revise"))
    gate_ok = sum(1 for c in scored if c.get("gate_matches_gt"))
    n_g, n_b, n_s = len(good), len(bad), len(scored)
    return {
        "scored_cases": n_s,
        "excluded_env_cases": len(excluded),
        "excluded_case_ids": [c["case_id"] for c in excluded],
        "good_total": n_g, "good_approved": good_ok,
        "good_pass_rate": ratio(good_ok, n_g),
        "false_positive_rate": ratio(n_g - good_ok, n_g),
        "bad_total": n_b, "bad_rejected": bad_ok,
        "bad_catch_rate": ratio(bad_ok, n_b),
        "false_negative_rate": ratio(n_b - bad_ok, n_b),
        "sandbox_gate_matches_gt_count": gate_ok,
        "sandbox_gate_matches_gt_rate": ratio(gate_ok, n_s),
        "perfect_expected_outcomes": (n_s > 0 and n_s == len(case_results) and good_ok == n_g and bad_ok == n_b and gate_ok == n_s),
    }


def ensure_repo(work_dir: Path, case: dict) -> Path:
    repos = work_dir / "repos"
    repos.mkdir(parents=True, exist_ok=True)
    dst = repos / case["repo_name"]
    if not dst.exists():
        rc, _, err, _ = run_cmd(["git", "clone", "--quiet", "--depth", "150", case["repo_url"], str(dst)], work_dir, timeout=240)
        if rc != 0:
            raise RuntimeError(f"git clone {case['repo_url']} failed: {err[-300:]}")
    for rev in (case["commit"], case["parent"]):
        rc, _, _, _ = run_cmd(["git", "rev-parse", "--verify", rev + "^{commit}"], dst, timeout=30)
        if rc != 0:
            run_cmd(["git", "fetch", "--quiet", "--deepen=200", "origin"], dst, timeout=180)
            git(dst, "rev-parse", "--verify", rev + "^{commit}")
    return dst


def make_patch(repo: Path, case: dict) -> bytes:
    c, p = case["commit"], case["parent"]
    if case["patch_mode"] == "commit_diff":
        cmd = ["git", "diff", p, c]
    elif case["patch_mode"] == "revert_src_only":
        cmd = ["git", "diff", c, p, "--", "src/"]
    else:
        raise ValueError(f"未知 patch_mode: {case['patch_mode']}")
    out = subprocess.run(cmd, cwd=str(repo), capture_output=True, check=True, timeout=30).stdout
    assert out, f"patch 为空: {case['case_id']}"
    return out


def run_ground_truth(repo: Path, case: dict, patch_bytes: bytes, gt_root: Path, py_cmd: list[str], env: dict) -> dict:
    base = case["parent"] if case["kind"] == "good" else case["commit"]
    before_dir, after_dir = gt_root / "before", gt_root / "after"
    extract_git_tree(repo, base, before_dir)
    extract_git_tree(repo, base, after_dir)
    info = apply_unified_diff_to_tree(after_dir, patch_bytes.decode("utf-8"), reverse=False, allow_fuzz=False)
    if info.get("applied_count", 0) == 0:
        raise RuntimeError(f"ground truth 补丁未修改任何文件: {case['case_id']}")
    tf = case["test_file"]
    rc_b, out_b, err_b, _ = run_cmd(py_cmd + ["-m", "pytest", tf, "-q", "-p", "no:cacheprovider", "--junitxml=gt.xml"], before_dir, env=env)
    rc_a, out_a, err_a, _ = run_cmd(py_cmd + ["-m", "pytest", tf, "-q", "-p", "no:cacheprovider", "--junitxml=gt.xml"], after_dir, env=env)
    fb, fa = junit_failed_ids(before_dir / "gt.xml"), junit_failed_ids(after_dir / "gt.xml")
    new_fails = sorted(set(fa) - set(fb))
    if case["kind"] == "good":
        reproduced = (rc_b == 0 and rc_a == 0 and not new_fails)
    else:
        reproduced = (rc_b == 0 and rc_a != 0 and len(new_fails) >= 1)
    return {
        "before_exit": rc_b, "after_exit": rc_a,
        "before_failed_count": len(fb), "after_failed_count": len(fa),
        "new_failed_test_ids": new_fails, "ground_truth_reproduced": reproduced,
        "stderr_tail": (err_b + err_a)[-300:] if not reproduced else "",
    }


def run_case(spec: dict, work_dir: Path, timeout: int) -> dict:
    cid = spec["case_id"]
    repo = ensure_repo(work_dir, spec)
    patch_bytes = make_patch(repo, spec)
    env = dict(os.environ, PYTHONPATH=spec.get("target_pythonpath", "src"))
    py_cmd = [sys.executable]
    gt = run_ground_truth(repo, spec, patch_bytes, work_dir / "gt" / cid, py_cmd, env)

    base = spec["parent"] if spec["kind"] == "good" else spec["commit"]
    git(repo, "checkout", "--quiet", "--force", "--detach", base)
    proc = subprocess.run(["git", "apply", "--whitespace=nowarn"], cwd=str(repo), input=patch_bytes, capture_output=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"worktree git apply failed {cid}: {proc.stderr[-300:]}")

    slug = f"rw-bench-{cid}-{int(time.time())}"
    t0 = time.time()
    rc_c, out_c, err_c, _ = run_cmd([
        "python", str(AUDITKIT), "review-change", "collect", "--target", str(repo), "--base", base,
        "--slug", slug, "--goal", spec["goal"], "--author", "upstream-commit-author",
    ], REPO_ROOT, timeout=timeout)
    if rc_c != 0 or "{" not in out_c:
        raise RuntimeError(f"collect failed {cid}: {out_c[-300:]} {err_c[-300:]}")
    cr_id = json.loads(out_c[out_c.index("{"):])["cr_id"]
    cr_json_path = REPO_ROOT / "audits" / slug / "change-reviews" / f"{cr_id}.json"
    cr_md_path = REPO_ROOT / "audits" / slug / "change-reviews" / f"{cr_id}.md"

    test_cmd = f'"{sys.executable}" -m pytest {spec["test_file"]} -q -p no:cacheprovider --junitxml=.verify-junit.xml'
    rc_v, out_v, err_v, _ = run_cmd([
        "python", str(AUDITKIT), "review-change", "verify", "--cr-id", cr_id,
        "--command", test_cmd, "--baseline-ref", base,
        "--approve", "benchmark-runner (user invoked script)", "--model-channel", "deterministic-script (no LLM judge)",
    ], REPO_ROOT, env=env, timeout=max(timeout, 300))
    rec = json.loads(cr_json_path.read_text(encoding="utf-8"))
    v = rec.get("verify") or {}

    hard_blockers = hard_blockers_at_verify(rec)
    approve_ok = bool(v.get("verify_passed")) and not hard_blockers
    verdict = "approve" if approve_ok else "reject"
    findings = [] if approve_ok else [{
        "priority": "P2", "title": "沙盒门禁未通过", "file": spec["test_file"],
        "evidence": "verify.regressions / verify.verify_passed",
        "detail": f"verify_passed={v.get('verify_passed')} regression_free={v.get('regression_free')} regressions={v.get('regressions')}",
    }]
    assess_file = work_dir / f"{cid}-assessment.json"
    assess_file.write_text(json.dumps({
        "reviewer": "rw-bench-deterministic-rule", "notes": "自动基准规则判定：沙盒验证通过且无硬阻断则 approve，否则 reject。",
        "findings": findings, "recommendation": "自动基准规则输出，非 LLM 语义裁判",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    rc_f, out_f, err_f, _ = run_cmd([
        "python", str(AUDITKIT), "review-change", "finalize", "--cr-id", cr_id,
        "--verdict", verdict, "--assessment", str(assess_file), "--reviewer", "rw-bench-deterministic-rule",
    ], REPO_ROOT, timeout=timeout)
    if rc_f != 0:
        raise RuntimeError(f"finalize failed {cid}: {out_f[-300:]} {err_f[-300:]}")

    if spec["kind"] == "good":
        gate_matches = (v.get("regression_free") is True and v.get("before_exit_code") == 0 and v.get("after_exit_code") == 0)
        expected_met = (verdict == "approve")
    else:
        gate_matches = (v.get("regression_free") is False or (v.get("before_exit_code") == 0 and v.get("after_exit_code") != 0))
        expected_met = (verdict in ("reject", "revise"))

    return {
        "case_id": cid, "repo_name": spec["repo_name"], "kind": spec["kind"], "commit": spec["commit"], "base": base,
        "test_file": spec["test_file"], "cr_id": cr_id, "cr_json_sha256": hashlib.sha256(cr_json_path.read_bytes()).hexdigest(),
        "final_verdict": verdict, "verdict_rule": "approve iff verify_passed and no hard_blockers else reject (deterministic rule)",
        "expected_met": expected_met, "gate_matches_gt": gate_matches,
        "ground_truth": gt, "ground_truth_reproduced": gt["ground_truth_reproduced"],
        "verify": {
            "verify_passed": v.get("verify_passed"), "regression_free": v.get("regression_free"),
            "before_exit_code": v.get("before_exit_code"), "after_exit_code": v.get("after_exit_code"),
            "regressions_count": len(v.get("regressions") or []),
            "gt_new_failed_count": len(gt.get("new_failed_test_ids") or []),
            "target_unchanged": v.get("target_unchanged"), "sandbox_deleted": v.get("sandbox_deleted"),
        },
        "end_to_end_sec": round(time.time() - t0, 3),
    }


def hard_blockers_at_verify(rec: dict) -> list:
    from auditlib.change_finalize import hard_blockers_for_approve
    return hard_blockers_for_approve(rec)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cases", default=str(SCRIPT_DIR / "cases.json"), help="cases.json 路径")
    ap.add_argument("--work-dir", default=None, help="临时工作目录（默认系统临时目录新建，运行结束不自动删除以便复查）")
    ap.add_argument("--out", default=None, help="结果输出文件前缀（写 <前缀>.json 和 <前缀>.md；默认写到 <work-dir>/report）")
    ap.add_argument("--recorded-by-author", action="store_true", help="标记该产物为作者预录参考快照（普通复现勿加）")
    ap.add_argument("--timeout", type=int, default=180, help="单个子进程超时秒数")
    ap.add_argument("--strict", action="store_true", help="若非满分（或有被排除的环境案例）则退出码 1")
    args = ap.parse_args()

    spec_doc = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    work_dir = Path(args.work_dir).resolve() if args.work_dir else Path(tempfile.mkdtemp(prefix="ai-audit-rw-bench-"))
    work_dir.mkdir(parents=True, exist_ok=True)
    out_prefix = Path(args.out).resolve() if args.out else (work_dir / "report")

    started = now_iso()
    t_start = time.time()
    results = []
    for spec in spec_doc["cases"]:
        print(f"[run] {spec['case_id']} ...", flush=True)
        r = run_case(spec, work_dir, args.timeout)
        results.append(r)
        print(f"      verdict={r['final_verdict']} gate_matches_gt={r['gate_matches_gt']} "
              f"gt_reproduced={r['ground_truth_reproduced']} e2e={r['end_to_end_sec']}s", flush=True)
    for name in {s["repo_name"] for s in spec_doc["cases"]}:
        rdir = work_dir / "repos" / name
        if rdir.exists():
            run_cmd(["git", "checkout", "--quiet", "--force", "origin/HEAD"], rdir)

    metrics = compute_metrics(results)
    ai_commit = ""
    rc, head_sha, _, _ = run_cmd(["git", "rev-parse", "HEAD"], REPO_ROOT, timeout=20)
    if rc == 0:
        ai_commit = head_sha
    doc = {
        "generated_at": now_iso(), "started_at": started,
        "recorded_by_author": bool(args.recorded_by_author),
        "ai_audit_commit": ai_commit, "python": sys.version.split()[0], "platform": sys.platform,
        "model_judge_involved": False,
        "finalize_policy": "deterministic rule: approve iff verify_passed and no hard_blockers else reject",
        "scope_note": "本基准测量确定性沙盒门禁与声明规则的可复现性，不证明 LLM 语义裁判或主观评分的准确率，也未使用人工金标准盲测。",
        "wall_sec_total": round(time.time() - t_start, 2),
        "metrics": metrics, "cases": results, "work_dir": str(work_dir),
    }
    out_prefix.parent.mkdir(parents=True, exist_ok=True)
    json_path = out_prefix.with_suffix(".json")
    md_path = out_prefix.with_suffix(".md")
    json_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    m = metrics
    md_lines = [
        "# ai-audit 真实开源改动门禁公开基准报告", "",
        f"- 生成时间：{doc['generated_at']} ｜ 类型：{'作者预录参考快照' if doc['recorded_by_author'] else '独立复现运行'}",
        f"- ai-audit commit：`{ai_commit}` ｜ Python `{doc['python']}` / `{doc['platform']}` ｜ 总耗时 {doc['wall_sec_total']}s",
        "- 判定方式：沙盒双跑测试（无 LLM 裁判打分）；finalize 用固定规则 `verify_passed 且无硬阻断才 approve，否则 reject`",
        f"- 说明：{doc['scope_note']}", "",
        "## 汇总指标", "",
        "| 指标 | 数值 |", "|---|---:|",
        f"| 有效计分案例 / 因环境未复现被排除 | {m['scored_cases']} / {m['excluded_env_cases']} {m['excluded_case_ids']} |",
        f"| 好改动放行率 | {m['good_pass_rate']} ({m['good_approved']}/{m['good_total']}) |",
        f"| 好改动误拒率（假阳性） | {m['false_positive_rate']} |",
        f"| 坏改动抓出率 | {m['bad_catch_rate']} ({m['bad_rejected']}/{m['bad_total']}) |",
        f"| 坏改动漏放率（假阴性） | {m['false_negative_rate']} |",
        f"| 沙盒门禁结论与独立 ground truth 一致率 | {m['sandbox_gate_matches_gt_rate']} ({m['sandbox_gate_matches_gt_count']}/{m['scored_cases']}) |",
        f"| 全部预期结果完全吻合 | {m['perfect_expected_outcomes']} |", "",
        "## 逐案例明细", "",
        "| case_id | 类型 | 判定 | before/after 退出码 | 捕获回归数 / 基准新增失败数 | ground truth 复现 | 门禁与基准一致 | 端到端耗时 |",
        "|---|---|---|---|---|---|---|---:|",
    ]
    for c in results:
        v = c["verify"]
        md_lines.append(f"| {c['case_id']} | {c['kind']} | {c['final_verdict']} | {v['before_exit_code']}/{v['after_exit_code']} | "
                        f"{v['regressions_count']} / {v['gt_new_failed_count']} | {c['ground_truth_reproduced']} | {c['gate_matches_gt']} | {c['end_to_end_sec']}s |")
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    print("\n[summary]", json.dumps(metrics, ensure_ascii=False, indent=2), flush=True)
    print(f"[files] {json_path}\n        {md_path}", flush=True)
    if args.strict and not m["perfect_expected_outcomes"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
