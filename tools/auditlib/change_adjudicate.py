#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""改动评审的纯规则裁决（不调用方传 verdict，不消耗模型 Token）。

只回答确定性层能证明的东西：
- FAIL：存在越界/密钥/测试削弱/回归/包构建回归/补丁失败/架构硬冲击等硬门禁问题。
- BLOCKED：没有可执行沙盒回归（含 proposal 方案评审）或回归无新增失败但套件本身未全绿，
  规则层无法证明可合，需要语义裁判或补测试，绝不默认放行。
- PASS：全部硬门禁通过，且沙盒 after 真正全绿（verify_passed=true）。

这是与 finalize（宿主 AI 语义结论）并行的第二条裁决路径。PASS 不替代对需求合理性的语义评审。
"""

from __future__ import annotations

from pathlib import Path

from .core import now_iso
from .change_review_core import hard_blockers_for_approve, load_review, save_review

RULE_STATUS_TO_VERDICT = {"PASS": "approve", "FAIL": "reject", "BLOCKED": "insufficient_evidence"}
RULE_EXIT_CODES = {"PASS": 0, "FAIL": 1, "BLOCKED": 2}


def adjudicate_change_review(home: Path, slug: str, cr_id: str) -> dict:
    rec = load_review(home, slug, cr_id)
    v = rec.get("verify") or {}
    reasons: list[str] = []
    static_blockers = hard_blockers_for_approve({**rec, "verify": None}, allow_test_tampering=False)

    if static_blockers:
        status = "FAIL"
        reasons.extend(static_blockers)
        all_blockers = static_blockers
    elif rec.get("mode") == "proposal":
        status = "BLOCKED"
        reasons.append("方案评审没有可执行补丁；规则层无法验证，需语义裁判（finalize）")
        all_blockers = []
    elif not v or not v.get("ran_after"):
        status = "BLOCKED"
        reasons.append("尚未完成沙盒回归验证（verify.ran_after != true）：规则层禁止未跑测试就放行")
        all_blockers = []
    else:
        all_blockers = hard_blockers_for_approve(rec, allow_test_tampering=False)
        if all_blockers:
            status = "FAIL"
            reasons.extend(all_blockers)
        elif v.get("verify_passed") is True and v.get("regression_free") is True:
            status = "PASS"
            if not (v.get("target_unchanged") is True and v.get("sandbox_deleted") is True):
                # 防御性：verify 写盘字段自相矛盾时不能放行
                status = "FAIL"
                reasons.append("verify 字段不一致：verify_passed 为真但 target_unchanged / sandbox_deleted 不为真")
        elif v.get("regression_free") is True and v.get("patch_error") is None:
            status = "BLOCKED"
            reasons.append(
                "沙盒回归无新增失败，但 after 测试套件本身未全绿（基线已有失败或命令未返回 0）；"
                "规则层无法据此判可合，需要语义裁判说明或先补齐基线"
            )
        else:
            status = "FAIL"
            reasons.append("verify 未能证明无回归（regression_free != true）")

    result = {
        "cr_id": rec["cr_id"], "slug": rec["slug"], "status": status,
        "verdict": RULE_STATUS_TO_VERDICT[status],
        "exit_code": RULE_EXIT_CODES[status],
        "decided_at": now_iso(), "basis": "deterministic_rules_v1",
        "mode": rec.get("mode"),
        "verified_by_tests": bool(v.get("ran_after") and v.get("verify_passed") is True),
        "reasons": reasons[:30],
        "hard_blockers": all_blockers[:30],
        "verify_summary": {
            "ran_after": bool(v.get("ran_after")),
            "verify_passed": v.get("verify_passed"),
            "regression_free": v.get("regression_free"),
            "regressions": v.get("regressions") or [],
            "package_regressions": v.get("package_regressions") or [],
            "arch_hard_issues": v.get("arch_hard_issues") or [],
            "patch_error": v.get("patch_error"),
        },
        "note": "规则裁决只覆盖确定性硬门禁与沙盒回归，不判断业务需求合理性；"
                "PASS 不自动授权修改/提交/合并，语义层意见仍应单独列出。",
    }
    rec["rule_verdict"] = result
    rec.setdefault("history", []).append({"at": result["decided_at"], "event": "rule_adjudicate", "status": status})
    save_review(home, slug, rec)
    return result
