#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""命令行入口：参数解析与子命令装配。"""

from __future__ import annotations

import argparse
import json
import sys

from .core import AuditError, VERSION
from .audit import (
    cmd_baseline, cmd_checklist, cmd_checks, cmd_diff, cmd_flags, cmd_graph, cmd_hash, cmd_impact,
    cmd_deepchecks, cmd_incremental, cmd_ledger, cmd_redact, cmd_sample, cmd_scan,
)
from .agentguard import cmd_agentchecks
from .scoring import (
    cmd_calc, cmd_consistency, cmd_findings, cmd_iterate, cmd_report_views, cmd_round, cmd_score,
    cmd_validate,
)
from .evaluation import cmd_acceptance, cmd_evalset, cmd_evaluate
from .verification import (
    cmd_apply_check, cmd_authorize, cmd_backup, cmd_plan, cmd_probe, cmd_rollback, cmd_verify,
)
from .teaching import cmd_glossary, cmd_library, cmd_teaching
from .benchmark import cmd_bench
from .review import cmd_review
from .opensource import cmd_opensource
from .intake_parser import add_intake_parser
from .bridge_parser import add_bridge_parsers
from .sarif import cmd_sarif
from .injection import cmd_injection_scan
from .hotspots import cmd_hotspots
from .sonar import cmd_sonar

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="auditkit.py", description="AI 工程审计确定性工具（V1）")
    parser.add_argument("--version", action="version", version="auditkit " + VERSION)
    parser.add_argument("--home", default=None, help="本系统仓库根目录（默认 tools/ 的上一级）")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("scan", help="扫描目标项目并写 scan.json")
    p.add_argument("--target", required=True)
    p.add_argument("--slug")
    p.add_argument("--digest-only", action="store_true")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("hash", help="只输出目录聚合摘要")
    p.add_argument("--target", required=True)
    p.set_defaults(func=cmd_hash)

    p = sub.add_parser("flags", help="规则识别项目类型与 flags")
    p.add_argument("--slug", required=True)
    p.set_defaults(func=cmd_flags)

    p = sub.add_parser("checklist", help="按 flags 生成 scoring.json 骨架")
    p.add_argument("--slug", required=True)
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_checklist)

    p = sub.add_parser("graph", help="构建本地 import 依赖图")
    p.add_argument("--slug", required=True)
    p.add_argument("--target")
    p.set_defaults(func=cmd_graph)

    p = sub.add_parser("impact", help="计算变更文件影响范围")
    p.add_argument("--slug", required=True)
    p.add_argument("--changed", required=True)
    p.set_defaults(func=cmd_impact)

    p = sub.add_parser("checks", help="JSON 合法性、疑似密钥与测试文件检查")
    p.add_argument("--target", required=True)
    p.add_argument("--slug")
    p.set_defaults(func=cmd_checks)

    p = sub.add_parser("deepchecks", help="深水区确定性检查：模块内聚/耦合、子项目、交付索引、兄弟交付物、文档命令")
    p.add_argument("--slug", required=True)
    p.add_argument("--target")
    p.set_defaults(func=cmd_deepchecks)

    p = sub.add_parser("agentchecks", help="可选专项：编码 Agent 护栏的只读确定性线索（指令文件、allow/deny、hooks、MCP/Skill、CI；不计入 A/B/C）")
    p.add_argument("--slug", required=True)
    p.add_argument("--target")
    p.set_defaults(func=cmd_agentchecks)

    p = sub.add_parser("injection-scan", help="确定性提示注入线索扫描：只告警不阻断、不改写原文")
    p.add_argument("--slug", required=True)
    p.add_argument("--target")
    p.set_defaults(func=cmd_injection_scan)

    p = sub.add_parser("calc", help="安全算术复算")
    p.add_argument("--expr", required=True)
    p.set_defaults(func=cmd_calc)

    p = sub.add_parser("sample", help="固定规则抽样")
    p.add_argument("--dir", required=True)
    p.add_argument("--count", type=int, default=5)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--ext", default="")
    p.set_defaults(func=cmd_sample)

    p = sub.add_parser("redact", help="密钥模式脱敏")
    p.add_argument("--text")
    p.add_argument("--file")
    p.add_argument("--in-place", action="store_true")
    p.set_defaults(func=cmd_redact)

    p = sub.add_parser("score", help="计算 A/B/C/S 并写 scores.json")
    p.add_argument("--slug", required=True)
    p.set_defaults(func=cmd_score)

    p = sub.add_parser("validate", help="校验报告与评分")
    p.add_argument("--slug", required=True)
    p.add_argument("--kind", choices=["audit", "implement"], default="audit")
    p.add_argument("--exclude", action="append", default=[])
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("baseline", help="保存哈希基线")
    p.add_argument("--slug", required=True)
    p.add_argument("--target")
    p.set_defaults(func=cmd_baseline)

    p = sub.add_parser("diff", help="对比基线的文件变化")
    p.add_argument("--slug", required=True)
    p.add_argument("--target")
    p.set_defaults(func=cmd_diff)

    p = sub.add_parser("ledger", help="追加资源账本或查看汇总")
    p.add_argument("--slug", required=True)
    p.add_argument("--entry")
    p.add_argument("--summary", action="store_true")
    p.set_defaults(func=cmd_ledger)

    g = sub.add_parser("glossary", help="术语库查询与新增")
    gs = g.add_subparsers(dest="glossary_action", required=True)
    gs.add_parser("list")
    gg = gs.add_parser("get")
    gg.add_argument("--term", required=True)
    gq = gs.add_parser("search")
    gq.add_argument("--query", required=True)
    ga = gs.add_parser("add")
    ga.add_argument("--entry", required=True)
    g.set_defaults(func=cmd_glossary)

    # ---- V2 ----
    p = sub.add_parser("acceptance", help="生成并冻结验收标准表（动态模板 + 派生准则 + 自定义准则）")
    p.add_argument("--slug", required=True)
    p.add_argument("--template")
    p.add_argument("--criteria")
    p.add_argument("--boundaries", nargs="+", default=None, help="冻结验收要求的业务边界标签（如 empty_input max_size invalid_input），纳入冻结哈希；样本集漏配时判 incomplete")
    p.add_argument("--force", action="store_true")
    p.add_argument("--note")
    p.set_defaults(func=cmd_acceptance)

    p = sub.add_parser("evalset", help="创建固定样本评测集")
    p.add_argument("--slug", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--dir")
    p.add_argument("--files", nargs="+", help="显式样本文件列表（v1.1：可跨目录点名交付索引里的主交付物）")
    p.add_argument("--boundary", action="append", default=None, metavar="LABEL=PATH", help="显式指定一个业务边界样本（可重复，如 --boundary empty_input=empty.md），标签对应 acceptance --boundaries")
    p.add_argument("--count", type=int, default=5)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--ext", default="")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_evalset)

    p = sub.add_parser("evaluate", help="按评测结果汇总产出准则等级并可写回 scoring.json")
    p.add_argument("--slug", required=True)
    p.add_argument("--evalset", required=True)
    p.add_argument("--results", required=True)
    p.add_argument("--apply", action="store_true")
    p.set_defaults(func=cmd_evaluate)

    p = sub.add_parser("round", help="审计轮次：保存、列表、对比、趋势")
    p.add_argument("--slug", required=True)
    p.add_argument("--save", action="store_true")
    p.add_argument("--note")
    p.add_argument("--list", dest="list_rounds", action="store_true")
    p.add_argument("--compare", nargs=2, type=int, metavar=("N1", "N2"))
    p.add_argument("--trend", action="store_true")
    p.set_defaults(func=cmd_round)

    p = sub.add_parser("sarif", help="把改动评审的确定性硬门禁/规则裁决导出为 SARIF 2.1.0")
    p.add_argument("--slug", required=True)
    p.add_argument("--cr-id", help="改动评审 cr_id（缺省取最新一条）")
    p.add_argument("--out", help="输出 SARIF 文件（缺省 audits/<slug>/ai-audit.sarif）")
    p.add_argument("--fail-on", choices=["error", "warning", "none"], default="error",
                   help="出现何种 level 时退出码 1（默认 error；warning=none 仅导出不阻断）")
    p.add_argument("--anchor-uri", help="无单一源码位置的结果所用的仓库相对定位锚点（默认：本次改动首个合法文件；无则 README.md）")
    p.set_defaults(func=cmd_sarif)

    p = sub.add_parser("consistency", help="多份评分结果的一致性检查")
    p.add_argument("--files", nargs="+", required=True)
    p.add_argument("--max-score-range", type=float, default=10.0)
    p.add_argument("--max-level-drift", type=int, default=1)
    p.set_defaults(func=cmd_consistency)

    # ---- V3 ----
    p = sub.add_parser("authorize", help="记录 IMPLEMENT 授权（范围、路径、验收、授权人）或只读输出候选范围建议")
    p.add_argument("--slug", required=True)
    p.add_argument("--entry", help="授权记录 JSON 文件路径（--suggest 时可省略）")
    p.add_argument("--suggest", action="store_true", help="只读输出：按 baseline 与当前工作区差异建议 allowed_paths（不写授权）")
    p.add_argument("--target")
    p.add_argument("--exclude", action="append", default=[], metavar="PATTERN")
    p.set_defaults(func=cmd_authorize)

    p = sub.add_parser("plan", help="保存优化任务计划，并校验是否超出授权范围")
    p.add_argument("--slug", required=True)
    p.add_argument("--entry", required=True)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("backup", help="实施前备份被审计项目用于回滚")
    p.add_argument("--slug", required=True)
    p.add_argument("--target")
    p.add_argument("--tag", default="before-implement")
    p.add_argument("--force", action="store_true")
    p.add_argument("--include-sensitive", action="store_true", help="显式允许把 .env/私钥等敏感文件复制进备份（默认排除）")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("rollback", help="从备份恢复（默认仅演练，--confirm 才执行）")
    p.add_argument("--slug", required=True)
    p.add_argument("--target")
    p.add_argument("--tag", default="before-implement")
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--allow-target-mismatch", action="store_true", help="显式允许把备份恢复到与原始目标不同的目录")
    p.add_argument("--authorize-full-restore", action="store_true", help="显式授权本次回滚恢复/删除整个备份快照（需与 --authorized-by 同用）")
    p.add_argument("--authorized-by", help="显式授权整个快照恢复的确认人（仅与 --authorize-full-restore 连用）")
    p.set_defaults(func=cmd_rollback)

    p = sub.add_parser("apply-check", help="校验相对基线的全部变更是否在授权范围内")
    p.add_argument("--slug", required=True)
    p.add_argument("--target")
    p.add_argument("--exclude", action="append", default=[])
    p.set_defaults(func=cmd_apply_check)

    p = sub.add_parser("verify", help="执行声明式验证步骤并对比修改前后结果")
    p.add_argument("--slug", required=True)
    p.add_argument("--steps", required=True)
    p.add_argument("--label", default="after")
    p.add_argument("--cwd")
    p.add_argument("--timeout", type=int, default=120)
    p.add_argument("--compare")
    p.add_argument("--print-commands", action="store_true", help="仅展示将执行的确切命令，不执行")
    p.add_argument("--approve-commands", action="store_true", help="用户已确认展示过的确切命令")
    p.add_argument("--approved-by", help="确认命令的用户/角色")
    p.add_argument("--approve", metavar="CONFIRMER", help="一步确认执行并记录确认人（等价于 --approve-commands --approved-by）")
    p.add_argument("--model-channel", help="本次验证所用模型通道说明")
    p.add_argument("--accept-instrument-change", action="store_true", help="显式接受 rubric/验收标准哈希变化并继续对比")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("probe", help="在临时副本上做一次可撤销注释改动并运行验证命令，证明编辑→绿灯闭环（不写目标目录）")
    p.add_argument("--slug", required=True)
    p.add_argument("--target")
    p.add_argument("--command", help="验证命令（字符串，按参数拆分，不经 shell）")
    p.add_argument("--file", help="要追加探针注释的仓库内相对路径（可选，默认自动选一个源码文件）")
    p.add_argument("--timeout", type=int, default=120)
    p.add_argument("--print-commands", action="store_true", help="仅展示将改动的文件与命令，不执行")
    p.add_argument("--approve-commands", action="store_true", help="用户已确认展示过的改动与命令")
    p.add_argument("--approved-by", help="确认命令的用户/角色")
    p.add_argument("--approve", metavar="CONFIRMER", help="一步确认执行并记录确认人（等价于 --approve-commands --approved-by）")
    p.add_argument("--model-channel", help="本次验证所用模型通道说明")
    p.set_defaults(func=cmd_probe)

    # ---- V4 ----
    p = sub.add_parser("teaching", help="记录或查看术语教学日志与薄弱项")
    p.add_argument("--slug")
    p.add_argument("--entry")
    p.add_argument("--status", action="store_true")
    p.set_defaults(func=cmd_teaching)

    p = sub.add_parser("library", help="跨项目经验库：新增、列表、查询、按画像匹配")
    p.add_argument("--slug")
    p.add_argument("--entry")
    lg = p.add_mutually_exclusive_group(required=True)
    lg.add_argument("--add", action="store_true")
    lg.add_argument("--list", dest="list_lessons", action="store_true")
    lg.add_argument("--get", metavar="ID")
    lg.add_argument("--match", action="store_true")
    p.set_defaults(func=cmd_library)

    p = sub.add_parser("incremental", help="增量审计：变更、下游影响、证据失效与可选失效标记")
    p.add_argument("--slug", required=True)
    p.add_argument("--target")
    p.add_argument("--invalidate", action="store_true")
    p.set_defaults(func=cmd_incremental)

    # ---- I-3 / I-4 findings ----
    p = sub.add_parser("findings", help="校验并保存结构化 findings（严重缺陷、反驳记录、规则来源、反模式）")
    p.add_argument("--slug", required=True)
    p.add_argument("--entry", required=True)
    p.set_defaults(func=cmd_findings)

    # ---- v0.5 独立复核 ----
    p = sub.add_parser("review", help="记录独立复核：评审人≠作者、复核发现回流 findings、pass 复核确认关单")
    p.add_argument("--slug", required=True)
    p.add_argument("--entry", help="复核记录 JSON 文件")
    p.add_argument("--list", dest="list_reviews", action="store_true", help="列出复核记录")
    p.set_defaults(func=cmd_review)

    # ---- I-5 迭代终止 ----
    p = sub.add_parser("iterate", help="按有界迭代终止规则给出继续/停止/回滚建议")
    p.add_argument("--slug", required=True)
    p.add_argument("--target", type=float)
    p.add_argument("--max-rounds", type=int)
    p.add_argument("--stability", type=float)
    p.add_argument("--success-stable-rounds", type=int)
    p.add_argument("--stability-transitions", type=int)
    p.add_argument("--override", action="store_true")
    p.add_argument("--by")
    p.add_argument("--reason")
    p.set_defaults(func=cmd_iterate)

    # ---- I-10 分层视图 ----
    p = sub.add_parser("report-views", help="由同一份数据生成业务负责人视图与技术负责人视图")
    p.add_argument("--slug", required=True)
    p.set_defaults(func=cmd_report_views)

    # ---- I-1 审计质量基准 ----
    p = sub.add_parser("bench", help="审计质量基准：列出/生成 12 个验收场景夹具并评估断言")
    bg = p.add_mutually_exclusive_group(required=True)
    bg.add_argument("--list", action="store_true")
    bg.add_argument("--build", metavar="DIR")
    bg.add_argument("--run", metavar="DIR")
    bg.add_argument("--calibration-template", metavar="FILE", help="生成 26 条判断断言的复核校准表模板")
    p.add_argument("--state-home")
    p.add_argument("--only")
    p.add_argument("--report")
    p.add_argument("--calibration", metavar="FILE", help="复核校准结果文件（仅与 --run 连用）")
    p.add_argument("--require-calibrated", action="store_true", help="要求全部判断断言均有真实产物并经独立复核校准，否则退出码 1")
    p.set_defaults(func=cmd_bench)

    # ---- 开源发布：只读演练 → 干净 staging →（可选）新 git 仓库 ----
    p = sub.add_parser("opensource", help="生成 GitHub 可推送的开源副本：排除缓存/敏感文件、扫描密钥、可脱敏、可初始化新 git 仓库")
    p.add_argument("--target", default=".", help="要清洗的本地项目目录（只读，不会被修改；默认当前目录）")
    p.add_argument("--out", help="输出到全新的 staging 目录（--apply 时必需；可由 .opensource.json 提供）")
    p.add_argument("--apply", action="store_true", help="真正写入 --out；不加则只读演练，不写任何文件")
    p.add_argument("--license", choices=["none", "mit", "bsd-3-clause"], default=None,
                   help="目标缺少 LICENSE 时生成；默认 none（只告警）；可由 .opensource.json 提供")
    p.add_argument("--license-holder", help="LICENSE 版权人，默认 '<目录名> contributors'")
    p.add_argument("--license-year", help="LICENSE 年份，默认当前年")
    p.add_argument("--exclude", action="append", default=[], metavar="PATTERN", help="额外排除（目录名/路径前缀/fnmatch），可重复")
    p.add_argument("--include", action="append", default=[], metavar="PATTERN", help="强制重新纳入被默认规则/.gitignore/--exclude 误伤的路径（如源码目录名恰为 coverage）；敏感文件名与符号链接仍排除，可重复")
    p.add_argument("--allow-hit", action="append", default=[], metavar="PATH::RULE",
                   help="显式放行一条命中（如 tests/a.py::openai_style_key），可重复")
    p.add_argument("--redact-secrets", action="store_true", help="在副本中把命中的密钥替换为 [REDACTED]")
    p.add_argument("--redact-local-paths", action="store_true", help="在副本中把本地用户主目录绝对路径替换为 <USER_HOME>")
    p.add_argument("--no-gitignore", action="store_true", help="忽略目标根目录 .gitignore 的排除规则")
    p.add_argument("--max-file-mb", type=float, default=None, help="超过此大小的文件记 large_file 并阻断（默认 50）")
    p.add_argument("--git-init", action="store_true", help="在输出目录新建仅一个初始提交的 git 仓库（不导入源历史）")
    p.add_argument("--git-name", help="--git-init 的提交者名字（缺省读取 git config）")
    p.add_argument("--git-email", help="--git-init 的提交者邮箱（缺省读取 git config）")
    p.add_argument("--branch", default=None)
    p.add_argument("--commit-message", default=None, help="--git-init 的初始提交信息（默认 Initial commit；请保持中性，不要写内部制作过程）")
    p.add_argument("--zip", dest="zip_path", metavar="FILE", help="--apply 后同时打一个 zip（不含 .git）")
    p.add_argument("--report", metavar="FILE", help="把完整 JSON 报告另写到指定文件")
    p.add_argument("--no-preset", action="store_true",
                   help="忽略目标根目录的 .opensource.json 预设；只用命令行参数")
    p.set_defaults(func=cmd_opensource)

    p = sub.add_parser("hotspots", help="可选透镜：按公开热点方法列出常改的大文件（不计分、不改门禁）")
    p.add_argument("--slug", required=True)
    p.add_argument("--target")
    p.add_argument("--days", type=int, default=180)
    p.add_argument("--limit", type=int, default=15)
    p.set_defaults(func=cmd_hotspots)

    p = sub.add_parser("sonar", help="可选体检灯：汇总 SonarQube 扫描结果为红/黄/绿/灰提醒（不计分、不改门禁、不阻断）")
    p.add_argument("--slug", required=True)
    p.add_argument("--input", help="本地保存的 SonarQube api/issues/search JSON（与 --url 二选一）")
    p.add_argument("--url", help="显式给 SonarQube 基础地址，只读查询 api/issues/search（与 --input 二选一）")
    p.add_argument("--project-key", help="--url 模式必填；--input 模式可选（用于还原 component 相对路径前缀）")
    p.add_argument("--token-env", default="SONAR_TOKEN", help="--url 模式读取 token 的环境变量名（默认 SONAR_TOKEN）")
    p.add_argument("--target", help="可选目标目录：标注问题文件当前是否仍存在")
    p.add_argument("--limit", type=int, default=15)
    p.add_argument("--max-issues", type=int, default=2000)
    p.add_argument("--timeout", type=int, default=15)
    p.set_defaults(func=cmd_sonar)

    add_intake_parser(sub)
    add_bridge_parsers(sub)

    return parser


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except AuditError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0
