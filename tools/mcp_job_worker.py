#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCP 后台任务工作进程入口：读取 job 文件并在临时副本执行沙盒验证后回写结果。"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from auditlib.core import AuditError, now_iso  # noqa: E402
from auditlib.mcp_jobs import atomic_write_json  # noqa: E402
from auditlib.change_verify import run_review_verify  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--job-file", required=True)
    ap.add_argument("--home", required=True)
    args = ap.parse_args()
    jp = Path(args.job_file).resolve()
    job = json.loads(jp.read_text(encoding="utf-8"))
    job["status"] = "running"
    atomic_write_json(jp, job)

    buf = io.StringIO()
    try:
        expected_sha = job.get("command_sha256")
        if expected_sha and hashlib.sha256(str(job.get("command") or "").encode("utf-8")).hexdigest() != expected_sha:
            raise AuditError("后台任务文件中的 command 与授权入队时的 command_sha256 不一致（疑似任务文件被改动），拒绝执行")
        with contextlib.redirect_stdout(buf):
            rc = run_review_verify(Path(args.home), job["slug"], job["cr_id"], job["command"],
                                   timeout=int(job.get("timeout") or 180), approve_commands=True,
                                   approved_by=job["approved_by"], model_channel="mcp-background-job",
                                   baseline_dir=job.get("baseline_dir"), baseline_ref=job.get("baseline_ref"))
        text = buf.getvalue().strip()
        parsed = json.loads(text) if text.startswith("{") else {"raw": text[-2000:]}
        job["status"] = "done" if rc == 0 else "completed_with_findings"
        job["result"] = parsed
        job["finished_at"] = now_iso()
        atomic_write_json(jp, job)
        return 0
    except (AuditError, Exception) as exc:
        job["status"] = "failed"
        job["error"] = f"{type(exc).__name__}: {exc}"[:500]
        job["finished_at"] = now_iso()
        atomic_write_json(jp, job)
        return 1


if __name__ == "__main__":
    sys.exit(main())
