#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""structure_health：deepchecks 的结构健康启发式线索（机械拆分/重复代码块/零引用顶层定义/行数门禁线索）。

纯标准库；启发式线索不计分、不改 complete 门槛（见 AGENTS.md §3.5）。
"""

from __future__ import annotations

import ast
import hashlib
import re

from pathlib import Path
from .core import CODE_EXTS, count_lines, read_text


_PART_FILE_RE = re.compile(r"^(?P<stem>.+?)[._-]part[._-]?(?P<num>\d{1,3})(?P<ext>\.[A-Za-z0-9]+)$", re.I)
_LINE_GATE_RE = re.compile(
    r"(?:\b(?:FILE_SIZE_LIMIT|MAX_LINES|LINE_LIMIT|MAX_FILE_LINES|max_lines)\b\s*[:=]\s*\d{2,4}\b)"
    r"|(?:\blines?\s*<=?\s*\d{3,4}\b)")
_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_DUP_WINDOW = 12
_STRUCT_NOISE_SEGMENTS = {"tmp", "temp", ".tmp", ".pytest_tmp", ".pytest-tmp", "pytest_tmp", ".tmp-probe",
                          "pytest-precommit", ".pytest-cache", ".pytest_cache",
                          "archive", "archives", "backup", "backups", "snapshot", "snapshots", "vendor", "vendored",
                          "third_party", "third-party", "solution-package"}


def _struct_noise_path(rel: str) -> bool:
    """结构线索跳过隐藏/工具目录（.workbuddy/.agents/.github 等）与测试/临时副本目录，避免把拷贝噪声当重复代码或死代码。"""
    segs = [s.lower() for s in rel.replace("\\", "/").split("/")[:-1]]
    return any(s in _STRUCT_NOISE_SEGMENTS or s.startswith(".") for s in segs)


def _norm_struct_line(s: str) -> str | None:
    s = s.strip()
    if not s or len(s) < 8:
        return None
    if s.startswith(("#", "//", "/*", "*", "*/", "<!--")):
        return None
    if s in ("{", "}", "};", ");", "],", "})", "});") or set(s) <= set("{}();,[]= "):
        return None
    if re.match(r"^(?:import|from|export\s+(?:\*|\{)|package|using)\b", s):
        return None
    s = re.sub(r"\s+", " ", s)
    return s if len(s) >= 8 else None


def _extract_top_level_defs(rel: str, text: str) -> list:
    """返回 [(name, lineno)]：Python 用 AST 顶层定义；JS/TS 用行正则粗提取（启发式）。"""
    out = []
    ext = Path(rel).suffix.lower()
    if ext == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return out
        exported = set()
        for node in getattr(tree, "body", []):
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets):
                if isinstance(node.value, (ast.List, ast.Tuple)):
                    for elt in node.value.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            exported.add(elt.value)
        for node in getattr(tree, "body", []):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                nm = node.name
                if nm.startswith("__") and nm.endswith("__"):
                    continue
                if getattr(node, "decorator_list", None):
                    continue  # 装饰器通常注册为路由/CLI/钩子入口，保守不列为零引用候选
                if nm in exported:
                    continue
                out.append((nm, node.lineno))
        return out
    if ext in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
        pats = (
            re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\("),
            re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)\b"),
            re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)"),
        )
        for i, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith("export "):
                continue  # 导出项是公共入口，不当作零引用死代码候选
            for pat in pats:
                m = pat.match(line)
                if m:
                    nm = m.group(1)
                    if not (nm.startswith("__") and nm.endswith("__")):
                        out.append((nm, i))
                    break
        return out
    return out


def _structure_health_payload(target: Path, code_rels: list, files: list, lines: dict, excluded_tops: set) -> dict:
    """结构健康确定性线索（启发式，不计分不改门槛）：机械拆分、重复代码块、零引用顶层定义、行数门禁线索。"""
    out = {
        "heuristic": True,
        "note": ("以下为可选确定性线索（启发式，不计分、不改 complete 门槛）；必须在评分/报告里反证后决定 "
                 "KEEP/SIMPLIFY/REMOVE，不能直接当作缺陷扣分。禁止为过“行数硬线”而机械切分 .part-NN 文件。"),
    }
    # 1) 机械拆分：同目录同 stem 的 *.part-NN.* 序列
    part_groups: dict = {}
    for f in files:
        rel = f["rel"]
        if _struct_noise_path(rel):
            continue
        base = rel.rsplit("/", 1)[-1]
        m = _PART_FILE_RE.match(base)
        if not m:
            continue
        d = rel.rsplit("/", 1)[0] if "/" in rel else ""
        key = (d, m.group("stem").lower(), m.group("ext").lower())
        part_groups.setdefault(key, []).append({"path": rel, "num": m.group("num")})
    def _part_lines(rel: str) -> int:
        if rel in lines:
            return lines[rel]
        try:
            return count_lines(read_text(target / rel, limit=600_000))
        except Exception:
            return 0

    mech = []
    for (d, stem, ext), rows in part_groups.items():
        if len(rows) < 2:
            continue
        rows_sorted = sorted(rows, key=lambda x: (int(x["num"]), x["path"]))
        mech.append({
            "stem": (d + "/" if d else "") + stem + ext, "part_count": len(rows_sorted),
            "lines_total": sum(_part_lines(r["path"]) for r in rows_sorted),
            "parts": [r["path"] for r in rows_sorted][:12],
        })
    mech.sort(key=lambda x: (-x["part_count"], x["stem"]))
    out["mechanical_split"] = {
        "group_count": len(mech), "file_count": sum(g["part_count"] for g in mech),
        "lines_total": sum(g["lines_total"] for g in mech), "groups": mech[:20], "truncated": len(mech) > 20,
    }

    struct_rels = [r for r in code_rels if not _struct_noise_path(r)]
    text_cache: dict = {}
    for rel in struct_rels:
        text_cache[rel] = read_text(target / rel, limit=400_000)

    # 2) 重复代码块：规范化 12 行滑窗（忽略空行/注释/import/纯括号），命中窗口向后延伸成最大重复块并按覆盖区间去重
    win_hashes: dict = {}
    line_nos: dict = {}
    scanned = 0
    for rel in struct_rels:
        if lines.get(rel, 0) < _DUP_WINDOW:
            continue
        rows = []
        for lineno, raw in enumerate(text_cache.get(rel, "").splitlines(), 1):
            n = _norm_struct_line(raw)
            if n is not None:
                rows.append((lineno, n))
        if len(rows) < _DUP_WINDOW:
            continue
        scanned += 1
        hs = []
        for i in range(0, len(rows) - _DUP_WINDOW + 1):
            chunk = "\n".join(x[1] for x in rows[i:i + _DUP_WINDOW])
            hs.append(hashlib.sha1(chunk.encode("utf-8")).hexdigest())
        win_hashes[rel] = hs
        line_nos[rel] = [x[0] for x in rows]
    hash_map: dict = {}
    for rel, hs in win_hashes.items():
        for i, h in enumerate(hs):
            hash_map.setdefault(h, []).append((rel, i))
    raw_groups = [occ for occ in hash_map.values() if len(occ) >= 2]
    raw_groups.sort(key=lambda o: (-len(o), o[0][0], o[0][1]))
    accepted: list = []
    covered: dict = {}
    max_process = 400
    max_groups = 50
    capped = len(raw_groups) > max_process
    for occ in raw_groups[:max_process]:
        # 快速跳过：所有出现位置的起始行都已被已接受块覆盖（同一重复块的移位窗口）
        if all(any(cs <= line_nos[rel][i] <= ce for cs, ce in covered.get(rel, [])) for rel, i in occ):
            continue
        # 向后延伸：所有出现位置的下一个窗口哈希仍彼此相同 -> 命中块更长
        ext = 0
        while True:
            nxt = ext + 1
            b_rel, b_i = occ[0]
            if b_i + nxt >= len(win_hashes[b_rel]):
                break
            common = win_hashes[b_rel][b_i + nxt]
            ok = True
            for rel, i in occ[1:]:
                hs = win_hashes[rel]
                if i + nxt >= len(hs) or hs[i + nxt] != common:
                    ok = False
                    break
            if not ok:
                break
            ext = nxt
        starts = [(rel, line_nos[rel][i], line_nos[rel][i + ext + _DUP_WINDOW - 1]) for rel, i in occ]

        def _overlap_ratio(rel: str, s: int, e: int) -> float:
            cov = covered.get(rel, [])
            if not cov:
                return 0.0
            total = 0
            for cs, ce in cov:
                lo, hi = max(s, cs), min(e, ce)
                if hi >= lo:
                    total += hi - lo + 1
            return min(1.0, total / max(1, e - s + 1))

        # 任一出现区间与已接受块重叠过半即视为同一重复块，避免输出互相重叠的组
        if all(_overlap_ratio(rel, s, e) >= 0.5 for rel, s, e in starts):
            continue
        accepted.append({"occurrences": len(occ), "window_lines": ext + _DUP_WINDOW,
                         "locations": [{"path": rel, "line": s, "end_line": e} for rel, s, e in starts[:8]]})
        for rel, s, e in starts:
            covered.setdefault(rel, []).append((s, e))
        if len(accepted) >= max_groups:
            capped = True
            break
    out["duplicate_code"] = {
        "window_lines": _DUP_WINDOW, "scanned_files": scanned,
        "group_count": len(accepted), "groups": accepted[:20],
        "truncated": capped or len(accepted) > 20,
        "note": ("规范化 12 行连续滑窗（去空白/注释/import），命中窗口向后延伸为最大重复块并按出现区间去重，"
                 "跳过隐藏/工具目录与测试临时副本；候选上限 400、组上限 50，超出标 truncated；"
                 "用于发现跨文件复制粘贴，需人工确认非模板/协议样板或 solution-package 等交付副本带来的预期重复。"),
    }

    # 3) 零引用顶层定义候选（全代码标识符计数，含测试与同文件引用；启发式）
    ident_counts: dict = {}
    defs = []
    corpus_chars = 0
    for f in files:
        rel = f["rel"]
        if Path(rel).suffix.lower() not in CODE_EXTS or f["size"] > 400_000:
            continue
        top = rel.split("/", 1)[0].lower() if "/" in rel else ""
        if top in excluded_tops or _struct_noise_path(rel):
            continue
        text = text_cache.get(rel) or read_text(target / rel, limit=400_000)
        corpus_chars += len(text)
        if corpus_chars > 30_000_000:
            break
        for tok in _IDENT_RE.findall(text):
            ident_counts[tok] = ident_counts.get(tok, 0) + 1
        if rel in struct_rels:
            for nm, ln in _extract_top_level_defs(rel, text):
                defs.append((nm, rel, ln))
    if corpus_chars > 30_000_000:
        out["dead_code_candidates"] = {"not_measured": "代码语料超过 30MB 上限，未做零引用定义扫描（如实标未检查）"}
    else:
        def_count: dict = {}
        for nm, _, _ in defs:
            def_count[nm] = def_count.get(nm, 0) + 1
        dead = []
        for nm, rel, ln in defs:
            if len(nm) < 3 or def_count.get(nm, 0) != 1:
                continue
            if ident_counts.get(nm, 0) - def_count.get(nm, 0) <= 0:
                dead.append({"name": nm, "path": rel, "line": ln})
        dead.sort(key=lambda x: (x["path"], x["line"]))
        out["dead_code_candidates"] = {
            "definition_count": len(defs), "candidate_count": len(dead), "candidates": dead[:30],
            "note": "仅统计代码标识符出现次数（含测试与同文件引用）；已排除 export 导出、装饰器入口、__all__ 公开项；动态反射/配置驱动入口仍可能误报，须逐条反证。",
        }

    # 4) 行数门禁线索（仅代码文件）
    gate_hits = []
    for rel in struct_rels:
        for i, line in enumerate(text_cache.get(rel, "").splitlines(), 1):
            if _LINE_GATE_RE.search(line):
                gate_hits.append({"path": rel, "line": i, "text": line.strip()[:120]})
                if len(gate_hits) >= 12:
                    break
        if len(gate_hits) >= 12:
            break
    out["line_count_gate_clues"] = {
        "hit_count": len(gate_hits), "hits": gate_hits,
        "note": "代码里出现的行数上限常量/比较（启发式）；行数只能当线索，不能替代复杂度/内聚判断，也不要为过门禁机械拆分文件。",
    }
    return out
