#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯标准库 unified diff 应用器：只用于系统临时目录的副本（严格拒绝路径穿越/符号链接，上下文严格匹配）。"""

from __future__ import annotations

from pathlib import Path

from .core import AuditError, is_secret_like_name, safe_join
from .change_diff import parse_unified_diff


def validate_diff_paths(parsed: dict) -> list[str]:
    """返回路径安全违规列表（含 ..、绝对路径、盘符、反斜杠、空段等）。"""
    from .core import safe_relative_path
    out: list[str] = []
    seen: set[str] = set()
    for f in parsed.get("files") or []:
        for key in ("path", "old_path"):
            p = f.get(key)
            if not p:
                continue
            try:
                safe_relative_path(p, "diff 路径")
            except AuditError as exc:
                msg = f"{p}: {exc}"
                if msg not in seen:
                    seen.add(msg)
                    out.append(msg)
    return out


def _apply_hunks(orig_text: str, f: dict, path_label: str) -> str:
    lines = orig_text.splitlines()
    had_trailing_nl = orig_text.endswith("\n")
    # 计算每个 hunk 相对于原文件的偏移
    new_lines: list[str] = []
    cursor = 0  # 已复制到的原文件行索引（0 基）
    search_offset_base = 0
    for h in f["hunks"]:
        expected = max(0, h["old_start"] - 1)
        context_and_del = [t for tag, t in h["lines"] if tag in (" ", "-")]
        ctx_len = len(context_and_del)

        def matches_at(idx: int) -> bool:
            if idx < 0 or idx + ctx_len > len(lines):
                return False
            k = 0
            for tag, t in h["lines"]:
                if tag == " ":
                    if lines[idx + k] != t:
                        return False
                    k += 1
                elif tag == "-":
                    if lines[idx + k] != t:
                        return False
                    k += 1
            return True

        found = None
        if ctx_len == 0:
            found = min(expected, len(lines))
        elif matches_at(expected):
            found = expected
        else:
            # 在邻近范围查找唯一匹配位置（支持 git diff 多 hunk 顺序偏移）
            candidates = []
            lo = max(cursor, expected - 200)
            hi = min(max(0, len(lines) - ctx_len), expected + 200)
            for idx in range(lo, hi + 1):
                if matches_at(idx):
                    candidates.append(idx)
            if len(candidates) == 1:
                found = candidates[0]
            elif len(candidates) > 1:
                nearest = min(candidates, key=lambda x: (abs(x - expected), x))
                found = nearest
            elif cursor <= expected <= len(lines) and matches_at(min(expected, max(0, len(lines) - ctx_len))):
                found = min(expected, max(0, len(lines) - ctx_len))

        if found is None:
            raise AuditError(f"补丁上下文与目标文件不匹配，拒绝强行应用: {path_label} (hunk 原行 {h['old_start']})")
        if found < cursor:
            raise AuditError(f"补丁 hunk 顺序重叠，拒绝应用: {path_label}")

        new_lines.extend(lines[cursor:found])
        cursor = found
        for tag, t in h["lines"]:
            if tag == " ":
                new_lines.append(t)
                cursor += 1
            elif tag == "-":
                cursor += 1
            elif tag == "+":
                new_lines.append(t)
    new_lines.extend(lines[cursor:])
    out = "\n".join(new_lines) + ("\n" if had_trailing_nl and new_lines else "")
    return out


def _reverse_parsed(parsed: dict) -> dict:
    rev_files = []
    for f in parsed.get("files") or []:
        rev_hunks = []
        for h in f.get("hunks") or []:
            rev_lines = []
            for tag, t in h["lines"]:
                nt = "-" if tag == "+" else ("+" if tag == "-" else tag)
                rev_lines.append([nt, t])
            rev_hunks.append({
                "old_start": h["new_start"], "old_count": h["new_count"],
                "new_start": h["old_start"], "new_count": h["old_count"], "lines": rev_lines,
            })
        was_new = bool(f.get("is_new"))
        was_deleted = bool(f.get("is_deleted"))
        is_new_r = was_deleted
        is_deleted_r = was_new
        # 反向时的源路径是原 new_path，目标路径是原 old_path（普通修改两者相同）
        src_path_r = f.get("new_path") if not was_deleted else f.get("path")
        dst_path_r = f.get("old_path") if not was_new else f.get("path")
        main_path = dst_path_r or src_path_r or f.get("path")
        rev_files.append({
            "path": main_path,
            "old_path": None if is_new_r else (src_path_r or main_path),
            "new_path": None if is_deleted_r else (dst_path_r or main_path),
            "is_new": is_new_r, "is_deleted": is_deleted_r, "is_binary": f.get("is_binary", False),
            "added": f.get("removed", 0), "removed": f.get("added", 0),
            "added_lines": [], "removed_lines": [], "hunks": rev_hunks,
        })
    return {"files": rev_files, "files_count": len(rev_files),
            "lines_added": parsed.get("lines_removed", 0), "lines_removed": parsed.get("lines_added", 0)}


def apply_unified_diff_to_tree(root: Path, diff_text: str, reverse: bool = False) -> dict:
    parsed = parse_unified_diff(diff_text)
    if reverse:
        parsed = _reverse_parsed(parsed)
    violations = validate_diff_paths(parsed)
    if violations:
        raise AuditError("补丁包含非法路径（疑似路径穿越），拒绝应用: " + "; ".join(violations[:5]))
    if parsed.get("files_count", 0) > 200:
        raise AuditError("单次沙盒补丁最多 200 个文件，请缩小改动范围")

    changed: list[str] = []
    skipped_binary = 0
    for f in parsed["files"]:
        rel = f["path"]
        old_rel = f.get("old_path") or rel
        if f.get("is_binary"):
            skipped_binary += 1
            continue
        if is_secret_like_name(Path(rel).name) or is_secret_like_name(Path(old_rel).name):
            raise AuditError(f"拒绝在疑似敏感文件上应用测试补丁: {rel}")
        dst = safe_join(root, rel, "补丁目标")
        src = safe_join(root, old_rel, "补丁源文件")

        if f.get("is_new"):
            if dst.exists():
                raise AuditError(f"补丁声明新建文件，但副本中已存在: {rel}")
            body = "\n".join(t for h in f["hunks"] for tag, t in h["lines"] if tag == "+")
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text((body + "\n") if body else "", encoding="utf-8")
            changed.append(rel)
            continue

        if not src.is_file():
            raise AuditError(f"补丁要修改/删除的文件在副本中不存在: {old_rel}")
        orig_text = src.read_text(encoding="utf-8")

        if f.get("is_deleted"):
            if f["hunks"]:
                _apply_hunks(orig_text, f, rel)  # 先校验上下文一致，不匹配则报错而不误删
            src.unlink()
            changed.append(rel)
            continue

        patched = _apply_hunks(orig_text, f, rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(patched, encoding="utf-8")
        changed.append(rel)

    return {"applied_files": changed, "applied_count": len(changed), "binary_skipped": skipped_binary}
