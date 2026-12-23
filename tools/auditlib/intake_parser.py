#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""intake 子命令的 argparse 装配（从 cli.py 拆出以保持模块 ≤400 行）。"""

from __future__ import annotations

from .intake_cmd import cmd_intake


def add_intake_parser(sub) -> None:
    p = sub.add_parser("intake", help="知识摄入闭环：候选摄入、出处/查重核验、临时副本沙盒验证、独立复核后合并或拒绝")
    igs = p.add_subparsers(dest="intake_action", required=True)

    ig = igs.add_parser("ingest", help="摄入候选并立即做确定性核验；无出处/重复/违规直接 rejected 并退出 1")
    ig.add_argument("--entry", required=True, help="候选 JSON 文件：{source, quote, claimed_status?, author?, items:[...]}")
    ig.add_argument("--id", help="指定 intake ID（默认自动生成）")
    ig.add_argument("--author", help="候选作者标识（复核时 reviewer 必须 != author）")

    ic = igs.add_parser("check", help="重新执行出处/查重/密钥核验")
    ic.add_argument("--id", required=True)

    isb = igs.add_parser("sandbox", help="在临时副本应用候选并运行 pytest 与 bench --require-calibrated（需命令确认）")
    isb.add_argument("--id", required=True)
    isb.add_argument("--timeout", type=int, default=300, help="单个验证步骤超时秒数（默认 300）")
    isb.add_argument("--pytest-workers", type=int, default=4, help="沙盒内 pytest -n 并行数（默认 4，上限 8，避免嵌套并行过载）")
    isb.add_argument("--approve", metavar="CONFIRMER", help="一步确认执行沙盒并记录确认人（等价于 --approve-commands --approved-by，无需先单独跑 --print-commands）")
    isb.add_argument("--print-commands", action="store_true", help="仅展示将在临时副本执行的确切命令，不执行、不写记录")
    isb.add_argument("--approve-commands", action="store_true", help="用户已确认展示过的沙盒命令")
    isb.add_argument("--approved-by", help="确认命令的用户/角色")
    isb.add_argument("--model-channel", help="本次验证所用模型通道说明")

    irv = igs.add_parser("review", help="记录独立复核（reviewer≠author；pass 需 checks+sandbox 通过且哈希一致；reject 须列 findings_found）")
    irv.add_argument("--id", required=True)
    irv.add_argument("--entry", required=True, help="复核记录 JSON：{reviewer, reviewer_context, scope:[], verdict, notes, evidence:[], findings_found?}")

    im = igs.add_parser("merge", help="合并通过全部门禁的候选；合并后重算 score/validate，失败自动从备份恢复")
    im.add_argument("--id", required=True)
    im.add_argument("--slug", default="ai-audit", help="用于 score/validate/baseline/ledger 关联的审计 slug（默认 ai-audit）")

    irb = igs.add_parser("rollback", help="把已合并候选回滚到合并前备份快照（默认仅演练，--confirm 才执行）")
    irb.add_argument("--id", required=True)
    irb.add_argument("--confirm", action="store_true")
    irb.add_argument("--approved-by", help="确认回滚的用户/角色（--confirm 时必填）")
    irb.add_argument("--reason", help="回滚原因")
    irb.add_argument("--slug", default="ai-audit")

    irj = igs.add_parser("reject", help="手动拒绝候选（需 --reason）")
    irj.add_argument("--id", required=True)
    irj.add_argument("--reason", required=True)
    irj.add_argument("--approved-by")

    il = igs.add_parser("list", help="列出 intake 候选")
    il.add_argument("--status", help="按状态过滤：candidate / rejected / merged / rolled_back")

    ish = igs.add_parser("show", help="查看候选完整记录")
    ish.add_argument("--id", required=True)

    ip = igs.add_parser("patrol", help="可选周期巡检：用 agent-reach 检查 URL/关键词变化，只产候选清单，绝不自动改规则")
    ip.add_argument("--url", action="append", help="要巡检的官方文档/论文 URL（最多 5 个，可重复）")
    ip.add_argument("--query", help="可选检索关键词（agent-reach web search）")
    ip.add_argument("--from-file", help="离线回放 agent-reach JSON 输出（不联网）")
    ip.add_argument("--limit", type=int, default=5)
    ip.add_argument("--timeout", type=int, default=60)
    ip.add_argument("--approve-web", action="store_true", help="config allow_web_verification=false 时显式授权本次联网")
    ip.add_argument("--approved-by", help="联网授权确认人（--approve-web 时必填）")

    p.set_defaults(func=cmd_intake)
