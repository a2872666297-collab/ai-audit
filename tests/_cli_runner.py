#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""测试共享的进程内 CLI 执行器：语义与 `python tools/auditkit.py ...` 一致，但避免 Windows 下每次冷启动 Python 的开销。

每次调用完整快照并恢复 os.environ / sys.path / sys.argv / cwd，保证测试间隔离；
专门验证子进程入口的测试仍直接用 subprocess.run，不经过本模块。
"""

from __future__ import annotations

import io
import os
import sys
import types
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = str(ROOT / "tools")
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

from auditlib.cli import main as _cli_main  # noqa: E402


def run_cli_fast(home: Path, *args: str, expect: int | None = 0, extra_env: dict | None = None) -> types.SimpleNamespace:
    out, err = io.StringIO(), io.StringIO()
    saved_env = dict(os.environ)
    saved_path = list(sys.path)
    saved_argv = list(sys.argv)
    saved_cwd = os.getcwd()
    rc = 0
    try:
        os.environ.update({k: str(v) for k, v in (extra_env or {}).items()})
        os.environ["PYTHONIOENCODING"] = "utf-8"
        sys.argv = ["auditkit.py", "--home", str(home), *[str(a) for a in args]]
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = int(_cli_main(["--home", str(home), *[str(a) for a in args]]) or 0)
            except SystemExit as exc:
                code = exc.code
                rc = int(code) if isinstance(code, int) else (0 if code is None else 1)
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
        sys.path[:] = saved_path
        sys.argv = saved_argv
        os.chdir(saved_cwd)

    proc = types.SimpleNamespace(returncode=rc, stdout=out.getvalue(), stderr=err.getvalue())
    if expect is not None and proc.returncode != expect:
        raise AssertionError(
            f"cmd={args} rc={proc.returncode} (expect {expect})\nSTDOUT={proc.stdout[:1600]}\nSTDERR={proc.stderr[:1600]}"
        )
    return proc
