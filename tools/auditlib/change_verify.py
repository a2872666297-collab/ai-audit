#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""改动沙盒回归：在系统临时目录 before（未改）与 after（打补丁）两份副本跑测试，对比新增失败与架构冲击，绝不写目标项目。"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from .core import (
    AuditError, CODE_EXTS, IGNORE_DIRS, count_lines, is_test_path, now_iso,
    read_text, redact_text, safe_join, safe_relative_path, walk_and_hash,
)
from .audit_graph import build_import_graph
from .bridge_common import find_import_cycles
from .change_patch import apply_unified_diff_to_tree
from .change_review_core import load_review, re_collect_diff_text, save_review
from .verification_probe import _copy_for_probe


def _exec_cmd(argv: list[str], cwd: Path, timeout: int) -> dict:
    t0 = time.time()
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        proc = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, env=env)
        full_out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        out_t, _ = redact_text((proc.stdout or "")[-1500:])
        err_t, _ = redact_text((proc.stderr or "")[-1500:])
        return {"status": "passed" if proc.returncode == 0 else "failed", "exit_code": proc.returncode,
                "duration_ms": int((time.time() - t0) * 1000), "stdout_tail": out_t, "stderr_tail": err_t,
                "_full_text": full_out}
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "exit_code": None, "duration_ms": int((time.time() - t0) * 1000),
                "stdout_tail": "", "stderr_tail": f"超时（>{timeout}s）", "_full_text": ""}
    except (FileNotFoundError, OSError) as exc:
        return {"status": "error", "exit_code": None, "duration_ms": int((time.time() - t0) * 1000),
                "stdout_tail": "", "stderr_tail": str(exc), "_full_text": ""}


def _parse_failures(text: str) -> tuple[set[str], int | None]:
    ids: set[str] = set()
    for m in re.finditer(r"(?m)^FAILED\s+([^\s]+)", text):
        ids.add(m.group(1))
    for m in re.finditer(r"(?m)^(?:FAIL|ERROR):\s+([^\s]+)", text):
        ids.add(m.group(1))
    counts = [int(m.group(1)) for m in re.finditer(r"(\d+)\s+failed\b", text)]
    fail_count = max(counts) if counts else (len(ids) if ids else (0 if " passed" in text else None))
    return ids, fail_count


def _arch_metrics(root: Path) -> dict:
    code_rels = []
    sizes = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in sorted(dirnames)
                       if d.lower() not in IGNORE_DIRS and not d.lower().startswith(".git")
                       and not (Path(dirpath) / d).is_symlink()]
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if p.is_symlink() or p.suffix.lower() not in CODE_EXTS:
                continue
            rel = p.relative_to(root).as_posix()
            if is_test_path(rel) or p.stat().st_size > 600_000:
                continue
            code_rels.append(rel)
            sizes[rel] = count_lines(read_text(p))
    graph = build_import_graph(root, sorted(code_rels))
    cycles = find_import_cycles(graph["nodes"], graph["edges"], max_cycles=20)
    god_files = sorted([r for r, n in sizes.items() if n >= 800])
    over_files = sorted([r for r, n in sizes.items() if n > 400])
    return {"max_lines": max(sizes.values(), default=0), "god_files": god_files, "god_count": len(god_files),
            "oversized_files": over_files, "oversized_count": len(over_files),
            "cycle_count_sample": len(cycles), "cycle_samples": cycles[:10]}


def _extract_git_ref(target: Path, ref: str, dst: Path, max_files: int = 10000, max_bytes: int = 500 * 1024 * 1024) -> dict:
    """用只读 git archive 把指定 commit 的文件树导出到临时目录（不解压符号链接，校验每条路径防穿越）。"""
    if not ref or ref.startswith("-"):
        raise AuditError(f"非法 git ref: {ref!r}")
    proc = subprocess.run(["git", "-C", str(target), "archive", "--format=tar", ref],
                          capture_output=True, timeout=60)
    if proc.returncode != 0:
        raise AuditError(f"git archive {ref} 失败: {(proc.stderr or b'').decode('utf-8', errors='replace')[:200]}")
    dst.mkdir(parents=True, exist_ok=True)
    count = 0
    total = 0
    with tarfile.open(fileobj=io.BytesIO(proc.stdout or b""), mode="r:") as tf:
        for member in tf:
            rel = member.name
            while rel.startswith("./"):
                rel = rel[2:]
            if not rel:
                continue
            safe_relative_path(rel, "git archive 成员路径")
            if member.isdir():
                continue
            if not member.isfile():
                continue  # 不解压符号链接/设备等特殊条目
            count += 1
            if count > max_files:
                raise AuditError("基线快照文件数超出沙盒上限")
            fh = tf.extractfile(member)
            content = fh.read() if fh is not None else b""
            total += len(content)
            if total > max_bytes:
                raise AuditError("基线快照字节数超出沙盒上限")
            out_p = safe_join(dst, rel, "基线导出目标")
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_bytes(content)
    return {"ref": ref, "files": count, "bytes": total}


def _baseline_kind(source: dict) -> str:
    if source.get("kind") == "git":
        ref = source.get("base") or "HEAD"
        return f"git_archive:{ref}"
    return "reverse_patch_on_worktree_copy"


def run_review_verify(home: Path, slug: str, cr_id: str, command: str, timeout: int = 180,
                      print_commands: bool = False, approve_commands: bool = False,
                      approved_by: str | None = None, model_channel: str | None = None) -> int:
    rec = load_review(home, slug, cr_id)
    if rec.get("mode") != "diff":
        raise AuditError("方案评审（proposal）没有可打补丁的代码 diff，不能跑沙盒回归；请用 review-change finalize 做方案裁判")
    target = Path(rec["target"]).resolve()
    if not target.is_dir():
        raise AuditError(f"目标目录已不存在: {target}")
    try:
        argv = shlex.split(str(command or "").strip(), posix=True)
    except ValueError as exc:
        raise AuditError(f"--command 解析失败: {exc}")
    if not argv:
        raise AuditError("沙盒验证必须提供非空 --command（按参数拆分，不经 shell 执行）")
    timeout = max(5, min(int(timeout or 180), 1200))

    baseline_kind = _baseline_kind(rec.get("source") or {})
    plan = {
        "cr_id": cr_id, "slug": slug, "target": str(target), "command": argv, "timeout_sec_per_run": timeout,
        "baseline_source": baseline_kind,
        "sandbox_plan": "在系统临时目录构造真正的改动前基线副本（git 来源用 git archive 导出基线 commit；外部 diff 用反向打补丁还原）与打补丁后的 after 副本，分别执行上述命令并对比新增失败测试；结束后删除整个临时目录，目标工作区不被写入",
        "approval_required": True, "executed": False,
    }
    if print_commands:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    if not approve_commands or not str(approved_by or "").strip():
        raise AuditError("沙盒回归会执行目标项目测试命令：请先 --print-commands 展示确切命令并取得用户同意，再加 --approve-commands --approved-by <确认人>")

    diff_text = re_collect_diff_text(target, rec.get("source") or {})
    cur_sha = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()
    if cur_sha != (rec.get("source") or {}).get("diff_sha256"):
        raise AuditError("工作区 diff 在 collect 后已经变化（sha256 不一致）；请重新 review-change collect 后再验证，避免审的不是测的")

    before_digest = walk_and_hash(target)[1]
    t0 = time.time()
    started_at = now_iso()
    tmp = Path(tempfile.mkdtemp(prefix="ai-cr-verify-"))
    before_dir = tmp / "before"
    after_dir = tmp / "after"
    patch_error = None
    apply_info = None
    baseline_info = None
    b_step = None
    a_step = None
    arch_before = arch_after = None

    try:
        source = rec.get("source") or {}
        if source.get("kind") == "git":
            # git 来源：before 是基线 commit 的纯净树，after = before + 补丁（含新建未跟踪文件）
            base_ref = source.get("base") or "HEAD"
            baseline_info = _extract_git_ref(target, base_ref, before_dir)
            shutil.copytree(before_dir, after_dir)
            try:
                apply_info = apply_unified_diff_to_tree(after_dir, diff_text)
            except AuditError as exc:
                patch_error = str(exc)
        else:
            # 外部 diff 文件：当前目录视为 after，before 通过反向打补丁还原（还原失败则不伪造基线）
            _copy_for_probe(target, after_dir)
            _copy_for_probe(target, before_dir)
            try:
                apply_info = apply_unified_diff_to_tree(before_dir, diff_text, reverse=True)
                baseline_info = {"reverse_patch_applied": True}
            except AuditError as exc:
                patch_error = f"外部 diff 无法在当前目录副本上反向还原基线（请改用 git 仓库或确认 diff 对应当前工作区）：{exc}"

        if patch_error is None:
            arch_before = _arch_metrics(before_dir)
            b_step = _exec_cmd(argv, before_dir, timeout)
            arch_after = _arch_metrics(after_dir)
            a_step = _exec_cmd(argv, after_dir, timeout)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    after_digest = walk_and_hash(target)[1]
    target_unchanged = before_digest == after_digest
    sandbox_deleted = not tmp.exists()

    regressions: list[str] = []
    fixed: list[str] = []
    regression_free = False
    ran_after = a_step is not None
    b_ids, b_cnt = _parse_failures(b_step["_full_text"]) if b_step else (set(), None)
    a_ids, a_cnt = _parse_failures(a_step["_full_text"]) if a_step else (set(), None)
    if b_step and a_step:
        if b_ids or a_ids:
            regressions = sorted(a_ids - b_ids)
            fixed = sorted(b_ids - a_ids)
            regression_free = not regressions and not (b_step["exit_code"] == 0 and a_step["exit_code"] != 0)
        else:
            cnt_worse = b_cnt is not None and a_cnt is not None and a_cnt > b_cnt
            regression_free = not (b_step["exit_code"] == 0 and a_step["exit_code"] != 0) and not cnt_worse

    arch_new_issues: list[str] = []
    arch_hard_issues: list[str] = []
    if arch_before and arch_after:
        new_god = sorted(set(arch_after["god_files"]) - set(arch_before["god_files"]))
        new_over = sorted(set(arch_after["oversized_files"]) - set(arch_before["oversized_files"]))
        old_cyc_sets = {tuple(sorted(set(c[:-1]))) for c in (arch_before["cycle_samples"] or [])}
        new_cycles = [c for c in (arch_after["cycle_samples"] or []) if tuple(sorted(set(c[:-1]))) not in old_cyc_sets]
        if new_god:
            arch_hard_issues.append(f"本次改动新增上帝文件（≥800 行）: {', '.join(new_god[:5])}")
        if new_cycles:
            arch_hard_issues.append(f"本次改动新增 import 循环依赖: {new_cycles[0][0]} → {new_cycles[0][1]}")
        if new_over:
            arch_new_issues.append(f"本次改动新增 >400 行超大模块（线索）: {', '.join(new_over[:5])}")

    command_status = (a_step or {}).get("status") if ran_after else ("patch_failed" if patch_error else "not_run")
    after_exit = (a_step or {}).get("exit_code")
    before_exit = (b_step or {}).get("exit_code")
    verify_passed = bool(patch_error is None and ran_after and a_step.get("status") == "passed" and regression_free and target_unchanged and sandbox_deleted)

    clean_b = {k: v for k, v in (b_step or {}).items() if not k.startswith("_")}
    clean_a = {k: v for k, v in (a_step or {}).items() if not k.startswith("_")}
    vdoc = {
        "ran": True, "ran_after": ran_after, "started_at": started_at, "finished_at": now_iso(),
        "duration_ms": int((time.time() - t0) * 1000),
        "test_wall_sec": round(((clean_b.get("duration_ms") or 0) + (clean_a.get("duration_ms") or 0)) / 1000.0, 2),
        "command": argv, "command_status": command_status, "command_approval": {"approved_by": str(approved_by).strip(), "approved_at": started_at},
        "model_channel": model_channel or "unspecified",
        "before_step": clean_b, "after_step": clean_a,
        "before_exit_code": before_exit, "after_exit_code": after_exit,
        "before_failed_ids": sorted(b_ids)[:30], "after_failed_ids": sorted(a_ids)[:30],
        "before_fail_count": b_cnt, "after_fail_count": a_cnt,
        "baseline_source": baseline_kind, "baseline_info": baseline_info,
        "patch_applied": patch_error is None, "patch_error": patch_error, "apply_info": apply_info,
        "regressions": regressions, "fixed": fixed, "regression_free": regression_free,
        "arch_before": {k: v for k, v in (arch_before or {}).items() if k != "cycle_samples"},
        "arch_after": {k: v for k, v in (arch_after or {}).items() if k != "cycle_samples"},
        "arch_new_issues": arch_new_issues, "arch_hard_issues": arch_hard_issues,
        "verify_passed": verify_passed,
        "target_unchanged": target_unchanged, "sandbox_deleted": sandbox_deleted,
        "note": ("测试全绿且无回归" if verify_passed else
                 ("无新增回归但套件本身未全绿（含改动前已失败的测试）" if (ran_after and regression_free and not patch_error and not arch_hard_issues)
                  else "存在回归/补丁无法应用/测试异常，不能判合理可合")),
    }
    rec["verify"] = vdoc
    rec.setdefault("history", []).append({"at": now_iso(), "event": "verify", "verify_passed": verify_passed})
    save_review(home, slug, rec)
    print(json.dumps({
        "cr_id": cr_id, "slug": slug, "verify_passed": verify_passed, "regression_free": regression_free,
        "ran_after": ran_after, "before_exit_code": before_exit, "after_exit_code": after_exit,
        "regressions": regressions, "fixed": fixed, "arch_hard_issues": arch_hard_issues, "arch_new_issues": arch_new_issues,
        "patch_error": patch_error, "target_unchanged": target_unchanged, "sandbox_deleted": sandbox_deleted,
        "test_wall_sec": vdoc["test_wall_sec"], "note": vdoc["note"],
    }, ensure_ascii=False, indent=2))
    return 0 if verify_passed else 1
