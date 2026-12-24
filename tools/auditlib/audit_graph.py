#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit 拆分模块：audit_graph（由 audit.py 按职责拆出，经 audit 门面导出）。"""

from __future__ import annotations

import ast
import hashlib
import json
import posixpath
import random
import re
import sys
import uuid

from datetime import datetime
from pathlib import Path
from .core import (
    AuditError, CODE_EXTS, CONTENT_OUTPUT_EXTS, IGNORE_FILE_NAMES, MANIFEST_NAMES, OUTPUT_DIR_NAMES,
    TEXT_EXTS, _norm_rel_path, _target_for_slug, audit_dir, count_lines, find_secret_matches, home_dir,
    is_secret_like_name, is_test_path, iter_files, load_json, now_iso, parse_dependencies, read_text,
    redact_text, resolve_target, sha256_file, slug_ok_or_raise, walk_and_hash, write_json,
)
from .agentguard import summarize_coding_agent_surface
from .func_complexity import scan_function_complexity  # noqa: F401



PY_SUFFIXES = (".py",)


JS_SUFFIXES = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")


JS_IMPORT_RES = [
    re.compile(r"""from\s+['"](\.{1,2}/[^'"]+)['"]"""),
    re.compile(r"""import\s*\(\s*['"](\.{1,2}/[^'"]+)['"]"""),
    re.compile(r"""require\s*\(\s*['"](\.{1,2}/[^'"]+)['"]"""),
]


def _resolve_js(spec: str, current: str, rel_set: set) -> str | None:
    base = posixpath.normpath(posixpath.join(posixpath.dirname(current), spec))
    candidates = [base]
    candidates += [base + ext for ext in (".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".json")]
    candidates += [base + "/index" + ext for ext in (".js", ".ts", ".tsx", ".jsx")]
    for c in candidates:
        if c in rel_set:
            return c
    return None


def build_import_graph(target: Path, rels: list[str]):
    rel_set = set(rels)
    edges: set[tuple[str, str, str]] = set()
    py_files = [r for r in rels if r.lower().endswith(PY_SUFFIXES)]
    js_files = [r for r in rels if Path(r).suffix.lower() in JS_SUFFIXES]

    module_map: dict[str, list[str]] = {}
    for rel in py_files:
        mod = rel[:-3].replace("/", ".")
        if mod.endswith(".__init__"):
            mod = mod[: -len(".__init__")]
        module_map.setdefault(mod, []).append(rel)

    for rel in py_files:
        text = read_text(target / rel, limit=600_000)
        if not text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        cur_dir_parts = rel.split("/")[:-1]

        def resolve(mod_name: str, level: int) -> list[str]:
            out = []
            if level and level > 0:
                base = cur_dir_parts[: len(cur_dir_parts) - (level - 1)] if level > 1 else cur_dir_parts
                if level - 1 > len(cur_dir_parts):
                    return out
                full = ".".join([p for p in base if p] + ([mod_name] if mod_name else []))
                if full in module_map:
                    out.extend(module_map[full])
            else:
                if mod_name in module_map:
                    out.extend(module_map[mod_name])
                parts = mod_name.split(".")
                for i in range(len(parts) - 1, 0, -1):
                    prefix = ".".join(parts[:i])
                    if prefix in module_map:
                        out.extend(module_map[prefix])
            return out

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for t in resolve(alias.name, 0):
                        if t != rel:
                            edges.add((rel, t, "import"))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                resolved = resolve(mod, node.level or 0)
                for t in resolved:
                    if t != rel:
                        edges.add((rel, t, "import"))
                for alias in node.names:
                    sub = (mod + "." + alias.name) if mod else alias.name
                    for t in resolve(sub, node.level or 0):
                        if t != rel:
                            edges.add((rel, t, "import"))

    for rel in js_files:
        text = read_text(target / rel, limit=600_000)
        if not text:
            continue
        for rx in JS_IMPORT_RES:
            for m in rx.finditer(text):
                t = _resolve_js(m.group(1), rel, rel_set)
                if t and t != rel:
                    edges.add((rel, t, "import"))

    return {"nodes": rels, "edges": [{"from": a, "to": b, "kind": k} for a, b, k in sorted(edges)]}


def cmd_graph(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    scan = load_json(adir / "scan.json")
    target_raw = args.target or scan.get("target")
    target = resolve_target(target_raw)
    scan_target = scan.get("target")
    if scan_target and str(Path(scan_target).resolve()) == str(target):
        rels = sorted(scan.get("files", {}).keys())
    else:
        files_info, _, _ = walk_and_hash(target)
        rels = sorted(files_info.keys())
    code_rels = [r for r in rels if Path(r).suffix.lower() in CODE_EXTS]
    graph = build_import_graph(target, code_rels)
    graph["slug"] = slug
    graph["target"] = str(target)
    graph["created_at"] = now_iso()
    write_json(adir / "graph.json", graph)
    print(json.dumps({"slug": slug, "nodes": len(graph["nodes"]), "edges": len(graph["edges"]),
                      "out": str(adir / "graph.json")}, ensure_ascii=False, indent=2))
    return 0


def cmd_impact(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    graph = load_json(adir / "graph.json")
    changed = [c.strip().replace("\\", "/").lstrip("./") for c in (args.changed or "").split(",") if c.strip()]
    if not changed:
        raise AuditError("--changed 至少提供一个相对路径，多个用逗号分隔")
    reverse: dict[str, set] = {}
    for e in graph.get("edges", []):
        reverse.setdefault(e["to"], set()).add(e["from"])
    affected = set(changed)
    stack = list(changed)
    while stack:
        cur = stack.pop()
        for up in reverse.get(cur, set()):
            if up not in affected:
                affected.add(up)
                stack.append(up)
    affected_sorted = sorted(affected)
    tests = [f for f in affected_sorted if is_test_path(f)]
    result = {
        "slug": slug,
        "changed": sorted(set(changed)),
        "affected": affected_sorted,
        "affected_tests": tests,
        "unaffected_count": max(0, len(graph.get("nodes", [])) - len(affected_sorted)),
        "stale_note": "以上受影响文件相关的既有证据/测试结论应视为过期并重新验证；未受影响文件可复用缓存。",
    }
    write_json(adir / "impact.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _overengineering_candidates(target: Path, file_meta: dict, texts: dict) -> list:
    """确定性过度工程化候选提示：只作为五问检验的线索，绝不直接扣分。"""
    cands = []
    deps = parse_dependencies(target, file_meta)
    corpus = "\n".join(text for rel, text in texts.items() if Path(rel).suffix.lower() in CODE_EXTS).lower()
    skip_deps = {"pytest", "pytest-xdist", "ruff", "mypy", "black", "flake8", "isort", "tox", "nox", "setuptools", "wheel",
                 "build", "twine", "eslint", "prettier", "typescript", "vite", "webpack", "nodemon", "ts-node"}
    aliases = {"beautifulsoup4": ["bs4"], "python-dotenv": ["dotenv"], "pillow": ["pil"], "pyyaml": ["yaml"],
               "scikit-learn": ["sklearn"], "opencv-python": ["cv2"], "python-telegram-bot": ["telegram"],
               "lark-oapi": ["lark_oapi"], "google-generativeai": ["google.generativeai"],
               "langchain-openai": ["langchain_openai"], "langchain-community": ["langchain_community"],
               "@prisma/client": ["prisma"]}
    for dep, src in sorted(deps.items()):
        dlow = dep.lower()
        if dlow in skip_deps or dlow.startswith("@types/") or dlow.startswith("eslint-"):
            continue
        token = dlow.split("/")[-1].lstrip("@") if "/" in dlow else dlow
        cand_tokens = set(aliases.get(dlow, [])) | {dlow, dlow.replace("-", "_"), dlow.replace("-", ""), token.replace("-", "_")}
        if not any(tok and tok in corpus for tok in cand_tokens):
            cands.append({"kind": "unused_dependency", "name": dep, "declared_in": src,
                          "note": "候选提示：声明但未在代码文本中发现引用，需人工确认（可能由框架/配置/动态加载使用）；不直接扣分"})
    for rel, text in sorted(texts.items()):
        if Path(rel).suffix.lower() in CODE_EXTS and text:
            n_lines = count_lines(text)
            if n_lines > 400:
                cands.append({"kind": "oversized_module", "path": rel, "lines": n_lines, "threshold": 400,
                              "note": "候选提示：模块行数超过阈值，请结合职责判断是否过大；不直接扣分"})
    body_groups = {}
    for rel, text in texts.items():
        if not rel.lower().endswith(".py") or not text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and len(node.body) >= 4:
                dump = ast.dump(ast.Module(body=node.body, type_ignores=[]), annotate_fields=True, include_attributes=False)
                h = hashlib.sha256(dump.encode("utf-8")).hexdigest()
                body_groups.setdefault(h, []).append({"path": rel, "name": node.name, "line": node.lineno})
    for entries in body_groups.values():
        uniq = {(e["path"], e["name"]) for e in entries}
        if len(entries) >= 2 and len(uniq) >= 2:
            cands.append({"kind": "duplicate_function_body", "samples": entries[:6],
                          "note": "候选提示：多个函数函数体 AST 完全一致（重复逻辑），需人工确认是否有意为之；不直接扣分"})
    return cands[:40]


_FC_EXCLUDED_TOPS = {d.lower() for d in OUTPUT_DIR_NAMES} | {"archive", "demo_raw", "runs", "docs", "audits"}


def cmd_checks(args) -> int:
    target = resolve_target(args.target)
    json_checked = 0
    json_invalid = []
    secret_findings = []
    test_files = 0
    code_files = 0
    file_meta = {}
    texts = {}
    for p in iter_files(target):
        rel = p.relative_to(target).as_posix()
        ext = p.suffix.lower()
        name = p.name.lower()
        try:
            size = p.stat().st_size
        except OSError:
            continue
        file_meta[rel] = {"size": size, "sha256": "", "mtime": 0}
        if is_test_path(rel):
            test_files += 1
        if ext in CODE_EXTS:
            code_files += 1
        if ext == ".json" and name not in IGNORE_FILE_NAMES and size <= 2_000_000:
            json_checked += 1
            try:
                json.loads(read_text(p))
            except Exception as exc:
                json_invalid.append({"path": rel, "error": str(exc)[:200]})
        if ext in TEXT_EXTS and size <= 600_000 and not is_secret_like_name(p.name):
            text = read_text(p)
            texts[rel] = text
            if len(secret_findings) < 300:
                for hit in find_secret_matches(text, rel):
                    secret_findings.append(hit)
                    if len(secret_findings) >= 300:
                        break
    candidates = _overengineering_candidates(target, file_meta, texts)
    by_kind = {}
    for c in candidates:
        by_kind[c["kind"]] = by_kind.get(c["kind"], 0) + 1
    print(json.dumps({
        "target": str(target),
        "json_checked": json_checked,
        "json_invalid": json_invalid,
        "secret_finding_count": len(secret_findings),
        "secret_findings": secret_findings,
        "test_files": test_files,
        "code_files": code_files,
        # v1.15.1：不在此预过滤 600KB，交由 scan_function_complexity 内部安全跳过读取并记入超限未覆盖计数；
        # 排除目录与 deepchecks 的 excluded_tops 保持一致
        "function_complexity": scan_function_complexity(
            target,
            [rel for rel in file_meta
             if Path(rel).suffix.lower() in CODE_EXTS and not is_test_path(rel)
             and (rel.split("/", 1)[0].lower() if "/" in rel else "") not in _FC_EXCLUDED_TOPS],
        ),
        "overengineering_candidate_count": len(candidates),
        "overengineering_candidate_kinds": by_kind,
        "overengineering_candidates": candidates,
        "candidate_note": "以上为确定性候选提示，仅用于触发五问检验，不直接构成扣分或改造建议",
    }, ensure_ascii=False, indent=2))
    return 0
