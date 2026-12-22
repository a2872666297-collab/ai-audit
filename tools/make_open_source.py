#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立入口：等价于 `python tools/auditkit.py opensource ...`。

示例：
  python tools/make_open_source.py --target . --out dist/ai-audit-oss           # 只读演练
  python tools/make_open_source.py --target . --out dist/ai-audit-oss --apply --license mit
"""
from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from auditlib.cli import main as cli_main

    return cli_main(["opensource", *sys.argv[1:]])


if __name__ == "__main__":
    sys.exit(main())
