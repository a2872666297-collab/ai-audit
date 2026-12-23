#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCP 后台任务（长任务防 MCP 同步超时）：任务文件原子写入、后台工作进程拉起与进度轮询。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

from .core import AuditError, now_iso, redact_text
from .change_review_core import resolve_cr_location

_JOB_ID_RE = re.compile(r"^job-[A-Za-z0-9-]{4,64}$")


def _jobs_dir(home: Path) -> Path:
    return home / "audits" / ".jobs"


def job_id_or_raise(value: str) -> str:
    s = str(value or "").strip()
    if not _JOB_ID_RE.match(s) or ".." in s:
        raise AuditError(f"非法 job_id: {value!r}")
    return s


def job_file(home: Path, job_id: str) -> Path:
    return _jobs_dir(home) / f"{job_id_or_raise(job_id)}.json"


def atomic_write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    last_exc = None
    for _ in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as exc:
            last_exc = exc
            time.sleep(0.05)
    raise AuditError(f"写入后台任务状态文件失败: {path}: {last_exc}")


def start_verify_job(home: Path, cr_id: str, command: str, approved_by: str,
                     slug: str | None = None, timeout: int = 180,
                     baseline_dir: str | None = None, baseline_ref: str | None = None) -> dict:
    if not str(command or "").strip():
        raise AuditError("后台沙盒验证必须提供 command")
    if not str(approved_by or "").strip():
        raise AuditError("必须提供非空 approved_by（用户已在对话中确认确切命令的确认人）")
    timeout = max(5, min(int(timeout or 180), 1200))
    resolved_slug, rec = resolve_cr_location(home, cr_id, slug)
    if rec.get("mode") != "diff":
        raise AuditError("proposal 方案评审不支持沙盒测试任务")

    job_id = "job-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    red_cmd, _ = redact_text(str(command)[:300])
    job = {
        "job_id": job_id, "kind": "review_change_verify", "status": "queued",
        "created_at": now_iso(), "slug": resolved_slug, "cr_id": cr_id,
        "command": command, "command_preview": red_cmd, "approved_by": str(approved_by).strip(),
        "command_sha256": hashlib.sha256(str(command).encode("utf-8")).hexdigest(),
        "timeout": timeout, "pid": None, "deadline_epoch": time.time() + timeout * 2 + 180,
        "baseline_dir": baseline_dir, "baseline_ref": baseline_ref,
    }
    atomic_write_json(job_file(home, job_id), job)

    worker_py = Path(__file__).resolve().parents[1] / "mcp_job_worker.py"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.Popen(
        [sys.executable, str(worker_py), "--job-file", str(job_file(home, job_id)), "--home", str(home)],
        cwd=tempfile.gettempdir(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=creationflags, close_fds=True,
    )
    job["pid"] = proc.pid
    job["status"] = "running"
    job["started_at"] = now_iso()
    atomic_write_json(job_file(home, job_id), job)
    return {"job_id": job_id, "status": "running", "kind": job["kind"], "cr_id": cr_id, "slug": resolved_slug,
            "next": "后台已在临时副本执行沙盒回归；请用 MCP 的 poll_job 工具查询结果，无需阻塞当前会话"}


def read_job(home: Path, job_id: str) -> dict:
    jp = job_file(home, job_id)
    if not jp.is_file():
        raise AuditError(f"后台任务不存在: {job_id}")
    try:
        doc = json.loads(jp.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"job_id": job_id, "status": "running", "note": "状态文件写入中，请稍后再查"}
    if doc.get("status") in {"queued", "running"} and isinstance(doc.get("deadline_epoch"), (int, float)):
        if time.time() > doc["deadline_epoch"]:
            doc["status"] = "failed"
            doc["error"] = "后台任务超过兜底截止时间未完成（工作进程可能已被终止）"
            atomic_write_json(jp, doc)
    safe = {k: v for k, v in doc.items() if k not in {"command"}}
    return safe
