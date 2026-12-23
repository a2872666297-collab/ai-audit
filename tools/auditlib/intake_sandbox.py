#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""intake 沙盒评估：在系统临时目录的仓库副本上应用候选，依次跑 pytest 与 bench --require-calibrated，跑完删除副本。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .core import AuditError, TOOL_HOME, now_iso, redact_text, sha256_file
from .intake_base import apply_items_to_tree, candidate_hash, reject_record, save_record, touch

_SANDBOX_IGNORE = {
    ".git", ".hg", ".svn", "__pycache__", ".pytest_cache", ".pytest_tmp", ".mypy_cache",
    ".ruff_cache", ".tox", "dist", "build", ".workbuddy", "node_modules", "venv", ".venv", ".eggs",
}

_TRACKED_FILES = ("learning/glossary.jsonl", "learning/lessons.jsonl", "rubric/rubric.v1.json")


def _ignore(d, names):
    return [n for n in names if n in _SANDBOX_IGNORE or n.endswith((".pyc", ".pyo"))]


def _sha_or_none(p: Path) -> str | None:
    return sha256_file(p) if p.is_file() else None


def _bench_calibration_baseline_available(repo_root: Path) -> bool:
    """本地 gitignored 的 bench_work 校准基线是否齐备（干净公开克隆通常不含这些运行态产物）。"""
    return ((repo_root / "bench_work" / "calibration.json").is_file()
            and (repo_root / "bench_work" / ".bench-home" / "audits").is_dir())


def _bench_plan_argv(work: Path, calibrated: bool = True) -> list[str]:
    b = work / "bench_work"
    argv = [
        sys.executable, "tools/auditkit.py", "bench",
        "--run", str(b), "--state-home", str(b / ".bench-home"),
    ]
    if calibrated:
        argv += ["--calibration", str(b / "calibration.json"), "--require-calibrated"]
    return argv


def sandbox_plan(record: dict, home: Path, timeout: int, pytest_workers: int) -> dict:
    placeholder = "<系统临时目录中的仓库副本>"
    cal = _bench_calibration_baseline_available(TOOL_HOME)
    return {
        "intake_id": record["id"],
        "target_home": str(home),
        "bench_mode": "calibrated_baseline" if cal else "deterministic_bench_only_no_local_calibration_artifacts",
        "change": "复制仓库到系统临时目录并叠加目标 --home 的 learning/rubric 状态，仅在副本上应用候选变更；验证结束后删除整个临时目录",
        "steps": [
            {"name": "pytest", "argv": [sys.executable, "-m", "pytest", "-q", "-x", "-n", str(pytest_workers), "--dist", "loadgroup"], "cwd": placeholder},
            {"name": "bench", "argv": _bench_plan_argv(Path(placeholder), cal), "cwd": placeholder},
        ],
        "timeout_sec_per_step": timeout,
        "short_circuit": "pytest 以 -x 运行（首个失败即停）且未通过（非 0 退出码/超时/错误）时跳过 bench，直接判沙盒失败并将候选置为 rejected",
        "approval_required": True,
        "approval_hint": "未同意先向用户展示命令与隔离方式；用户同意后直接加 --approve <确认人> 一步执行（或 --approve-commands --approved-by）",
    }


def _run_step(name: str, argv: list[str], cwd: Path, timeout: int, env: dict | None = None) -> dict:
    t0 = time.time()
    try:
        proc = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, env=env)
        out_t, _ = redact_text((proc.stdout or "")[-2000:])
        err_t, _ = redact_text((proc.stderr or "")[-2000:])
        return {
            "name": name, "argv": argv, "exit_code": proc.returncode,
            "status": "passed" if proc.returncode == 0 else "failed",
            "duration_ms": int((time.time() - t0) * 1000),
            "stdout_tail": out_t, "stderr_tail": err_t,
        }
    except subprocess.TimeoutExpired:
        return {"name": name, "argv": argv, "exit_code": None, "status": "timeout",
                "duration_ms": int((time.time() - t0) * 1000), "stdout_tail": "", "stderr_tail": f"超时（>{timeout}s）"}
    except (FileNotFoundError, OSError) as exc:
        return {"name": name, "argv": argv, "exit_code": None, "status": "error",
                "duration_ms": int((time.time() - t0) * 1000), "stdout_tail": "", "stderr_tail": str(exc)[:1000]}


def _bench_summary(work: Path) -> dict:
    rp = work / "bench_work" / "bench-report.json"
    if not rp.is_file():
        return {"available": False}
    try:
        doc = json.loads(rp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"available": False}
    det = (doc.get("assertions") or {}).get("deterministic") or {}
    judg = (doc.get("assertions") or {}).get("judgment") or {}
    return {
        "available": True, "cases_total": doc.get("cases_total"), "cases_passed": doc.get("cases_passed"),
        "det_total": det.get("total"), "det_passed": det.get("passed"),
        "judgment_total": judg.get("total"), "judgment_passed": judg.get("passed"),
        "calibrated": judg.get("calibrated"), "calibration_complete": judg.get("calibration_complete"),
    }


def _copy_sandbox_tree(home: Path, work: Path) -> dict:
    shutil.copytree(TOOL_HOME, work, ignore=_ignore)
    overlaid = []
    # 叠加目标 --home 的状态文件（测试或自定义 --home 时确保测的是即将合并的基线）
    for rel in (*_TRACKED_FILES, "rubric/acceptance.v1.json", "config.json"):
        src = home / rel
        if src.is_file():
            dst = work / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            overlaid.append(rel)
    return {"code_source": str(TOOL_HOME), "state_overlay_from": str(home), "overlaid": overlaid}


def run_sandbox(home: Path, record: dict, timeout: int = 300, pytest_workers: int = 4,
                print_commands: bool = False, approve_commands: bool = False,
                approved_by: str | None = None, model_channel: str | None = None) -> int:
    if record.get("status") != "candidate":
        raise AuditError(f"仅 status=candidate 的候选可进入沙盒评估，当前为 {record.get('status')}")
    if not (record.get("checks") or {}).get("passed"):
        raise AuditError("候选未通过确定性核验（checks.passed != true），不能进入沙盒")
    if record["checks"].get("candidate_hash") != candidate_hash(record.get("items") or []):
        raise AuditError("候选 items 在核验后被改动；请先重新运行 auditkit intake check --id <id>")

    timeout = int(timeout or 300)
    pytest_workers = max(1, min(int(pytest_workers or 4), 8))
    if timeout <= 0:
        raise AuditError("--timeout 必须是正整数")

    plan = sandbox_plan(record, home, timeout, pytest_workers)
    if print_commands:
        print(json.dumps({**plan, "executed": False}, ensure_ascii=False, indent=2))
        return 0
    if os.environ.get("AUDITKIT_INTAKE_SANDBOX") == "1":
        raise AuditError("禁止在 intake 沙盒内部嵌套启动新的沙盒（防递归保护）")
    if not approve_commands or not str(approved_by or "").strip():
        raise AuditError("沙盒将运行候选验证命令（必须确认授权）：未同意请先 --print-commands 展示；用户已同意时直接用 --approve <确认人>（或 --approve-commands --approved-by <确认人>）一步执行")

    before_hashes = {rel: _sha_or_none(home / rel) for rel in _TRACKED_FILES}
    calibrated_bench = _bench_calibration_baseline_available(TOOL_HOME)
    bench_mode = "calibrated_baseline" if calibrated_bench else "deterministic_bench_only_no_local_calibration_artifacts"
    started_at = now_iso()
    t0 = time.time()
    tmp = Path(tempfile.mkdtemp(prefix=f"ai-intake-{record['id'][:16]}-"))
    work = tmp / "repo"
    steps: list[dict] = []
    applied = None
    copy_info = None
    copy_error = None
    try:
        try:
            copy_info = _copy_sandbox_tree(home, work)
            applied = apply_items_to_tree(work, record["items"], record["id"])
            # 清掉 bench state_home 里缓存的 glossary，让 _ensure_bench_home 复制本副本候选后的术语库
            cached_g = work / "bench_work" / ".bench-home" / "learning" / "glossary.jsonl"
            if cached_g.exists():
                cached_g.unlink()

            env = {**os.environ, "PYTHONIOENCODING": "utf-8",
                   "PYTEST_XDIST_AUTO_NUM_WORKERS": str(pytest_workers),
                   "AUDITKIT_INTAKE_SANDBOX": "1"}
            py_argv = [sys.executable, "-m", "pytest", "-q", "-x", "-n", str(pytest_workers), "--dist", "loadgroup"]
            py_step = _run_step("pytest", py_argv, work, timeout, env=env)
            steps.append(py_step)
            if py_step["status"] == "passed":
                b_step = _run_step("bench", _bench_plan_argv(work, calibrated_bench), work, timeout, env=env)
                b_step["summary"] = _bench_summary(work)
                steps.append(b_step)
            else:
                steps.append({"name": "bench", "status": "skipped", "exit_code": None,
                              "skip_reason": "pytest 未通过，短路跳过 bench 并拒绝候选"})
        except Exception as exc:
            copy_error = f"{type(exc).__name__}: {exc}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    after_hashes = {rel: _sha_or_none(home / rel) for rel in _TRACKED_FILES}
    target_unchanged = before_hashes == after_hashes
    sandbox_deleted = not tmp.exists()
    executed = [s for s in steps if s.get("status") in {"passed", "failed", "timeout", "error"}]
    passed = bool(not copy_error and target_unchanged and len(executed) == 2 and all(s["status"] == "passed" for s in executed))

    sb = {
        "passed": passed, "started_at": started_at, "finished_at": now_iso(),
        "bench_mode": bench_mode,
        "duration_ms": int((time.time() - t0) * 1000),
        "test_wall_sec": round(sum(s.get("duration_ms", 0) for s in executed) / 1000.0, 2),
        "candidate_hash": candidate_hash(record.get("items") or []),
        "copy": copy_info, "copy_error": copy_error, "applied_in_sandbox": applied,
        "steps": steps, "target_unchanged": target_unchanged, "sandbox_deleted": sandbox_deleted,
        "command_approval": {"approved_by": str(approved_by).strip(), "approved_at": started_at},
        "model_channel": model_channel or "unspecified",
    }
    record["sandbox"] = sb
    if passed:
        touch(record, "sandbox_passed", f"pytest + bench --require-calibrated 通过（壁钟 {sb['test_wall_sec']}s）")
        save_record(home, record)
        print(json.dumps({
            "id": record["id"], "status": record["status"], "sandbox_passed": True,
            "bench_mode": bench_mode,
            "test_wall_sec": sb["test_wall_sec"], "target_unchanged": target_unchanged,
            "steps": [{"name": s["name"], "status": s["status"], "exit_code": s.get("exit_code"), "summary": s.get("summary")} for s in steps],
            "next": "由非作者的独立只读复核人执行 auditkit intake review --id <id> --entry <review.json>",
        }, ensure_ascii=False, indent=2))
        return 0

    reasons = []
    if copy_error:
        reasons.append(f"沙盒复制/应用失败: {copy_error}")
    if not target_unchanged:
        reasons.append("安全异常：沙盒运行前后真实 learning/rubric 文件哈希发生变化")
    for s in steps:
        if s.get("status") in {"failed", "timeout", "error"}:
            tail = (s.get("stdout_tail") or "")[-300:] or (s.get("stderr_tail") or "")[-300:]
            reasons.append(f"{s['name']} {s['status']} (exit={s.get('exit_code')}): {tail}".strip())
    reject_record(record, "sandbox", reasons, extra={"test_wall_sec": sb["test_wall_sec"]})
    save_record(home, record)
    print(json.dumps({"id": record["id"], "status": "rejected", "sandbox_passed": False,
                      "target_unchanged": target_unchanged, "sandbox_deleted": sandbox_deleted,
                      "reject": record["reject"], "steps": steps}, ensure_ascii=False, indent=2))
    return 1
