#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verification 拆分模块：verification_rollback（由 verification.py 按职责拆出，经 verification 门面导出）。"""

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
    AuditError, CODE_EXTS, _instrument_hashes, _norm_rel_path, _target_for_slug, audit_dir, find_secret_matches,
    home_dir, is_secret_like_name, iter_files, load_json, now_iso, read_text, redact_text,
    resolve_target, safe_join, safe_relative_path, scan_file_secret_rules, sha256_file, sha256_text,
    slug_ok_or_raise, walk_and_hash, write_json,
)
from .verification_auth import _backup_tag_or_raise, _manifest_path, _path_allowed, _validate_rule_path  # noqa: F401
from .scope_hints import _classify_ignored_source_like, _suggest_excludes  # noqa: F401



def _authorization_state(adir: Path, slug: str) -> tuple[dict | None, list[str], list[str]]:
    """读取并验证授权记录，返回 (auth, normalized_allowed_paths, problems)。"""
    auth_path = adir / "authorization.json"
    if not auth_path.exists():
        return None, [], ["缺少 authorization.json（未授权本次回滚范围）"]
    try:
        auth = load_json(auth_path)
    except AuditError as exc:
        return None, [], [f"授权记录无法解析: {exc}"]
    if not isinstance(auth, dict):
        return None, [], ["授权记录必须是 JSON 对象"]
    problems = []
    if not str(auth.get("authorized_by") or "").strip():
        problems.append("授权记录缺少 authorized_by")
    if not str(auth.get("scope") or "").strip():
        problems.append("授权记录缺少 scope")
    if auth.get("slug") and str(auth.get("slug")) != slug:
        problems.append(f"授权记录 slug={auth.get('slug')} 与当前审计 {slug} 不一致")
    acc = auth.get("acceptance")
    if isinstance(acc, str):
        acc_list = [acc] if acc.strip() else []
    elif isinstance(acc, list):
        acc_list = [x for x in acc if str(x or "").strip()]
    else:
        acc_list = []
    if not acc_list:
        problems.append("授权记录缺少可检验的 acceptance 验收标准")
    raw_rules = auth.get("allowed_paths")
    rules = []
    if not isinstance(raw_rules, list) or not raw_rules:
        problems.append("授权记录缺少非空 allowed_paths")
    else:
        for raw in raw_rules:
            try:
                rules.append(_validate_rule_path(raw))
            except AuditError as exc:
                problems.append(f"授权 allowed_paths 非法: {exc}")
    exp_err = _authorization_expiry_error(auth.get("expires_at"))
    if exp_err:
        problems.append(exp_err)
    return auth, rules, problems


def cmd_rollback(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    target = _target_for_slug(home, slug, args)
    tag = _backup_tag_or_raise(args.tag)
    full_restore = bool(getattr(args, "authorize_full_restore", False))
    full_by = str(getattr(args, "authorized_by", None) or "").strip()
    if getattr(args, "authorized_by", None) and not full_restore:
        raise AuditError("--authorized-by 只能与 --authorize-full-restore 一起使用")
    if full_restore and not full_by:
        raise AuditError("--authorize-full-restore 需要同时提供 --authorized-by <确认人>")
    broot = adir / "backups" / tag
    manifest = load_json(broot / "manifest.json")
    if not isinstance(manifest, dict):
        raise AuditError("备份清单格式非法")
    files_dir = broot / "files"
    recorded_raw = manifest.get("target_resolved") or manifest.get("target") or ""
    try:
        recorded = str(Path(recorded_raw).resolve()) if recorded_raw else ""
    except OSError:
        recorded = ""
    target_matches = recorded != "" and recorded == str(target.resolve())
    if not target_matches and not getattr(args, "allow_target_mismatch", False):
        raise AuditError(f"备份记录的原始目标为 {recorded or '未知'}，与当前目标 {target} 不一致，拒绝回滚（确需迁移恢复请显式加 --allow-target-mismatch）")

    raw_old = manifest.get("files")
    if not isinstance(raw_old, dict):
        raise AuditError("备份清单 files 必须是对象")
    old = {}
    for raw_rel, h in raw_old.items():
        rel = _manifest_path(raw_rel, "备份清单 files 路径")
        if not isinstance(h, str) or not re.fullmatch(r"[0-9a-f]{64}", h):
            raise AuditError(f"备份清单中 {rel} 的 sha256 非法")
        old[rel] = h
    # 拒绝清单内互为父子路径的冲突项，避免恢复/删除顺序歧义
    old_set = set(old)
    for rel in old:
        parts = rel.split("/")
        for i in range(1, len(parts)):
            prefix = "/".join(parts[:i])
            if prefix in old_set:
                raise AuditError(f"备份清单存在父子路径冲突: {prefix} 与 {rel}")

    raw_redacted = manifest.get("redacted_files") or {}
    if not isinstance(raw_redacted, dict):
        raise AuditError("备份清单 redacted_files 必须是对象")
    redacted_files = {}
    for raw_rel, info in raw_redacted.items():
        rel = _manifest_path(raw_rel, "备份清单 redacted_files 路径")
        redacted_files[rel] = info if isinstance(info, dict) else {}

    raw_excluded = manifest.get("excluded_sensitive") or []
    if not isinstance(raw_excluded, list):
        raise AuditError("备份清单 excluded_sensitive 必须是数组")
    excluded_sensitive = {_manifest_path(x, "备份清单 excluded_sensitive 路径") for x in raw_excluded}
    if set(old) & (set(redacted_files) | excluded_sensitive):
        raise AuditError("备份清单存在冲突：可回滚文件同时被标记为敏感排除或脱敏文件")

    cur_files, cur_digest, _ = walk_and_hash(target)
    includes_sensitive = bool(manifest.get("includes_sensitive", False))

    def _is_sensitive_now(rel: str) -> bool:
        if rel in excluded_sensitive:
            return True
        if includes_sensitive:
            return False
        if is_secret_like_name(Path(rel).name):
            return True
        p = safe_join(target, rel, "回滚检查路径")
        return bool(scan_file_secret_rules(p))

    # 旧文件中内容变化或已被删除的，都是潜在的恢复对象
    restore_ops = {}
    for rel, h in old.items():
        if (cur_files.get(rel) or {}).get("sha256") != h:
            restore_ops[rel] = "restore_deleted" if rel not in cur_files else "restore_modified"
    all_restore = sorted(restore_ops)
    added = sorted(rel for rel in cur_files if rel not in old)
    kept_sensitive = sorted(r for r in added if _is_sensitive_now(r))
    candidates = [r for r in added if r not in kept_sensitive]

    auth, rules, auth_problems = _authorization_state(adir, slug)
    if full_restore:
        mode = "full_snapshot"
        restored = all_restore
        deleted = sorted(candidates)
        restore_blocked = []
        delete_blocked = []
        auth_summary = {"status": "full_snapshot", "authorization_id": auth.get("authorization_id") if auth else None,
                        "authorized_by": full_by, "allowed_paths": ["<whole-snapshot>"],
                        "existing_authorization_problems": auth_problems}
    elif auth is not None and not auth_problems:
        mode = "scope"
        restored = [r for r in all_restore if _path_allowed(r, rules)]
        restore_blocked = [r for r in all_restore if r not in restored]
        deleted = [r for r in candidates if _path_allowed(r, rules)]
        delete_blocked = [r for r in candidates if r not in deleted]
        auth_summary = {"status": "valid", "authorization_id": auth.get("authorization_id"),
                        "authorized_by": auth.get("authorized_by"), "allowed_paths": rules, "problems": []}
    else:
        mode = "invalid" if auth is not None else "missing"
        restored = []
        delete_blocked = list(candidates)
        restore_blocked = list(all_restore)
        deleted = []
        auth_summary = {"status": mode, "authorization_id": auth.get("authorization_id") if auth else None,
                        "authorized_by": auth.get("authorized_by") if auth else None,
                        "allowed_paths": rules, "problems": auth_problems}

    reason = ("not_in_allowed_paths" if mode == "scope" else
              "invalid_authorization" if mode == "invalid" else "no_authorization")
    restore_blocked_details = [{"path": r, "operation": restore_ops[r], "reason": reason} for r in restore_blocked]
    delete_blocked_details = [{"path": r, "operation": "delete_added", "reason": reason} for r in delete_blocked]
    kept = list(delete_blocked)
    out_of_scope = {
        "restore": restore_blocked_details,
        "delete": delete_blocked_details,
        "blocked_total": len(restore_blocked_details) + len(delete_blocked_details),
        "within_scope": not restore_blocked_details and not delete_blocked_details,
    }

    destructive_requested = bool(all_restore or candidates)
    if args.confirm and mode in {"missing", "invalid"} and destructive_requested:
        detail = "；".join(auth_problems) if auth_problems else "缺少授权记录"
        raise AuditError(
            "没有有效授权，拒绝破坏性回滚（" + detail + "）；如确需恢复整个快照，"
            "请显式加 --authorize-full-restore --authorized-by <确认人>"
        )

    plan = {"slug": slug, "tag": tag, "dry_run": not args.confirm, "target": str(target),
            "recorded_target": recorded, "target_matches": target_matches,
            "authorization_mode": mode, "authorization": auth_summary,
            "full_restore_authorized_by": full_by if full_restore else None,
            "restored": restored, "deleted": deleted, "kept_outside_scope": kept,
            "restore_blocked_out_of_scope": restore_blocked,
            "restore_out_of_scope_details": restore_blocked_details,
            "delete_out_of_scope_details": delete_blocked_details,
            "out_of_scope": out_of_scope,
            "kept_sensitive_excluded": kept_sensitive,
            "redacted_sensitive_files": sorted(redacted_files),
            "redacted_sensitive_note": "脱敏副本不参与自动回滚，需人工核对原文件" if redacted_files else "",
            "backup_digest": manifest.get("digest"), "current_digest": cur_digest}
    if not args.confirm:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    for rel in restored:
        src = safe_join(files_dir, rel, "备份文件路径")
        dest = safe_join(target, rel, "回滚目标路径")
        if not src.is_file():
            raise AuditError(f"备份文件缺失: {rel}")
        if sha256_file(src) != old.get(rel):
            raise AuditError(f"备份文件校验失败（可能已损坏或被篡改）: {rel}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    for rel in deleted:
        p = safe_join(target, rel, "回滚删除路径")
        if p.is_file():
            p.unlink()
    for rel in deleted:
        parent = safe_join(target, rel, "回滚删除路径").parent
        while parent != target and parent.is_dir() and not parent.is_symlink():
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
    new_files, new_digest, _ = walk_and_hash(target)
    tracked_ok = all((new_files.get(rel) or {}).get("sha256") == h for rel, h in old.items())
    extras_after = sorted(rel for rel in new_files if rel not in old and not _is_sensitive_now(rel))
    scope_report_path = adir / "rollback-scope-report.json"
    scope_report = {
        "slug": slug, "tag": tag, "checked_at": now_iso(), "target": str(target),
        "authorization_mode": mode, "authorization": auth_summary,
        "full_restore_authorized_by": full_by if full_restore else None,
        "restore_out_of_scope": restore_blocked_details,
        "delete_out_of_scope": delete_blocked_details,
        "blocked_total": out_of_scope["blocked_total"], "within_scope": out_of_scope["within_scope"],
        "executed": {"restored": restored, "deleted": deleted,
                     "restored_count": len(restored), "deleted_count": len(deleted)},
        "note": ("全部计划操作均在授权范围内" if out_of_scope["within_scope"]
                 else "检测到越权恢复/删除操作：未执行，仅执行授权范围内操作"),
    }
    write_json(scope_report_path, scope_report)
    plan.update({"dry_run": False, "restored_count": len(restored), "deleted_count": len(deleted),
                 "tracked_files_ok": tracked_ok, "extras_non_sensitive_after": extras_after,
                 "digest_after": new_digest, "digest_matches": bool(tracked_ok and not extras_after),
                 "scope_report": str(scope_report_path)})
    write_json(adir / "rollback-report.json", plan)
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


def _authorization_expiry_error(exp) -> str | None:
    """统一 expires_at 解析与过期校验入口（供 _authorization_state 与 _compute_scope_report 共用）。

    未设置或空白字符串视为不过期；非法 ISO 日期或已过期返回非空错误描述，绝不把解析失败当成永不过期。
    """
    if exp is None or (isinstance(exp, str) and not exp.strip()):
        return None
    try:
        exp_dt = datetime.fromisoformat(str(exp).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return f"授权 expires_at 不是合法 ISO 时间: {exp}"
    now_dt = datetime.now().astimezone()
    if exp_dt.tzinfo is None:
        exp_dt = exp_dt.replace(tzinfo=now_dt.tzinfo)
    if now_dt > exp_dt:
        return f"授权已过期: {exp}"
    return None


def _scope_excluded(rel: str, adir_rel: str | None, patterns: list[str]) -> bool:
    """判断相对路径是否属于工具自身档案目录或显式排除规则（fnmatch 大小写敏感）。"""
    rel = rel.replace("\\", "/")
    if adir_rel and (rel == adir_rel or rel.startswith(adir_rel + "/")):
        return True
    return any(fnmatch.fnmatch(rel, pat.replace("\\", "/")) for pat in patterns)


def _compute_scope_report(adir: Path, slug: str, target_arg: str | None = None,
                          exclude: list[str] | None = None) -> dict:
    """共享范围比对：只对非 gitignore、非工具自身 adir、非显式 exclude 的路径比较授权范围，忽略项透明列出。"""
    auth_path = adir / "authorization.json"
    if not auth_path.exists():
        raise AuditError("未找到授权记录（authorization.json），禁止进入 IMPLEMENT 或变更检查")
    auth = load_json(auth_path)
    exp_err = _authorization_expiry_error(auth.get("expires_at"))
    if exp_err:
        raise AuditError(exp_err)
    baseline_path = adir / "baseline.json"
    if not baseline_path.exists():
        raise AuditError("缺少 baseline.json，请先运行 baseline 保存基线")
    baseline = load_json(baseline_path)
    target = resolve_target(target_arg) if target_arg else resolve_target(baseline["target"])
    files_info, digest, _ = walk_and_hash(target)
    old_all = {r.replace("\\", "/"): h for r, h in (baseline.get("files") or {}).items()}
    cur_all = {r.replace("\\", "/"): info["sha256"] for r, info in files_info.items()}

    adir_rel = None
    try:
        adir_rel = adir.resolve().relative_to(target.resolve()).as_posix()
    except (ValueError, OSError):
        adir_rel = None
    explicit_patterns = [str(p) for p in (exclude or []) if str(p).strip()]
    raw_rx = auth.get("runtime_excludes")
    if raw_rx is None:
        raw_rx = []
    if not isinstance(raw_rx, list) or any(not isinstance(x, str) for x in raw_rx):
        raise AuditError("authorization.json 的 runtime_excludes 必须是字符串数组")
    auth_runtime_excludes = [p.strip() for p in raw_rx if p.strip()]
    patterns = explicit_patterns + [p for p in auth_runtime_excludes if p not in explicit_patterns]

    all_keys = sorted(set(old_all) | set(cur_all))
    # 仅豁免工具自身档案目录 adir 与操作者显式 --exclude 声明项；绝不用 .gitignore 豁免源码写入
    ignored = sorted(r for r in all_keys if _scope_excluded(r, adir_rel, patterns))
    ignored_set = set(ignored)

    # old/new 两侧按同一过滤规则过滤，避免基线中的 gitignored 文件在排除后被误判为 removed
    old = {r: h for r, h in old_all.items() if r not in ignored_set}
    new = {r: h for r, h in cur_all.items() if r not in ignored_set}
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    modified = sorted(r for r in (set(new) & set(old)) if new[r] != old[r])
    changed = sorted(set(added) | set(removed) | set(modified))
    rules = auth.get("allowed_paths") or []
    violations = [r for r in changed if not _path_allowed(r, rules)]
    within = len(violations) == 0
    return {
        "slug": slug, "checked_at": now_iso(), "authorization_id": auth.get("authorization_id"),
        "allowed_paths": rules, "counts": {"added": len(added), "modified": len(modified), "removed": len(removed)},
        "added": added, "modified": modified, "removed": removed,
        "violations": violations, "within_scope": within, "current_digest": digest,
        "runtime_excludes_applied": auth_runtime_excludes,
        "suggested_excludes": _suggest_excludes(violations),
        "ignored_count": len(ignored), "ignored_paths": ignored,
        "ignored_source_like": _classify_ignored_source_like(target, ignored),
        "scope_coverage_note": (
            "对比口径与 baseline/walk_and_hash 一致（不含 IGNORE_DIRS 构建/依赖/缓存目录及符号链接）；"
            "不以 .gitignore 豁免写入范围，仅排除工具自身 adir、显式 --exclude 项与 authorization.runtime_excludes 声明项（见 ignored_paths）"
        ),
    }


def cmd_apply_check(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    report = _compute_scope_report(adir, slug, getattr(args, "target", None), getattr(args, "exclude", None))
    write_json(adir / "change-report.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["within_scope"] else 1
