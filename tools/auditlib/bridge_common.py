#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨环境桥接公共层：工作目录解析、slug 防串档、目标登记表、只读摘要与静默调用现有命令。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .core import AuditError, TOOL_HOME, load_json, now_iso, resolve_target, slug_ok_or_raise, walk_and_hash, write_json

AI_AUDIT_HOME = TOOL_HOME.resolve()


def pick_python_interpreter(preferred: str | None = None) -> str:
    """挑选一个能独立运行 ai-audit（Python>=3.11）的解释器，优先不依赖 WorkBuddy 内置运行时。"""
    candidates: list[str] = []
    for c in (preferred, os.environ.get("AI_AUDIT_PYTHON")):
        if c and str(c).strip():
            candidates.append(str(c).strip())
    # 常见系统级 python 目录优先，再退回 PATH 上的 python / 当前解释器
    candidates.extend([
        str(Path.home() / "AppData" / "Local" / "Programs" / "Python" / "Python314" / "python.exe"),
        str(Path.home() / "AppData" / "Local" / "Programs" / "Python" / "Python313" / "python.exe"),
        str(Path.home() / "AppData" / "Local" / "Programs" / "Python" / "Python312" / "python.exe"),
        shutil.which("python") or "",
        sys.executable,
    ])
    seen = set()
    tool_py = AI_AUDIT_HOME / "tools" / "auditkit.py"
    for cand in candidates:
        if not cand:
            continue
        key = os.path.normcase(cand)
        if key in seen:
            continue
        seen.add(key)
        try:
            p = subprocess.run([cand, str(tool_py), "--version"], capture_output=True, text=True, timeout=8)
            if p.returncode == 0 and "auditkit" in (p.stdout or ""):
                return str(Path(cand).resolve())
        except (OSError, subprocess.SubprocessError):
            continue
    return sys.executable


def resolve_workspace_target(target_arg: str | None = None) -> Path:
    """显式传 --target 用该目录；不传则取调用方当前工作目录（cwd）作为目标项目。"""
    if target_arg and str(target_arg).strip():
        return resolve_target(str(target_arg))
    cwd = Path.cwd().resolve()
    if not cwd.is_dir():
        raise AuditError(f"当前工作目录不可用作目标项目: {cwd}")
    return cwd


def norm_path_key(target: Path) -> str:
    return os.path.normcase(str(target.resolve()))


def registry_path(home: Path) -> Path:
    return home / "audits" / "registry.json"


def load_registry(home: Path) -> dict:
    p = registry_path(home)
    if p.is_file():
        try:
            doc = load_json(p)
            if isinstance(doc, dict) and isinstance(doc.get("targets"), dict) and isinstance(doc.get("slugs"), dict):
                return doc
        except AuditError:
            pass
    return {"version": 1, "targets": {}, "slugs": {}}


def slug_for_target(home: Path, target: Path, requested: str | None = None) -> str:
    """显式 slug 校验并防覆盖他项目；默认 slug = 目录名清洗 + 路径短哈希，冲突自动加序号。"""
    reg = load_registry(home)
    tkey = norm_path_key(target)
    known = (reg.get("targets") or {}).get(tkey) or {}
    if known.get("slug"):
        if requested and requested != known["slug"]:
            slug_ok_or_raise(requested)
            other = (reg.get("slugs") or {}).get(requested)
            if other and other != tkey:
                raise AuditError(f"slug {requested} 已属于另一个项目 ({other})；请换一个 slug 或不传让工具自动生成")
            return requested
        return known["slug"]
    if requested:
        slug = slug_ok_or_raise(requested)
        other = (reg.get("slugs") or {}).get(slug)
        if other and other != tkey:
            raise AuditError(f"slug {slug} 已属于另一个项目 ({other})，拒绝混用档案")
        return slug

    import hashlib
    raw_stem = re.sub(r"[^A-Za-z0-9._-]+", "-", target.name).strip(".-_") or "project"
    if not raw_stem[0].isalnum():
        raw_stem = "p-" + raw_stem
    h = hashlib.sha256(tkey.encode("utf-8")).hexdigest()[:6]
    base = f"{raw_stem[:48]}-{h}".lower()
    slug = base
    n = 2
    while True:
        existing_target = (reg.get("slugs") or {}).get(slug)
        if not existing_target or existing_target == tkey:
            return slug_ok_or_raise(slug)
        slug = f"{base}-{n}"
        n += 1


def register_target(home: Path, slug: str, target: Path, kind: str) -> None:
    reg = load_registry(home)
    tkey = norm_path_key(target)
    now = now_iso()
    prev = reg["targets"].get(tkey) or {}
    rec = dict(prev)
    rec.update({"slug": slug, "target": str(target.resolve()), "last_seen_at": now})
    rec[f"last_{kind}_at"] = now
    rec.setdefault("first_seen_at", prev.get("first_seen_at") or now)
    reg["targets"][tkey] = rec
    reg["slugs"][slug] = tkey
    write_json(registry_path(home), reg)


def target_digest(target: Path) -> tuple[str, int]:
    files_info, digest, _ = walk_and_hash(target)
    return digest, len(files_info)


def quiet_call(fn, args) -> tuple[int, dict | str]:
    """在进程内调用现有 cmd_*（捕获其 print，避免污染外层 JSON/MCP stdout）。"""
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = int(fn(args) or 0)
    except AuditError:
        raise
    text = buf.getvalue().strip()
    try:
        return rc, (json.loads(text) if text else {})
    except json.JSONDecodeError:
        return rc, text


def find_import_cycles(nodes: list[str], edges: list[dict], max_cycles: int = 10) -> list[list[str]]:
    """Kahn 去源后，在残余子图中找简单环路径（迭代实现，无递归深度限制）。"""
    node_set = set(nodes)
    adj: dict[str, list[str]] = {n: [] for n in nodes}
    indeg: dict[str, int] = {n: 0 for n in nodes}
    for e in edges:
        a, b = e.get("from"), e.get("to")
        if a in node_set and b in node_set and b not in adj[a]:
            adj[a].append(b)
            indeg[b] += 1
    queue = [n for n in nodes if indeg[n] == 0]
    qi = 0
    while qi < len(queue):
        u = queue[qi]
        qi += 1
        for v in adj[u]:
            indeg[v] -= 1
            if indeg[v] == 0:
                queue.append(v)
    cyclic = {n for n in nodes if indeg[n] > 0}
    cycles: list[list[str]] = []
    seen_edges: set[tuple[str, str]] = set()
    for start in sorted(cyclic):
        if len(cycles) >= max_cycles:
            break
        # 从 start 沿残余图 DFS 找一条回到 start 的路径
        stack: list[tuple[str, list[str]]] = [(start, [start])]
        while stack and len(cycles) < max_cycles:
            cur, path = stack.pop()
            for nxt in sorted(adj[cur], reverse=True):
                if nxt not in cyclic:
                    continue
                if nxt == start and len(path) > 1:
                    cyc = path + [start]
                    key = (start, tuple(sorted(path)))
                    if key not in seen_edges:
                        seen_edges.add(key)
                        cycles.append(cyc)
                    break
                elif nxt not in path:
                    stack.append((nxt, path + [nxt]))
    return cycles
