#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verification 拆分模块：verification_verify（由 verification.py 按职责拆出，经 verification 门面导出）。"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import shutil
import subprocess
import time
import uuid

from datetime import datetime
from pathlib import Path
from .core import (
    AuditError, _instrument_hashes, _norm_rel_path, _target_for_slug, audit_dir, find_secret_matches,
    home_dir, is_secret_like_name, iter_files, load_json, now_iso, read_text, redact_text,
    resolve_target, safe_join, safe_relative_path, scan_file_secret_rules, sha256_file, sha256_text,
    slug_ok_or_raise, walk_and_hash, write_json,
)



def _affected_context(adir: Path):
    changed = set()
    affected = set()
    known = False
    dp = adir / "diff.json"
    ip = adir / "impact.json"
    if dp.exists():
        known = True
        diff = load_json(dp)
        for k in ("added", "modified", "removed"):
            changed |= {_norm_rel_path(x) for x in (diff.get(k) or [])}
    if ip.exists():
        known = True
        imp = load_json(ip)
        affected |= {_norm_rel_path(x) for x in (imp.get("affected") or [])}
        affected |= {_norm_rel_path(x) for x in (imp.get("changed") or [])}
        changed |= affected
    elif dp.exists():
        affected |= set(changed)
    return changed, affected, known


def cmd_verify(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    steps_doc = load_json(Path(args.steps).resolve())
    steps = steps_doc.get("steps") if isinstance(steps_doc, dict) else steps_doc
    if not isinstance(steps, list) or not steps:
        raise AuditError("验证步骤文件必须包含非空 steps 数组")
    base_cwd = Path(args.cwd).resolve() if args.cwd else _target_for_slug(home, slug, args)
    if not base_cwd.is_dir():
        raise AuditError(f"工作目录不存在: {base_cwd}")
    if getattr(args, "print_commands", False):
        preview = []
        for i, st in enumerate(steps, 1):
            if not isinstance(st, dict):
                raise AuditError(f"第 {i} 个验证步骤不是对象")
            cmd = st.get("cmd")
            if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
                raise AuditError(f"第 {i} 个验证步骤的 cmd 必须是非空字符串数组")
            preview.append({"name": st.get("name") or f"step-{i}", "kind": st.get("kind", "test"), "cmd": cmd,
                            "cwd": str(base_cwd / st["cwd"]) if st.get("cwd") else str(base_cwd),
                            "when_changed": st.get("when_changed") or []})
        print(json.dumps({"slug": slug, "approval_required": True, "steps": preview,
                          "instructions": "未同意先向用户展示；用户同意后加 --approve <确认人> 一步执行（或 --approve-commands --approved-by）"},
                         ensure_ascii=False, indent=2))
        return 0
    from .core_util import _resolve_command_approval
    _ok, _by = _resolve_command_approval(args)
    if not _ok:
        raise AuditError("运行被审计项目代码前必须确认确切命令：未同意时先用 --print-commands 展示；用户已同意时直接用 --approve <确认人>（或 --approve-commands --approved-by <确认人>）执行")
    args.approve_commands = True
    args.approved_by = _by
    approved_at = now_iso()
    cur_inst = _instrument_hashes(home, adir)
    steps_path_resolved = Path(args.steps).resolve()
    cur_inst["steps_hash"] = sha256_text(steps_path_resolved.read_text(encoding="utf-8"))
    cur_inst["steps_file"] = steps_path_resolved.name
    vdir = adir / "verification"
    compare_path = None
    if getattr(args, "compare", None):
        compare_path = Path(args.compare).resolve()
    elif args.label in {"after", "before"}:
        _other = "before" if args.label == "after" else "after"
        _cand = vdir / f"latest-{_other}.json"
        if _cand.exists():
            compare_path = _cand
    instrument_changes = []
    if compare_path is not None and compare_path.exists():
        prev_doc = load_json(compare_path)
        prev_inst = prev_doc.get("instrument") or {}
        for fld in ("rubric_hash", "acceptance_hash", "steps_hash", "plan_hash"):
            if prev_inst.get(fld) and cur_inst.get(fld) and prev_inst.get(fld) != cur_inst.get(fld):
                instrument_changes.append({"field": fld, "from": prev_inst.get(fld), "to": cur_inst.get(fld)})
        if instrument_changes and not getattr(args, "accept_instrument_change", False):
            raise AuditError("检测到审计仪器哈希变化（rubric/验收标准/验证步骤脚本/计划）: " + ", ".join(c["field"] for c in instrument_changes) + "；替换验证命令或修改口径后结果不可直接对比，如确认以新脚本/新口径继续请加 --accept-instrument-change（变化会记录在报告中）")
    changed, affected, known = _affected_context(adir)
    affected_all = changed | affected
    results = []
    started_at = now_iso()
    t0 = time.time()
    for i, st in enumerate(steps, 1):
        if not isinstance(st, dict):
            raise AuditError(f"第 {i} 个验证步骤不是对象")
        name = str(st.get("name") or f"step-{i}")
        cmd = st.get("cmd")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
            raise AuditError(f"步骤 {name} 的 cmd 必须是非空字符串数组（不经过 shell）")
        kind = st.get("kind", "test")
        expect = st.get("expect_exit", 0)
        if isinstance(expect, bool) or not isinstance(expect, int):
            raise AuditError(f"步骤 {name} 的 expect_exit 必须是整数")
        timeout = st.get("timeout", args.timeout)
        when = st.get("when_changed") or []
        if when and known and not any(_norm_rel_path(x) in affected_all for x in when):
            results.append({"name": name, "kind": kind, "status": "skipped_unaffected", "exit_code": None,
                            "expected_exit": expect, "when_changed": when, "duration_ms": 0,
                            "note": "变更未触及 when_changed 列出的文件或其下游，选择性回归跳过"})
            continue
        cwd = base_cwd / st["cwd"] if st.get("cwd") else base_cwd
        rec = {"name": name, "kind": kind, "cmd": cmd, "expected_exit": expect, "cwd": str(cwd)}
        t1 = time.time()
        try:
            proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout)
            rec["exit_code"] = proc.returncode
            out_tail, _ = redact_text((proc.stdout or "")[-1500:])
            err_tail, _ = redact_text((proc.stderr or "")[-1500:])
            rec["stdout_tail"] = out_tail
            rec["stderr_tail"] = err_tail
            rec["status"] = "passed" if proc.returncode == expect else "failed"
        except subprocess.TimeoutExpired:
            rec["exit_code"] = None
            rec["status"] = "timeout"
            rec["error"] = f"超时（>{timeout}s）"
            rec["stdout_tail"] = ""
            rec["stderr_tail"] = ""
        except FileNotFoundError as exc:
            rec["exit_code"] = None
            rec["status"] = "error"
            rec["error"] = f"命令不存在或不可执行: {exc}"
            rec["stdout_tail"] = ""
            rec["stderr_tail"] = ""
        except OSError as exc:
            rec["exit_code"] = None
            rec["status"] = "error"
            rec["error"] = str(exc)
            rec["stdout_tail"] = ""
            rec["stderr_tail"] = ""
        rec["duration_ms"] = int((time.time() - t1) * 1000)
        results.append(rec)
    executed = [r for r in results if r["status"] != "skipped_unaffected"]
    passed = all(r["status"] == "passed" for r in executed) if executed else True
    approval = {"approved_by": str(args.approved_by).strip(), "approved_at": approved_at}
    run = {"slug": slug, "label": args.label, "run_id": "v-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6],
           "started_at": started_at, "finished_at": now_iso(), "duration_ms": int((time.time() - t0) * 1000),
           "cwd": str(base_cwd), "passed": passed, "executed": len(executed),
           "skipped": len(results) - len(executed), "steps": results,
           "instrument": cur_inst, "instrument_changes": instrument_changes,
           "command_approval": approval,
           "model_channel": getattr(args, "model_channel", None) or "unspecified"}
    vdir.mkdir(parents=True, exist_ok=True)
    archive = vdir / f"{args.label}-{run['run_id']}.json"
    write_json(archive, run)
    write_json(vdir / f"latest-{args.label}.json", run)
    comparison = None
    verified = None
    if compare_path is not None:
        if not compare_path.exists():
            raise AuditError(f"对照验证文件不存在: {compare_path}")
        before = load_json(compare_path)
        bmap = {s["name"]: s for s in (before.get("steps") or [])}
        items = []
        regressions = []
        fixed = []
        for r in results:
            b = bmap.get(r["name"])
            if b is None:
                items.append({"step": r["name"], "before": None, "after": r["status"], "classification": "new_step"})
                continue
            bs, cs = b.get("status"), r["status"]
            if bs == "passed" and cs == "passed":
                cls = "still_passed"
            elif bs == "failed" and cs == "passed":
                cls = "fixed"
                fixed.append(r["name"])
            elif bs == "passed" and cs == "failed":
                cls = "regression"
                regressions.append(r["name"])
            elif bs == "failed" and cs == "failed":
                cls = "still_failing"
            else:
                cls = "changed"
            items.append({"step": r["name"], "before": bs, "before_exit": b.get("exit_code"),
                          "after": cs, "after_exit": r.get("exit_code"), "classification": cls})
        comparison = {"before_file": str(compare_path), "before_label": before.get("label"),
                      "before_passed": before.get("passed"), "after_passed": passed, "steps": items,
                      "fixed": fixed, "regressions": regressions, "regression": len(regressions) > 0}
        verified = bool(passed and not regressions)
    report = {
        "run": {k: run[k] for k in ("slug", "label", "run_id", "passed", "executed", "skipped", "steps")},
        "archive": str(archive), "compared_to": str(compare_path) if compare_path else None,
        "comparison": comparison, "verified": verified,
        "instrument": cur_inst, "instrument_changes": instrument_changes,
        "command_approval": approval, "model_channel": run["model_channel"],
    }
    exit_ok = bool(passed and (verified is not False))
    report["exit_ok"] = exit_ok
    if not exit_ok:
        report["failure_reason"] = "存在回归" if (comparison and comparison.get("regression")) else "验证步骤未全部通过或执行出错/超时"
    write_json(adir / "verification-report.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if exit_ok else 1
