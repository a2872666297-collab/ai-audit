#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""改动沙盒回归：在系统临时目录 before（未改）与 after（打补丁）两份副本跑测试，对比新增失败与架构冲击，绝不写目标项目。"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shlex
import shutil
import stat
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
from .change_review_core import cr_dir, load_review, re_collect_diff_text, save_review
from .change_test_results import combine_step_result, xml_fingerprints
from .verification_probe import _copy_for_probe


def _split_command(command: str) -> list[str]:
    s = str(command or "").strip()
    if not s:
        return []
    try:
        lex = shlex.shlex(s, posix=True)
        lex.whitespace_split = True
        lex.escape = ""  # 保留 Windows 路径中的反斜杠（如 C:\tools\pytest.exe）
        return list(lex)
    except ValueError as exc:
        raise AuditError(f"--command 解析失败: {exc}")


def _rmtree_force(path: Path) -> None:
    def _onerr(func, p, _):
        try:
            os.chmod(p, stat.S_IWRITE)
        except OSError:
            pass
        func(p)
    if path.exists():
        shutil.rmtree(path, onerror=_onerr)


def _exec_cmd(argv: list[str], cwd: Path, timeout: int) -> dict:
    t0 = time.time()
    run_argv = list(argv)
    if run_argv and os.name == "nt":
        resolved = shutil.which(run_argv[0])
        if resolved:
            run_argv[0] = resolved
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    base = {"command_run": run_argv}
    try:
        proc = subprocess.run(run_argv, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, env=env)
        full_out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        out_t, _ = redact_text((proc.stdout or "")[-1500:])
        err_t, _ = redact_text((proc.stderr or "")[-1500:])
        return {**base, "status": "passed" if proc.returncode == 0 else "failed", "exit_code": proc.returncode,
                "duration_ms": int((time.time() - t0) * 1000), "stdout_tail": out_t, "stderr_tail": err_t,
                "_full_text": full_out}
    except subprocess.TimeoutExpired:
        return {**base, "status": "timeout", "exit_code": None, "duration_ms": int((time.time() - t0) * 1000),
                "stdout_tail": "", "stderr_tail": f"超时（>{timeout}s）", "_full_text": ""}
    except (FileNotFoundError, OSError) as exc:
        return {**base, "status": "error", "exit_code": None, "duration_ms": int((time.time() - t0) * 1000),
                "stdout_tail": "", "stderr_tail": str(exc), "_full_text": ""}


def _run_and_measure(argv: list[str], root: Path, timeout: int) -> tuple[dict, dict]:
    fp_before = xml_fingerprints(root)
    step = _exec_cmd(argv, root, timeout)
    res = combine_step_result(step["_full_text"], step.get("exit_code"), root, fp_before)
    step["test_formats"] = res["formats"]
    return step, res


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
            if member.isdir() or not member.isfile():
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


def _prepare_baselines(target: Path, source: dict, diff_text: str, tmp: Path,
                       baseline_dir: str | None, baseline_ref: str | None) -> tuple[Path, Path, str, dict, str | None, dict | None]:
    """构造 before 与 after（after 恒等于 before + 补丁），返回 (before, after, baseline_kind, baseline_info, patch_error, apply_info)。"""
    before_dir = tmp / "before"
    after_dir = tmp / "after"
    b_info: dict = {}
    patch_error = None
    apply_info = None

    if baseline_dir:
        bpath = Path(baseline_dir).resolve()
        if not bpath.is_dir():
            return before_dir, after_dir, "explicit_baseline_dir", {}, f"--baseline-dir 不存在或不是目录: {bpath}", None
        _copy_for_probe(bpath, before_dir)
        b_info = {"baseline_dir": str(bpath), "baseline_digest": walk_and_hash(bpath)[1]}
        kind = "explicit_baseline_dir"
    elif source.get("kind") == "git" or baseline_ref:
        ref = baseline_ref or source.get("base") or "HEAD"
        try:
            b_info = _extract_git_ref(target, ref, before_dir)
            kind = f"git_archive:{ref}"
        except AuditError as exc:
            return before_dir, after_dir, f"git_archive:{ref}", {}, str(exc), None
    else:
        # 外部 diff：自动识别当前工作区处于「已含改动」还是「干净改前」状态；失败不伪造基线
        orig_copy = tmp / "orig"
        _copy_for_probe(target, orig_copy)
        kind = "external_diff_auto"
        detected = False
        try:
            _copy_for_probe(orig_copy, before_dir)
            r_info = apply_unified_diff_to_tree(before_dir, diff_text, reverse=True, allow_fuzz=True)
            b_info = {"worktree_state": "contains_changes", "reverse_apply": r_info}
            detected = True
        except AuditError as exc_rev:
            _rmtree_force(before_dir)
            try:
                probe_after = tmp / "probe_after"
                _copy_for_probe(orig_copy, probe_after)
                apply_unified_diff_to_tree(probe_after, diff_text, reverse=False, allow_fuzz=True)
                _rmtree_force(probe_after)
                _copy_for_probe(orig_copy, before_dir)
                b_info = {"worktree_state": "clean_base"}
                detected = True
            except AuditError as exc_fwd:
                patch_error = (f"外部 diff 既无法反向还原当前目录副本（{str(exc_rev)[:160]}），也无法在干净副本上正向应用"
                               f"（{str(exc_fwd)[:160]}）。请用 --baseline-dir 指定改动前的基线目录。")
        if not detected and patch_error is None:
            patch_error = "未能构造外部 diff 的基线"

    if patch_error is None:
        shutil.copytree(before_dir, after_dir)
        try:
            apply_info = apply_unified_diff_to_tree(after_dir, diff_text, reverse=False, allow_fuzz=True)
            b_info["patch_fuzz_count"] = (b_info.get("reverse_apply") or {}).get("fuzz_count", 0) + apply_info.get("fuzz_count", 0)
        except AuditError as exc:
            patch_error = f"补丁无法应用到基线副本 after: {exc}"
    return before_dir, after_dir, kind, b_info, patch_error, apply_info


def _baseline_label(source: dict, baseline_dir: str | None, baseline_ref: str | None) -> str:
    if baseline_dir:
        return "explicit_baseline_dir"
    if source.get("kind") == "git" or baseline_ref:
        return f"git_archive:{baseline_ref or source.get('base') or 'HEAD'}"
    return "external_diff_auto"


def run_review_verify(home: Path, slug: str, cr_id: str, command: str, timeout: int = 180,
                      print_commands: bool = False, approve_commands: bool = False,
                      approved_by: str | None = None, model_channel: str | None = None,
                      baseline_dir: str | None = None, baseline_ref: str | None = None) -> int:
    rec = load_review(home, slug, cr_id)
    if rec.get("mode") != "diff":
        raise AuditError("方案评审（proposal）没有可打补丁的代码 diff，不能跑沙盒回归；请用 review-change finalize 做方案裁判")
    target = Path(rec["target"]).resolve()
    if not target.is_dir():
        raise AuditError(f"目标目录已不存在: {target}")
    argv = _split_command(command)
    if not argv:
        raise AuditError("沙盒验证必须提供非空 --command（按参数拆分，不经 shell 执行）")
    timeout = max(5, min(int(timeout or 180), 1200))
    baseline_label = _baseline_label(rec.get("source") or {}, baseline_dir, baseline_ref)
    plan = {
        "cr_id": cr_id, "slug": slug, "target": str(target), "command": argv, "timeout_sec_per_run": timeout,
        "baseline_source": baseline_label,
        "sandbox_plan": ("在系统临时目录构造真正的改动前基线副本 before（策略：" + baseline_label + "；after 恒由 before+补丁构造）分别执行命令，"
                         "用 JUnit XML + 多语言文本解析对比新增失败测试并检测架构冲击；结束后删除整个临时目录，目标工作区不被写入"),
        "approval_required": True, "executed": False,
        "one_step_approval_hint": f"--approve <确认人>（一步确认并执行，无需先单独跑 --print-commands）",
    }
    if print_commands:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    if not approve_commands or not str(approved_by or "").strip():
        raise AuditError("沙盒回归必须确认授权后执行测试命令：未获同意时请先用 --print-commands 展示；用户已同意时用 --approve <确认人>（或 --approve-commands --approved-by <确认人>）一步执行")

    diff_text = re_collect_diff_text(target, rec.get("source") or {})
    cur_sha = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()
    if cur_sha != (rec.get("source") or {}).get("diff_sha256"):
        raise AuditError("工作区 diff 在 collect 后已经变化（sha256 不一致）；请重新 review-change collect 后再验证，避免审的不是测的")

    before_digest = walk_and_hash(target)[1]
    base_dir_digest_before = walk_and_hash(Path(baseline_dir).resolve())[1] if baseline_dir and Path(baseline_dir).resolve().is_dir() else None
    t0 = time.time()
    started_at = now_iso()
    tmp_parent = os.environ.get("AI_AUDIT_CR_TMP_ROOT")
    tmp = Path(tempfile.mkdtemp(prefix="ai-cr-verify-", dir=tmp_parent if tmp_parent and Path(tmp_parent).is_dir() else None))
    patch_error = None
    apply_info = None
    baseline_info: dict = {}
    b_step = a_step = None
    b_res = a_res = None
    arch_before = arch_after = None
    baseline_kind = baseline_label

    try:
        before_dir, after_dir, baseline_kind, baseline_info, patch_error, apply_info = _prepare_baselines(
            target, rec.get("source") or {}, diff_text, tmp, baseline_dir, baseline_ref)
        if patch_error is None:
            arch_before = _arch_metrics(before_dir)
            b_step, b_res = _run_and_measure(argv, before_dir, timeout)
            arch_after = _arch_metrics(after_dir)
            a_step, a_res = _run_and_measure(argv, after_dir, timeout)
    finally:
        _rmtree_force(tmp)

    after_digest = walk_and_hash(target)[1]
    base_dir_unchanged = True if base_dir_digest_before is None else (base_dir_digest_before == walk_and_hash(Path(baseline_dir).resolve())[1])
    target_unchanged = (before_digest == after_digest) and base_dir_unchanged
    sandbox_deleted = not tmp.exists()

    regressions: list[str] = []
    fixed: list[str] = []
    package_regressions: list[str] = []
    regression_free = False
    ran_after = a_step is not None
    b_ids, b_cnt = (b_res or {}).get("failed_ids", set()), (b_res or {}).get("fail_count")
    a_ids, a_cnt = (a_res or {}).get("failed_ids", set()), (a_res or {}).get("fail_count")
    b_pkgs = (b_res or {}).get("failed_packages") or set()
    a_pkgs = (a_res or {}).get("failed_packages") or set()
    if b_step and a_step:
        regressions = sorted(a_ids - b_ids)
        fixed = sorted(b_ids - a_ids)
        package_regressions = sorted(a_pkgs - b_pkgs)  # 包级/编译失败独立字段与硬门禁，不混入用例 regressions 虚增用例数
        # 即使基线已有失败用例 ID，也必须检查失败总数上涨与 after 超时/崩溃，防止把基线非零退出当成免死金牌
        cnt_worse = b_cnt is not None and a_cnt is not None and a_cnt > b_cnt
        # after 非零退出却解析不到任何失败用例 ID/包失败/失败计数（如段错误 139、套件启动即崩），同样属于无法证明无回归
        after_unparsed_fail = (a_step.get("exit_code") not in (0, None) and a_cnt is None
                               and not a_ids and not a_pkgs)
        after_abnormal = a_step.get("status") not in ("passed", "failed") or after_unparsed_fail
        regression_free = (not regressions and not package_regressions and not cnt_worse and not after_abnormal
                           and not (b_step["exit_code"] == 0 and a_step["exit_code"] != 0))
        if not regression_free and not regressions and not package_regressions:
            why = (f"测试命令异常退出或超时且无法建立完整失败基线（after status={a_step.get('status')}，exit={a_step.get('exit_code')}）"
                   if after_abnormal else f"after 失败数多于基线（before failed={b_cnt}，after failed={a_cnt}）")
            regressions = [f"<summary> {why}"]

    arch_new_issues: list[str] = []
    arch_hard_issues: list[str] = []
    verify_warnings: list[str] = []
    if baseline_info.get("patch_fuzz_count"):
        verify_warnings.append(f"基线补丁应用使用了受限上下文模糊匹配（{baseline_info['patch_fuzz_count']} 处，详见 apply_info.fuzz_hunks 与 baseline_info 内的 fuzz_hunks 明细）")
    if (baseline_info.get("worktree_state") == "clean_base"):
        verify_warnings.append("当前目录处于未打补丁状态：after 由基线副本正向打补丁生成，测试结论对应该补丁应用后的结果")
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
    b_ms, a_ms = clean_b.get("duration_ms") or 0, clean_a.get("duration_ms") or 0
    if b_ms >= 1000 and a_ms >= b_ms * 2 and (a_ms - b_ms) >= 2000:
        verify_warnings.append(
            f"非阻断性能提示：after 测试耗时 {round(a_ms / 1000, 2)}s 明显高于 before {round(b_ms / 1000, 2)}s"
            "（>2 倍且增量 >2s）；墙钟受负载噪声影响仅作参考、不作硬门禁，建议人工排查性能退化")
    cmd_sha = hashlib.sha256(str(command).encode("utf-8")).hexdigest()
    formats_seen = sorted(set(((b_res or {}).get("formats") or []) + ((a_res or {}).get("formats") or [])))
    vdoc = {
        "ran": True, "ran_after": ran_after, "started_at": started_at, "finished_at": now_iso(),
        "duration_ms": int((time.time() - t0) * 1000),
        "test_wall_sec": round(((clean_b.get("duration_ms") or 0) + (clean_a.get("duration_ms") or 0)) / 1000.0, 2),
        "command": argv, "command_status": command_status,
        "command_approval": {"approved_by": str(approved_by).strip(), "approved_at": started_at, "command_sha256": cmd_sha},
        "model_channel": model_channel or "unspecified",
        "before_step": clean_b, "after_step": clean_a,
        "before_exit_code": before_exit, "after_exit_code": after_exit,
        "before_failed_ids": sorted(b_ids)[:50], "after_failed_ids": sorted(a_ids)[:50],
        "before_failed_packages": sorted(b_pkgs)[:50], "after_failed_packages": sorted(a_pkgs)[:50],
        "before_fail_count": b_cnt, "after_fail_count": a_cnt,
        "test_result_formats": formats_seen,
        "before_junit_files": (b_res or {}).get("junit_files", []), "after_junit_files": (a_res or {}).get("junit_files", []),
        "baseline_source": baseline_kind, "baseline_info": baseline_info,
        "patch_applied": patch_error is None, "patch_error": patch_error, "apply_info": apply_info,
        "verify_warnings": verify_warnings,
        "regressions": regressions, "fixed": fixed, "package_regressions": package_regressions, "regression_free": regression_free,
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
    invalidated_at = now_iso()
    stale_final = None
    if rec.get("rule_verdict") is not None:
        # 新验证结果可能从 PASS 变成 FAIL/BLOCKED：旧规则裁决立即失效，
        # 下次 sarif/adjudicate 必须按最新 verify 重算，绝不能沿用过期 PASS。
        rec.pop("rule_verdict", None)
        rec.setdefault("history", []).append({"at": invalidated_at, "event": "rule_verdict_invalidated_by_reverify"})
    if rec.get("final") is not None:
        # 语义 final 同样绑定于当时的验证证据。重验换掉了证据，旧 approve/revise
        # 与旧 Markdown 报告都不能继续冒充当前结论；保留历史后要求重新 finalize。
        stale_final = rec.pop("final")
        rec.setdefault("history", []).append({
            "at": invalidated_at, "event": "final_invalidated_by_reverify",
            "previous_verdict": stale_final.get("verdict"),
            "previous_finalized_at": stale_final.get("finalized_at"),
        })
    rec["status"] = "verified" if verify_passed else "verification_failed"
    rec.setdefault("history", []).append({"at": now_iso(), "event": "verify", "verify_passed": verify_passed})
    save_review(home, slug, rec)
    if stale_final is not None:
        # 旧报告必须同步重写成“尚未 finalize”的最新证据视图，不能留下过期 approve。
        from .change_finalize import render_markdown
        md_path = cr_dir(home, slug) / f"{cr_id}.md"
        md_path.write_text(render_markdown(rec), encoding="utf-8")
        rec.setdefault("artifacts", {})["report_md"] = str(md_path)
        save_review(home, slug, rec)
    print(json.dumps({
        "cr_id": cr_id, "slug": slug, "verify_passed": verify_passed, "regression_free": regression_free,
        "ran_after": ran_after, "before_exit_code": before_exit, "after_exit_code": after_exit,
        "regressions": regressions, "package_regressions": package_regressions, "fixed": fixed, "arch_hard_issues": arch_hard_issues, "arch_new_issues": arch_new_issues,
        "patch_error": patch_error, "target_unchanged": target_unchanged, "sandbox_deleted": sandbox_deleted,
        "test_wall_sec": vdoc["test_wall_sec"], "test_result_formats": formats_seen,
        "baseline_source": baseline_kind, "verify_warnings": verify_warnings, "note": vdoc["note"],
    }, ensure_ascii=False, indent=2))
    return 0 if verify_passed else 1
