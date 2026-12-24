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


def _match_hunk_at(lines: list[str], start: int, hunk_lines: list, fuzz_max: int):
    """返回 (context_mismatches, positions)；positions 为 [(tag, orig_idx_or_None, text, hunk_li)]。删除行 '-' 永不模糊放行。"""
    idx = start
    mm = 0
    positions = []
    for li, (tag, t) in enumerate(hunk_lines):
        if tag == "+":
            positions.append((tag, None, t, li))
            continue
        if idx >= len(lines):
            return None
        if lines[idx] == t:
            positions.append((tag, idx, lines[idx], li))
        else:
            if tag == "-" or fuzz_max <= 0:
                return None
            mm += 1
            if mm > fuzz_max:
                return None
            positions.append((tag, idx, lines[idx], li))  # 上下文模糊时保留原文件真实行，不制造伪上下文
        idx += 1
    return mm, positions


def _apply_hunks(orig_text: str, f: dict, path_label: str, allow_fuzz: bool = False) -> tuple[str, list[dict]]:
    nl_char = "\r\n" if "\r\n" in orig_text else "\n"
    lines = orig_text.splitlines()
    orig_nls = [True] * len(lines)
    if lines and not orig_text.endswith(("\n", "\r")):
        orig_nls[-1] = False
    new_lines: list[str] = []
    new_nls: list[bool] = []
    cursor = 0
    fuzz_records: list[dict] = []
    for h in f["hunks"]:
        expected = max(0, h["old_start"] - 1)
        ctx_len = sum(1 for tag, _ in h["lines"] if tag in (" ", "-"))
        nn_set = set(h.get("no_newline_at") or [])
        found = None
        matched_pos = None
        fuzz_mm = 0

        if ctx_len == 0:
            found = min(expected, len(lines))
            matched_pos = [(tag, None, t, li) for li, (tag, t) in enumerate(h["lines"]) if tag == "+"]
        else:
            # 1) 精确匹配：期望位置或 ±200 行内偏移（原行为完全不变）
            strict_cands = []
            for idx in [expected] + list(range(max(cursor, expected - 200), min(max(0, len(lines) - ctx_len), expected + 200) + 1)):
                if idx < cursor and idx != expected:
                    continue
                if 0 <= idx <= max(0, len(lines) - ctx_len):
                    m = _match_hunk_at(lines, idx, h["lines"], 0)
                    if m is not None:
                        strict_cands.append((idx, m[1]))
            if strict_cands:
                found, matched_pos = min(strict_cands, key=lambda x: (abs(x[0] - expected), x[0]))
            elif allow_fuzz:
                # 2) 有限上下文模糊匹配（最多 2 行上下文不一致，删除行仍严格匹配），按不一致数与距离择优
                fuzz_cands = []
                lo = max(cursor, expected - 300)
                hi = min(max(0, len(lines) - ctx_len), expected + 300)
                for idx in range(lo, hi + 1):
                    m = _match_hunk_at(lines, idx, h["lines"], 2)
                    if m is not None:
                        fuzz_cands.append((m[0], abs(idx - expected), idx, m[1]))
                if fuzz_cands:
                    best = min(fuzz_cands, key=lambda x: (x[0], x[1], x[2]))
                    fuzz_mm, found, matched_pos = best[0], best[2], best[3]

        if found is None or matched_pos is None:
            raise AuditError(f"补丁上下文与目标文件不匹配，拒绝强行应用: {path_label} (hunk 原行 {h['old_start']})")
        if found < cursor:
            raise AuditError(f"补丁 hunk 顺序重叠，拒绝应用: {path_label}")

        new_lines.extend(lines[cursor:found])
        new_nls.extend(orig_nls[cursor:found])
        cursor = found
        for tag, orig_idx, t, li in matched_pos:
            if tag == "+":
                new_lines.append(t)
                new_nls.append(li not in nn_set)
            elif tag == " ":
                new_lines.append(lines[orig_idx])
                orig_nl = orig_nls[orig_idx] if orig_idx < len(orig_nls) else True
                new_nls.append(False if li in nn_set else orig_nl)
                cursor = orig_idx + 1
            elif tag == "-":
                cursor = orig_idx + 1
        if fuzz_mm:
            fuzz_records.append({"path": path_label, "old_start": h["old_start"],
                                 "context_mismatches": fuzz_mm, "matched_offset": found - expected})
    new_lines.extend(lines[cursor:])
    new_nls.extend(orig_nls[cursor:])
    if not new_lines:
        return "", fuzz_records
    out = nl_char.join(new_lines) + (nl_char if new_nls[-1] else "")
    return out, fuzz_records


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
                "no_newline_at": [i for i in (h.get("no_newline_at") or []) if 0 <= i < len(rev_lines)],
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


def apply_unified_diff_to_tree(root: Path, diff_text: str, reverse: bool = False, allow_fuzz: bool = False) -> dict:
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
    fuzz_hunks: list[dict] = []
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
            body_lines: list[str] = []
            body_nls: list[bool] = []
            for h in f["hunks"]:
                nn_set = set(h.get("no_newline_at") or [])
                for li, (tag, t) in enumerate(h["lines"]):
                    if tag == "+":
                        body_lines.append(t)
                        body_nls.append(li not in nn_set)
            body = (("\n".join(body_lines) + ("\n" if body_nls[-1] else "")) if body_lines else "")
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(body.encode("utf-8"))
            changed.append(rel)
            continue

        if not src.is_file():
            raise AuditError(f"补丁要修改/删除的文件在副本中不存在: {old_rel}")
        with open(src, "r", encoding="utf-8", newline="") as fh_in:
            orig_text = fh_in.read()

        if f.get("is_deleted"):
            if f["hunks"]:
                _, fr = _apply_hunks(orig_text, f, rel, allow_fuzz=allow_fuzz)
                fuzz_hunks.extend(fr)
            src.unlink()
            changed.append(rel)
            continue

        patched, fr = _apply_hunks(orig_text, f, rel, allow_fuzz=allow_fuzz)
        fuzz_hunks.extend(fr)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(patched.encode("utf-8"))
        changed.append(rel)

    return {"applied_files": changed, "applied_count": len(changed), "binary_skipped": skipped_binary,
            "fuzz_count": len(fuzz_hunks), "fuzz_hunks": fuzz_hunks[:20]}
