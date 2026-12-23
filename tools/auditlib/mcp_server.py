#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯标准库 MCP stdio 服务（NDJSON JSON-RPC 2.0）：薄壳包装 ai-audit 内核，不复制任何评分/审计逻辑。

协议约定：stdout 只输出换行分隔的 JSON-RPC 消息；所有内部 cmd_* 的 print 一律在 redirect_stdout 中吞掉；
通知（无 id）绝不回包；未知方法回 -32601；工具业务异常回 isError=true 的文本结果而不使进程退出。
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

from .core import AuditError, VERSION, load_json
from .bridge_common import AI_AUDIT_HOME, load_registry
from .bridge_precheck import run_precheck
from .change_review_core import (
    collect_change_review, compact_review_summary, resolve_cr_location,
)
from .change_finalize import finalize_change_review
from .change_adjudicate import adjudicate_change_review
from .mcp_jobs import read_job, start_verify_job

SUPPORTED_PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18"}
DEFAULT_PROTOCOL = "2024-11-05"

TOOLS = [
    {
        "name": "precheck",
        "description": "对指定项目做秒级确定性预检（扫描、flags、模块规模/上帝文件/超400行、循环依赖、JSON 合法性、密钥模式、交付索引）。不写目标项目目录，审计产物写入 ai-audit 自身 audits/<slug>/。0 模型 Token。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "被审项目绝对路径（强烈建议显式传入，不传则用服务端 cwd）"},
                "slug": {"type": "string", "description": "可选档案标识；不传按目录名+路径哈希自动生成"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "项目秒级确定性预检", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "review_change_collect",
        "description": "采集并确定性检查一个改动（不传来源参数时默认抓目标 git 工作区未提交改动与未跟踪新文件）：路径穿越、allowed_paths 越界、新增行密钥、依赖变更、测试缺口、受影响测试，给出 hard_blockers。纯静态不执行测试。语义判定随后由调用方 AI 结合代码上下文完成。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "目标项目绝对路径（不传用服务端 cwd，建议显式传）"},
                "slug": {"type": "string"},
                "diff_file": {"type": "string", "description": "unified diff / .patch 文件路径（四选一）"},
                "staged": {"type": "boolean", "description": "仅审已 git add 的暂存区改动"},
                "base": {"type": "string", "description": "与某 git 引用比较（git diff <base>）"},
                "proposal_file": {"type": "string", "description": "未写代码的方案说明文件路径（四选一）"},
                "goal": {"type": "string", "description": "声明的本次改动目的（用于合理性对齐）"},
                "allowed_paths": {"type": "array", "items": {"type": "string"}, "description": "声明允许修改的路径前缀或通配模式"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "改动确定性检查采集", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "get_review_summary",
        "description": "只读查询已有结果：传 cr_id 返回该次改动评审（含 verify 与 final 判定）；传 slug/target 返回 precheck 摘要与最近改动评审列表；都不传时列出已登记的目标项目。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cr_id": {"type": "string"},
                "slug": {"type": "string"},
                "target": {"type": "string"},
                "full": {"type": "boolean", "description": "true 时返回 cr_id 完整 JSON（默认精简摘要）"},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "查询审计与改动评审摘要", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "review_change_adjudicate",
        "description": "纯规则裁决一个已 collect（diff 模式还应先完成 start_change_verify）的改动评审：不接受调用方 verdict，由脚本按硬门禁 + 沙盒回归给出 PASS/FAIL/BLOCKED（写盘 rec.rule_verdict 并返回）。未跑沙盒测试或套件本身未全绿一律 BLOCKED，不默认放行。",
        "inputSchema": {
            "type": "object",
            "properties": {"cr_id": {"type": "string"}, "slug": {"type": "string"}},
            "required": ["cr_id"],
            "additionalProperties": False,
        },
        "annotations": {"title": "改动评审纯规则裁决", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "review_change_finalize",
        "description": "落盘语义裁判结论（finalize）：调用方阅读代码后提交 verdict 与 assessment；工具仍强制拦截硬门禁未决、P0/P1 发现与 approve 冲突等。用户拒绝硬门禁时不得用本工具绕过；MCP 终于有正式交裁判结果的接口，不再只靠口头转述。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cr_id": {"type": "string"},
                "slug": {"type": "string"},
                "verdict": {"type": "string", "enum": ["approve", "revise", "reject", "insufficient_evidence"]},
                "assessment": {
                    "type": "object",
                    "description": "裁判意见：{reviewer?, notes(必填), findings:[{title,priority,detail,file,evidence,...}], recommendation?, simpler_alternative?, test_changes_justification?}",
                    "required": ["notes"],
                    "properties": {
                        "reviewer": {"type": "string"}, "notes": {"type": "string"},
                        "findings": {"type": "array", "items": {"type": "object"}},
                        "recommendation": {"type": "string"}, "simpler_alternative": {"type": "string"},
                        "minimal_change_opinion": {"type": "string"},
                        "test_changes_justification": {"type": "string"},
                    },
                },
                "reviewer": {"type": "string", "description": "裁判者标识（缺省取 assessment.reviewer）"},
            },
            "required": ["cr_id", "verdict", "assessment"],
            "additionalProperties": False,
        },
        "annotations": {"title": "改动评审语义定稿", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "start_change_verify",
        "description": "异步启动沙盒回归测试（后台工作进程在系统临时目录 before/after 两份副本分别跑 command 并对比新增失败测试与新增上帝文件/循环依赖；立即返回 job_id 不阻塞会话，跑完自动删除副本、不碰目标项目）。强制要求 approved_by：调用前必须已获得用户对这条确切 command 的明确同意（在对话回复中向用户展示该命令与临时副本隔离说明即可，无需额外工具往返）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cr_id": {"type": "string", "description": "review_change_collect 返回的 cr_id"},
                "command": {"type": "string", "description": "要执行的测试/验证命令（按参数拆分不经 shell）"},
                "approved_by": {"type": "string", "description": "明确同意这条确切命令的用户/角色标识（非空，必填）"},
                "slug": {"type": "string"},
                "timeout": {"type": "integer", "minimum": 5, "maximum": 1200, "default": 180},
                "baseline_dir": {"type": "string", "description": "可选：显式指定改动前基线目录（非 git 项目推荐）"},
                "baseline_ref": {"type": "string", "description": "可选：git 项目基线 ref/commit（默认 HEAD 或 --base）"},
            },
            "required": ["cr_id", "command", "approved_by"],
            "additionalProperties": False,
        },
        "annotations": {"title": "后台启动改动沙盒回归", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "poll_job",
        "description": "只读查询 start_change_verify 的后台任务状态：status 为 queued/running/done/completed_with_findings/failed。",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
            "additionalProperties": False,
        },
        "annotations": {"title": "查询后台任务进度", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
]


def _resolve_slug_for_target(home: Path, slug_arg: str | None, target_arg: str | None) -> str:
    if slug_arg:
        return slug_arg
    if target_arg:
        from .bridge_common import norm_path_key, resolve_workspace_target
        tkey = norm_path_key(resolve_workspace_target(target_arg))
        reg = load_registry(home)
        rec = (reg.get("targets") or {}).get(tkey) or {}
        if rec.get("slug"):
            return rec["slug"]
    raise AuditError("该查询需要 slug 或 target（或改传 cr_id）")


def call_tool(name: str, arguments: dict, home: Path) -> dict:
    args = arguments if isinstance(arguments, dict) else {}
    if name == "precheck":
        return run_precheck(home, args.get("target"), args.get("slug"))

    if name == "review_change_collect":
        rec = collect_change_review(
            home, target_arg=args.get("target"), slug_arg=args.get("slug"),
            diff_file=args.get("diff_file"), staged=bool(args.get("staged")), base=args.get("base"),
            proposal_file=args.get("proposal_file"), goal=args.get("goal") or "",
            allowed_paths=args.get("allowed_paths") or None, author="mcp-caller",
        )
        out = compact_review_summary(rec)
        out["next_hint"] = ("proposal 模式：规则层无法验证；阅读 proposal_file 后调 review_change_finalize 落盘语义结论" if rec["mode"] == "proposal"
                            else "如需沙盒测试验证：先向用户展示确切测试命令并获同意，再调 start_change_verify（传 approved_by）并轮询 poll_job；之后可调 review_change_adjudicate 取纯规则结论，或 review_change_finalize 落盘语义结论")
        return out

    if name == "get_review_summary":
        if args.get("cr_id"):
            slug, rec = resolve_cr_location(home, args["cr_id"], args.get("slug"))
            return rec if args.get("full") else compact_review_summary(rec)
        if args.get("slug") or args.get("target"):
            slug = _resolve_slug_for_target(home, args.get("slug"), args.get("target"))
            adir = home / "audits" / slug
            pre = load_json(adir / "precheck.json") if (adir / "precheck.json").is_file() else None
            crs = []
            crd = adir / "change-reviews"
            if crd.is_dir():
                for p in sorted(crd.glob("cr-*.json"), reverse=True)[:5]:
                    try:
                        r = json.loads(p.read_text(encoding="utf-8"))
                        crs.append({"cr_id": r.get("cr_id"), "status": r.get("status"), "mode": r.get("mode"),
                                    "verdict": (r.get("final") or {}).get("verdict"),
                                    "rule_status": (r.get("rule_verdict") or {}).get("status"),
                                    "created_at": r.get("created_at")})
                    except (json.JSONDecodeError, OSError):
                        continue
            return {"slug": slug, "precheck": pre, "recent_change_reviews": crs}
        reg = load_registry(home)
        items = sorted(reg.get("targets", {}).values(), key=lambda x: str(x.get("last_seen_at") or ""), reverse=True)
        return {"count": len(items), "targets": [{k: t.get(k) for k in ("slug", "target", "last_seen_at")} for t in items[:50]]}

    if name == "start_change_verify":
        return start_verify_job(home, args.get("cr_id"), args.get("command"), args.get("approved_by"),
                                slug=args.get("slug"), timeout=int(args.get("timeout") or 180),
                                baseline_dir=args.get("baseline_dir"), baseline_ref=args.get("baseline_ref"))
    if name == "review_change_adjudicate":
        slug, _ = resolve_cr_location(home, args.get("cr_id"), args.get("slug"))
        return adjudicate_change_review(home, slug, args.get("cr_id"))
    if name == "review_change_finalize":
        slug, _ = resolve_cr_location(home, args.get("cr_id"), args.get("slug"))
        return finalize_change_review(home, slug, args.get("cr_id"), args.get("verdict"),
                                      args.get("assessment"), reviewer_arg=args.get("reviewer"))
    if name == "poll_job":
        return read_job(home, args.get("job_id"))
    raise AuditError(f"未知 MCP 工具: {name}")


def handle_message(msg, home: Path) -> dict | None:
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    method = msg.get("method")
    has_id = "id" in msg
    if not has_id or not method:
        return None  # JSON-RPC 通知一律不回包

    rid = msg.get("id")
    try:
        if method == "initialize":
            pv = (msg.get("params") or {}).get("protocolVersion")
            proto = pv if pv in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
            result = {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "ai-audit", "version": VERSION},
                "instructions": "跨工作区审计工具：precheck 秒级预检；review_change_collect 改动确定性检查；长耗时测试用 start_change_verify（须先有用户 approved_by）+ poll_job；review_change_adjudicate 纯规则裁决（未验证=BLOCKED）；review_change_finalize 落盘语义结论；所有评审结论均非修改代码的自动授权。",
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            params = msg.get("params") or {}
            name = params.get("name") or ""
            arguments = params.get("arguments") or {}
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    payload = call_tool(name, arguments, home)
                result = {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], "isError": False}
            except AuditError as exc:
                result = {"content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False)}], "isError": True}
            except Exception as exc:
                result = {"content": [{"type": "text", "text": json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)}], "isError": True}
        else:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": rid, "result": result}
    except Exception as exc:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"Internal error: {type(exc).__name__}: {exc}"}}


def serve(stdin, stdout, home: Path | None = None) -> int:
    home = (home or AI_AUDIT_HOME).resolve()
    for stream in (stdin, stdout):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    for raw_line in stdin:
        line = (raw_line or "").strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            try:
                stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
                stdout.flush()
            except BrokenPipeError:
                return 0
            continue
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items:
            try:
                resp = handle_message(item, home)
            except Exception as exc:
                rid = item.get("id") if isinstance(item, dict) else None
                resp = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"Internal error: {exc}"}}
            if resp is not None:
                try:
                    stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                    stdout.flush()
                except BrokenPipeError:
                    return 0
    return 0
