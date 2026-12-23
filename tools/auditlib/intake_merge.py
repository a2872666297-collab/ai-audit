#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""intake 合并与回滚：全门禁复核 + 防调包哈希 + 备份回滚点 + 合并后 score/validate 自动验证（失败自动恢复原文件）。"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import shutil
from pathlib import Path

from .core import AuditError, load_json, now_iso, safe_join, sha256_file, slug_ok_or_raise, write_json
from .review_common import _norm_identity, _validate_common
from .audit_misc import cmd_baseline
from .audit_ledger import cmd_ledger
from .scoring_engine import cmd_score
from .scoring_validate_cmd import cmd_validate
from .intake_base import (
    _append_jsonl, apply_items_to_tree, candidate_hash, intake_dir, load_record, save_record, touch,
)
from .intake_validate import verify_items

TARGET_REL_FILES = ("learning/glossary.jsonl", "learning/lessons.jsonl", "rubric/rubric.v1.json")
_SLUG_AUX_NAMES = ("scores.json", "self-review.json", "baseline.json", "manifest.json")


def _aux_rel_files(home: Path, slug: str) -> list[str]:
    out = [f"audits/{slug}/{n}" for n in _SLUG_AUX_NAMES if (home / "audits" / slug / n).is_file()]
    if (home / "audits" / "index.json").is_file():
        out.append("audits/index.json")
    return out


def _merge_blockers(home: Path, rec: dict) -> list[str]:
    blockers: list[str] = []
    if rec.get("status") != "candidate":
        blockers.append(f"当前状态为 {rec.get('status')}，只有 status=candidate 可合并")
        return blockers
    items = rec.get("items") or []
    cur_h = candidate_hash(items)
    if (rec.get("checks") or {}).get("passed") is not True:
        blockers.append("确定性核验未通过（checks.passed != true）")
    elif (rec.get("checks") or {}).get("candidate_hash") != cur_h:
        blockers.append("候选 items 在 check 后被修改（candidate_hash 不匹配），请重新 check")
    sb = rec.get("sandbox") or {}
    if sb.get("passed") is not True:
        blockers.append("沙盒评估未通过（sandbox.passed != true）")
    elif sb.get("candidate_hash") != cur_h:
        blockers.append("候选 items 与沙盒运行时不一致（candidate_hash 防调包拦截），请重新 sandbox")

    reviews = rec.get("reviews") or []
    latest = reviews[-1] if reviews else None
    if not latest:
        blockers.append("缺少独立复核记录（须先运行 auditkit intake review）")
    else:
        errs: list[str] = []
        _validate_common(latest, None, errs, f"复核记录 {latest.get('review_id')}")
        if _norm_identity(latest.get("author")) != _norm_identity(rec.get("author")):
            errs.append("复核记录 author 与候选 author 不一致")
        if errs:
            blockers.extend(errs)
        if latest.get("verdict") != "pass":
            blockers.append(f"最近一次复核结论为 {latest.get('verdict')}，非 pass")
        if latest.get("candidate_hash") != cur_h:
            blockers.append("最近一次复核针对的候选哈希与当前 items 不一致（防调包拦截）")

    # 合并前再跑一次实时查重与出处核验（防止 check/sandbox 之后库内新增了同名条目）
    live = verify_items(home, items, rec.get("source"), rec.get("quote"), exclude_intake_id=rec["id"])
    if not live["passed"]:
        blockers.extend(f"合并前复检失败: {e}" for e in live["errors"])
    return blockers


def _write_backup(home: Path, bdir: Path, rels: list[str], intake_id: str) -> dict:
    if bdir.exists():
        shutil.rmtree(bdir)
    bdir.mkdir(parents=True, exist_ok=True)
    meta = {}
    for rel in rels:
        src = safe_join(home, rel, "合并目标")
        existed = src.is_file()
        info = {"existed": existed}
        if existed:
            dst = safe_join(bdir, rel, "备份路径")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            info["sha256"] = sha256_file(dst)
        meta[rel] = info
    manifest = {"intake_id": intake_id, "home": str(home.resolve()), "created_at": now_iso(), "files": meta}
    write_json(bdir / "manifest.json", manifest)
    return manifest


def _restore_backup(home: Path, bdir: Path, manifest: dict) -> list[str]:
    if Path(manifest.get("home") or "").resolve() != home.resolve():
        raise AuditError(f"备份目标目录与当前 --home 不一致，拒绝恢复: {manifest.get('home')} != {home}")
    for rel, info in (manifest.get("files") or {}).items():
        dst = safe_join(home, rel, "恢复目标")
        if info.get("existed"):
            bsrc = safe_join(bdir, rel, "备份文件")
            expected = info.get("sha256")
            if sha256_file(bsrc) != expected:
                raise AuditError(f"备份文件 sha256 校验失败（可能被篡改），停止恢复: {rel}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bsrc, dst)
            if sha256_file(dst) != expected:
                raise AuditError(f"恢复后 sha256 校验不一致: {rel}")
        else:
            if dst.exists():
                dst.unlink()
    return sorted(manifest.get("files") or {})


def _post_verify(home: Path, slug: str) -> dict:
    adir = home / "audits" / slug
    do_baseline = (adir / "baseline.json").is_file()
    do_score = (adir / "scoring.json").is_file() and (adir / "acceptance.json").is_file()
    do_validate = do_score and (adir / "report.md").is_file()
    res = {"ran_baseline": do_baseline, "ran_score": do_score, "ran_validate": do_validate,
           "valid": True, "errors": [], "warnings": [], "ok": True}
    try:
        if do_baseline:
            with contextlib.redirect_stdout(io.StringIO()):
                cmd_baseline(argparse.Namespace(home=str(home), slug=slug, target=str(home)))
        if do_score:
            with contextlib.redirect_stdout(io.StringIO()):
                cmd_score(argparse.Namespace(home=str(home), slug=slug))
        if do_validate:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cmd_validate(argparse.Namespace(home=str(home), slug=slug))
            try:
                parsed = json.loads(buf.getvalue())
            except json.JSONDecodeError:
                parsed = {"valid": False, "errors": ["validate 输出非 JSON"], "warnings": []}
            res["valid"] = bool(rc == 0 and parsed.get("valid") is True)
            res["errors"] = parsed.get("errors") or []
            res["warnings"] = parsed.get("warnings") or []
    except AuditError as exc:
        res["valid"] = False
        res["errors"].append(str(exc))
    res["ok"] = res["valid"] and not any("score 失败" in e for e in res["errors"])
    return res


def _record_ledger(home: Path, slug: str, rec: dict, applied: dict, bdir: Path) -> str | None:
    sb = rec.get("sandbox") or {}
    tws = sb.get("test_wall_sec")
    latest = (rec.get("reviews") or [{}])[-1]
    entry = {
        "mode": "IMPLEMENT", "slug": slug, "intake_id": rec["id"],
        "review_id": latest.get("review_id"), "reviewer": latest.get("reviewer"),
        "test_wall_sec": tws if isinstance(tws, (int, float)) else None,
        "process_rounds": 1, "change_commands": None, "change_tokens": None,
        "process_cost_accuracy": "measured" if isinstance(tws, (int, float)) else "unknown",
        "input_token_accuracy": "unknown", "output_token_accuracy": "unknown",
        "cache_token_accuracy": "unknown", "external_cost_accuracy": "unknown",
        "external_cost": None, "external_api_calls": 0, "files_changed": applied["files_changed"],
        "note": f"intake 合并 {rec['id']}（test_wall_sec 为该候选沙盒实测 pytest+bench 壁钟）",
    }
    _append_jsonl(intake_dir(home) / "ledger.jsonl", [dict(entry, timestamp=now_iso())])
    if not (home / "audits" / slug).is_dir():
        return None
    lf = bdir / "ledger-entry.json"
    write_json(lf, entry)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cmd_ledger(argparse.Namespace(home=str(home), slug=slug, entry=str(lf), summary=False))
    try:
        return json.loads(buf.getvalue()).get("run_id")
    except json.JSONDecodeError:
        return None


def merge_candidate(home: Path, intake_id: str, slug: str = "ai-audit") -> int:
    rec = load_record(home, intake_id)
    slug_ok_or_raise(slug)
    blockers = _merge_blockers(home, rec)
    if blockers:
        print(json.dumps({"id": intake_id, "merged": False, "status": rec.get("status"), "blockers": blockers},
                         ensure_ascii=False, indent=2))
        return 1

    bdir = intake_dir(home) / "backups" / intake_id
    rels = sorted(set(TARGET_REL_FILES) | set(_aux_rel_files(home, slug)))
    manifest = _write_backup(home, bdir, rels, intake_id)
    applied = apply_items_to_tree(home, rec["items"], intake_id)
    verify = _post_verify(home, slug)

    if not verify["ok"]:
        restored = _restore_backup(home, bdir, manifest)
        rec.setdefault("merge_attempts", []).append({
            "at": now_iso(), "ok": False, "auto_rolled_back": True, "verify": verify, "applied": applied,
        })
        touch(rec, "merge_failed_auto_rollback", "；".join(verify["errors"][:3]))
        save_record(home, rec)
        print(json.dumps({
            "id": intake_id, "merged": False, "status": rec["status"], "auto_rolled_back": True,
            "restored_files": restored, "verify": verify,
            "note": "合并后校验未通过，已从备份恢复原文件；候选保持 candidate，修复后需重走沙盒与复核",
        }, ensure_ascii=False, indent=2))
        return 1

    latest = rec["reviews"][-1]
    ledger_run_id = _record_ledger(home, slug, rec, applied, bdir)
    rec["status"] = "merged"
    rec["merge"] = {
        "merged_at": now_iso(), "ok": True, "review_id": latest["review_id"], "reviewer": latest["reviewer"],
        "author": rec["author"], "applied": applied, "files_changed": applied["files_changed"],
        "backup_dir": bdir.relative_to(home).as_posix(), "post_merge_verify": verify,
        "ledger_run_id": ledger_run_id, "baseline_updated": verify["ran_baseline"],
        "rollback_command": f"python tools/auditkit.py intake rollback --id {intake_id} --confirm --approved-by <确认人>",
    }
    touch(rec, "merged", f"经 {latest['review_id']}（{latest['reviewer']}）独立复核通过后合并")
    save_record(home, rec)
    print(json.dumps({"id": intake_id, "status": "merged", "merged_at": rec["merge"]["merged_at"],
                      "applied": applied, "files_changed": rec["merge"]["files_changed"],
                      "post_merge_verify": verify, "ledger_run_id": ledger_run_id,
                      "rollback": rec["merge"]["rollback_command"]}, ensure_ascii=False, indent=2))
    return 0


def _read_only_validate(home: Path, slug: str) -> dict:
    adir = home / "audits" / slug
    if not ((adir / "scoring.json").is_file() and (adir / "scores.json").is_file() and (adir / "report.md").is_file()):
        return {"ran_validate": False, "valid": None}
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cmd_validate(argparse.Namespace(home=str(home), slug=slug))
    try:
        parsed = json.loads(buf.getvalue())
    except json.JSONDecodeError:
        return {"ran_validate": True, "valid": False}
    return {"ran_validate": True, "valid": bool(rc == 0 and parsed.get("valid") is True),
            "errors": parsed.get("errors") or []}


def rollback_intake(home: Path, intake_id: str, confirm: bool = False,
                    approved_by: str | None = None, reason: str | None = None,
                    slug: str = "ai-audit") -> int:
    rec = load_record(home, intake_id)
    if rec.get("status") != "merged" or not rec.get("merge"):
        raise AuditError(f"仅 status=merged 的候选可回滚（当前 {rec.get('status')}）")
    bdir = intake_dir(home) / "backups" / intake_id
    manifest = load_json(bdir / "manifest.json")
    if Path(manifest.get("home") or "").resolve() != home.resolve():
        raise AuditError("备份 manifest 记录的 home 与当前 --home 不一致，拒绝回滚")

    would_restore = sorted(rel for rel, i in manifest["files"].items() if i.get("existed"))
    would_remove = sorted(rel for rel, i in manifest["files"].items() if not i.get("existed"))
    if not confirm:
        print(json.dumps({"id": intake_id, "dry_run": True, "would_restore": would_restore,
                          "would_remove": would_remove,
                          "confirm_hint": "确认后加 --confirm --approved-by <确认人>"}, ensure_ascii=False, indent=2))
        return 0
    if not str(approved_by or "").strip():
        raise AuditError("执行回滚必须加 --approved-by <确认人>")

    restored = _restore_backup(home, bdir, manifest)
    post_val = _read_only_validate(home, slug)

    rec["status"] = "rolled_back"
    rec["rollback"] = {
        "rolled_back_at": now_iso(), "approved_by": str(approved_by).strip(), "reason": str(reason or ""),
        "restored_files": restored, "removed_files": would_remove, "post_rollback_validate": post_val,
    }
    touch(rec, "rolled_back", f"由 {approved_by} 确认回滚到合并前快照")
    save_record(home, rec)
    print(json.dumps({"id": intake_id, "status": "rolled_back", "restored_files": restored,
                      "removed_files": would_remove, "snapshot_restored_exact": True,
                      "post_rollback_validate": post_val},
                     ensure_ascii=False, indent=2))
    return 0
