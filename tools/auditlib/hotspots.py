#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""可选热点透镜：读 git 历史里“经常变 + 体积大”的文件，给排查顺序只读线索。

方法来自 CodeScene 公开的 Hotspots 指南：用文件行数近似复杂度、用改动频率近似投入，
找两者重叠的文件（https://docs.enterprise.codescene.io/versions/4.0.16/guides/technical/hotspots.html）。
这是对本工具已有确定性证据的补充，不是 CodeScene 产品、不是 Code Health、不计分，
也不能证明某个文件真的有缺陷。"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .core import (
    AuditError, CODE_EXTS, IGNORE_DIRS, _target_for_slug, audit_dir, count_lines,
    home_dir, is_test_path, now_iso, read_text, safe_join, safe_relative_path,
    slug_ok_or_raise, write_json,
)

METHOD_URL = "https://docs.enterprise.codescene.io/versions/4.0.16/guides/technical/hotspots.html"
SCHEMA = "hotspot-lens/v1"
_MARKER = "__AIAUDIT_COMMIT__"


def _git(target: Path, args: list[str], timeout: int = 90) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(target), *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )


def _unavailable(slug: str, target: Path, days: int, reason: str) -> dict:
    return {
        "schema": SCHEMA, "slug": slug, "target": str(target), "generated_at": now_iso(),
        "available": False, "reason": reason, "window_days": days,
        "advisory_only": True, "affects_scores": False, "affects_gate": False,
        "counts_as_shared_audit_evidence": False,
        "method": {
            "name": "CodeScene public Hotspots guide (adapted lens, not the CodeScene algorithm)",
            "source_url": METHOD_URL,
        },
        "hotspots": [], "not_measured": [
            "函数级圈复杂度", "跨文件共同修改耦合", "作者/团队分布", "缺陷率或真实业务损失",
        ],
        "note": "没有足够 git 历史时只报告不可用，不把 0 或猜测当热点结论，也不影响 A/B/C/S。",
    }


def analyze_hotspots(slug: str, target: Path, days: int = 180, limit: int = 15) -> dict:
    """只读分析 target 的 git 历史；返回可序列化透镜结果。"""
    if isinstance(days, bool) or not isinstance(days, int) or days < 1 or days > 3650:
        raise AuditError("hotspots --days 必须是 1 到 3650 的整数")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 100:
        raise AuditError("hotspots --limit 必须是 1 到 100 的整数")
    target = target.resolve()
    if not shutil.which("git"):
        return _unavailable(slug, target, days, "git_not_installed")
    try:
        inside = _git(target, ["rev-parse", "--is-inside-work-tree"])
        if inside.returncode != 0 or inside.stdout.strip().lower() != "true":
            return _unavailable(slug, target, days, "not_a_git_worktree")
        head_p = _git(target, ["rev-parse", "HEAD"])
        if head_p.returncode != 0:
            return _unavailable(slug, target, days, "no_commits")
        head = head_p.stdout.strip()
        git_version = (_git(target, ["--version"]).stdout.strip() or None)
        since_dt = datetime.now(timezone.utc) - timedelta(days=days)
        since = since_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        log_p = _git(
            target,
            ["-c", "core.quotepath=false", "log", "--no-merges", f"--since={since}", "--no-renames", "--numstat",
             f"--format={_MARKER}%x09%H%x09%ct"],
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return _unavailable(slug, target, days, "git_history_timeout")
    if log_p.returncode != 0:
        return _unavailable(slug, target, days, "git_history_failed: " + (log_p.stderr or "").strip()[:300])

    stats: dict[str, dict] = {}
    seen_in_commit: set[str] = set()
    commit_sha: str | None = None
    commit_ts = 0
    scanned_commits = 0
    for line in log_p.stdout.splitlines():
        if line.startswith(_MARKER + "\t"):
            parts = line.split("\t")
            commit_sha = parts[1] if len(parts) > 1 else None
            try:
                commit_ts = int(parts[2]) if len(parts) > 2 else 0
            except ValueError:
                commit_ts = 0
            seen_in_commit = set()
            scanned_commits += 1
            continue
        if not commit_sha or "\t" not in line:
            continue
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        added_raw, deleted_raw, path_text = parts
        if not path_text or path_text.startswith('"'):
            continue
        path_text = path_text.replace("\\", "/")
        try:
            path_text = safe_relative_path(path_text, "git 历史文件路径")
        except AuditError:
            continue
        if any(p in IGNORE_DIRS for p in path_text.split("/")):
            continue
        if Path(path_text).suffix.lower() not in CODE_EXTS or is_test_path(path_text):
            continue
        if added_raw == "-" or deleted_raw == "-":
            continue
        try:
            full = safe_join(target, path_text, "git 历史文件路径")
        except AuditError:
            continue
        if not full.is_file():
            continue
        if path_text not in seen_in_commit:
            seen_in_commit.add(path_text)
            ent = stats.setdefault(path_text, {
                "path": path_text, "commit_count": 0, "churn_added": 0, "churn_deleted": 0,
                "last_changed_ts": 0,
            })
            ent["commit_count"] += 1
            ent["last_changed_ts"] = max(ent["last_changed_ts"], commit_ts)
            ent["churn_added"] += 0 if added_raw == "-" else (int(added_raw) if added_raw.isdigit() else 0)
            ent["churn_deleted"] += 0 if deleted_raw == "-" else (int(deleted_raw) if deleted_raw.isdigit() else 0)

    rows = []
    for ent in stats.values():
        try:
            text = read_text(target / ent["path"])
            loc = count_lines(text)
        except (OSError, UnicodeError):
            loc = 0
        if loc <= 0:
            continue
        row = dict(ent)
        row["current_loc"] = loc
        row["hotspot_rank_index"] = round(ent["commit_count"] * math.log2(1 + loc), 3)
        row["last_changed_at"] = (
            datetime.fromtimestamp(ent["last_changed_ts"], timezone.utc).isoformat()
            if ent["last_changed_ts"] else None
        )
        row.pop("last_changed_ts", None)
        rows.append(row)
    rows.sort(key=lambda r: (-r["hotspot_rank_index"], -r["commit_count"], r["path"]))
    total = len(rows)
    return {
        "schema": SCHEMA, "slug": slug, "target": str(target), "generated_at": now_iso(),
        "available": True, "head": head, "git_version": git_version,
        "window": {"days": days, "since": since, "scanned_commits": scanned_commits},
        "advisory_only": True, "affects_scores": False, "affects_gate": False,
        "counts_as_shared_audit_evidence": False,
        "method": {
            "name": "CodeScene public Hotspots guide (adapted lens, not the CodeScene algorithm)",
            "source_url": METHOD_URL,
            "complexity_proxy": "当前文本行数 current_loc（不是 AST/圈复杂度）",
            "effort_proxy": "window 内非 merge commit 触达该文件的次数 commit_count",
            "ranking": "hotspot_rank_index = commit_count × log2(1 + current_loc)，仅用于本透镜排序",
        },
        "candidate_pool_count": total,
        "limit": limit,
        "hotspots": rows[:limit],
        "not_measured": [
            "函数级圈复杂度", "跨文件共同修改耦合", "作者/团队分布", "缺陷率或真实业务损失",
        ],
        "limitations": [
            "只看最近窗口内的主分支可达 git 历史；浅克隆、未提交改动、被重写的文件不在统计里。",
            "大文件更可能是改动集中处，但频繁改动也可能只是正常迭代；这是排查顺序线索，不是缺陷证据。",
            "测试文件、二进制文件、生成/忽略目录不计入；未解析 AST，行数只是 CodeScene 指南中的复杂度代理。",
        ],
        "note": "CodeScene 公开指南的方法线索，不是 CodeScene 产品结果/认证，不进入 A/B/C 评分或硬门禁。",
    }


def cmd_hotspots(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    target = _target_for_slug(home, slug, args)
    payload = analyze_hotspots(slug, target, days=int(args.days), limit=int(args.limit))
    out = audit_dir(home, slug) / "hotspots.json"
    write_json(out, payload)
    view = {
        "slug": slug, "out": str(out), "available": payload.get("available"),
        "advisory_only": True, "affects_scores": False, "affects_gate": False,
        "window": payload.get("window"), "candidate_pool_count": payload.get("candidate_pool_count"),
        "hotspots": [
            {k: h.get(k) for k in ("path", "commit_count", "current_loc", "churn_added",
                                   "churn_deleted", "hotspot_rank_index", "last_changed_at")}
            for h in payload.get("hotspots") or []
        ],
        "reason": payload.get("reason"),
        "note": payload.get("note"),
    }
    print(json.dumps(view, ensure_ascii=False, indent=2))
    return 0
