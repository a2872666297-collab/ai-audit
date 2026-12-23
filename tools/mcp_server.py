#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ai-audit MCP stdio 服务器启动入口（供 Claude Code / Codex / WorkBuddy / Kimi 等宿主配置）。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from auditlib.mcp_server import serve  # noqa: E402
from auditlib.bridge_common import AI_AUDIT_HOME  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(prog="ai-audit-mcp", description="ai-audit MCP stdio server")
    ap.add_argument("--home", default=str(AI_AUDIT_HOME), help="ai-audit 档案主目录（默认 ai-audit 仓库自身）")
    args = ap.parse_args()
    return int(serve(sys.stdin, sys.stdout, Path(args.home).resolve()) or 0)


if __name__ == "__main__":
    sys.exit(main())
