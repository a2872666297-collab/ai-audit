#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分层视图：业务负责人摘要与技术负责人视图。"""

from __future__ import annotations

import ast
import json
import re

from decimal import Decimal
from pathlib import Path
from .core import (
    AuditError, _active_flags, _canonical_hash, _instrument_hashes, audit_dir, d, find_secret_matches,
    home_dir, load_json, now_iso, read_text, round1, sha256_text, slug_ok_or_raise, write_json,
)

def _fs(v):
    return "未评估" if v is None else f"{float(v):.1f}"


def cmd_report_views(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    profile = load_json(adir / "profile.json") if (adir / "profile.json").exists() else {}
    scores = load_json(adir / "scores.json")
    findings_doc = load_json(adir / "findings.json") if (adir / "findings.json").exists() else {}
    self_review = load_json(adir / "self-review.json") if (adir / "self-review.json").exists() else {}
    verification = load_json(adir / "verification-report.json") if (adir / "verification-report.json").exists() else None
    s = scores.get("scores") or {}
    verdict = scores.get("verdict") or {}
    comp = scores.get("completeness") or {}
    alerts = scores.get("alerts") or []
    flist = findings_doc.get("findings") or []
    open_high = [f for f in flist if f.get("status", "open") == "open" and f.get("priority") in {"P0", "P1"}]
    views_dir = adir / "views"
    views_dir.mkdir(parents=True, exist_ok=True)
    now = now_iso()

    ex = []
    ex.append(f"# 业务负责人摘要：{profile.get('business_goal') or slug}")
    ex.append("")
    ex.append(f"> 生成时间：{now} ｜ 完整技术报告见 ../report.md ｜ 技术负责人视图见 tech-lead.md")
    ex.append("")
    ex.append("## 一句话结论")
    ex.append("")
    ex.append(f"- 结论：{verdict.get('label') or '未评估'}")
    ex.append(f"- 完整度：{comp.get('status')}（阈值覆盖率 {comp.get('threshold')}；未检查项：{len((scores.get('unverified') or {}).get('dimension_items') or [])} 个检查项 / {len((scores.get('unverified') or {}).get('output_criteria') or [])} 个产出准则）")
    ex.append(f"- 工程化成熟度 A：{_fs((s.get('A') or {}).get('value'))} / 100")
    ex.append(f"- 产出符合度 B：{_fs((s.get('B') or {}).get('value'))} / 100")
    ex.append(f"- 工程适配度 C：{_fs((s.get('C') or {}).get('value'))} / 100")
    ex.append(f"- 综合分 S：{_fs((s.get('S') or {}).get('value'))} / 100（原始等级 {verdict.get('raw_grade') or '未评估'}，有效等级 {verdict.get('effective_grade') or '未评估'}）")
    ex.append("")
    ex.append("## 需要您关注的风险（开放 P0 / P1）")
    ex.append("")
    if open_high:
        for f in open_high:
            ex.append(f"- **[{f.get('priority')}] {f.get('title')}**：{f.get('business_impact') or f.get('description')}")
            if f.get("recommendation"):
                ex.append(f"  - 建议：{f.get('recommendation')}")
    else:
        ex.append("- 当前没有开放的 P0/P1 发现。")
    if alerts:
        ex.append("")
        ex.append("## 评分警示")
        ex.append("")
        for a in alerts:
            ex.append(f"- {a.get('message')}")
    ex.append("")
    ex.append("## 可以保持不变的部分")
    ex.append("")
    prop = scores.get("proportionality") or {}
    counted = sum(1 for k in ("oe", "ug") for x in (prop.get(k) or {}).get("items", []) if x.get("counted"))
    if counted == 0:
        ex.append("- 未记录过度工程化或欠工程化扣分：不建议为提升分数而新增技术组件，维持现有简单实现。")
    else:
        ex.append(f"- 已记录 {counted} 项适配性扣分，具体“保持不变清单”见完整报告第 15 项。")
    ex.append("")
    ex.append("## 尚未验证的范围")
    ex.append("")
    unv = scores.get("unverified") or {}
    ex.append(f"- 未检查工程项 {len(unv.get('dimension_items') or [])} 个、未检查产出准则 {len(unv.get('output_criteria') or [])} 个；细节见完整报告第 8、17 项。")
    (views_dir / "executive-summary.md").write_text("\n".join(ex) + "\n", encoding="utf-8")

    tech = []
    tech.append(f"# 技术负责人视图：{slug}")
    tech.append("")
    tech.append(f"> 生成时间：{now} ｜ 完整报告见 ../report.md ｜ 机器可读结果见 ../scores.json、../self-review.json")
    tech.append("")
    tech.append(f"- rubric 版本：{scores.get('rubric_version')} ｜ 模型通道：见 report.md 头部 ｜ 结论：{verdict.get('code')}（{verdict.get('label')}）")
    tech.append("")
    tech.append("## 三分数与综合分")
    tech.append("")
    tech.append("| 指标 | 分值 | 覆盖率 | 可信度 | 未检查/适用 | 状态 |")
    tech.append("|---|---:|---:|---|---|---|")
    for k, label in (("A", "工程化成熟度"), ("B", "产出符合度"), ("C", "工程适配度"), ("S", "综合分")):
        v = s.get(k) or {}
        cov = v.get("coverage")
        cov_s = "—" if cov is None else f"{float(cov):.1%}"
        if k == "B" and v.get("sample_coverage") is not None:
            cov_s = f"{cov_s}（样本 {float(v.get('sample_coverage')):.0%}）"
        un = ""
        if k == "A":
            un = f"{v.get('unchecked_items', 0)}/{v.get('total_applicable_items', 0)}"
        elif k == "B":
            un = f"{v.get('unchecked_criteria', 0)}/{v.get('total_applicable_criteria', 0)}"
        tech.append(f"| {label} {k} | {_fs(v.get('value'))} | {cov_s} | {v.get('confidence') or '—'} | {un or '—'} | {v.get('status')} |")
    tech.append("")
    tech.append(f"- 原始等级 {verdict.get('raw_grade')} → 有效等级 {verdict.get('effective_grade')}；封顶项：{verdict.get('caps') or '无'}")
    tech.append("")
    tech.append("## 维度得分")
    tech.append("")
    tech.append("| 维度 | 分数 | 覆盖率 | 可信度 | 状态 |")
    tech.append("|---|---:|---:|---|---|")
    for did, dv in (scores.get("dimensions") or {}).items():
        cov = dv.get("coverage")
        tech.append(f"| {dv.get('name', did)} | {_fs(dv.get('score'))} | {'—' if cov is None else f'{float(cov):.1%}'} | {dv.get('confidence') or '—'} | {dv.get('status')} |")
    tech.append("")
    tech.append("## 产出验收准则")
    tech.append("")
    tech.append("| 准则 | 等级 | 状态 | 权重 |")
    tech.append("|---|---:|---|---:|")
    for c in (scores.get("output") or {}).get("criteria") or []:
        lv = f"L{c['level']}" if c.get("level") is not None else "—"
        tech.append(f"| {c.get('name', c.get('id'))} | {lv} | {c.get('state')} | {c.get('weight')} |")
    tech.append("")
    tech.append("## 证据、完整性与适配性")
    tech.append("")
    ev = self_review.get("evidence") or {}
    tech.append(f"- 证据总数 {ev.get('total', 0)}；分级 {ev.get('tier_counts')}；低可信度 {ev.get('low_confidence', 0)} 条")
    tech.append(f"- 适配性审查：{(self_review.get('proportionality') or {})}")
    tech.append(f"- 完整度原因：{comp.get('reasons') or '无'}")
    tech.append(f"- 发现：{scores.get('findings_summary')}")
    tech.append("")
    tech.append("## 修改与验证状态")
    tech.append("")
    if verification:
        tech.append(f"- 最近验证：label={verification.get('run', {}).get('label')} ｜ passed={verification.get('run', {}).get('passed')} ｜ verified={verification.get('verified')} ｜ exit_ok={verification.get('exit_ok')} ｜ 对照={verification.get('compared_to')}")
        tech.append(f"- 仪器变化：{verification.get('instrument_changes') or '无'} ｜ 命令确认：{verification.get('command_approval')}")
    else:
        tech.append("- 尚未执行 V3 verify 修改前后验证。")
    tech.append("")
    tech.append("## 结构与未验证清单")
    tech.append("")
    tech.append(f"- 自审表：{self_review.get('item_states')}；产出准则：{self_review.get('criteria_states')}")
    tech.append(f"- 未检查工程项：{(self_review.get('unverified') or {}).get('dimension_items') or '无'}")
    tech.append(f"- 未检查产出准则：{(self_review.get('unverified') or {}).get('output_criteria') or '无'}")
    (views_dir / "tech-lead.md").write_text("\n".join(tech) + "\n", encoding="utf-8")
    print(json.dumps({"slug": slug, "views": [str(views_dir / "executive-summary.md"), str(views_dir / "tech-lead.md")]}, ensure_ascii=False, indent=2))
    return 0
