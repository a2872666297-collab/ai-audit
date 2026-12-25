#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""validate 命令：证据、结构、C 分、复核门槛、报告与密钥泄漏总校验。"""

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
from .scoring_validate import REPORT_TITLES, _check_evidence_links, _iter_scoring_items, _load_evidence, _validate_proportionality_section, _validate_structure  # noqa: F401
from .scoring_findings import _validate_findings_doc  # noqa: F401
from .scoring_engine import compute_scores  # noqa: F401


def _scan_implement_secrets(adir: Path, errors: list[str]) -> None:
    files = [adir / n for n in ("report.md", "evidence.jsonl", "findings.json", "reviews.jsonl")]
    rdir = adir / "reviews"
    if rdir.is_dir():
        files.extend(sorted(rdir.glob("*.json")))
    for p in files:
        if p.exists():
            for h in find_secret_matches(read_text(p), p.relative_to(adir).as_posix())[:20]:
                errors.append(f"疑似密钥泄漏: {h['rule']} @ {h['locator']} ({h['preview']})")


def _validate_implement_kind(home: Path, adir: Path, slug: str, args) -> tuple[list[str], list[str]]:
    """IMPLEMENT/VERIFY 专项档案强校验：不是放宽校验，而是校验该类档案真正该有的硬证据与门槛。"""
    from .review_gate import validate_review_gate
    from .verification_rollback import _authorization_state, _compute_scope_report

    errors: list[str] = []
    warnings: list[str] = []
    required = ["authorization.json", "baseline.json", "plan.json", "findings.json",
                "evidence.jsonl", "reviews.jsonl", "report.md"]
    for name in required:
        p = adir / name
        if not p.exists():
            errors.append(f"缺少必要文件: {name}")
        elif name in ("report.md", "evidence.jsonl") and not read_text(p).strip():
            errors.append(f"必要文件为空: {name}")
    if errors:
        return errors, warnings

    try:
        _auth, _rules, auth_problems = _authorization_state(adir, slug)
        errors.extend(f"授权记录无效: {x}" for x in auth_problems)
        fdoc = load_json(adir / "findings.json")
        if not isinstance(fdoc, dict) or not isinstance(fdoc.get("findings"), list):
            raise AuditError("findings.json 缺少 findings 数组")
    except AuditError as exc:
        errors.append(f"档案 JSON 无法解析: {exc}")
        return errors, warnings

    ev_map = _load_evidence(adir / "evidence.jsonl", errors, warnings)
    ev_ids = set(ev_map.keys())
    rubric_path = home / "rubric" / "rubric.v1.json"
    if not rubric_path.exists():
        errors.append(f"缺少 rubric/rubric.v1.json，无法校验 findings 规则与结构: {rubric_path}")
    else:
        _validate_findings_doc(fdoc, load_json(rubric_path), ev_ids, errors, warnings)
    validate_review_gate(adir, fdoc, ev_ids, errors, warnings)

    from .review_common import _norm_independence

    has_pass_review = False
    saw_self_pass = False
    for line in read_text(adir / "reviews.jsonl").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict) and rec.get("verdict") in ("pass", "通过"):
            if _norm_independence(rec.get("independence_level")) == "self_same_context":
                saw_self_pass = True
                continue
            has_pass_review = True
            break
    if not has_pass_review:
        if saw_self_pass:
            errors.append("reviews.jsonl 中仅有同上下文自审（self_same_context）pass 记录，不能替代非作者独立复核通过凭证")
        else:
            errors.append("reviews.jsonl 中缺少 verdict=pass 的独立复核记录")

    open_p01 = [f"{f.get('id')}({f.get('priority')})" for f in fdoc["findings"]
                if isinstance(f, dict) and f.get("status") not in ("fixed", "closed")
                and f.get("priority") in ("P0", "P1")]
    if open_p01:
        errors.append("存在未关单的 P0/P1 发现，不得通过 IMPLEMENT 交付校验: " + ", ".join(open_p01))
    open_low_items = [f for f in fdoc["findings"]
                      if isinstance(f, dict) and f.get("status") not in ("fixed", "closed")
                      and f.get("priority") not in ("P0", "P1")]
    open_low = [str(f.get("id")) for f in open_low_items]
    if open_low:
        low_prios = sorted({str(f.get("priority")) for f in open_low_items if f.get("priority")})
        label = "/".join(low_prios) if low_prios else "P2/P3"
        warnings.append(f"仍有未关单的 {label} 发现（仅告警，请确认已在报告中说明）: " + ", ".join(open_low))

    try:
        scope_rep = _compute_scope_report(adir, slug, getattr(args, "target", None), exclude=getattr(args, "exclude", None))
        if not scope_rep["within_scope"]:
            msg = "存在超出授权范围的变更文件（越界）: " + ", ".join(scope_rep["violations"])
            sugg = scope_rep.get("suggested_excludes") or []
            if sugg:
                msg += ("；若属测试/定时任务运行期产物，请重新运行 auditkit authorize --entry 在 entry.runtime_excludes 中声明"
                        "（不要手改 authorization.json），或在 validate/apply-check 加 --exclude <模式> 重跑（建议模式: "
                        + ", ".join(sugg) + "；仅作提示，不会自动豁免）")
            msg += ("；若属新一轮工作尚未登记授权，可运行 auditkit authorize --slug " + slug
                    + " --suggest 查看候选 allowed_paths 后补记授权")
            errors.append(msg)
        else:
            applied = scope_rep.get("runtime_excludes_applied") or []
            src_like = scope_rep.get("ignored_source_like") or []
            if src_like:
                warnings.append("runtime_excludes " + (", ".join(applied) or "(见 ignored_paths)")
                                + f" 豁免了 {len(src_like)} 个源码类文件（ignored_source_like: "
                                + ", ".join(src_like[:8]) + "）；请确认不是用运行期排除隐藏源码改动，必要时改用 allowed_paths 明示授权")
            elif applied:
                warnings.append("已按授权声明的 runtime_excludes 豁免运行期产物: " + ", ".join(applied)
                                + f"（ignored_count={scope_rep.get('ignored_count', 0)}，见 ignored_paths）")
    except AuditError as exc:
        errors.append(f"授权范围现场复算失败: {exc}")

    _scan_implement_secrets(adir, errors)
    return errors, warnings


def cmd_validate(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    if getattr(args, "kind", "audit") == "implement":
        errors, warnings = _validate_implement_kind(home, adir, slug, args)
        print(json.dumps({"slug": slug, "kind": "implement", "valid": not errors,
                          "errors": errors, "warnings": warnings}, ensure_ascii=False, indent=2))
        return 0 if not errors else 1
    errors: list[str] = []
    warnings: list[str] = []

    required = ["profile.json", "scoring.json", "scores.json", "evidence.jsonl", "report.md"]
    for name in required:
        if not (adir / name).exists():
            errors.append(f"缺少必要文件: {name}")
    if not (adir / "acceptance.json").exists():
        errors.append("缺少冻结验收标准 acceptance.json（请先运行 auditkit acceptance 冻结标准）")
    if not (adir / "self-review.json").exists():
        errors.append("缺少 self-review.json（请先运行 auditkit score 生成轻量自审表）")
    if errors:
        print(json.dumps({"slug": slug, "valid": False, "errors": errors, "warnings": warnings}, ensure_ascii=False, indent=2))
        return 1

    scoring = load_json(adir / "scoring.json")
    rubric = load_json(home / "rubric" / "rubric.v1.json")
    acceptance = load_json(adir / "acceptance.json")
    profile_path = adir / "profile.json"
    profile = load_json(profile_path) if profile_path.exists() else {}
    ev = _load_evidence(adir / "evidence.jsonl", errors, warnings)
    scores_file = load_json(adir / "scores.json")
    from .core_util import _archive_rubric
    eff_rubric, rb_info, rb_err = _archive_rubric(home, adir, scoring, scores_file)
    if rb_err:
        errors.append(rb_err)
    rubric = eff_rubric

    # 0) 结构与冻结口径一致性：rubric 检查项/权重/版本、冻结验收准则/权重/哈希
    _validate_structure(scoring, rubric, acceptance, profile, errors)

    # 0.1) B 类产出符合度防手改：等级/状态/覆盖/证据必须等于 evaluate 原始结果的复算值
    from .evaluation_binding import validate_evaluation_binding
    _eval_path = adir / "evaluation.json"
    _eval_doc = load_json(_eval_path) if _eval_path.exists() else None
    b_errors, b_warnings = validate_evaluation_binding(home, adir, scoring, acceptance, _eval_doc)
    errors.extend(b_errors)
    warnings.extend(b_warnings)

    # 0.5) findings 结构、严重缺陷、反驳与规则来源
    findings_path = adir / "findings.json"
    findings_doc_raw = load_json(findings_path) if findings_path.exists() else None
    if findings_doc_raw is not None:
        _validate_findings_doc(findings_doc_raw, rubric, set(ev.keys()), errors, warnings)

    # 0.55) 独立复核门槛：复核记录合法性、fixed/closed 关单记录、复核发现回流
    from .review_gate import validate_review_gate
    validate_review_gate(adir, findings_doc_raw, set(ev.keys()), errors, warnings)

    # 0.6) 自审表与仪器哈希
    sr_path = adir / "self-review.json"
    if sr_path.exists():
        sr = load_json(sr_path)
        sr_sc_hash = (sr.get("instrument") or {}).get("scoring_hash")
        cur_sc_hash = sha256_text((adir / "scoring.json").read_text(encoding="utf-8"))
        if sr_sc_hash and sr_sc_hash != cur_sc_hash:
            errors.append("self-review.json 已过期（scoring.json 已变化），请重新运行 auditkit score")
        if (sr.get("verdict") or {}).get("code") != (scores_file.get("verdict") or {}).get("code"):
            errors.append("self-review.json 的 verdict 与 scores.json 不一致，请重新运行 auditkit score")
        ind = sr.get("independence")
        if ind is None:
            warnings.append("self-review.json 为历史记录：缺少 independence 独立性档位披露（新 score 自动写入「同上下文自审」）")
        elif not isinstance(ind, dict) or ind.get("level") != "self_same_context" or ind.get("independent") is not False:
            errors.append("self-review.json 的 independence 必须如实披露为同上下文自审（level=self_same_context, independent=false），不得冒充独立复核")

    # 1) 复算（带 findings 以校验严重缺陷封顶）
    try:
        recomputed = compute_scores(scoring, rubric, findings_doc_raw, evidence=ev,
                                    ctx={"deepchecks_present": (adir / "deepchecks.json").exists()})
    except AuditError as exc:
        errors.append(f"scoring.json 无法算分: {exc}")
        recomputed = None
    if recomputed is not None:
        for k in ("A", "B", "C", "S"):
            a = (recomputed["scores"].get(k) or {}).get("value")
            b = (scores_file.get("scores", {}).get(k) or {}).get("value")
            if a is None and b is None:
                continue
            if a is None or b is None or abs(float(a) - float(b)) > 1e-6:
                errors.append(f"scores.json 中 {k}={b} 与复算值 {a} 不一致，请重新运行 auditkit score")
        for did, dv in recomputed["dimensions"].items():
            sv = (scores_file.get("dimensions", {}).get(did) or {}).get("score")
            if dv.get("score") != sv:
                errors.append(f"维度 {did} 的分数与复算不一致")
        rc = recomputed.get("completeness") or {}
        sc_comp = scores_file.get("completeness") or {}
        if rc.get("status") != sc_comp.get("status"):
            errors.append("scores.json 的 completeness 与复算不一致，请重新运行 auditkit score")
        exp_bc_o = (recomputed.get("output") or {}).get("boundary_coverage")
        got_bc_o = (scores_file.get("output") or {}).get("boundary_coverage")
        if exp_bc_o != got_bc_o:
            errors.append("scores.json 的 output.boundary_coverage 与复算不一致（被手改或删除），请重新运行 auditkit score")
        rv = recomputed.get("verdict") or {}
        sv2 = scores_file.get("verdict") or {}
        for fld in ("code", "raw_grade", "effective_grade"):
            if rv.get(fld) != sv2.get(fld):
                errors.append(f"scores.json 的 verdict.{fld}={sv2.get(fld)} 与复算值 {rv.get(fld)} 不一致，请重新运行 auditkit score")
        if [c.get("rule") for c in (rv.get("caps") or [])] != [c.get("rule") for c in (sv2.get("caps") or [])]:
            errors.append("scores.json 的 verdict.caps 与复算不一致，请重新运行 auditkit score")
        inst = scores_file.get("instrument") or {}
        cur_rubric_hash = _canonical_hash(rubric)
        if inst.get("rubric_hash") and inst.get("rubric_hash") != cur_rubric_hash:
            errors.append("scores.json 记录的 rubric_hash 与当前 rubric 不一致（规则已变更），请重新运行 score 并复核")
        if inst.get("acceptance_hash") is not None and inst.get("acceptance_hash") != acceptance.get("frozen_hash"):
            errors.append("scores.json 记录的 acceptance_hash 与冻结验收标准不一致，请重新运行 score")

    # 2) 证据引用与等级封顶
    for kind, owner, item in _iter_scoring_items(scoring, rubric):
        _check_evidence_links(kind, owner, item, ev, errors, warnings)
    _validate_proportionality_section(scoring, ev, errors, warnings)
    # 2.5) 复杂度成本线索是否在 C 分审查中有回应（只提醒，不阻断；旧审计无该字段不告警）
    dc_path = adir / "deepchecks.json"
    if dc_path.exists():
        try:
            dc_doc = load_json(dc_path)
        except AuditError:
            dc_doc = {}
        cc = (dc_doc.get("complexity_cost") or {}) if isinstance(dc_doc, dict) else {}
        cue_kinds = {str(c.get("kind")) for c in (cc.get("cues") or []) if isinstance(c, dict)}
        if cue_kinds:
            prop_doc = scoring.get("proportionality") or {}
            cats = {str(r.get("category")) for key in ("oe", "ug") for r in (prop_doc.get(key) or [])
                    if isinstance(r, dict) and r.get("category")}
            unaddressed = sorted(cue_kinds - cats)
            if unaddressed:
                warnings.append("deepchecks.complexity_cost 提示复杂度成本候选线索（" + ", ".join(unaddressed) +
                                "），但 proportionality 未给出对应 category 的 OE/UG 判断；请在 C 分审查/报告第 5 节说明维持、简化或扣分理由")

    # 3) 报告结构与数值
    report = read_text(adir / "report.md")
    for i, title in enumerate(REPORT_TITLES, 1):
        if not re.search(r"^##\s+" + str(i) + r"\.\s*\S", report, re.MULTILINE):
            errors.append(f"报告缺少第 {i} 项内容，应包含标题: ## {i}. {title}")
    for label in ("工程化成熟度", "产出符合度", "工程适配度"):
        if label not in report:
            errors.append(f"报告必须并列呈现三个独立分数（缺少“{label}”）")
    for k, name in (("A", "工程化成熟度"), ("B", "产出符合度"), ("C", "工程适配度"), ("S", "综合评分")):
        val = (scores_file.get("scores", {}).get(k) or {}).get("value")
        if val is None:
            continue
        v = float(val)
        cands = {f"{v:.1f}", f"{v:g}", str(int(v)) if v == int(v) else f"{v:g}"}
        if not any(c in report for c in cands):
            errors.append(f"报告未出现与 scores.json 一致的{name}数值 {v:.1f}")
    if scores_file.get("scores", {}).get("S", {}).get("value") is None and "综合评分" not in report:
        warnings.append("综合分未生成（存在未评估的 A/B/C 项），报告仍需说明原因")

    # 4) 密钥泄漏检查
    secret_files = [adir / name for name in ("report.md", "evidence.jsonl", "findings.json", "reviews.jsonl")]
    if (adir / "agentchecks.json").exists():
        secret_files.append(adir / "agentchecks.json")
    reviews_dir = adir / "reviews"
    if reviews_dir.is_dir():
        secret_files.extend(sorted(reviews_dir.glob("*.json")))
    for p in secret_files:
        if p.exists():
            name = p.relative_to(adir).as_posix()
            text = read_text(p)
            hits = find_secret_matches(text, name)
            for h in hits[:20]:
                errors.append(f"疑似密钥泄漏: {h['rule']} @ {h['locator']} ({h['preview']})")

    for _kw in ((rubric.get("gates") or {}).get("single_pass") or {}).get("report_keywords") or []:
        if str(_kw) not in report:
            errors.append(f"报告缺少一次审完必填关键词「{_kw}」：须写明模块化/内聚/耦合判定与一次审完自检")

    # 5) 可选的编码 Agent 护栏专项：仅提醒，不计分、不阻断
    scan_path = adir / "scan.json"
    if scan_path.exists() and not (adir / "agentchecks.json").exists():
        try:
            scan_doc = load_json(scan_path)
        except AuditError:
            scan_doc = {}
        surface = scan_doc.get("coding_agent_surface") if isinstance(scan_doc, dict) else None
        if isinstance(surface, dict) and surface.get("applicable"):
            warnings.append("检测到编码 Agent 指示/配置面：建议运行 auditkit agentchecks --slug <slug>（只读专项线索，不计入 A/B/C）；未运行须在报告未验证范围说明")

    valid = len(errors) == 0
    _sp = (scores_file.get("single_pass") or {}) if isinstance(scores_file, dict) else {}
    print(json.dumps({"slug": slug, "valid": valid, "errors": errors, "warnings": warnings, "rubric_basis": rb_info,
                      "single_pass": {"passed": _sp.get("passed"), "reasons": _sp.get("reasons") or []}},
                     ensure_ascii=False, indent=2))
    return 0 if valid else 1
