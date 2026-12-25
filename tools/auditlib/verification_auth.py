#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verification 拆分模块：verification_auth（由 verification.py 按职责拆出，经 verification 门面导出）。"""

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


_UNIVERSAL_RUNTIME_EXCLUDES = {"*", "**", "**/*", "*/**", "/*", "**/**"}


def _runtime_exclude_problem(pat: str, allowed: list) -> str | None:
    """拒绝无差别通配或覆盖 allowed_paths 的 runtime_excludes，防止用运行期排除悄悄藏掉源码改动。"""
    p = _norm_rel_path(pat)
    if p in _UNIVERSAL_RUNTIME_EXCLUDES or p.rstrip("/") in ("*", "**"):
        return f"runtime_excludes 不允许无差别通配: {pat}"
    for rule in allowed or []:
        r = _norm_rel_path(rule)
        if not r:
            continue
        r_core = r.rstrip("/")
        if fnmatch.fnmatch(r_core, p) or fnmatch.fnmatch(r_core + "/x", p) or r_core == p:
            return f"runtime_excludes 与 allowed_paths 重叠（不得豁免已授权改动的路径）: {pat} 覆盖 {rule}"
    return None


def _scope_suggest(home: Path, slug: str, args) -> dict:
    """只读生成授权范围建议：按 baseline 与当前工作区差异列出候选 allowed_paths（不写授权）。"""
    adir = audit_dir(home, slug)
    baseline_path = adir / "baseline.json"
    if not baseline_path.exists():
        raise AuditError("缺少 baseline.json，无法给出授权范围建议（请先运行 baseline）")
    baseline = load_json(baseline_path)
    target = resolve_target(getattr(args, "target", None) or baseline["target"])
    files_info, _, _ = walk_and_hash(target)
    old_all = {r.replace("\\", "/"): h for r, h in (baseline.get("files") or {}).items()}
    cur_all = {r.replace("\\", "/"): info["sha256"] for r, info in files_info.items()}
    adir_rel = None
    try:
        adir_rel = adir.resolve().relative_to(target.resolve()).as_posix()
    except (ValueError, OSError):
        adir_rel = None
    patterns = [str(p) for p in (getattr(args, "exclude", None) or []) if str(p).strip()]
    # 与 _compute_scope_report 一致：已授权声明的 runtime_excludes 同样视为豁免，不重复建议为 allowed_paths
    auth_path = adir / "authorization.json"
    if auth_path.exists():
        try:
            auth_doc = load_json(auth_path)
        except Exception:
            auth_doc = {}
        rx = auth_doc.get("runtime_excludes") if isinstance(auth_doc, dict) else None
        if isinstance(rx, list):
            for p in rx:
                if isinstance(p, str) and p.strip() and p not in patterns:
                    patterns.append(p)

    def _skip(rel: str) -> bool:
        if adir_rel and (rel == adir_rel or rel.startswith(adir_rel + "/")):
            return True
        return any(fnmatch.fnmatchcase(rel, p.replace("\\", "/")) for p in patterns)

    old = {r: h for r, h in old_all.items() if not _skip(r)}
    new = {r: h for r, h in cur_all.items() if not _skip(r)}
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    modified = sorted(r for r in (set(new) & set(old)) if new[r] != old[r])
    changed = sorted(set(added) | set(modified) | set(removed))
    return {
        "slug": slug, "mode": "suggest", "suggestion_only": True, "target": str(target),
        "generated_at": now_iso(),
        "counts": {"added": len(added), "modified": len(modified), "removed": len(removed)},
        "suggested_allowed_paths": changed[:400], "truncated": len(changed) > 400,
        "removed_paths": removed[:100],
        "note": ("以上为按 baseline 与当前工作区差异生成的候选 allowed_paths（只读建议，不写授权）；"
                 "请人工剔除不应授权的文件后写入 authorize 的 entry，再用 auditkit authorize --entry 记录；"
                 "未跟踪运行期产物建议改用 entry.runtime_excludes 或在命令上加 --exclude，不要授权为源码路径。"),
    }


def cmd_authorize(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    if getattr(args, "suggest", False):
        print(json.dumps(_scope_suggest(home, slug, args), ensure_ascii=False, indent=2))
        return 0
    adir = audit_dir(home, slug)
    entry_path = getattr(args, "entry", None)
    if not entry_path:
        raise AuditError("authorize 需要 --entry FILE 或 --suggest")
    entry = load_json(Path(entry_path).resolve())
    if not isinstance(entry, dict):
        raise AuditError("授权记录必须是 JSON 对象")
    scope = str(entry.get("scope") or "").strip()
    if not scope:
        raise AuditError("授权记录缺少 scope")
    raw_paths = entry.get("allowed_paths")
    if not isinstance(raw_paths, list) or not raw_paths:
        raise AuditError("授权记录必须提供非空的 allowed_paths 数组")
    allowed = [_validate_rule_path(x) for x in raw_paths]
    raw_runtime = entry.get("runtime_excludes")
    if raw_runtime is None:
        raw_runtime = []
    if not isinstance(raw_runtime, list) or any(not isinstance(x, str) for x in raw_runtime):
        raise AuditError("runtime_excludes 必须是字符串数组（项目内相对路径通配，如 logs/*）")
    runtime_excludes = []
    for x in raw_runtime:
        if not x.strip():
            continue
        norm_x = _validate_rule_path(x)
        problem = _runtime_exclude_problem(norm_x, allowed)
        if problem:
            raise AuditError(problem)
        runtime_excludes.append(norm_x)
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
        "runtime_excludes": runtime_excludes,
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
    broot_resolved = broot.resolve()
    files = {}
    redacted_files = {}
    excluded_sensitive = []
    excluded_details = []
    include_sensitive = bool(getattr(args, "include_sensitive", False))
    agg = hashlib.sha256()
    for p in iter_files(target):
        try:
            p_res = p.resolve()
        except OSError:
            continue
        # v1.15（F-001）：默认 home 位于 target 内时，broot 已创建在 target 下；
        # 必须跳过正在写入的备份目录自身，否则会把 backups/<tag>/files 当源文件递归复制。
        if p_res == broot_resolved or broot_resolved in p_res.parents:
            continue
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
