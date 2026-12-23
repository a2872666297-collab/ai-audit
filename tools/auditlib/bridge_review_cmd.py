#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""auditkit review-change 子命令分发（collect / verify / finalize / show / list）。"""

from __future__ import annotations

import json
from pathlib import Path

from .core import AuditError, home_dir, load_json
from .change_review_core import collect_change_review, compact_review_summary, cr_dir, resolve_cr_location
from .change_finalize import finalize_change_review, render_markdown
from .change_adjudicate import adjudicate_change_review
from .change_verify import run_review_verify


def _flat_patterns(raw_list) -> list[str]:
    out: list[str] = []
    for item in raw_list or []:
        for piece in str(item).split(","):
            p = piece.strip()
            if p:
                out.append(p)
    return out


def cmd_review_change(args) -> int:
    home = home_dir(args)
    act = args.review_action

    if act == "collect":
        allowed = _flat_patterns(args.allowed_paths)
        rec = collect_change_review(
            home, target_arg=args.target, slug_arg=args.slug, diff_file=args.diff,
            staged=bool(args.staged), base=args.base, proposal_file=args.proposal,
            goal=args.goal or "", allowed_paths=allowed or None, author=args.author or "caller-ai",
        )
        out = compact_review_summary(rec)
        if rec["mode"] == "proposal":
            out["next"] = {
                "finalize": f"阅读 proposal_file 后运行 review-change finalize --cr-id {rec['cr_id']} --verdict <approve|revise|reject|insufficient_evidence> --assessment <judge.json> --reviewer <裁判者>",
                "note": "方案评审无代码补丁，不跑沙盒回归；结论 basis 会标 proposal_only",
            }
        else:
            out["next"] = {
                "verify_print": f"review-change verify --cr-id {rec['cr_id']} --command \"<测试命令>\" --print-commands",
                "verify_run": f"review-change verify --cr-id {rec['cr_id']} --command \"<测试命令>\" --approve <用户确认人>",
                "rule_adjudicate": f"review-change adjudicate --cr-id {rec['cr_id']}（纯规则裁决，不调用方 verdict；退出码 0=PASS / 1=FAIL / 2=BLOCKED）",
                "finalize": f"review-change finalize --cr-id {rec['cr_id']} --verdict <approve|revise|reject|insufficient_evidence> --assessment <judge.json> --reviewer <裁判者>",
            }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if act == "verify":
        slug, _ = resolve_cr_location(home, args.cr_id, args.slug)
        from .core_util import _resolve_command_approval
        _ok, _by = _resolve_command_approval(args)
        return run_review_verify(home, slug, args.cr_id, args.command, timeout=args.timeout,
                                 print_commands=args.print_commands, approve_commands=_ok,
                                 approved_by=_by, model_channel=args.model_channel,
                                 baseline_dir=getattr(args, "baseline_dir", None),
                                 baseline_ref=getattr(args, "baseline_ref", None))

    if act == "finalize":
        slug, _ = resolve_cr_location(home, args.cr_id, args.slug)
        assessment = load_json(Path(args.assessment).resolve())
        summary = finalize_change_review(home, slug, args.cr_id, args.verdict, assessment, reviewer_arg=args.reviewer)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    if act == "adjudicate":
        slug, _ = resolve_cr_location(home, args.cr_id, args.slug)
        summary = adjudicate_change_review(home, slug, args.cr_id)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return int(summary.get("exit_code") or 0)

    if act == "show":
        slug, rec = resolve_cr_location(home, args.cr_id, args.slug)
        if args.markdown:
            text = render_markdown(rec)
            print(text)
        else:
            print(json.dumps(compact_review_summary(rec) if not args.full else rec, ensure_ascii=False, indent=2))
        return 0

    if act == "list":
        from .bridge_common import resolve_workspace_target, slug_for_target
        target = resolve_workspace_target(args.target)
        slug = slug_for_target(home, target, args.slug)
        d = cr_dir(home, slug)
        rows = []
        for p in sorted(d.glob("cr-*.json"), reverse=True)[:int(args.limit or 10)]:
            try:
                r = json.loads(p.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            rows.append({"cr_id": r.get("cr_id"), "mode": r.get("mode"), "status": r.get("status"),
                         "created_at": r.get("created_at"), "goal": r.get("goal"),
                         "verdict": (r.get("final") or {}).get("verdict"), "files_count": (r.get("summary") or {}).get("files_count")})
        print(json.dumps({"slug": slug, "target": str(target), "count": len(rows), "reviews": rows}, ensure_ascii=False, indent=2))
        return 0

    raise AuditError(f"未知 review-change 动作: {act}")
