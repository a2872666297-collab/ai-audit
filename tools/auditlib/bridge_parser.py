#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""桥接三件套（precheck / review-change / integrate）的 argparse 装配，避免 cli.py 超过 400 行。"""

from __future__ import annotations

from .bridge_precheck import cmd_precheck
from .bridge_review_cmd import cmd_review_change
from .bridge_integrate import cmd_integrate
from .change_external import cmd_external_review
from .housekeeping import cmd_housekeeping


def add_bridge_parsers(sub) -> None:
    p = sub.add_parser("precheck", help="跨工作区秒级确定性预检（默认 --target 取当前目录；只写 ai-audit 档案目录，目标只读）")
    p.add_argument("--target", help="目标项目路径（默认当前工作目录 cwd）")
    p.add_argument("--slug", help="可选档案 slug（默认目录名+路径短哈希防串档）")
    p.set_defaults(func=cmd_precheck)

    rc = sub.add_parser("review-change", help="改动合理性审查：collect 采集硬门禁 / verify 沙盒回归 / finalize 裁判合并 / show / list")
    rc.set_defaults(func=cmd_review_change)
    rcs = rc.add_subparsers(dest="review_action", required=True)

    c = rcs.add_parser("collect", help="采集改动并做确定性硬门禁检查（纯静态，不执行测试）")
    c.add_argument("--target", help="目标项目目录（默认当前工作目录）")
    c.add_argument("--slug", help="可选 slug")
    src = c.add_mutually_exclusive_group()
    src.add_argument("--diff", help="unified diff / patch 文件路径")
    src.add_argument("--staged", action="store_true", help="只审 git 暂存区（git add 过的）改动")
    src.add_argument("--base", help="与指定 git 引用比较（git diff <base> --）")
    src.add_argument("--proposal", help="未写代码的方案说明 Markdown/文本文件（方案评审模式）")
    c.add_argument("--goal", default="", help="本次改动声明的业务目的（用于合理性对齐）")
    c.add_argument("--allowed-paths", nargs="*", default=[], help="声明允许修改的路径前缀/通配模式（可逗号分隔）")
    c.add_argument("--author", default="caller-ai", help="发起/被审改动的作者标识（复核判定时对比独立性）")

    v = rcs.add_parser("verify", help="在临时副本 before/after 跑沙盒测试对比回归（需 --print-commands 或用户确认）")
    v.add_argument("--cr-id", required=True, help="collect 返回的 cr_id")
    v.add_argument("--slug", help="可选 slug（不传自动按 cr_id 定位）")
    v.add_argument("--command", required=True, help="要执行的测试/验证命令（不经 shell）")
    v.add_argument("--timeout", type=int, default=180, help="单次运行超时秒数（默认 180）")
    v.add_argument("--print-commands", action="store_true", help="只展示确切命令与副本计划，不执行")
    v.add_argument("--approve-commands", action="store_true")
    v.add_argument("--approved-by", help="确认命令的用户/角色")
    v.add_argument("--approve", metavar="CONFIRMER", help="一步确认执行沙盒回归并记录确认人（等价于 --approve-commands --approved-by，用户已同意时无需先单独跑 --print-commands）")
    v.add_argument("--baseline-dir", help="显式指定改动前基线目录（非 git 项目推荐；before/after 均从该目录的临时副本构造）")
    v.add_argument("--baseline-ref", help="git 项目指定用于对比的基线 ref/commit（默认取 --base 或 HEAD）")
    v.add_argument("--model-channel")

    f = rcs.add_parser("finalize", help="合并语义裁判结论与硬门禁校验，输出最终判定与 Markdown 报告")
    f.add_argument("--cr-id", required=True)
    f.add_argument("--slug")
    f.add_argument("--verdict", required=True, help="approve / revise / reject / insufficient_evidence")
    f.add_argument("--assessment", required=True, help="裁判意见 JSON：{reviewer?, notes, findings:[...], recommendation?, simpler_alternative?}")
    f.add_argument("--reviewer", help="裁判者标识（默认取 assessment.reviewer）")

    a = rcs.add_parser("adjudicate", help="纯规则裁决：不接收调用方 verdict，只按硬门禁 + 沙盒回归给出 PASS/FAIL/BLOCKED（退出码 0/1/2）")
    a.add_argument("--cr-id", required=True)
    a.add_argument("--slug")

    er = rcs.add_parser("external-review", help="可选：导入 OpenCodeReview 的 JSON 作为只读候选线索（不覆盖 rule_verdict/final，不安装或调用外部工具）")
    er.add_argument("--cr-id", required=True)
    er.add_argument("--slug")
    er.add_argument("--input", required=True, metavar="FILE", help="由 `ocr review --format json --output FILE` 生成的 JSON；由调用方自行运行")
    er.set_defaults(func=cmd_external_review)

    s = rcs.add_parser("show", help="查看一次改动评审记录")
    s.add_argument("--cr-id", required=True)
    s.add_argument("--slug")
    s.add_argument("--full", action="store_true", help="输出完整 JSON（默认精简摘要）")
    s.add_argument("--markdown", action="store_true", help="直接输出 Markdown 报告文本")

    ls = rcs.add_parser("list", help="列出某项目的改动评审记录")
    ls.add_argument("--target")
    ls.add_argument("--slug")
    ls.add_argument("--limit", type=int, default=10)

    it = sub.add_parser("integrate", help="跨 harness 接入管理：安装 SKILL.md 与终端快捷命令、查看状态、生成 MCP 配置片段")
    it.set_defaults(func=cmd_integrate)
    its = it.add_subparsers(dest="integrate_action", required=True)
    for name, helptext in (
        ("install", "安装渲染后的 SKILL.md 到共享技能目录并生成 ai-audit 终端快捷脚本（已存在非本工具文件先备份）"),
        ("uninstall", "移除本工具安装的 SKILL.md 与带本工具标记的快捷脚本（不动其他文件）"),
        ("status", "查看 Skill 与快捷脚本安装状态及各 harness 可见性"),
        ("print-mcp-config", "输出 MCP stdio 配置片段（只展示不写入任何配置文件）"),
    ):
        sp = its.add_parser(name, help=helptext)
        sp.add_argument("--skills-dir", help="自定义技能目录（默认 ~/.agents/skills）")
        sp.add_argument("--shim-dir", help="自定义终端脚本目录（默认 ~/.local/bin）")
        sp.add_argument("--python", help="指定用于快捷脚本/MCP 的 Python 解释器路径")
        sp.add_argument("--client", default="generic", help="print-mcp-config 格式：generic / workbuddy / claude / codex / kimi")

    hk = sub.add_parser("housekeeping", help="列出/归档 audits/ 下明显测试压测遗留目录（默认只读演练，不碰 registry 登记 slug）")
    hk.add_argument("--apply", action="store_true", help="把候选目录移动到 audits/_trash/trash-<时间戳>/ 并写 manifest（可手动移回还原）")
    hk.set_defaults(func=cmd_housekeeping)
