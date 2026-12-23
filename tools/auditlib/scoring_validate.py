#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评分校验辅助：报告结构、scoring 结构与 C 分审查校验。"""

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
from .scoring_base import C_EVIDENCE_SUPPORT_TAGS, LEVEL_SCORE, OE_CATEGORIES, REQUIRED_TIER, _c_evidence_problem, _c_evidence_supports, _five_questions_valid  # noqa: F401

REPORT_TITLES = [
    "项目名称、类型和目标", "实际项目结构与架构概览", "工程化成熟度百分比", "产出符合度百分比",
    "工程适配度百分比", "综合评分与计算依据", "各评分项的具体证据", "证据可信度与未验证范围",
    "当前做得好的地方", "真实存在的问题", "问题对业务的影响", "优化优先级",
    "最小必要优化方案", "优化成本、Token 成本和风险", "可以保持不变的部分", "本次涉及的新术语及其解释",
    "尚未解决的问题", "下一阶段验收标准",
]


def _load_evidence(path: Path, errors: list, warnings: list) -> dict:
    ev = {}
    if not path.exists():
        errors.append("缺少 evidence.jsonl")
        return ev
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"evidence.jsonl 第 {i} 行 JSON 解析失败: {exc}")
            continue
        eid = item.get("id")
        if not eid:
            errors.append(f"evidence.jsonl 第 {i} 行缺少 id")
            continue
        if eid in ev:
            errors.append(f"证据 id 重复: {eid}")
        tier = item.get("tier")
        if isinstance(tier, bool) or not isinstance(tier, int) or tier not in {0, 1, 2, 3, 4}:
            errors.append(f"证据 {eid} 的 tier 必须是 0-4 整数")
        conf = item.get("confidence")
        if conf not in {"high", "medium", "low"}:
            errors.append(f"证据 {eid} 的 confidence 必须是 high / medium / low")
        for req in ("claim", "kind", "locator", "status"):
            if not item.get(req):
                warnings.append(f"证据 {eid} 建议补充字段 {req}")
        ev[eid] = item
    return ev


def _iter_scoring_items(scoring: dict, rubric: dict):
    dims_in = scoring.get("dimensions") or {}
    for dim in rubric["dimensions"]:
        spec = dims_in.get(dim["id"]) or {}
        for it in spec.get("items") or []:
            yield "dimension", dim["id"], it
    out = scoring.get("output") or {}
    for c in out.get("criteria") or []:
        yield "criterion", "output", c


def _check_evidence_links(kind: str, owner: str, item: dict, ev: dict, errors: list, warnings: list):
    iid = item.get("id", "?")
    state = item.get("state")
    level = item.get("level")
    if state is None:
        state = "scored" if level is not None else "not_checked"
    if state != "scored":
        if level is not None:
            errors.append(f"{iid}: 状态为 {state} 时不得设置 level")
        return
    if isinstance(level, bool) or not isinstance(level, int) or level not in LEVEL_SCORE:
        errors.append(f"{iid}: scored 状态必须有 0-4 整数 level")
        return
    refs = item.get("evidence") or []
    if not refs:
        errors.append(f"{iid}: 已评项必须关联至少 1 条证据 ID")
        return
    cited = []
    for ref in refs:
        if ref not in ev:
            errors.append(f"{iid}: 引用了不存在的证据 ID {ref}")
        else:
            cited.append(ev[ref])
    if not cited:
        return
    need_tier = REQUIRED_TIER[level]
    if level >= 1:
        ok = False
        for e in cited:
            t = e.get("tier")
            c = e.get("confidence")
            if isinstance(t, int) and t >= need_tier and (level < 2 or c != "low"):
                ok = True
                break
        if not ok:
            extra = "且可信度不为 low" if level >= 2 else ""
            errors.append(f"{iid}: 等级 L{level} 需要至少一条 E{need_tier}+ {extra}的证据支撑")
    if level == 0:
        if not any(e.get("status") == "confirmed_absent" or e.get("kind") in {"defect", "search_record"} for e in cited):
            warnings.append(f"{iid}: L0 建议引用 confirmed_absent 搜索记录或 defect 类证据")


def _validate_structure(scoring: dict, rubric: dict, acceptance: dict, profile: dict, errors: list) -> None:
    """强制校验 scoring 与 rubric / 冻结验收标准一致，防止删减或改写检查项、准则与权重影响得分。"""
    if scoring.get("rubric_version") != rubric.get("version"):
        errors.append(f"scoring.rubric_version={scoring.get('rubric_version')} 与 rubric 当前版本 {rubric.get('version')} 不一致")
    dims_in = scoring.get("dimensions") or {}
    rubric_dim_ids = {dv["id"] for dv in rubric["dimensions"]}
    for extra_dim in sorted(set(dims_in) - rubric_dim_ids):
        errors.append(f"scoring.json 包含 rubric 中不存在的维度: {extra_dim}")
    active = _active_flags(profile or {})
    for dim in rubric["dimensions"]:
        did = dim["id"]
        spec = dims_in.get(did)
        if spec is None:
            errors.append(f"scoring.json 缺少维度: {did}")
            continue
        items_in = spec.get("items") or []
        by_id = {}
        for it in items_in:
            iid = it.get("id")
            if not iid:
                errors.append(f"维度 {did} 存在缺少 id 的检查项")
                continue
            if iid in by_id:
                errors.append(f"维度 {did} 检查项 id 重复: {iid}")
            by_id[iid] = it
        expected = {}
        all_rubric = {}
        for it in dim["items"]:
            all_rubric[it["id"]] = it
            trig = it.get("trigger") or []
            if (not trig) or any(t in active for t in trig):
                expected[it["id"]] = it
        for iid in by_id:
            if iid not in all_rubric:
                errors.append(f"检查项 {did}/{iid} 不在 rubric v{rubric.get('version')} 中（禁止添加 rubric 之外的检查项）")
            elif iid not in expected:
                errors.append(f"检查项 {did}/{iid} 未被当前项目 flags 触发，不应计入评分")
        for iid, rit in expected.items():
            got = by_id.get(iid)
            if got is None:
                errors.append(f"缺少 rubric 要求的检查项: {did}/{iid}（禁止删减检查项影响得分）")
                continue
            w = got.get("weight")
            if isinstance(w, bool) or not isinstance(w, (int, float)) or abs(float(w) - float(rit["weight"])) > 1e-9:
                errors.append(f"检查项 {did}/{iid} 的权重被修改: {w}，rubric 为 {rit['weight']}")
    out = scoring.get("output") or {}
    if out.get("acceptance_hash") != acceptance.get("frozen_hash"):
        errors.append("scoring.output.acceptance_hash 与冻结验收标准 acceptance.json 不一致（请重新运行 checklist 或恢复原验收标准）")
    if out.get("template") != acceptance.get("template"):
        errors.append(f"scoring.output.template={out.get('template')} 与冻结验收模板 {acceptance.get('template')} 不一致")
    crits_in = out.get("criteria") or []
    c_by = {}
    for c in crits_in:
        cid = c.get("id")
        if not cid:
            errors.append("scoring.output.criteria 存在缺少 id 的准则")
            continue
        if cid in c_by:
            errors.append(f"验收准则 id 重复: {cid}")
        c_by[cid] = c
    acc_ids = set()
    for ac in acceptance.get("criteria") or []:
        cid = ac["id"]
        acc_ids.add(cid)
        got = c_by.get(cid)
        if got is None:
            errors.append(f"缺少冻结验收标准中的准则: {cid}（禁止删减准则影响 B 分）")
            continue
        w = got.get("weight")
        if isinstance(w, bool) or not isinstance(w, (int, float)) or abs(float(w) - float(ac["weight"])) > 1e-6:
            errors.append(f"验收准则 {cid} 的权重被修改: {w}，冻结标准为 {ac['weight']}")
    for cid in c_by:
        if cid not in acc_ids:
            errors.append(f"scoring.output.criteria 包含冻结验收标准之外的准则: {cid}")


def _validate_proportionality_section(scoring: dict, ev: dict, errors: list, warnings: list) -> None:
    prop = scoring.get("proportionality") or {}
    if not isinstance(prop, dict):
        errors.append("proportionality 必须是对象")
        return
    review = prop.get("review") if isinstance(prop.get("review"), dict) else {}
    if not review:
        errors.append("scoring.proportionality.review 缺失：C 分必须完成适配性审查才能计分")
    else:
        missing = [f for f in ("overengineering_checked", "underengineering_checked", "five_questions_completed") if review.get(f) is not True]
        if missing:
            errors.append("proportionality.review 未完成必要检查: " + ", ".join(missing))
        refs = review.get("evidence") or []
        if not isinstance(refs, list) or not refs:
            errors.append("proportionality.review 必须关联至少 1 条证据 ID")
        else:
            covered = set()
            for ref in refs:
                e = ev.get(ref)
                if not isinstance(e, dict):
                    errors.append(f"proportionality.review 引用了不存在的证据 ID {ref}")
                    continue
                why = _c_evidence_problem(e, None)
                if why:
                    errors.append(f"proportionality.review 证据 {ref} 不足以支撑适配性审查结论: {why}")
                else:
                    covered |= _c_evidence_supports(e)
            for tag in C_EVIDENCE_SUPPORT_TAGS:
                if tag not in covered:
                    errors.append(f"proportionality.review 缺少已确认且 supports 包含 {tag} 的证据，不能证明适配性审查结论")
    for key, required in (("oe", "overengineering"), ("ug", "underengineering")):
        for rec in prop.get(key) or []:
            if not isinstance(rec, dict):
                errors.append(f"{key}: 适配性条目必须是对象")
                continue
            pid = rec.get("id") or key
            refs = rec.get("evidence") or []
            if not isinstance(refs, list):
                errors.append(f"{pid}: evidence 必须是数组")
                refs = []
            cat = rec.get("category")
            if cat is not None and cat not in OE_CATEGORIES:
                errors.append(f"{pid}: category={cat!r} 不在复杂度成本口径分类中（{', '.join(OE_CATEGORIES)}）")
            conf = rec.get("confidence", "medium")
            counted = conf != "low"
            missing_refs = []
            for ref in refs:
                if ref not in ev:
                    missing_refs.append(ref)
                    errors.append(f"{pid}: 引用了不存在的证据 ID {ref}")
            if counted:
                if not refs:
                    errors.append(f"{pid}: 已计入扣分必须提供证据 ID")
                if not _five_questions_valid(rec.get("five_questions")):
                    errors.append(f"{pid}: 已计入扣分必须提供完整五问记录 five_questions（problem/usage/impact_if_removed/simpler_alternative/cost）")
                if refs:
                    ok = False
                    problems = []
                    for ref in refs:
                        e = ev.get(ref)
                        if not isinstance(e, dict):
                            continue
                        why = _c_evidence_problem(e, required)
                        if why:
                            problems.append(f"{ref}: {why}")
                            errors.append(f"{pid}: 引用证据 {ref} 不能支撑适配性审查结论（需 {required}）: {why}")
                        else:
                            ok = True
                    if not ok:
                        detail = "；".join(problems) if problems else "没有可用的已确认证据"
                        errors.append(f"{pid}: 计入扣分但缺少能证明 {required} 的已确认证据: {detail}")
            elif refs and any(isinstance(ev.get(ref), dict) for ref in refs):
                # 低可信扣分不计入，但若引用证据明确无法绑定适配性结论，给出提示便于复核
                warnings.append(f"{pid}: 低可信扣分未计入 C 分，仍建议核对证据与 {required} 的关联")
