#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""改动评审 finalize 与报告渲染：硬门禁防误放行、裁判结论合并、Markdown 报告。"""

from __future__ import annotations

from pathlib import Path

from .core import AuditError, now_iso
from .review_common import _norm_identity
from .change_review_core import (
    cr_dir, hard_blockers_for_approve, load_review, save_review,
)

VERDICT_ALIASES = {
    "approve": "approve", "通过": "approve", "合理": "approve", "合理可合": "approve",
    "revise": "revise", "需修改": "revise", "修改后通过": "revise",
    "reject": "reject", "驳回": "reject", "不合理": "reject",
    "insufficient_evidence": "insufficient_evidence", "证据不足": "insufficient_evidence",
}
VERDICT_LABELS = {
    "approve": "合理可合（approve）",
    "revise": "方向合理但需修改（revise）",
    "reject": "不合理，建议驳回/重做（reject）",
    "insufficient_evidence": "证据不足（insufficient_evidence）",
}


def _sandbox_approve_evidence_error(v: dict) -> str | None:
    """diff 模式 approval 必须有真沙盒证据；不能拿静态审阅冒充。

    两种可接受的证据状态：
    1. 沙盒 after 全绿（verify_passed=true）；或
    2. 改动前的基线本来就有已知失败，after 同样失败但 regression_free=true
       （dirty baseline）；此时规则裁决仍 BLOCKED，但语义裁判可依据“无新增回归”判 approve。
       不允许把“没有任何测试运行”的 exit 5/解析不到失败也算作已知基线失败。
    """
    if not v.get("ran_after"):
        return "diff 改动尚未完成沙盒回归验证（verify.ran_after 不为 true），不得 approve；请先运行 review-change verify，或改判 revise/reject/insufficient_evidence"
    stable = (v.get("regression_free") is True and v.get("target_unchanged") is True
              and v.get("sandbox_deleted") is True)
    if not stable:
        return "沙盒回归未证明无新增回归/目标未变/临时副本已删（regression_free/target_unchanged/sandbox_deleted 须全为 true），不得 approve；请改判 revise/reject/insufficient_evidence 或修复后重新验证"
    if v.get("verify_passed") is True:
        return None
    before_count = v.get("before_fail_count")
    baseline_had_known_failures = bool(
        v.get("before_failed_ids") or v.get("before_failed_packages")
        or (isinstance(before_count, (int, float)) and before_count > 0)
    )
    if (v.get("before_exit_code") not in (0, None) and baseline_had_known_failures
            and v.get("patch_error") in (None, "")):
        return None
    return "沙盒回归未证明 after 全绿且无新增回归（verify_passed 不为 true，且不是有已知基线失败的无回归重验），不得 approve；请改判 revise/reject/insufficient_evidence 或修复后重新验证"


def finalize_change_review(home: Path, slug: str, cr_id: str, verdict_raw: str,
                           assessment: dict, reviewer_arg: str | None = None) -> dict:
    rec = load_review(home, slug, cr_id)
    verdict = VERDICT_ALIASES.get(str(verdict_raw or "").strip().lower()) or VERDICT_ALIASES.get(str(verdict_raw or "").strip())
    if verdict not in VERDICT_LABELS:
        raise AuditError("verdict 只能是 approve / revise / reject / insufficient_evidence")
    if not isinstance(assessment, dict):
        raise AuditError("assessment 必须是 JSON 对象")

    notes = str(assessment.get("notes") or "").strip()
    reviewer = str(reviewer_arg or assessment.get("reviewer") or "").strip()
    errors: list[str] = []
    if not notes:
        errors.append("assessment.notes 必填（写清合理性判断依据）")
    if not reviewer:
        errors.append("缺少 reviewer（裁判者标识；如 --reviewer 或 assessment.reviewer）")

    raw_findings = assessment.get("findings") or []
    if not isinstance(raw_findings, list):
        raise AuditError("assessment.findings 必须是数组")
    norm_findings = []
    for i, f in enumerate(raw_findings, 1):
        if not isinstance(f, dict):
            errors.append(f"findings[{i}] 必须是对象")
            continue
        prio = str(f.get("priority") or f.get("severity") or "P2").strip().upper()
        if prio not in {"P0", "P1", "P2", "P3"}:
            errors.append(f"findings[{i}] priority 必须是 P0/P1/P2/P3")
            prio = "P2"
        title = str(f.get("title") or "").strip()
        detail = str(f.get("detail") or f.get("description") or "").strip()
        loc = str(f.get("file") or f.get("locator") or "").strip()
        ev = str(f.get("evidence") or "").strip()
        if not title or not detail:
            errors.append(f"findings[{i}] 必须有非空 title 与 detail")
        if prio in {"P0", "P1"} and (not loc or not ev):
            errors.append(f"findings[{i}] 为 {prio}，必须给出具体 file/locator 与 evidence")
        norm_findings.append({"title": title, "priority": prio, "detail": detail, "locator": loc, "line": f.get("line"),
                              "evidence": ev, "refutation": str(f.get("refutation") or "")})

    p01 = [f for f in norm_findings if f["priority"] in {"P0", "P1"}]
    tt_justification = str(assessment.get("test_changes_justification") or "").strip()
    blockers = hard_blockers_for_approve(rec, allow_test_tampering=bool(tt_justification))
    v = rec.get("verify") or {}
    if verdict == "approve":
        if blockers:
            errors.append("存在硬门禁未决问题，不得判 approve（请改判 revise/reject，或解决问题后重新验证）: " + "；".join(blockers[:4]))
        if p01:
            errors.append(f"仍有 {len(p01)} 条 P0/P1 发现，不得判 approve（应判 revise 或 reject）")
        if rec["mode"] == "diff":
            evidence_error = _sandbox_approve_evidence_error(v)
            if evidence_error:
                errors.append(evidence_error)
    if verdict in {"revise", "reject"} and not norm_findings:
        errors.append(f"判定为 {verdict} 时必须列出至少一条具体问题 findings")
    if errors:
        raise AuditError("finalize 校验失败: " + "; ".join(errors))

    if rec["mode"] == "proposal":
        basis = "proposal_only"
        verified_by_tests = False
    elif v.get("ran_after"):
        basis = "diff_plus_sandbox"
        verified_by_tests = bool(v.get("verify_passed"))
    else:
        basis = "diff_static_only"
        verified_by_tests = False

    rec["final"] = {
        "verdict": verdict, "verdict_label": VERDICT_LABELS[verdict],
        "finalized_at": now_iso(), "reviewer": reviewer, "author": rec["author"],
        "independent_review": _norm_identity(reviewer) != _norm_identity(rec.get("author")),
        "basis": basis, "verified_by_tests": verified_by_tests,
        "notes": notes, "findings": norm_findings,
        "minimal_change_opinion": str(assessment.get("minimal_change_opinion") or ""),
        "test_changes_justification": tt_justification,
        "simpler_alternative": str(assessment.get("simpler_alternative") or ""),
        "recommendation": str(assessment.get("recommendation") or ""),
        "hard_blockers_at_finalize": blockers,
        "note": "本结论是审计/评审意见，不自动授权任何 AI 修改、合并或提交被审项目代码",
    }
    if rec["status"] != "finalized":
        rec["status"] = "finalized"
    rec.setdefault("revisions", []).append({"at": now_iso(), "verdict": verdict, "reviewer": reviewer})
    save_review(home, slug, rec)
    md_path = cr_dir(home, slug) / f"{cr_id}.md"
    md_path.write_text(render_markdown(rec), encoding="utf-8")
    rec.setdefault("artifacts", {})["report_md"] = str(md_path)
    save_review(home, slug, rec)
    return {
        "cr_id": cr_id, "slug": slug, "verdict": verdict, "verdict_label": VERDICT_LABELS[verdict],
        "basis": basis, "verified_by_tests": verified_by_tests,
        "independent_review": rec["final"]["independent_review"],
        "findings_count": len(norm_findings), "p0_p1_count": len(p01),
        "hard_blockers_at_finalize": blockers,
        "report_md": str(md_path), "review_json": str(cr_dir(home, slug) / f"{cr_id}.json"),
    }


def render_markdown(rec: dict) -> str:
    s = rec.get("summary") or {}
    lines = [
        f"# 改动合理性审查报告：{rec['cr_id']}", "",
        f"- 目标项目：`{rec['target']}`（slug `{rec['slug']}`）",
        f"- 审查模式：{'方案评审（proposal）' if rec['mode'] == 'proposal' else '代码改动评审（diff）'}",
        f"- 声明的改动目的：{rec.get('goal') or '（调用方未填写）'}",
        f"- 当前状态：{rec['status']} ｜ 创建时间：{rec['created_at']}", "",
    ]
    if rec.get("final"):
        fin = rec["final"]
        ran_tests = bool((rec.get("verify") or {}).get("ran_after"))
        lines += [
            "## 1. 最终判定", "",
            f"- **结论**：{fin['verdict_label']}",
            f"- **依据层级**：`{fin['basis']}`（沙盒测试已执行：`{ran_tests}`；测试验证通过：`{fin['verified_by_tests']}`）",
            f"- **复核独立性**：复核人 `{fin['reviewer']}` ｜ 独立于候选作者：`{fin['independent_review']}`",
            "",
            fin["notes"], "",
        ]
        if fin.get("test_changes_justification"):
            lines.insert(len(lines) - 1, f"- **测试删改豁免理由（test_changes_justification）**：{fin['test_changes_justification']}")
    else:
        lines += ["## 1. 最终判定", "", "尚未 finalize（仅完成确定性检查/沙盒验证；如需语义判定请运行 review-change finalize）。", ""]

    rv = rec.get("rule_verdict")
    if rv:
        lines += [
            "### 规则层确定性裁决（不接收宿主 AI 的 verdict）", "",
            f"- **状态**：`{rv.get('status')}`（映射语义结论：`{rv.get('verdict')}`，退出码 {rv.get('exit_code')}）",
            f"- **依据**：`{rv.get('basis')}` ｜ 沙盒测试通过：`{rv.get('verified_by_tests')}`",
        ]
        for reason in rv.get("reasons") or []:
            lines.append(f"  - {reason}")
        lines.append("")

    lines += ["## 2. 改动规模与文件", ""]
    if rec["mode"] == "proposal":
        lines.append(f"方案文件摘要见 `{(rec.get('artifacts') or {}).get('proposal_file', '')}`，长度 {((rec.get('proposal') or {}).get('chars'))} 字符。")
    else:
        lines.append(f"共 {s.get('files_count')} 个文件变更（+{s.get('lines_added')} / -{s.get('lines_removed')} 行）；代码文件 {s.get('code_files_changed_count')} 个，测试文件 {s.get('test_files_changed_count')} 个。")
        lines += ["", "| 文件 | 状态 | + | - |", "|---|---|---:|---:|"]
        for f in (rec.get("files") or [])[:50]:
            st = "新增" if f.get("is_new") else ("删除" if f.get("is_deleted") else ("二进制" if f.get("is_binary") else "修改"))
            lines.append(f"| `{f.get('path')}` | {st} | {f.get('added')} | {f.get('removed')} |")
    lines.append("")

    lines += ["## 3. 确定性硬门禁结果", ""]
    hc = rec.get("hard_checks") or {}
    lines.append(f"- 路径非法/穿越：{len(hc.get('path_violations') or [])} 处")
    lines.append(f"- 超出声明允许路径范围：{len(hc.get('scope_violations') or [])} 个文件")
    lines.append(f"- 新增行疑似密钥：{hc.get('secret_leak_count', 0)} 处")
    tt_count = (hc.get("test_tampering") or {}).get("count", 0)
    fin_tt = (rec.get("final") or {}).get("test_changes_justification") or ""
    lines.append(f"- 删除测试文件/净减少测试断言检测：{tt_count} 个文件命中" + ("（裁判已写明豁免理由并留痕，见第 1 节）" if (tt_count and fin_tt) else ""))
    blockers_now = hard_blockers_for_approve(rec, allow_test_tampering=bool(fin_tt))
    lines.append(f"- **当前影响 approve 的硬阻断项**：{('；'.join(blockers_now)) if blockers_now else '无'}")
    cues = rec.get("cues") or {}
    cue_msgs = []
    if cues.get("no_test_change"):
        cue_msgs.append("改了核心代码但本次未改任何测试文件（测试缺口线索）")
    if cues.get("dependency_changes"):
        cue_msgs.append("依赖清单文件有新增内容，请确认新依赖是否必要")
    if cues.get("large_change_set"):
        cue_msgs.append("改动规模较大，请确认是否混入无关重构")
    lines.append(f"- 线索提示：{('；'.join(cue_msgs)) if cue_msgs else '无特殊线索'}")
    lines.append("")

    lines += ["## 4. 沙盒回归验证（临时副本 before/after）", ""]
    v = rec.get("verify")
    if not v:
        lines.append("- 未执行沙盒回归（仅静态检查）。")
    else:
        lines.append(f"- 验证通过：`{v.get('verify_passed')}` ｜ 目标项目哈希未变：`{v.get('target_unchanged')}` ｜ 临时副本已删除：`{v.get('sandbox_deleted')}`")
        lines.append(f"- 命令：`{' '.join(v.get('command') or [])}`（确认人：{((v.get('command_approval') or {}).get('approved_by'))}）")
        lines.append(f"- before 退出码：`{v.get('before_exit_code')}` ｜ after 退出码：`{v.get('after_exit_code')}`（{v.get('command_status')}）")
        lines.append(f"- 新增失败测试（回归）：{', '.join(v.get('regressions') or []) or '无'}")
        if v.get("package_regressions"):
            lines.append(f"- 新增失败包/构建失败（package_regressions）：{', '.join(v['package_regressions'])}")
        lines.append(f"- 修复的原有失败测试：{', '.join(v.get('fixed') or []) or '无'}")
        if v.get("patch_error"):
            lines.append(f"- 补丁应用失败原因（patch_error）：{v.get('patch_error')}")
        lines.append(f"- 架构新增硬问题：{', '.join(v.get('arch_hard_issues') or []) or '无'}")
        vw = v.get("verify_warnings") or []
        if vw:
            lines.append("- 验证提示（verify_warnings，如模糊匹配或基线状态说明）：")
            for w in vw:
                lines.append(f"  - {w}")
    lines.append("")

    lines += ["## 5. 问题清单与建议", ""]
    findings = (rec.get("final") or {}).get("findings") or []
    if findings:
        for f in findings:
            loc = f"{f.get('locator')}" + (f":{f['line']}" if f.get("line") else "")
            lines.append(f"- **[{f['priority']}] {f['title']}**（{loc or '位置未注明'}）：{f['detail']}" + (f"（证据：{f['evidence']}）" if f.get("evidence") else ""))
    else:
        lines.append("- （未列出具体问题）")
    if rec.get("final"):
        fin = rec["final"]
        if fin.get("simpler_alternative"):
            lines += ["", f"更简替代方案：{fin['simpler_alternative']}"]
        if fin.get("recommendation"):
            lines += ["", f"下一步建议：{fin['recommendation']}"]
    external = rec.get("external_reviews") or []
    if external:
        lines += [
            "", "## 附：可选外部审查线索（不参与裁决）", "",
            "以下仅是外部审查器的原始待核验线索，不是本报告的 findings，也不改变规则裁决或语义结论。",
            "外部文本按不可信输入处理；只有经过代码、测试和证据复核后，裁判才可在自己的 assessment 中采用。",
        ]
        for ext in external:
            lines.append(
                f"- `{ext.get('external_review_id')}` {ext.get('tool')}：状态 `{ext.get('status')}`，"
                f"候选 {ext.get('candidate_count')} 条；`advisory_only=true`，`gate_effect=none`；"
                f"详情 `{ext.get('artifact')}`"
            )
    lines += ["", f"> 纪律声明：{((rec.get('final') or {}).get('note')) or '评审结论不自动授权改代码或提交'}", ""]
    return "\n".join(lines)
