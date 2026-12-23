#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""闭环探针：在临时副本上追加一行可撤销注释并运行验证命令，证明“编辑→绿灯”闭环；不写入目标项目。"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid

from datetime import datetime
from pathlib import Path

from .core import (
    AuditError, IGNORE_DIRS, _norm_rel_path, _target_for_slug, audit_dir, home_dir,
    is_secret_like_name, is_test_path, iter_files, now_iso, redact_text, resolve_target,
    safe_relative_path, sha256_file, slug_ok_or_raise, write_json,
)

_COMMENT_PREFIX = {
    ".py": "#", ".sh": "#", ".ps1": "#", ".rb": "#", ".pl": "#", ".r": "#",
    ".js": "//", ".jsx": "//", ".ts": "//", ".tsx": "//", ".mjs": "//", ".cjs": "//",
    ".java": "//", ".go": "//", ".rs": "//", ".c": "//", ".cpp": "//", ".h": "//",
    ".hpp": "//", ".cs": "//", ".kt": "//", ".swift": "//", ".php": "//", ".scss": "//",
    ".sql": "--", ".lua": "--", ".hs": "--",
    ".bat": "REM", ".cmd": "REM",
}
_MAX_PROBE_FILES = 5000
_MAX_PROBE_BYTES = 300 * 1024 * 1024
_PROBE_COMMENT = "auditkit probe"


def _probe_comment(rel: str) -> str:
    mark = _COMMENT_PREFIX.get(Path(rel).suffix.lower())
    if not mark:
        raise AuditError(f"不支持在 {rel} 中写探针注释（后缀 {Path(rel).suffix.lower() or '无'}）")
    return f"{mark} {_PROBE_COMMENT}"


def _pick_probe_file(target: Path) -> str:
    candidates: list[str] = []
    for p in iter_files(target):
        rel = p.relative_to(target).as_posix()
        if is_secret_like_name(rel) or p.suffix.lower() not in _COMMENT_PREFIX:
            continue
        try:
            if p.stat().st_size > 200_000:
                continue
            raw = p.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw:
            continue
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        candidates.append(rel)
    if not candidates:
        raise AuditError("目标目录没有可用于探针的文本源码文件，请用 --file 指定仓库内相对路径")
    candidates.sort(key=lambda r: (is_test_path(r), len(r), r))
    return candidates[0]


def _apply_probe_comment(path: Path, comment: str) -> None:
    text = path.read_bytes().decode("utf-8")
    if text and not text.endswith("\n"):
        text += "\n"
    if text and not text.endswith("\n\n"):
        text += "\n"
    path.write_text(text + comment + "\n", encoding="utf-8")


def _copy_for_probe(target: Path, work: Path) -> dict:
    files = 0
    size = 0
    for root, dirs, names in os.walk(target, followlinks=False):
        dirs[:] = [d for d in sorted(dirs)
                   if d.lower() not in IGNORE_DIRS and not (Path(root) / d).is_symlink()]
        relroot = Path(root).relative_to(target)
        (work / relroot).mkdir(parents=True, exist_ok=True)
        for name in sorted(names):
            src = Path(root) / name
            if src.is_symlink() or not src.is_file():
                continue
            st = src.stat()
            files += 1
            size += st.st_size
            if files > _MAX_PROBE_FILES or size > _MAX_PROBE_BYTES:
                raise AuditError(
                    f"目标目录过大（>{_MAX_PROBE_FILES} 文件或 >{_MAX_PROBE_BYTES // (1024 * 1024)}MB），"
                    "不适合整仓探针；请改用 verify 或提供更小的目标目录"
                )
            shutil.copy2(src, work / relroot / name)
    return {"files": files, "bytes": size, "ignored_dirs": sorted(IGNORE_DIRS)}


def cmd_probe(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    target = resolve_target(str(Path(args.target).resolve())) if getattr(args, "target", None) \
        else _target_for_slug(home, slug, args)
    if not getattr(args, "command", None) or not str(args.command).strip():
        raise AuditError("probe 必须提供 --command \"<验证命令>\"（按参数拆分，不经 shell）")
    try:
        argv = shlex.split(str(args.command).strip(), posix=True)
    except ValueError as exc:
        raise AuditError(f"--command 解析失败: {exc}")
    if not argv:
        raise AuditError("--command 不能为空")
    run_id = "p-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    rel = getattr(args, "file", None)
    if rel:
        rel = safe_relative_path(_norm_rel_path(rel), "探针文件")
        if any(part.lower() in IGNORE_DIRS for part in Path(rel).parts):
            raise AuditError(f"探针文件不能位于被忽略目录（依赖/缓存/版本控制）: {rel}")
        if is_secret_like_name(rel):
            raise AuditError(f"拒绝在疑似敏感文件上做探针: {rel}")
        if not (target / rel).is_file():
            raise AuditError(f"目标文件不存在: {rel}")
    else:
        rel = _pick_probe_file(target)
    comment = _probe_comment(rel)
    timeout = int(getattr(args, "timeout", 120) or 120)
    if timeout <= 0:
        raise AuditError("--timeout 必须是正整数")
    plan = {
        "slug": slug, "target": str(target), "file": rel,
        "change": "在临时副本中向该文件末尾追加一行注释，运行命令后删除整个临时副本；目标目录不被写入",
        "comment": comment, "command": argv, "timeout_sec": timeout,
        "sandbox": "系统临时目录中的目标副本（复制时跳过 .git/依赖/缓存目录与符号链接）",
        "approval_required": True,
    }
    if getattr(args, "print_commands", False):
        print(json.dumps({
            **plan,
            "instructions": "未同意先向用户展示；用户同意后加 --approve <确认人> 一步执行（或 --approve-commands --approved-by）",
        }, ensure_ascii=False, indent=2))
        return 0
    from .core_util import _resolve_command_approval
    _ok, _by = _resolve_command_approval(args)
    if not _ok:
        raise AuditError(
            "运行被审计项目代码前必须确认改动与命令：未同意时先用 probe --print-commands 展示；"
            "用户已同意时直接用 --approve <确认人>（或 --approve-commands --approved-by <确认人>）执行"
        )
    args.approve_commands = True
    args.approved_by = _by
    approved_by = str(args.approved_by).strip()
    approved_at = now_iso()
    target_before = sha256_file(target / rel)
    work_parent = tempfile.mkdtemp(prefix="auditkit-probe-")
    work = Path(work_parent) / "repo"
    work.mkdir()
    started_at = now_iso()
    t0 = time.time()
    copy_stats = None
    cmd_rec = None
    after_sha = None
    try:
        copy_stats = _copy_for_probe(target, work)
        probe_path = work / rel
        _apply_probe_comment(probe_path, comment)
        after_sha = sha256_file(probe_path)
        t1 = time.time()
        try:
            proc = subprocess.run(argv, cwd=str(work), capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout)
            out_tail, _ = redact_text((proc.stdout or "")[-1500:])
            err_tail, _ = redact_text((proc.stderr or "")[-1500:])
            cmd_rec = {"argv": argv, "exit_code": proc.returncode,
                       "status": "passed" if proc.returncode == 0 else "failed",
                       "stdout_tail": out_tail, "stderr_tail": err_tail,
                       "duration_ms": int((time.time() - t1) * 1000), "timeout_sec": timeout}
        except subprocess.TimeoutExpired:
            cmd_rec = {"argv": argv, "exit_code": None, "status": "timeout",
                       "error": f"超时（>{timeout}s）", "stdout_tail": "", "stderr_tail": "",
                       "duration_ms": int((time.time() - t1) * 1000), "timeout_sec": timeout}
        except (FileNotFoundError, OSError) as exc:
            cmd_rec = {"argv": argv, "exit_code": None, "status": "error", "error": str(exc),
                       "stdout_tail": "", "stderr_tail": "",
                       "duration_ms": int((time.time() - t1) * 1000), "timeout_sec": timeout}
    finally:
        shutil.rmtree(work_parent, ignore_errors=True)
    target_after = sha256_file(target / rel)
    passed = bool(cmd_rec and cmd_rec.get("status") == "passed")
    report = {
        "slug": slug, "run_id": run_id, "started_at": started_at, "finished_at": now_iso(),
        "duration_ms": int((time.time() - t0) * 1000),
        "target": str(target),
        "probe": {
            "file": rel, "comment": comment,
            "original_sha256": target_before, "modified_sha256_in_copy": after_sha,
            "target_file_unchanged": target_before == target_after,
            "copy": copy_stats,
            "note": "改动只发生在临时副本；运行结束后副本已删除，目标文件哈希未变化",
        },
        "command": cmd_rec,
        "command_approval": {"approved_by": approved_by, "approved_at": approved_at},
        "model_channel": getattr(args, "model_channel", None) or "unspecified",
        "probe_passed": passed,
        "verdict": "loop_proven" if passed else "loop_failed",
        "note": ("命令在含探针注释的临时副本上退出码 0，证明“编辑→验证→绿灯”闭环成立" if passed
                 else "探针命令未通过（失败/超时/出错）；不得据此声称编辑→绿灯闭环成立"),
    }
    write_json(adir / "probes" / f"probe-{run_id}.json", report)
    write_json(adir / "probe.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if passed else 1
