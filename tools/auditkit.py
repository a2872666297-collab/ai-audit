#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""auditkit 命令行入口（薄封装）。

实现已按职责拆分到 auditlib/：
- core        基础 IO、哈希、路径安全、脱敏
- audit       扫描、画像、检查、依赖图、基线、账本
- scoring     算分、校验、发现项、轮次、迭代、视图
- evaluation  冻结验收与固定样本评测
- verification 授权、计划、备份、回滚、验证
- teaching    术语、教学日志、经验库
- benchmark   质量基准与复核校准
- review      v0.5 独立复核：复核记录、复核发现回流、validate 关单门槛
- agentguard  编码 Agent 护栏专项：只读线索，不计入 A/B/C
- opensource  开源发布：排除缓存/敏感文件、内容扫描/脱敏、生成可推 GitHub 的干净副本
- intake      知识摄入闭环：摄入、出处/查重核验、临时副本沙盒、独立复核后合并/拒绝与回滚
- cli         参数解析与子命令装配

本文件保留原模块名，兼容既有调用与测试中的 import auditkit。
"""
from __future__ import annotations

from auditlib.core import *  # noqa: F401,F403
from auditlib.audit import *  # noqa: F401,F403
from auditlib.scoring import *  # noqa: F401,F403
from auditlib.evaluation import *  # noqa: F401,F403
from auditlib.verification import *  # noqa: F401,F403
from auditlib.teaching import *  # noqa: F401,F403
from auditlib.benchmark import *  # noqa: F401,F403
from auditlib.review import *  # noqa: F401,F403
from auditlib.agentguard import *  # noqa: F401,F403
from auditlib.opensource import *  # noqa: F401,F403
from auditlib.intake import *  # noqa: F401,F403
from auditlib.cli import build_parser, main  # noqa: F401
from auditlib.core import (  # noqa: F401
    VERSION, TOOL_HOME, AuditError,
)
from auditlib.scoring import (  # noqa: F401
    compute_scores, normalize_weights, _iteration_decision, _verification_summary,
)

if __name__ == "__main__":
    import sys
    sys.exit(main())
