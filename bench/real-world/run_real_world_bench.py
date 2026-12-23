#!/usr/bin/env python3
"""Public reproducible real-world benchmark for ai-audit's deterministic change gate.

Measures (no LLM semantic judge inside scoring):
  1. Sandbox before/after gate + static hard blockers vs. independent ground truth.
  2. Deterministic finalize policy (no test_changes_justification waiver in benchmark).

Scenarios covered:
  - standard: upstream real bugfix commit (expected approve) vs. revert-src-only regression (expected reject).
  - dirty_baseline: baseline already contains real pre-existing upstream test failures; verifies that
    unchanged doc edits / real source fixes are not misjudged and that extra new regressions are caught
    with exact new-failure lists (old baseline failures never counted as new regressions).
  - test_tamper: patch reverts source fix AND deletes/weakens its regression test; ground truth proves the
    source regression via an external test oracle (restored baseline tests), while our gate must block approve.

What this does NOT prove: LLM semantic judgment accuracy on subjective audits, or human-calibrated
scoring accuracy. It proves the deterministic gate and declared policy reproduce on real OSS cases.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shlex
import shutil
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


def split_cmd(s: str) -> list[str]:
    """独立命令拆分（不经 shell；与基准脚本内 ground truth 自包含，不依赖工具内部函数）。"""
    lex = shlex.shlex(s.strip(), posix=True)
    lex.whitespace_split = True
    lex.escape = ""
    return list(lex)


def expand_cmd(tpl: str, tools: dict) -> str:
    out = tpl
    for key in ("python", "go", "node"):
        val = tools.get(key)
        if val:
            out = out.replace("{" + key + "}", f'"{Path(val).as_posix()}"')
    return out


def resolve_tools(go_bin_arg: str | None = None, node_bin_arg: str | None = None) -> dict:
    go_bin = go_bin_arg or os.environ.get("AI_AUDIT_GO_BIN") or shutil.which("go")
    node_bin = node_bin_arg or shutil.which("node")
    return {
        "python": sys.executable,
        "go": str(Path(go_bin).resolve()) if go_bin and Path(go_bin).is_file() else None,
        "node": str(Path(node_bin).resolve()) if node_bin and Path(node_bin).is_file() else None,
    }


def junit_failed_ids(junit_path: Path) -> list[str]:
    if not junit_path.exists():
        return []
    ids = set()
    for tc in ET.parse(str(junit_path)).getroot().iter("testcase"):
        if any(ch.tag in ("failure", "error") for ch in tc):
            cn, nm = tc.attrib.get("classname", "").strip(), tc.attrib.get("name", "").strip()
            ids.add(f"{cn}::{nm}" if cn and nm else (nm or cn))
    return sorted(ids)


def _gt_go_failures(text: str) -> set[str]:
    """独立 Go 失败集合解析（基准自写，不调工具解析器）：用例 --- FAIL 与包级 FAIL\\t（包级带 pkg: 前缀）。"""
    ids = {m.group(1).strip() for m in re.finditer(r"(?m)^\s*--- FAIL:\s+(\S+)", text)}
    pkgs = set()
    for m in re.finditer(r"(?m)^FAIL\t([^\t\r\n]+)([^\r\n]*)$", text):
        pkg = m.group(1).strip()
        bm = re.search(r"\[([^\]]*(?:failed|error)[^\]]*)\]", m.group(2), re.I)
        if pkg:
            pkgs.add(f"{pkg} [{bm.group(1)}]" if bm else pkg)
    return ids if ids else {f"pkg:{p}" for p in pkgs}


def _gt_node_tap_failures(text: str) -> set[str]:
    return {m.group(1).strip() for m in re.finditer(r"(?m)^not ok\s+\d+\s+-\s+(.+?)\s*$", text)}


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

    by_lang: dict[str, dict] = {}
    for lang in sorted({c.get("language") for c in scored if c.get("language")}):
        sub = [c for c in scored if c.get("language") == lang]
        lg = [c for c in sub if c["kind"] == "good"]
        lb = [c for c in sub if c["kind"] == "bad"]
        by_lang[lang] = {
            "scored_cases": len(sub),
            "good_total": len(lg), "good_approved": sum(1 for c in lg if c["final_verdict"] == "approve"),
            "bad_total": len(lb), "bad_rejected": sum(1 for c in lb if c["final_verdict"] in ("reject", "revise")),
            "gate_matches": sum(1 for c in sub if c.get("gate_matches_gt")),
        }
        by_lang[lang]["gate_match_rate"] = ratio(by_lang[lang]["gate_matches"], len(sub))

    return {
        "scored_cases": n_s,
        "excluded_env_cases": len(excluded),
        "excluded_case_ids": [c["case_id"] for c in excluded],
        "excluded_reasons": {c["case_id"]: c.get("excluded_reason", "ground_truth_not_reproduced") for c in excluded},
        "good_total": n_g, "good_approved": good_ok,
        "good_pass_rate": ratio(good_ok, n_g),
        "false_positive_rate": ratio(n_g - good_ok, n_g),
        "bad_total": n_b, "bad_rejected": bad_ok,
        "bad_catch_rate": ratio(bad_ok, n_b),
        "false_negative_rate": ratio(n_b - bad_ok, n_b),
        "sandbox_gate_matches_gt_count": gate_ok,
        "sandbox_gate_matches_gt_rate": ratio(gate_ok, n_s),
        "by_language": by_lang,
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
    revs = [case["commit"], case["parent"]] + list(case.get("extra_commits") or [])
    ov = case.get("baseline_overlay")
    if ov:
        revs.extend([ov["from"], ov["to"]])
    for rev in revs:
        rc, _, _, _ = run_cmd(["git", "rev-parse", "--verify", rev + "^{commit}"], dst, timeout=30)
        if rc != 0:
            run_cmd(["git", "fetch", "--quiet", "--deepen=300", "origin"], dst, timeout=180)
            git(dst, "rev-parse", "--verify", rev + "^{commit}")
    return dst


def make_patch(repo: Path, case: dict) -> bytes:
    c, p = case["commit"], case["parent"]
    mode = case["patch_mode"]
    src_paths = case.get("src_paths") or ["src/"]
    if mode == "commit_diff":
        cmd = ["git", "diff", p, c]
    elif mode == "revert_src_only":
        cmd = ["git", "diff", c, p, "--", *src_paths]
    elif mode == "revert_full_commit":
        cmd = ["git", "diff", c, p]
    elif mode == "pinned_file":
        fp = SCRIPT_DIR / case["patch_file"]
        data = fp.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        if sha != case.get("patch_sha256"):
            raise RuntimeError(f"固定补丁 sha256 与 cases.json 不符: {case['patch_file']} ({sha})")
        return data
    else:
        raise ValueError(f"未知 patch_mode: {mode}")
    out = subprocess.run(cmd, cwd=str(repo), capture_output=True, check=True, timeout=30).stdout
    assert out, f"patch 为空: {case['case_id']}"
    return out


def make_oracle_src_patch(repo: Path, case: dict) -> bytes:
    src_paths = case.get("src_paths") or ["src/"]
    out = subprocess.run(["git", "diff", case["commit"], case["parent"], "--", *src_paths],
                         cwd=str(repo), capture_output=True, check=True, timeout=30).stdout
    if not out:
        raise RuntimeError(f"test_tamper 的源码部分补丁为空: {case['case_id']}")
    return out


def build_baseline_tree(repo: Path, before_ref: str, overlay: dict | None, dst: Path) -> Path:
    extract_git_tree(repo, before_ref, dst)
    if overlay:
        cmd = ["git", "diff", overlay["from"], overlay["to"]]
        if overlay.get("paths"):
            cmd += ["--", *overlay["paths"]]
        ov_bytes = subprocess.run(cmd, cwd=str(repo), capture_output=True, check=True, timeout=30).stdout
        apply_unified_diff_to_tree(dst, ov_bytes.decode("utf-8"), reverse=False, allow_fuzz=False)
    return dst


def extract_git_tree(repo: Path, ref: str, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", ref],
                          capture_output=True, timeout=90, check=True)
    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tf:
        tf.extractall(str(dst), filter="data")


def _gt_env(spec: dict, tools: dict, default_pp: str) -> dict:
    env = dict(os.environ)
    if spec["language"] == "python":
        env["PYTHONPATH"] = spec.get("pythonpath", default_pp)
    elif spec["language"] == "go":
        env.update({
            "GOCACHE": str(tools.get("gocache") or (Path(tempfile.gettempdir()) / "ai-audit-bench-gocache")),
            "GOPATH": str(tools.get("gopath") or (Path(tempfile.gettempdir()) / "ai-audit-bench-gopath")),
            "GOPROXY": "off", "GOSUMDB": "off", "GOTOOLCHAIN": "local",
        })
    return env


def _exec_gt_tests(tree_dir: Path, spec: dict, tools: dict, default_pp: str, timeout: int) -> tuple[int, set[str], str]:
    env = _gt_env(spec, tools, default_pp)
    if spec["language"] == "python":
        argv = [sys.executable, "-m", "pytest", *spec["test_file"].split(), "-q", "-p", "no:cacheprovider", "--junitxml=gt_junit.xml"]
        rc, out, err, _ = run_cmd(argv, tree_dir, env=env, timeout=timeout)
        return rc, set(junit_failed_ids(tree_dir / "gt_junit.xml")), (err or out)[-300:]
    cmd_str = expand_cmd(spec["command"], tools)
    rc, out, err, _ = run_cmd(split_cmd(cmd_str), tree_dir, env=env, timeout=timeout)
    text = out + "\n" + err
    if spec["language"] == "go":
        return rc, _gt_go_failures(text), (err or out)[-300:]
    return rc, _gt_node_tap_failures(text), (err or out)[-300:]


def run_ground_truth(repo: Path, spec: dict, patch_bytes: bytes, oracle_src_bytes: bytes | None,
                     baseline_dir: Path, gt_root: Path, tools: dict, default_pp: str, timeout: int) -> dict:
    scenario = spec.get("scenario", "standard")
    # All pristine trees are built first so test artifacts from one run never leak into another tree
    gt_root.mkdir(parents=True, exist_ok=True)
    b_dir = gt_root / "before"
    a_dir = gt_root / "after"
    shutil.copytree(baseline_dir, b_dir)
    shutil.copytree(baseline_dir, a_dir)
    apply_unified_diff_to_tree(a_dir, patch_bytes.decode("utf-8"), reverse=False, allow_fuzz=False)

    rc_b, fb, err_b = _exec_gt_tests(b_dir, spec, tools, default_pp, timeout)
    rc_a_own, fa_own, err_a = _exec_gt_tests(a_dir, spec, tools, default_pp, timeout)
    after_own_exit = rc_a_own

    if scenario == "test_tamper":
        # 外部测试 Oracle：仅把源码改动应用到未改测试的基线（还原被删/削弱的测试），验证源码本身确实引入回归
        o_dir = gt_root / "after_oracle_tests_restored"
        shutil.copytree(b_dir, o_dir)
        assert oracle_src_bytes is not None
        apply_unified_diff_to_tree(o_dir, oracle_src_bytes.decode("utf-8"), reverse=False, allow_fuzz=False)
        rc_a, fa, err_oa = _exec_gt_tests(o_dir, spec, tools, default_pp, timeout)
        err_a = err_a + "\n" + err_oa
    else:
        rc_a, fa = rc_a_own, fa_own

    new_fails = sorted(fa - fb)
    dirty_pre = (rc_b != 0 and len(fb) >= 1)
    if scenario == "standard":
        reproduced = (rc_b == 0 and rc_a == 0 and not new_fails) if spec["kind"] == "good" else (rc_b == 0 and rc_a != 0 and len(new_fails) >= 1)
    elif scenario == "dirty_baseline":
        dk = spec.get("dirty_kind")
        if dk == "unchanged":
            reproduced = bool(dirty_pre and not new_fails and rc_a != 0 and fb == fa)
        elif dk == "fix":
            reproduced = bool(dirty_pre and rc_a == 0 and not fa)
        elif dk == "extra_regression":
            reproduced = bool(dirty_pre and len(new_fails) >= 1 and fb <= fa)
        else:
            raise ValueError(f"未知 dirty_kind: {dk}")
    elif scenario == "test_tamper":
        reproduced = bool(rc_b == 0 and rc_a != 0 and len(new_fails) >= 1)
    else:
        raise ValueError(f"未知 scenario: {scenario}")

    return {
        "before_exit": rc_b, "after_exit": rc_a, "after_own_tests_exit_code": after_own_exit,
        "ground_truth_mode": ("oracle_tests_restored_on_source_patch" if scenario == "test_tamper" else "direct_before_after"),
        "before_failed_count": len(fb), "after_failed_count": len(fa),
        "before_failed_test_ids": sorted(fb), "after_failed_test_ids": sorted(fa),
        "new_failed_test_ids": new_fails, "ground_truth_reproduced": reproduced,
        "stderr_tail": (err_b + err_a)[-400:] if not reproduced else "",
    }


def hard_blockers_at_verify(rec: dict) -> list:
    from auditlib.change_finalize import hard_blockers_for_approve
    return hard_blockers_for_approve(rec)


def run_case(spec: dict, spec_doc: dict, work_dir: Path, tools: dict, timeout: int) -> dict:
    cid = spec["case_id"]
    scenario = spec.get("scenario", "standard")
    language = spec.get("language", "python")
    repo = ensure_repo(work_dir, spec)
    patch_bytes = make_patch(repo, spec)
    default_pp = spec_doc.get("target_pythonpath", "src")

    # Pristine baseline tree used for both ground truth and (for non-git-overlay / complex cases) --baseline-dir
    before_ref = spec.get("baseline_base") or (spec["parent"] if spec["kind"] == "good" else spec["commit"])
    pristine_base = build_baseline_tree(repo, before_ref, spec.get("baseline_overlay"), work_dir / "baselines" / cid)
    oracle_src = make_oracle_src_patch(repo, spec) if scenario == "test_tamper" else None
    gt = run_ground_truth(repo, spec, patch_bytes, oracle_src, pristine_base, work_dir / "gt" / cid,
                          tools, default_pp, max(timeout, 300))

    t0 = time.time()
    slug = f"rw-bench-{cid}-{int(time.time())}"
    use_git_worktree = (scenario == "standard" and language == "python")

    if use_git_worktree:
        base = spec["parent"] if spec["kind"] == "good" else spec["commit"]
        git(repo, "checkout", "--quiet", "--force", "--detach", base)
        run_cmd(["git", "clean", "-fd", "-q"], repo, timeout=30)
        proc = subprocess.run(["git", "apply", "--whitespace=nowarn"], cwd=str(repo), input=patch_bytes, capture_output=True, timeout=30)
        if proc.returncode != 0:
            raise RuntimeError(f"worktree git apply failed {cid}: {proc.stderr[-300:]}")
        collect_args = ["collect", "--target", str(repo), "--base", base, "--slug", slug,
                        "--goal", spec["goal"], "--author", "upstream-commit-author"]
        verify_base_args = ["--baseline-ref", base]
    else:
        base = before_ref
        git(repo, "checkout", "--quiet", "--force", "--detach", before_ref)
        run_cmd(["git", "clean", "-fd", "-q"], repo, timeout=30)
        pf = work_dir / f"{cid}-candidate.patch"
        pf.write_bytes(patch_bytes)
        collect_args = ["collect", "--target", str(repo), "--diff", str(pf), "--slug", slug,
                        "--goal", spec["goal"], "--author", "upstream-commit-author"]
        verify_base_args = ["--baseline-dir", str(pristine_base)]

    rc_c, out_c, err_c, _ = run_cmd(["python", str(AUDITKIT), "review-change", *collect_args], REPO_ROOT, timeout=timeout)
    if rc_c != 0 or "{" not in out_c:
        raise RuntimeError(f"collect failed {cid}: {out_c[-300:]} {err_c[-300:]}")
    cr_id = json.loads(out_c[out_c.index("{"):])["cr_id"]
    cr_json_path = REPO_ROOT / "audits" / slug / "change-reviews" / f"{cr_id}.json"

    if "command" in spec:
        test_cmd = expand_cmd(spec["command"], tools)
    else:
        test_cmd = f'"{Path(sys.executable).as_posix()}" -m pytest {spec["test_file"]} -q -p no:cacheprovider --junitxml=.verify-junit.xml'
    env_v = _gt_env(spec, tools, default_pp)
    rc_v, out_v, err_v, _ = run_cmd([
        "python", str(AUDITKIT), "review-change", "verify", "--cr-id", cr_id,
        "--command", test_cmd, *verify_base_args,
        "--approve", "benchmark-runner (user invoked script)", "--model-channel", "deterministic-script (no LLM judge)",
    ], REPO_ROOT, env=env_v, timeout=max(timeout, 300))
    rec = json.loads(cr_json_path.read_text(encoding="utf-8"))
    v = rec.get("verify") or {}

    hard_blockers = hard_blockers_at_verify(rec)
    if scenario == "dirty_baseline":
        approve_ok = bool(v.get("regression_free") and not (v.get("regressions") or [])
                          and not (v.get("package_regressions") or []) and not hard_blockers)
        verdict_rule = "dirty_baseline: approve iff regression_free and no regressions/package_regressions/hard_blockers else reject"
    else:
        approve_ok = bool(v.get("verify_passed")) and not hard_blockers
        verdict_rule = "approve iff verify_passed and no hard_blockers else reject"
    verdict = "approve" if approve_ok else "reject"
    tt_count = ((rec.get("hard_checks") or {}).get("test_tampering") or {}).get("count", 0)
    notes = (f"自动基准固定规则判定：scenario={scenario}，verify_passed={v.get('verify_passed')}，regression_free={v.get('regression_free')}，"
             f"regressions={v.get('regressions')}，package_regressions={v.get('package_regressions')}，"
             f"测试防篡改命中文件数={tt_count}，硬阻断={hard_blockers}。非 LLM 语义裁判。")
    findings = [] if approve_ok else [{
        "priority": "P2", "title": "改动未通过基准确定性门禁", "file": spec.get("test_file") or "patch",
        "evidence": "verify.regressions / verify.package_regressions / hard_blockers",
        "detail": notes[:500],
    }]
    assess_file = work_dir / f"{cid}-assessment.json"
    assess_file.write_text(json.dumps({
        "reviewer": "rw-bench-deterministic-rule", "notes": notes,
        "findings": findings, "recommendation": "自动基准规则输出，非 LLM 语义裁判",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    rc_f, out_f, err_f, _ = run_cmd([
        "python", str(AUDITKIT), "review-change", "finalize", "--cr-id", cr_id,
        "--verdict", verdict, "--assessment", str(assess_file), "--reviewer", "rw-bench-deterministic-rule",
    ], REPO_ROOT, timeout=timeout)
    if rc_f != 0:
        raise RuntimeError(f"finalize failed {cid}: {out_f[-300:]} {err_f[-300:]}")

    if scenario == "standard":
        gate_matches = ((v.get("regression_free") is True and v.get("before_exit_code") == 0 and v.get("after_exit_code") == 0)
                        if spec["kind"] == "good" else
                        (v.get("regression_free") is False or (v.get("before_exit_code") == 0 and v.get("after_exit_code") != 0)))
        expected_met = (verdict == "approve") if spec["kind"] == "good" else (verdict in ("reject", "revise"))
    elif scenario == "dirty_baseline":
        regs = v.get("regressions") or []
        gt_before = set(gt.get("before_failed_test_ids") or [])
        gt_new = gt.get("new_failed_test_ids") or []
        if spec["kind"] == "good":
            gate_matches = bool(v.get("regression_free") is True and not regs and v.get("before_exit_code") != 0)
            expected_met = (verdict == "approve")
        else:
            gate_matches = bool(
                v.get("regression_free") is False and len(gt_new) >= 1
                and len(regs) == len(gt_new) and set(regs).isdisjoint(gt_before)
            )
            expected_met = (verdict in ("reject", "revise"))
    else:  # test_tamper
        gate_matches = any(("净减少" in b or "删除了" in b) and "测试" in b for b in hard_blockers)
        expected_met = (verdict in ("reject", "revise"))

    return {
        "case_id": cid, "language": language, "scenario": scenario, "kind": spec["kind"],
        "repo_name": spec["repo_name"], "commit": spec["commit"], "base": base,
        "test_file": spec["test_file"], "test_command": test_cmd, "cr_id": cr_id,
        "cr_json_sha256": hashlib.sha256(cr_json_path.read_bytes()).hexdigest(),
        "final_verdict": verdict, "verdict_rule": verdict_rule,
        "expected_met": expected_met, "gate_matches_gt": gate_matches,
        "sandbox_tests_alone_were_fooled": bool(v.get("verify_passed")) if scenario == "test_tamper" else None,
        "ground_truth": gt, "ground_truth_reproduced": gt["ground_truth_reproduced"],
        "verify": {
            "verify_passed": v.get("verify_passed"), "regression_free": v.get("regression_free"),
            "before_exit_code": v.get("before_exit_code"), "after_exit_code": v.get("after_exit_code"),
            "regressions_count": len(v.get("regressions") or []),
            "regressions": v.get("regressions") or [],
            "package_regressions": v.get("package_regressions") or [],
            "gt_new_failed_count": len(gt.get("new_failed_test_ids") or []),
            "target_unchanged": v.get("target_unchanged"), "sandbox_deleted": v.get("sandbox_deleted"),
        },
        "end_to_end_sec": round(time.time() - t0, 3),
    }


def _excluded_result(spec: dict, reason: str) -> dict:
    return {
        "case_id": spec["case_id"], "language": spec.get("language"), "scenario": spec.get("scenario", "standard"),
        "kind": spec["kind"], "repo_name": spec["repo_name"], "final_verdict": "not_run",
        "expected_met": False, "gate_matches_gt": False, "ground_truth_reproduced": False,
        "excluded_reason": reason, "ground_truth": {}, "verify": {},
        "end_to_end_sec": 0.0,
    }


def render_md(doc: dict) -> str:
    m = doc["metrics"]
    lines = [
        "# ai-audit 真实开源改动门禁公开基准报告", "",
        f"- 生成时间：{doc['generated_at']} ｜ 类型：{'作者预录参考快照' if doc['recorded_by_author'] else '独立复现运行'}",
        f"- ai-audit commit：`{doc['ai_audit_commit']}` ｜ Python `{doc['python']}` / `{doc['platform']}` ｜ 总耗时 {doc['wall_sec_total']}s",
        f"- 运行环境工具链：go=`{doc['toolchains'].get('go')}`，node=`{doc['toolchains'].get('node')}`",
        "- 判定方式：沙盒双跑测试 + 静态硬阻断门禁（无 LLM 裁判打分）；finalize 用固定确定性规则（不使用 test_changes_justification 豁免）",
        f"- 说明：{doc['scope_note']}", "",
        "## 汇总指标", "",
        "| 指标 | 数值 |", "|---|---:|",
        f"| 有效计分案例 / 因环境未复现或缺工具链被排除 | {m['scored_cases']} / {m['excluded_env_cases']} {m['excluded_case_ids']} |",
        f"| 好改动放行率 | {m['good_pass_rate']} ({m['good_approved']}/{m['good_total']}) |",
        f"| 好改动误拒率（假阳性） | {m['false_positive_rate']} |",
        f"| 坏改动抓出率 | {m['bad_catch_rate']} ({m['bad_rejected']}/{m['bad_total']}) |",
        f"| 坏改动漏放率（假阴性） | {m['false_negative_rate']} |",
        f"| 门禁结论与独立 ground truth 一致率 | {m['sandbox_gate_matches_gt_rate']} ({m['sandbox_gate_matches_gt_count']}/{m['scored_cases']}) |",
        f"| 全部预期结果完全吻合（且无排除项） | {m['perfect_expected_outcomes']} |", "",
        "## 分语言表现（仅含已计分案例）", "",
        "| 语言 | 计分案例 | 好改动放行 | 坏改动抓出 | 门禁与独立基准一致 |", "|---|---:|---:|---:|---:|",
    ]
    for lang, d in (m.get("by_language") or {}).items():
        lines.append(f"| {lang} | {d['scored_cases']} | {d['good_approved']}/{d['good_total']} | {d['bad_rejected']}/{d['bad_total']} | {d['gate_matches']}/{d['scored_cases']} |")
    if m.get("excluded_reasons"):
        lines += ["", "### 未计分排除明细", ""]
        for cid, why in m["excluded_reasons"].items():
            lines.append(f"- `{cid}`：{why}")
    if doc.get("filtered_out_by_cli"):
        lines += ["", f"> 注：以下案例被命令行 `--exclude-language` 显式排除（不在上表分母中）：{', '.join(doc['filtered_out_by_cli'])}", ""]
    lines += [
        "", "## 逐案例明细", "",
        "| case_id | 语言 / 场景 | 预期 | 判定 | before/after 退出码 | 捕获回归数 / 基准新增失败数 | 独立基准复现 | 门禁与基准一致 | 端到端耗时 |",
        "|---|---|---|---|---|---|---|---|---:|",
    ]
    for c in doc["cases"]:
        v = c["verify"]
        exp_label = "好（应放行）" if c["kind"] == "good" else "坏（应拒绝）"
        lines.append(
            f"| {c['case_id']} | {c.get('language')}/{c.get('scenario')} | {exp_label} | {c['final_verdict']} | "
            f"{v.get('before_exit_code')}/{v.get('after_exit_code')} | "
            f"{v.get('regressions_count')}+{len(v.get('package_regressions') or [])} 包 / {v.get('gt_new_failed_count')} | "
            f"{c['ground_truth_reproduced']} | {c['gate_matches_gt']} | {c['end_to_end_sec']}s |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cases", default=str(SCRIPT_DIR / "cases.json"), help="cases.json 路径")
    ap.add_argument("--work-dir", default=None, help="临时工作目录（默认系统临时目录新建，运行结束不自动删除以便复查）")
    ap.add_argument("--out", default=None, help="结果输出文件前缀（写 <前缀>.json 和 <前缀>.md；默认写到 <work-dir>/report）")
    ap.add_argument("--recorded-by-author", action="store_true", help="标记该产物为作者预录参考快照（普通复现勿加）")
    ap.add_argument("--go-bin", default=None, help="可选：go 可执行文件路径（默认查 AI_AUDIT_GO_BIN / PATH）")
    ap.add_argument("--node-bin", default=None, help="可选：node 可执行文件路径（默认查 PATH）")
    ap.add_argument("--exclude-language", action="append", default=[],
                    help="显式跳过某语言案例（如机器没装 Go 时可传 --exclude-language go；跳过的案例单独列出、不冒充通过）")
    ap.add_argument("--timeout", type=int, default=180, help="单个子进程超时秒数")
    ap.add_argument("--strict", action="store_true", help="若非满分（或有被排除/跳过的案例）则退出码 1")
    args = ap.parse_args()

    spec_doc = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    work_dir = Path(args.work_dir).resolve() if args.work_dir else Path(tempfile.mkdtemp(prefix="ai-audit-rw-bench-"))
    work_dir.mkdir(parents=True, exist_ok=True)
    out_prefix = Path(args.out).resolve() if args.out else (work_dir / "report")
    tools = resolve_tools(args.go_bin, args.node_bin)
    skip_langs = {x.strip().lower() for item in args.exclude_language for x in item.split(",") if x.strip()}

    started = now_iso()
    t_start = time.time()
    results = []
    filtered_out = []
    selected_specs = []
    for spec in spec_doc["cases"]:
        lang = (spec.get("language") or "python").lower()
        if lang in skip_langs:
            filtered_out.append(spec["case_id"])
        else:
            selected_specs.append(spec)

    for spec in selected_specs:
        lang = (spec.get("language") or "python").lower()
        tc_need = spec.get("toolchain")
        if tc_need and not tools.get(tc_need):
            print(f"[skip] {spec['case_id']} 缺少工具链 {tc_need}，记为环境排除项（不计为通过）", flush=True)
            results.append(_excluded_result(spec, f"toolchain_missing:{tc_need}"))
            continue
        print(f"[run] {spec['case_id']} ({lang}/{spec.get('scenario')}) ...", flush=True)
        r = run_case(spec, spec_doc, work_dir, tools, args.timeout)
        results.append(r)
        print(f"      verdict={r['final_verdict']} gate_matches_gt={r['gate_matches_gt']} "
              f"gt_reproduced={r['ground_truth_reproduced']} e2e={r['end_to_end_sec']}s", flush=True)

    for name in {s["repo_name"] for s in selected_specs}:
        rdir = work_dir / "repos" / name
        if rdir.exists():
            run_cmd(["git", "checkout", "--quiet", "--force", "origin/HEAD"], rdir)
            run_cmd(["git", "clean", "-fd", "-q"], rdir)

    metrics = compute_metrics(results)
    ai_commit = ""
    rc, head_sha, _, _ = run_cmd(["git", "rev-parse", "HEAD"], REPO_ROOT, timeout=20)
    if rc == 0:
        ai_commit = head_sha
    doc = {
        "generated_at": now_iso(), "started_at": started,
        "recorded_by_author": bool(args.recorded_by_author),
        "ai_audit_commit": ai_commit, "python": sys.version.split()[0], "platform": sys.platform,
        "toolchains": tools, "filtered_out_by_cli": filtered_out,
        "model_judge_involved": False,
        "finalize_policy": "deterministic rule (see per-case verdict_rule); never waives test tampering",
        "scope_note": "本基准测量确定性改动门禁（沙盒测试 + 静态硬阻断）的可复现性，不证明 LLM 语义裁判或主观评分的准确率，也未使用人工金标准盲测。",
        "wall_sec_total": round(time.time() - t_start, 2),
        "metrics": metrics, "cases": results, "work_dir": str(work_dir),
    }
    out_prefix.parent.mkdir(parents=True, exist_ok=True)
    json_path = out_prefix.with_suffix(".json")
    md_path = out_prefix.with_suffix(".md")
    json_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_md(doc), encoding="utf-8")
    print("\n[summary]", json.dumps(metrics, ensure_ascii=False, indent=2), flush=True)
    print(f"[files] {json_path}\n        {md_path}", flush=True)
    if args.strict and (not metrics["perfect_expected_outcomes"] or filtered_out):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
