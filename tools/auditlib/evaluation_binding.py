#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B 类产出符合度的不可手改绑定：scoring.output.criteria 必须等于 evaluate 复算结果。

漏洞背景（2026-12-24 实测）：evaluate --apply 只把 suggested_level 抄进 scoring.json 一次；
旧版 score/validate 只重算加权公式，不核对 B 等级与 audit-results 的一致性。宿主因此可以
在样本全 fail 后只手把 B 准则的 level 改回 3 再跑 score，validate 仍全绿。

本模块用 evaluate 写盘的原始结果快照 + 冻结样本集 + 验收准则重新聚合，逐项锁定
state / level / sample_coverage / evidence；任何手改都会在 score 与 validate 被拒绝。
"""

from __future__ import annotations

import json
from pathlib import Path

from .core import AuditError, load_json
from .evaluation import _aggregate_evaluation, _results_canonical_hash
from .freeze_integrity import freeze_integrity_issues


def _load_evidence_map(adir: Path) -> dict[str, dict]:
    """宽松读取 evidence.jsonl，供 B 级 override 的证据门槛核对（存在性/等级/可信度）。"""
    out: dict[str, dict] = {}
    p = adir / "evidence.jsonl"
    if not p.exists():
        return out
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict) and item.get("id"):
            out[str(item["id"])] = item
    return out


def _candidate_names(adir: Path, meta: dict, evaluation: dict | None) -> list[str]:
    names: list[str] = []
    for hint in ((evaluation or {}).get("results_file"), (meta or {}).get("results_file"), "evaluation-results.json"):
        if isinstance(hint, str) and hint and hint not in names:
            names.append(hint)
    for p in sorted(adir.glob("*.json")):
        if p.name not in names:
            names.append(p.name)
    return names


def _locate_results_doc(adir: Path, results_hash: str, meta: dict,
                        evaluation: dict | None) -> tuple[object | None, str | None]:
    """按 results_hash 在审计档案内定位原始结果快照（不信任外部路径）。"""
    for name in _candidate_names(adir, meta, evaluation):
        p = adir / name
        try:
            if not p.is_file() or p.stat().st_size > 20_000_000:
                continue
            doc = load_json(p)
        except (OSError, AuditError):
            continue
        if _results_canonical_hash(doc) == results_hash:
            return doc, name
    return None, None


def _criteria_map(out: dict) -> dict[str, dict]:
    crits = out.get("criteria")
    if isinstance(crits, dict):
        return {str(k): v for k, v in crits.items() if isinstance(v, dict)}
    return {str(c.get("id")): c for c in (crits or []) if isinstance(c, dict) and c.get("id")}


def validate_evaluation_binding(home: Path, adir: Path, scoring: dict, acceptance: dict,
                                evaluation: dict | None = None) -> tuple[list[str], list[str]]:
    """核对 B 类等级与 evaluate 原始结果一致。返回 (errors, warnings)。"""
    errors: list[str] = []
    warnings: list[str] = []
    out = scoring.get("output") or {}
    crits = _criteria_map(out)
    has_scored = False
    for c in crits.values():
        state = c.get("state")
        if state is None:
            state = "scored" if c.get("level") is not None else "not_checked"
        if state == "scored" or c.get("level") is not None:
            has_scored = True
            break

    ev_path = adir / "evaluation.json"
    if evaluation is None and ev_path.exists():
        try:
            evaluation = load_json(ev_path)
        except AuditError as exc:
            errors.append(f"evaluation.json 无法解析: {exc}")
            evaluation = {}
    meta = out.get("evalset") if isinstance(out.get("evalset"), dict) else None

    if not meta:
        fi_e0, fi_w0 = freeze_integrity_issues(acceptance, None, "")
        errors.extend(fi_e0)
        warnings.extend(fi_w0)
        if has_scored or evaluation:
            errors.append(
                "B 类产出符合度缺少 evaluate 绑定：scoring.output.evalset 缺失，已评 B 准则等级不得手填。"
                "请运行 auditkit evaluate --slug <slug> --evalset <name> --results <file> --apply 重新生成。"
            )
        return errors, warnings

    # 1) 绑定元数据与冻结标准/样本集一致
    name = str(meta.get("name") or "")
    if not name:
        errors.append("scoring.output.evalset.name 缺失")
    evalset_path = adir / "evalsets" / f"{name}.json"
    evalset = None
    if name:
        try:
            evalset = load_json(evalset_path)
        except AuditError as exc:
            errors.append(f"无法读取 evaluate 绑定的固定样本集 evalsets/{name}.json: {exc}")
    if isinstance(evalset, dict):
        if evalset.get("samples_hash") != meta.get("samples_hash"):
            errors.append(
                f"scoring.output.evalset.samples_hash={meta.get('samples_hash')} 与固定样本集 "
                f"evalsets/{name}.json 的 samples_hash={evalset.get('samples_hash')} 不一致"
            )
    fi_e1, fi_w1 = freeze_integrity_issues(acceptance, evalset, name)
    errors.extend(fi_e1)
    warnings.extend(fi_w1)
    if not meta.get("results_hash"):
        errors.append("scoring.output.evalset.results_hash 缺失，无法核对 B 等级来源")
        return errors, warnings

    # 2) 按哈希定位原始评测结果（evaluate 写盘的 evaluation-results.json，兼容旧档案的 audit-results.json）
    doc, found_name = _locate_results_doc(adir, str(meta["results_hash"]), meta, evaluation)
    if doc is None:
        errors.append(
            f"找不到与 scoring.output.evalset.results_hash={meta['results_hash']} 匹配的原始评测结果快照；"
            "请重新运行 auditkit evaluate --apply（B 等级只能由原始样本 verdict 复算）"
        )
        return errors, warnings

    # 3) 用与 evaluate 完全相同的纯函数复算
    if isinstance(evalset, dict) and isinstance(acceptance, dict):
        try:
            agg_doc = _aggregate_evaluation(acceptance, evalset, doc)
        except AuditError as exc:
            errors.append(f"B 类原始评测结果无法复算: {exc}")
            return errors, warnings
    else:
        return errors, warnings

    expected_crits = agg_doc["criteria"]
    acc_ids = [str(c.get("id")) for c in (acceptance.get("criteria") or []) if isinstance(c, dict)]
    ev_map = _load_evidence_map(adir)
    # v1.12 evaluate 新写的绑定强制“证据集合相等”（evaluate --apply 已改为只写评测结果证据）。
    # 旧档案（无 results_file 字段）允许 scoring 里已有的人工补充证据，只查原始证据不缺失，保持向后兼容。
    strict_evidence = ("results_file" in meta) or (
        isinstance(evaluation, dict) and "results_file" in evaluation
    )
    for cid in acc_ids:
        exp = expected_crits.get(cid)
        got = crits.get(cid)
        if exp is None:
            continue
        if got is None:
            errors.append(f"scoring.output.criteria 缺少冻结验收准则 {cid}")
            continue
        g_state = got.get("state")
        if g_state is None:
            g_state = "scored" if got.get("level") is not None else "not_checked"
        got_ev = {str(x) for x in (got.get("evidence") or [])}
        g_level = got.get("level")
        exp_state = exp.get("state")
        exp_level = exp.get("suggested_level")
        expected_ev = set(exp.get("evidence") or [])
        ov = got.get("level_override")
        override_ok = False
        override_ev: set[str] = set()
        if ov is not None:
            before = len(errors)
            if not isinstance(ov, dict):
                errors.append(f"B 准则 {cid} 的 level_override 必须是对象（含 level/reason/evidence）")
            else:
                o_level = ov.get("level")
                if o_level not in {1, 4}:
                    errors.append(f"B 准则 {cid} 的 level_override.level 只能是 1（仅有草稿）或 4（真实使用/业务效果），不能是 {o_level!r}")
                if o_level != g_level:
                    errors.append(f"B 准则 {cid} 的 level_override.level={o_level} 与 level={g_level} 不一致")
                if not (isinstance(ov.get("reason"), str) and ov.get("reason").strip()):
                    errors.append(f"B 准则 {cid} 的 level_override.reason 必须为非空字符串（说明为什么能超过 evaluate 建议等级）")
                oev = ov.get("evidence")
                if not isinstance(oev, list) or not oev or not all(isinstance(x, str) and x.strip() for x in oev):
                    errors.append(f"B 准则 {cid} 的 level_override.evidence 必须是非空证据 ID 字符串数组")
                    oev = []
                for eid in oev:
                    override_ev.add(eid)
                    if eid not in got_ev:
                        errors.append(f"B 准则 {cid} 的 level_override 证据 {eid} 未列入该准则 evidence，validate 不会计入")
                    e = ev_map.get(eid)
                    if not isinstance(e, dict):
                        errors.append(f"B 准则 {cid} 的 level_override 引用了不存在的证据 ID {eid}")
                        continue
                    t = e.get("tier")
                    if o_level == 4 and (not isinstance(t, int) or isinstance(t, bool) or t < 4 or e.get("confidence") == "low"):
                        errors.append(f"B 准则 {cid} 提升到 L4 需要 E4 且非 low 可信度的真实使用/效果证据；{eid} 不满足 (tier={t})")
                if o_level == 4 and exp_level != 3:
                    errors.append(
                        f"B 准则 {cid} 只有 evaluate 建议 L3（全部冻结样本 pass）时才允许用 level_override 提升到 L4；"
                        f"当前 suggested_level={exp_level}"
                    )
                if o_level == 1 and exp_level not in {0, None}:
                    errors.append(
                        f"B 准则 {cid} 的 L1 override 只适用于 evaluate 建议 L0 或未检查（仅草稿/无实际交付物）的情形；"
                        f"当前 suggested_level={exp_level}"
                    )
            if len(errors) == before:
                override_ok = True

        # 旧档案兼容：v1.12 之前没有 level_override，但 B L4/L1 是旧版合法口径。
        # 没带 results_file 的旧绑定容忍这种手填，但必须真正有对应等级证据：
        #   L4 需 evaluate 建议 L3（全样本 pass）且有 tier=4 非 low 的证据；
        #   L1 仅限建议 L0/未检查（仅草稿）。
        legacy_l41 = False
        if (ov is None and not strict_evidence and g_level != exp_level and g_level in {1, 4}):
            def _has_tier(ids, need: int) -> bool:
                for eid in ids:
                    e = ev_map.get(eid)
                    if not isinstance(e, dict):
                        continue
                    t = e.get("tier")
                    if isinstance(t, int) and not isinstance(t, bool) and t >= need and e.get("confidence") != "low":
                        return True
                return False

            # 旧档案兼容也不信任 scoring 里新追加的证据：必须是 evaluate 原始
            # 结果集自带的 E4（L4）或至少一条有效证据（L1）。
            if g_level == 4 and exp_level == 3 and _has_tier(expected_ev, 4):
                legacy_l41 = True
                warnings.append(f"B 准则 {cid} 为旧档案：按旧口径接受 L4（有 E4 证据）；建议补 level_override.reason/evidence 以便显式留痕")
            elif g_level == 1 and exp_level in {0, None} and _has_tier(expected_ev, 0):
                legacy_l41 = True
                warnings.append(f"B 准则 {cid} 为旧档案：按旧口径接受 L1（仅草稿）；建议补 level_override.reason/evidence")

        state_ok = g_state == exp_state
        if (not state_ok and (override_ok or legacy_l41) and g_level == 1 and g_state == "scored"
                and exp_state == "not_checked"):
            state_ok = True  # 仅草稿可标 L1（从 not_checked 改为 scored 只此一途）
        if not state_ok:
            errors.append(
                f"B 准则 {cid} 的 state={g_state} 与 evaluate 原始结果复算值 {exp_state} 不一致（禁止手改 B 状态）"
            )
        if g_level != exp_level and not (override_ok and g_level == ov.get("level")) and not legacy_l41:
            errors.append(
                f"B 准则 {cid} 的 level={g_level} 与 evaluate 原始结果复算的 suggested_level="
                f"{exp_level} 不一致（禁止手改 B 等级；只有带 reason+合格证据的 L1/L4 level_override 例外，"
                "或重新运行 evaluate --apply 修正样本验收结果）"
            )
        missing_ev = [e for e in (exp.get("evidence") or []) if e not in got_ev]
        if missing_ev:
            errors.append(f"B 准则 {cid} 缺少 evaluate 原始结果产出的证据 ID: {', '.join(missing_ev[:5])}")
        if strict_evidence:
            allowed_ev = expected_ev | override_ev
            extra_ev = sorted(got_ev - allowed_ev)
            if extra_ev:
                errors.append(
                    f"B 准则 {cid} 的 evidence 含 evaluate 原始结果与 level_override 之外的证据 ID: "
                    f"{', '.join(extra_ev[:5])}（禁止单侧追加更强证据绕过 B 证据等级门槛）"
                )
        # 关键安全上限：B 等级所需的证据等级/可信度必须由 evaluate 原始证据（或合法 override
        # 证据）自身满足——不能靠 scoring 里额外追加的 E3 去“补门槛”。即使 strict_evidence
        # 使用的 results_file 字段被删除、退化成旧档案超集兼容，这条仍兜底。
        grade_ev = expected_ev | override_ev
        if isinstance(g_level, int) and g_level >= 1:
            from .scoring_base import REQUIRED_TIER
            need_tier = REQUIRED_TIER.get(g_level, 4)
            ok_tier = False
            for eid in grade_ev:
                e = ev_map.get(eid)
                if not isinstance(e, dict):
                    continue
                t = e.get("tier")
                if isinstance(t, int) and not isinstance(t, bool) and t >= need_tier and (g_level < 2 or e.get("confidence") != "low"):
                    ok_tier = True
                    break
            if not ok_tier:
                errors.append(
                    f"B 准则 {cid} 的 evaluate 原始证据不足以支撑 L{g_level}（需 E{need_tier}+ 且非 low）；"
                    "在 scoring.json 单侧追加证据不能替代原始评测证据"
                )

    sc_cov = out.get("sample_coverage")
    try:
        cov_ok = sc_cov is not None and abs(float(sc_cov) - float(agg_doc["sample_coverage"])) <= 1e-6
    except (TypeError, ValueError):
        cov_ok = False
    if not cov_ok:
        errors.append(
            f"scoring.output.sample_coverage={sc_cov} 与 evaluate 原始结果复算的样本覆盖率 {agg_doc['sample_coverage']} 不一致"
        )
    # 业务边界样本覆盖绑定：复算值只认冻结 acceptance.json + evalsets/<name>.json，手改 scoring.json 无效
    exp_bc = agg_doc.get("boundary_coverage") or {"required": [], "missing": []}
    got_bc = out.get("boundary_coverage")
    if exp_bc.get("required"):
        if got_bc != exp_bc:
            errors.append(
                "scoring.output.boundary_coverage 与冻结边界要求及固定样本集复算值不一致（禁止手改或删除绕过，请重新运行 evaluate --apply）"
            )
    elif got_bc is not None:
        errors.append("scoring.output.boundary_coverage 非空但冻结验收未声明 boundary_requirements（请重新运行 evaluate --apply 同步）")
    if agg_doc["stale_samples"]:
        errors.append(
            "evaluate 之后冻结样本内容已变化（sha256 不再新鲜）: " + ", ".join(agg_doc["stale_samples"][:5]) +
            "；请对当前样本重新运行 auditkit evaluate --apply，不得沿用旧等级"
        )

    # 4) evaluation.json 自身也必须与同一份原始结果复算一致（防止把聚合结果也手改）
    if isinstance(evaluation, dict) and evaluation:
        if evaluation.get("results_hash") == meta.get("results_hash"):
            for key, exp_val in (("evalset_hash", meta.get("samples_hash")),
                                 ("acceptance_hash", acceptance.get("frozen_hash")),
                                 ("samples", agg_doc["samples"]),
                                 ("sample_coverage", agg_doc["sample_coverage"]),
                                 ("stale_samples", agg_doc["stale_samples"])):
                if evaluation.get(key) != exp_val:
                    errors.append(f"evaluation.json 的 {key}={evaluation.get(key)!r} 与复算值 {exp_val!r} 不一致")
            if exp_bc.get("required") and evaluation.get("boundary_coverage") != exp_bc:
                errors.append("evaluation.json 的 boundary_coverage 与冻结边界要求及固定样本集复算值不一致")
            ecrit = evaluation.get("criteria") or {}
            for cid in acc_ids:
                exp = expected_crits[cid]
                got = ecrit.get(cid) if isinstance(ecrit, dict) else None
                if not isinstance(got, dict):
                    errors.append(f"evaluation.json 缺少准则 {cid} 的汇总")
                    continue
                for fld in ("state", "suggested_level", "counts", "known", "avg",
                            "sample_coverage", "full_coverage", "evidence"):
                    if got.get(fld) != exp.get(fld):
                        errors.append(
                            f"evaluation.json 中准则 {cid} 的 {fld}={got.get(fld)!r} 与原始评测结果复算值 {exp.get(fld)!r} 不一致"
                        )
            if evaluation.get("evaluated_at") != meta.get("evaluated_at"):
                errors.append("evaluation.json 的 evaluated_at 与 scoring.output.evalset.evaluated_at 不一致")
        elif evaluation.get("evalset") == name:
            warnings.append("evaluation.json 是比 scoring 绑定更新的预览（results_hash 不同）；如需采用请运行 evaluate --apply 并重新 score")
    return errors, warnings
