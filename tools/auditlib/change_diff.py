#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""diff 采集与解析：支持 git diff（未提交/staged/base 区间+未跟踪新文件）与外部 .patch 文件解析。"""

from __future__ import annotations

import difflib
import hashlib
import re
import shutil
import subprocess
from pathlib import Path

from .core import AuditError

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/~^:@-]*$")


def _clean_git_path(raw: str) -> str | None:
    s = raw.strip()
    if not s:
        return None
    # 仅在制表符后紧跟 YYYY-MM-DD 时视为传统时间戳后缀剥离，避免截断文件名中真实的 tab
    s = re.sub(r"\t\d{4}-\d{2}-\d{2}.*$", "", s)
    if s == "/dev/null":
        return None
    if s.startswith('"') and s.endswith('"'):
        inner = s[1:-1]
        if "\\" in inner:
            try:
                inner = inner.encode("latin1", errors="ignore").decode("unicode_escape").encode("latin1", errors="ignore").decode("utf-8", errors="replace")
            except Exception:
                pass
        s = inner
    if s == "/dev/null":
        return None
    if s.startswith("a/") or s.startswith("b/"):
        s = s[2:]
    return s or None


def _finalize_entry(cur: dict) -> dict:
    old_p = cur.get("old_path")
    new_p = cur.get("path")
    is_new = bool(cur.get("new_file")) or old_p is None
    is_deleted = bool(cur.get("deleted_file")) or (new_p is None and old_p is not None)
    main_path = old_p if (new_p is None and old_p is not None) else new_p
    old_ln = 0
    new_ln = 0
    added_lines = []
    removed_lines = []
    clean_hunks = []
    for h in cur["hunks"]:
        old_ln = h["old_start"]
        new_ln = h["new_start"]
        hlines = []
        for tag, text in h["lines"]:
            hlines.append([tag, text])
            if tag == "+":
                added_lines.append({"line_no": new_ln, "text": text})
                new_ln += 1
            elif tag == "-":
                removed_lines.append({"line_no": old_ln, "text": text})
                old_ln += 1
            elif tag == " ":
                old_ln += 1
                new_ln += 1
        clean_hunks.append({
            "old_start": h["old_start"], "old_count": h["old_count"],
            "new_start": h["new_start"], "new_count": h["new_count"], "lines": hlines,
            "no_newline_at": list(h.get("no_newline_at") or []),
        })
    return {
        "path": main_path, "old_path": old_p, "new_path": new_p,
        "is_new": is_new, "is_deleted": is_deleted, "is_binary": bool(cur.get("is_binary")),
        "added": len(added_lines), "removed": len(removed_lines),
        "added_lines": added_lines, "removed_lines": removed_lines, "hunks": clean_hunks,
    }


def parse_unified_diff(text: str) -> dict:
    files: list[dict] = []
    cur: dict | None = None
    cur_hunk: dict | None = None

    def flush_cur():
        nonlocal cur
        if cur is not None:
            files.append(_finalize_entry(cur))
            cur = None

    raw_lines = (text or "").splitlines()
    has_diff_marker = any(l.startswith(("diff --git ", "--- ", "@@ ")) for l in raw_lines[:50])
    if text.strip() and not has_diff_marker:
        raise AuditError("提供的 --diff 内容不像 unified diff（缺少 ---/+++ 或 diff --git 头）")

    for line in raw_lines:
        if line.startswith("diff --git "):
            flush_cur()
            cur = {"hunks": [], "old_path": None, "path": None, "new_file": False, "deleted_file": False}
            cur_hunk = None
            m = re.match(r'^diff --git ("?[ab]/.*?) ("?[ab]/.*?)$', line)
            if m:
                cur["old_path"] = _clean_git_path(m.group(1))
                cur["path"] = _clean_git_path(m.group(2))
            continue
        if cur is not None and line.startswith("new file mode"):
            cur["new_file"] = True
            cur_hunk = None
            continue
        if cur is not None and line.startswith("deleted file mode"):
            cur["deleted_file"] = True
            cur_hunk = None
            continue
        if cur is not None and line.startswith("rename from "):
            cur["old_path"] = _clean_git_path(line[len("rename from "):])
            continue
        if cur is not None and line.startswith("rename to "):
            cur["path"] = _clean_git_path(line[len("rename to "):])
            continue
        if cur is not None and (line.startswith("Binary files") or line.startswith("GIT binary patch")):
            cur["is_binary"] = True
            cur_hunk = None
            continue
        if line.startswith("--- "):
            if cur is not None and (cur["hunks"] or cur.get("_saw_header")):
                flush_cur()
                cur = {"hunks": [], "old_path": None, "path": None, "new_file": False, "deleted_file": False, "_saw_header": True}
            elif cur is None:
                cur = {"hunks": [], "old_path": None, "path": None, "new_file": False, "deleted_file": False, "_saw_header": True}
            cur["old_path"] = _clean_git_path(line[4:])
            if cur["old_path"] is None and line[4:].split("\t", 1)[0].strip() == "/dev/null":
                cur["new_file"] = True
            cur_hunk = None
            continue
        if line.startswith("+++ ") and cur is not None:
            cur["path"] = _clean_git_path(line[4:])
            if cur["path"] is None and line[4:].split("\t", 1)[0].strip() == "/dev/null":
                cur["deleted_file"] = True
            cur["_saw_header"] = True
            cur_hunk = None
            continue
        m = _HUNK_RE.match(line)
        if m and cur is not None:
            cur_hunk = {
                "old_start": int(m.group(1)), "old_count": int(m.group(2) or 1),
                "new_start": int(m.group(3)), "new_count": int(m.group(4) or 1), "lines": [],
            }
            cur["hunks"].append(cur_hunk)
            continue
        if cur_hunk is not None and cur is not None:
            if line.startswith(("+", "-", " ")):
                cur_hunk["lines"].append([line[0], line[1:]])
            elif line == "" and not cur_hunk["lines"]:
                continue
            elif line.startswith("\\"):
                if cur_hunk["lines"]:
                    nn = cur_hunk.setdefault("no_newline_at", [])
                    li = len(cur_hunk["lines"]) - 1
                    if li not in nn:
                        nn.append(li)
                continue
            else:
                cur_hunk = None
            continue
    flush_cur()
    files = [f for f in files if f["path"] or f["old_path"] or f["is_binary"]]
    for f in files:
        if not f["path"]:
            f["path"] = f["old_path"]
    total_added = sum(f["added"] for f in files)
    total_removed = sum(f["removed"] for f in files)
    return {"files": files, "files_count": len(files), "lines_added": total_added, "lines_removed": total_removed}


def _git_path_token(p: str) -> str:
    """按 git C 风格对含制表符/引号/反斜杠/换行的路径加引号转义，普通路径原样返回。"""
    if any(ch in p for ch in ("\t", '"', "\\", "\n", "\r")):
        esc = (p.replace("\\", "\\\\").replace('"', '\\"')
               .replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r"))
        return '"' + esc + '"'
    return p


def _untracked_diffs(target: Path, limit: int = 50, max_bytes: int = 500_000,
                     exclude: set[str] | None = None) -> tuple[str, list[str]]:
    proc = subprocess.run(["git", "-C", str(target), "ls-files", "--others", "--exclude-standard", "-z"],
                          capture_output=True, timeout=30)
    if proc.returncode != 0:
        return "", []
    raw_names = (proc.stdout or b"").decode("utf-8", errors="replace").split("\x00")
    chunks: list[str] = []
    included: list[str] = []
    skip = set(exclude or ())
    for rel in sorted(x for x in raw_names if x):
        if len(included) >= limit:
            break
        if rel in skip:
            continue
        p = target / rel
        try:
            if not p.is_file() or p.is_symlink() or p.stat().st_size > max_bytes:
                continue
            raw = p.read_bytes()
            if b"\x00" in raw[:8192]:
                continue
            text = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        a_tok, b_tok = _git_path_token(f"a/{rel}"), _git_path_token(f"b/{rel}")
        blob_id = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()[:7]
        head_lines = [f"diff --git {a_tok} {b_tok}", "new file mode 100644", f"index 0000000..{blob_id}"]
        if text:
            udiff = list(difflib.unified_diff([], text.splitlines(), fromfile="/dev/null", tofile=b_tok, n=3, lineterm=""))
            if not text.endswith("\n"):
                plus_idx = [i for i in range(2, len(udiff)) if udiff[i].startswith("+")]
                if plus_idx:
                    udiff.insert(plus_idx[-1] + 1, "\\ No newline at end of file")
            chunks.append("\n".join(head_lines + udiff) + "\n")
        else:
            # git 原生空文件补丁（index 0000000..e69de29）：git apply 与内部应用器均创建 0 字节文件
            chunks.append("\n".join(head_lines) + "\n")
        included.append(rel)
    return "".join(chunks), included


def collect_git_diff(target: Path, staged: bool = False, base: str | None = None) -> tuple[str, dict]:
    if not shutil.which("git"):
        raise AuditError("未找到 git 可执行文件；请用 --diff 指定补丁文件或 --proposal 指定方案文件")
    inside = subprocess.run(["git", "-C", str(target), "rev-parse", "--is-inside-work-tree"],
                            capture_output=True, text=True, timeout=20)
    if inside.returncode != 0 or (inside.stdout or "").strip() != "true":
        raise AuditError(f"目标目录不是 git 仓库: {target}；请改用 --diff FILE 或 --proposal FILE")
    if base:
        if base.startswith("-") or not _SAFE_REF_RE.match(base):
            raise AuditError(f"非法或不安全的 --base 引用: {base!r}")

    meta: dict = {"mode": "staged" if staged else ("base" if base else "working"), "untracked_files": []}
    if staged:
        argv = ["git", "-C", str(target), "diff", "--cached", "--no-color", "--no-ext-diff"]
        p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        if p.returncode != 0:
            raise AuditError(f"git diff --cached 失败: {(p.stderr or '')[:300]}")
        return p.stdout or "", meta

    if base:
        argv = ["git", "-C", str(target), "diff", "--no-color", "--no-ext-diff", base, "--"]
        p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        if p.returncode != 0:
            raise AuditError(f"git diff {base} 失败: {(p.stderr or '')[:300]}")
        diff_out = p.stdout or ""
        # v1.15（F-002）：显式 --base 也必须带上本地未跟踪新文件（git diff 不含 untracked）；
        # 排除已在 git diff 出现的路径，防止 tracked→rm --cached 等场景重复计入同一文件。
        # v1.15.1：用 git --name-only -z 取精确路径，避免 core.quotepath 八进制转义（"a/\344..."）
        # 或路径含空格 / " b/" 时正则失配导致同名文件重复计入。
        np = subprocess.run(
            ["git", "-C", str(target), "-c", "core.quotepath=false", "diff", "--name-only", "-z",
             "--no-color", "--no-ext-diff", base, "--"],
            capture_output=True, timeout=30,
        )
        if np.returncode == 0:
            seen = {x for x in (np.stdout or b"").decode("utf-8", errors="replace").split("\x00") if x}
        else:
            seen = {
                p for f in parse_unified_diff(diff_out)["files"]
                for p in (f.get("old_path"), f.get("path")) if p
            }
        ut_diff, ut_names = _untracked_diffs(target, exclude=seen)
        meta["untracked_files"] = ut_names
        return diff_out + ut_diff, meta

    head = subprocess.run(["git", "-C", str(target), "rev-parse", "--verify", "HEAD"], capture_output=True, timeout=15)
    if head.returncode == 0:
        p = subprocess.run(["git", "-C", str(target), "diff", "--no-color", "--no-ext-diff", "HEAD", "--"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        out = p.stdout or ""
    else:
        p1 = subprocess.run(["git", "-C", str(target), "diff", "--cached", "--no-color", "--no-ext-diff", "--"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        p2 = subprocess.run(["git", "-C", str(target), "diff", "--no-color", "--no-ext-diff", "--"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        out = (p1.stdout or "") + (p2.stdout or "")
    ut_diff, ut_names = _untracked_diffs(target)
    meta["untracked_files"] = ut_names
    return out + ut_diff, meta
