#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证模块：授权、计划、备份、安全回滚、范围检查与验证步骤执行。"""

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

def _validate_rule_path(rule: str) -> str:
    r = _norm_rel_path(rule)
    if not r:
        raise AuditError("路径规则不能为空")
    if r.startswith("/") or re.match(r"^[A-Za-z]:", r) or ".." in r.split("/"):
        raise AuditError(f"只允许项目内相对路径，不得为绝对路径或包含 ..: {rule}")
    return r


def _path_allowed(rel: str, rules: list) -> bool:
    rel = _norm_rel_path(rel)
    for raw in rules or []:
        r = _norm_rel_path(raw)
        if not r:
            continue
        if r.endswith("/"):
            if rel.startswith(r):
                return True
        elif fnmatch.fnmatch(rel, r):
            return True
        elif rel == r or rel.startswith(r + "/"):
            return True
    return False


def cmd_authorize(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    entry = load_json(Path(args.entry).resolve())
    if not isinstance(entry, dict):
        raise AuditError("授权记录必须是 JSON 对象")
    scope = str(entry.get("scope") or "").strip()
    if not scope:
        raise AuditError("授权记录缺少 scope")
    raw_paths = entry.get("allowed_paths")
    if not isinstance(raw_paths, list) or not raw_paths:
        raise AuditError("授权记录必须提供非空的 allowed_paths 数组")
    allowed = [_validate_rule_path(x) for x in raw_paths]
    acc = entry.get("acceptance")
    if isinstance(acc, str):
        acc = [acc] if acc.strip() else []
    if not isinstance(acc, list) or not acc:
        raise AuditError("授权记录缺少可检验的 acceptance 验收标准")
    by = str(entry.get("authorized_by") or "").strip()
    if not by:
        raise AuditError("授权记录缺少 authorized_by")
    expires_at = entry.get("expires_at")
    if expires_at is not None:
        try:
            datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
        except ValueError:
            raise AuditError("expires_at 必须是 ISO 时间格式")
    auth_path = adir / "authorization.json"
    if auth_path.exists():
        old = load_json(auth_path)
        with (adir / "authorization-history.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(old, ensure_ascii=False) + "\n")
    record = {
        "authorization_id": "auth-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6],
        "slug": slug, "granted_at": now_iso(), "scope": scope, "allowed_paths": allowed,
        "acceptance": acc, "authorized_by": by, "expires_at": expires_at,
        "rollback_point": entry.get("rollback_point"), "note": entry.get("note", ""),
    }
    write_json(auth_path, record)
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0


def cmd_plan(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    entry = load_json(Path(args.entry).resolve())
    tasks = entry.get("tasks") if isinstance(entry, dict) else None
    if not isinstance(tasks, list) or not tasks:
        raise AuditError("计划文件必须包含非空 tasks 数组")
    auth_path = adir / "authorization.json"
    auth = load_json(auth_path) if auth_path.exists() else None
    seen = set()
    norm_tasks = []
    for i, t in enumerate(tasks, 1):
        if not isinstance(t, dict):
            raise AuditError(f"第 {i} 个任务不是对象")
        tid = str(t.get("id") or f"T{i}")
        if tid in seen:
            raise AuditError(f"任务 id 重复: {tid}")
        seen.add(tid)
        pr = t.get("priority")
        if pr not in {"P0", "P1", "P2", "P3"}:
            raise AuditError(f"任务 {tid} 的 priority 必须是 P0 / P1 / P2 / P3")
        title = str(t.get("title") or "").strip()
        if not title:
            raise AuditError(f"任务 {tid} 缺少 title")
        files = t.get("files")
        if not isinstance(files, list) or not files:
            raise AuditError(f"任务 {tid} 必须列出允许修改的 files")
        nfiles = []
        for f in files:
            nf = _validate_rule_path(f)
            if "*" in nf or "?" in nf:
                raise AuditError(f"任务 {tid} 的 files 需为具体文件路径（不含通配符）: {f}")
            nfiles.append(nf)
        verify = t.get("verification") or {}
        if not isinstance(verify, dict):
            raise AuditError(f"任务 {tid} 的 verification 必须是对象")
        norm_tasks.append({
            "id": tid, "priority": pr, "title": title, "finding_ref": t.get("finding_ref", ""),
            "files": nfiles, "minimal_change": t.get("minimal_change", ""),
            "simpler_alternative": t.get("simpler_alternative", ""),
            "verification": {"tests": list(verify.get("tests") or []), "replay": list(verify.get("replay") or []),
                             "regression": list(verify.get("regression") or [])},
            "acceptance": t.get("acceptance") or [], "rollback": t.get("rollback", ""),
            "defer_reason": t.get("defer_reason", ""),
        })
    if auth is not None:
        violations = [(t["id"], f) for t in norm_tasks for f in t["files"] if not _path_allowed(f, auth.get("allowed_paths", []))]
        if violations:
            raise AuditError("任务文件超出授权范围: " + ", ".join(f"{tid}:{f}" for tid, f in violations))
    counts = {p: sum(1 for t in norm_tasks if t["priority"] == p) for p in ("P0", "P1", "P2", "P3")}
    plan = {"slug": slug, "planned_at": now_iso(), "authorization_id": auth.get("authorization_id") if auth else None,
            "tasks": norm_tasks, "counts_by_priority": counts,
            "note": entry.get("note", "") if isinstance(entry, dict) else ""}
    write_json(adir / "plan.json", plan)
    print(json.dumps({"slug": slug, "tasks": len(norm_tasks), "counts_by_priority": counts,
                      "authorization_id": plan["authorization_id"], "file": str(adir / "plan.json")}, ensure_ascii=False, indent=2))
    return 0


BACKUP_TAG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,40}")


def _backup_tag_or_raise(tag: str) -> str:
    if not isinstance(tag, str) or not BACKUP_TAG_RE.fullmatch(tag):
        raise AuditError("备份标签只能包含字母、数字、点、下划线和连字符，且不能以符号开头")
    return tag


def _manifest_path(rel, what: str) -> str:
    """清单路径必须是规范的项目内相对 POSIX 路径。"""
    safe = safe_relative_path(rel, what)
    if rel != safe:
        raise AuditError(f"{what} 不是规范相对路径: {rel!r}")
    return safe


def _backup_redacted_copy(src: Path, dest: Path, rel: str, rules: list[str]) -> dict:
    """把含密钥的文本文件脱敏后存入备份；该副本只供参考，不参与自动回滚。"""
    raw = read_text(src)
    redacted, count = redact_text(raw)
    if find_secret_matches(redacted, rel):
        # 双重保险：任何残余命中都不落盘，避免规则变化造成泄漏
        redacted = "# [备份已脱敏：原文件疑似包含敏感信息，未保存原文]\n"
        count = 0
    dest.write_text(redacted, encoding="utf-8")
    return {"rules": rules, "rule_count": len(rules), "redactions": count,
            "sha256": sha256_file(dest), "restorable": False}


def cmd_backup(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    target = _target_for_slug(home, slug, args)
    tag = _backup_tag_or_raise(args.tag)
    broot = adir / "backups" / tag
    if broot.exists() and not args.force:
        raise AuditError(f"备份标签已存在: {tag}（如需覆盖请加 --force）")
    if broot.exists():
        shutil.rmtree(broot)
    files_dir = broot / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    redacted_files = {}
    excluded_sensitive = []
    excluded_details = []
    include_sensitive = bool(getattr(args, "include_sensitive", False))
    agg = hashlib.sha256()
    for p in iter_files(target):
        rel = safe_relative_path(p.relative_to(target).as_posix(), "待备份文件路径")
        if not include_sensitive and is_secret_like_name(p.name):
            # 默认不把 .env / 私钥 / 凭据文件复制进审计备份目录
            excluded_sensitive.append(rel)
            excluded_details.append({"path": rel, "reason": "sensitive_filename"})
            continue
        secret_rules = [] if include_sensitive else scan_file_secret_rules(p)
        if secret_rules:
            # 普通 config.json / settings.py 内部也可能含密钥：默认只保存脱敏副本，不保存可回滚原文
            dest = safe_join(files_dir, rel, "备份目标路径")
            dest.parent.mkdir(parents=True, exist_ok=True)
            redacted_files[rel] = _backup_redacted_copy(p, dest, rel, secret_rules)
            excluded_sensitive.append(rel)
            excluded_details.append({"path": rel, "reason": "content_secret", "rules": secret_rules})
            continue
        dest = safe_join(files_dir, rel, "备份目标路径")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)
        h = sha256_file(dest)
        files[rel] = h
        agg.update(rel.encode("utf-8"))
        agg.update(b"\0")
        agg.update(h.encode("ascii"))
        agg.update(b"\n")
    manifest = {"slug": slug, "tag": tag, "created_at": now_iso(), "target": str(target),
                "target_resolved": str(target.resolve()), "digest": agg.hexdigest(),
                "files_total": len(files), "files": files, "includes_sensitive": include_sensitive,
                "excluded_sensitive": sorted(excluded_sensitive),
                "excluded_sensitive_details": sorted(excluded_details, key=lambda x: x["path"]),
                "redacted_files": redacted_files}
    write_json(broot / "manifest.json", manifest)
    print(json.dumps({"slug": slug, "tag": tag, "files_total": len(files), "digest": manifest["digest"],
                      "excluded_sensitive": sorted(excluded_sensitive),
                      "redacted_sensitive": sorted(redacted_files),
                      "redacted_files_count": len(redacted_files),
                      "includes_sensitive": include_sensitive, "backup": str(broot)},
                     ensure_ascii=False, indent=2))
    return 0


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
    exp = auth.get("expires_at")
    if exp:
        try:
            exp_dt = datetime.fromisoformat(str(exp).replace("Z", "+00:00"))
            now_dt = datetime.now().astimezone()
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=now_dt.tzinfo)
            if now_dt > exp_dt:
                problems.append(f"授权已过期: {exp}")
        except ValueError:
            problems.append("授权 expires_at 不是合法 ISO 时间")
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


def cmd_apply_check(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    auth_path = adir / "authorization.json"
    if not auth_path.exists():
        raise AuditError("未找到授权记录（authorization.json），禁止进入 IMPLEMENT 或变更检查")
    auth = load_json(auth_path)
    exp = auth.get("expires_at")
    if exp:
        try:
            exp_dt = datetime.fromisoformat(str(exp).replace("Z", "+00:00"))
        except ValueError:
            exp_dt = None
        if exp_dt is not None:
            now_dt = datetime.now().astimezone()
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=now_dt.tzinfo)
            if now_dt > exp_dt:
                raise AuditError(f"授权已过期: {exp}")
    baseline_path = adir / "baseline.json"
    if not baseline_path.exists():
        raise AuditError("缺少 baseline.json，请先运行 baseline 保存基线")
    baseline = load_json(baseline_path)
    target = resolve_target(args.target) if getattr(args, "target", None) else resolve_target(baseline["target"])
    files_info, digest, _ = walk_and_hash(target)
    old = baseline.get("files") or {}
    new = {rel: info["sha256"] for rel, info in files_info.items()}
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    modified = sorted(r for r in (set(new) & set(old)) if new[r] != old[r])
    changed = sorted(set(added) | set(removed) | set(modified))
    rules = auth.get("allowed_paths") or []
    violations = [r for r in changed if not _path_allowed(r, rules)]
    within = len(violations) == 0
    report = {
        "slug": slug, "checked_at": now_iso(), "authorization_id": auth.get("authorization_id"),
        "allowed_paths": rules, "counts": {"added": len(added), "modified": len(modified), "removed": len(removed)},
        "added": added, "modified": modified, "removed": removed,
        "violations": violations, "within_scope": within, "current_digest": digest,
    }
    write_json(adir / "change-report.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if within else 1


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
                          "instructions": "向用户展示以上确切命令并取得明确同意后，加 --approve-commands --approved-by <确认人> 执行"},
                         ensure_ascii=False, indent=2))
        return 0
    if not getattr(args, "approve_commands", False) or not str(getattr(args, "approved_by", "") or "").strip():
        raise AuditError("运行被审计项目代码前必须确认确切命令：先执行 verify --slug <slug> --steps <file> --print-commands 展示命令，经用户明确同意后加 --approve-commands --approved-by <确认人> 再执行")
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
