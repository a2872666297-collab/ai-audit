#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""auditkit precheck：跨工作区秒级确定性预检（0 模型 Token，只写 ai-audit 自己的档案目录，目标项目只读）。"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from .core import _active_flags, home_dir, load_json, now_iso, resolve_target, write_json
from .audit_scan import cmd_scan
from .audit_profile import cmd_flags
from .audit_graph import cmd_graph, cmd_checks
from .audit_deepchecks import cmd_deepchecks
from .bridge_common import (
    AI_AUDIT_HOME, find_import_cycles, quiet_call, register_target, resolve_workspace_target,
    ensure_target_registered, interprocess_lock, target_digest,
)


def _other_slugs_for_target(home: Path, slug: str, target: Path) -> list:
    """找出同一目标在 audits/ 下遗留的其他 slug 档案（旧归档/重复 slug），只读提示不自动改写。"""
    out = []
    audits_dir = home / "audits"
    if not audits_dir.is_dir():
        return out
    want = os.path.normcase(os.path.normpath(str(target)))
    for d in sorted(audits_dir.iterdir()):
        if not d.is_dir() or d.name == slug or d.name.startswith(".") or d.name.startswith("_"):
            continue
        pj = d / "profile.json"
        if not pj.exists():
            continue
        try:
            prof = load_json(pj)
        except Exception:
            continue
        t = prof.get("target") if isinstance(prof, dict) else None
        if not isinstance(t, str) or not t.strip():
            continue
        try:
            tt = os.path.normcase(os.path.normpath(str(resolve_target(t))))
        except Exception:
            tt = os.path.normcase(os.path.normpath(str(t)))  # 目标已不存在的旧 profile 也照常提示
        if tt == want:
            out.append(d.name)
    return out


def run_precheck(home: Path, target_arg: str | None = None, slug_arg: str | None = None) -> dict:
    target = resolve_workspace_target(target_arg)
    slug = ensure_target_registered(home, target, slug_arg, "precheck")

    with interprocess_lock(home / "audits" / ".locks" / f"{slug}.precheck.lock"):
        before_digest, _ = target_digest(target)
        scan_info = quiet_call(cmd_scan, argparse.Namespace(home=str(home), target=str(target), slug=slug, digest_only=False))[1]
        quiet_call(cmd_flags, argparse.Namespace(home=str(home), slug=slug))
        quiet_call(cmd_graph, argparse.Namespace(home=str(home), slug=slug, target=str(target)))
        rc_checks, checks_out = quiet_call(cmd_checks, argparse.Namespace(home=str(home), target=str(target), slug=slug))
        quiet_call(cmd_deepchecks, argparse.Namespace(home=str(home), slug=slug, target=str(target)))

        adir = home / "audits" / slug
        scan = load_json(adir / "scan.json") if (adir / "scan.json").exists() else {}
        profile = load_json(adir / "profile.json") if (adir / "profile.json").exists() else {}
        graph = load_json(adir / "graph.json") if (adir / "graph.json").exists() else {}
        dc = load_json(adir / "deepchecks.json") if (adir / "deepchecks.json").exists() else {}

        after_digest, _ = target_digest(target)
        unchanged = before_digest == after_digest and scan.get("digest") == after_digest

        mods = dc.get("modules") or {}
        cc = (dc.get("complexity_cost") or {})
        cycles = find_import_cycles(graph.get("nodes") or [], graph.get("edges") or [])
        doc_cmds = dc.get("documented_commands") or []
        di = dc.get("delivery_index") or {}
        active_flags = sorted(_active_flags(profile))
        secret_count = checks_out.get("secret_finding_count", 0) if isinstance(checks_out, dict) else 0
        json_invalid = checks_out.get("json_invalid", []) if isinstance(checks_out, dict) else []

        cues: list[str] = []
        if mods.get("god_count"):
            cues.append(f"存在 {mods['god_count']} 个上帝文件（≥800 行）")
        if mods.get("oversized_count"):
            cues.append(f"存在 {mods['oversized_count']} 个超大模块（>400 行）")
        if cycles:
            cues.append(f"发现 {len(cycles)} 组 import 循环依赖示例（如 {cycles[0][0]} → {cycles[0][1]}）")
        if secret_count:
            cues.append(f"静态扫描命中 {secret_count} 处疑似密钥模式（仅预览已脱敏，需人工确认是否假密钥/夹具）")
        if json_invalid:
            cues.append(f"{len(json_invalid)} 个 JSON 文件解析失败")
        if not ((scan.get("tests") or {}).get("count")):
            cues.append("未识别到测试文件（test 目录或 test_*.py）")
        if doc_cmds:
            cues.append(f"文档声明了 {len(doc_cmds)} 条验真/自检命令（可在用户确认后实跑验证）")
        if cc.get("cues"):
            cues.append(f"复杂度成本线索 {len(cc['cues'])} 条（模块数/门禁数/指令面/验证耗时）")
        sh = dc.get("structure_health") or {}
        mech = sh.get("mechanical_split") or {}
        dup = sh.get("duplicate_code") or {}
        dead = sh.get("dead_code_candidates") or {}
        lg = sh.get("line_count_gate_clues") or {}
        if mech.get("group_count"):
            cues.append(f"结构线索: 发现 {mech['group_count']} 组 *.part-NN 机械拆分文件（{mech.get('file_count')} 个文件/{mech.get('lines_total')} 行）")
        if dup.get("group_count"):
            cues.append(f"结构线索: 发现 {dup['group_count']} 组 ≥{dup.get('window_lines', 12)} 行重复代码块（启发式，需反证）")
        if dead.get("candidate_count"):
            cues.append(f"结构线索: {dead['candidate_count']} 个顶层定义疑似零引用（启发式，需反证）")
        if lg.get("hit_count"):
            cues.append(f"结构线索: 发现 {lg['hit_count']} 处行数上限常量/比较（勿把行数当唯一复杂度代理）")
        other_slugs = _other_slugs_for_target(home, slug, target)
        if other_slugs:
            cues.append(f"同一目标还存在其他历史 slug 档案: {', '.join(other_slugs[:5])}（可能为旧档案，请沿用当前 slug 且勿混用旧结论）")

        summary = {
            "schema": "precheck/v1",
            "generated_at": now_iso(),
            "slug": slug, "target": str(target), "home": str(home),
            "tool_home": str(AI_AUDIT_HOME),
            "read_only_target_unchanged": unchanged,
            "files_total": scan.get("files_total"),
            "digest": after_digest,
            "type": profile.get("type"), "risk_level": profile.get("risk_level"),
            "suggested_template": profile.get("suggested_template"),
            "active_flags": active_flags,
            "tests": {"count": (scan.get("tests") or {}).get("count")},
            "modules": {
                "code_files": mods.get("code_files"), "total_lines": mods.get("total_lines"),
                "max_lines": mods.get("max_lines"), "god_count": mods.get("god_count"),
                "oversized_count": mods.get("oversized_count"), "high_fanout_count": mods.get("high_fanout_count"),
            },
            "cycle_samples": cycles[:5], "cycle_sample_count": len(cycles),
            "checks": {
                "json_checked": checks_out.get("json_checked") if isinstance(checks_out, dict) else None,
                "json_invalid_count": len(json_invalid), "json_invalid_samples": json_invalid[:5],
                "secret_finding_count": secret_count, "rc": rc_checks,
            },
            "delivery_index_found": bool(di.get("index_found")),
            "complexity_cues": cc.get("cues") or [],
            "structure_health": {
                "mechanical_split": {"group_count": mech.get("group_count", 0), "file_count": mech.get("file_count", 0), "lines_total": mech.get("lines_total", 0)},
                "duplicate_code_groups": dup.get("group_count", 0),
                "dead_code_candidate_count": dead.get("candidate_count", 0),
                "line_count_gate_clue_count": lg.get("hit_count", 0),
            },
            "other_slugs_for_target": other_slugs,
            "documented_verify_commands": [c.get("command") for c in doc_cmds[:5]],
            "cues": cues,
            "note": "本预检只做确定性静态检查，不直接给 A/B/C/S 分数；完整评分需按 AGENTS.md 流程取证评级并经 score/validate",
            "next": {
                "review_change_cmd": f"python \"{AI_AUDIT_HOME / 'tools' / 'ai_bridge.py'}\" review-change collect --target \"{target}\"",
                "full_audit_ref": f"{AI_AUDIT_HOME / 'AGENTS.md'}",
            },
        }
        write_json(adir / "precheck.json", summary)
        register_target(home, slug, target, "precheck")
    return summary


def cmd_precheck(args) -> int:
    import json
    home = home_dir(args)
    summary = run_precheck(home, args.target, args.slug)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["read_only_target_unchanged"] else 1
