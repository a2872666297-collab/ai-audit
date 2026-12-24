#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轻量 Python 函数级复杂度/嵌套确定性线索（纯标准库 ast，零第三方依赖，只读）。

定位：只给确定性线索（供 arch-cohesion / arch-boundaries 等判断函数级臃肿与职责混杂参考），
不直接扣分、不改门禁阈值、不替代业务判断。阈值为启发式默认值，**不是行业标准**。

指标口径（固定可复算）：
- body_lines：从函数首条语句（含 docstring）到末行的跨度行数（end_lineno - body[0].lineno + 1）。
- max_nesting：控制流结构（if / for / async for / while / try，含 try*/except* 对应的 ast.TryStar）最大嵌套层数；
  elif（AST 中为 orelse 里的 If）与上一级 if 同级，不虚增嵌套；不跨嵌套 def/class/lambda 边界。
- cyclomatic：经典 McCabe 扩展代理，1 + If/For/AsyncFor/While/ExceptHandler/IfExp 各 1
  + BoolOp(len(values)-1) + 推导式 if 过滤条件数（try* 的 except* 处理器同样以 ExceptHandler 计入）；
  嵌套 def/class/lambda 边界隔离、不并入外层（其中 def 单独成函数计算）。
统计边界（如实披露，不静默漏记）：
- lambda 单独按表达式测量指标并列入 lambda_functions（排序取前 20 个，总数见 lambdas_total），不混入 functions_total，其内部分支也不并入外层函数。
- 超过 _MAX_FILE_BYTES（600KB）或不可读的 .py 不读取解析，但计入 python_files_listed 及 oversize/unreadable 计数。
仅覆盖 Python 源码（默认调用方排除测试文件）；非 Python 代码文件数量单独记账，绝不冒充已检查。
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Iterable

from .core import is_test_path, read_text

FUNCTION_COMPLEXITY_THRESHOLDS = {
    "body_lines": 80,
    "nesting_depth": 4,
    "cyclomatic": 10,
}

_NESTING_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.TryStar)
_DEF_BOUNDARIES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_TOP_LIST_LIMIT = 20
_MAX_FILE_BYTES = 600_000


def _max_nesting(fn: ast.AST) -> int:
    stack: list[tuple[ast.AST, int]] = [(fn, 0)]
    max_depth = 0
    while stack:
        node, depth = stack.pop()
        if node is not fn and isinstance(node, _DEF_BOUNDARIES):
            continue
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _DEF_BOUNDARIES):
                continue
            if isinstance(node, ast.If) and isinstance(child, ast.If) and any(child is o for o in node.orelse):
                child_depth = depth  # elif 与外层 if 同层
            elif isinstance(child, _NESTING_NODES):
                child_depth = depth + 1
            else:
                child_depth = depth
            if child_depth > max_depth:
                max_depth = child_depth
            stack.append((child, child_depth))
    return max_depth


def _cyclomatic(fn: ast.AST) -> int:
    stack = [c for c in ast.iter_child_nodes(fn) if not isinstance(c, _DEF_BOUNDARIES)]
    score = 1
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp)):
            score += 1
        elif isinstance(node, ast.BoolOp):
            score += max(0, len(node.values) - 1)
        elif isinstance(node, ast.comprehension):
            score += len(node.ifs)
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, _DEF_BOUNDARIES):
                stack.append(child)
    return score


def _iter_functions(root: ast.AST, prefix: str = ""):
    for node in ast.iter_child_nodes(root):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qual = f"{prefix}.{node.name}" if prefix else node.name
            yield qual, node
            yield from _iter_functions(node, qual)
        elif isinstance(node, ast.ClassDef):
            qual = f"{prefix}.{node.name}" if prefix else node.name
            yield from _iter_functions(node, qual)
        elif not isinstance(node, ast.Lambda):
            yield from _iter_functions(node, prefix)


def _iter_lambdas(root: ast.AST, prefix: str = ""):
    """按作用域顺序逐个产出 lambda（含嵌套 lambda），每个 AST Lambda 节点恰好产出一次。"""
    for node in ast.iter_child_nodes(root):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            qual = f"{prefix}.{node.name}" if prefix else node.name
            yield from _iter_lambdas(node, qual)
        elif isinstance(node, ast.Lambda):
            qual = f"{prefix or '<module>'}.<lambda@L{node.lineno}:C{node.col_offset}>"
            yield qual, node
            yield from _iter_lambdas(node, qual)
        else:
            yield from _iter_lambdas(node, prefix)


def analyze_python_source(text: str, rel_path: str = "") -> dict:
    """解析单份 Python 源码并返回其中 def 函数与 lambda 的确定性指标（语法错误如实记录，不抛异常）。"""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, TypeError, RecursionError, MemoryError) as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200], "functions": [],
                "lambdas_count": 0, "lambdas": []}
    out = []
    for qual, node in _iter_functions(tree):
        end_lineno = getattr(node, "end_lineno", None) or node.lineno
        first_line = node.body[0].lineno if node.body else node.lineno
        out.append({
            "path": rel_path,
            "name": qual,
            "lineno": int(node.lineno),
            "body_lines": max(1, int(end_lineno) - int(first_line) + 1),
            "max_nesting": _max_nesting(node),
            "cyclomatic": _cyclomatic(node),
        })
    lam_list = []
    for qual, node in _iter_lambdas(tree):
        end_lineno = getattr(node, "end_lineno", None) or node.lineno
        lam_list.append({
            "path": rel_path, "name": qual, "kind": "lambda", "lineno": int(node.lineno),
            "body_lines": max(1, int(end_lineno) - int(node.lineno) + 1),
            "max_nesting": _max_nesting(node), "cyclomatic": _cyclomatic(node),
        })
    return {"ok": True, "error": None, "functions": out, "lambdas_count": len(lam_list), "lambdas": lam_list}


def _reasons_for(f: dict, th: dict) -> list[str]:
    reasons = []
    if f["body_lines"] > th["body_lines"]:
        reasons.append("long_function")
    if f["max_nesting"] >= th["nesting_depth"]:
        reasons.append("deep_nesting")
    if f["cyclomatic"] > th["cyclomatic"]:
        reasons.append("high_cyclomatic")
    return reasons


def _top_items(all_funcs: list[dict], th: dict, key: str, pred) -> list[dict]:
    picked = [f for f in all_funcs if pred(f)]
    picked.sort(key=lambda f: (-f[key], -f["cyclomatic"], f["path"], f["lineno"]))
    return [
        {**f, "reasons": _reasons_for(f, th)}
        for f in picked[:_TOP_LIST_LIMIT]
    ]


def scan_function_complexity(target: Path, code_rel_paths: Iterable[str]) -> dict:
    """对给定非测试代码相对路径集合做只读扫描，汇总函数级复杂度/嵌套线索。"""
    th = dict(FUNCTION_COMPLEXITY_THRESHOLDS)
    py_rels: list[str] = []
    non_py_count = 0
    seen: set[str] = set()
    for rel in sorted({str(r).replace("\\", "/") for r in code_rel_paths}):
        if rel in seen or is_test_path(rel):
            continue
        seen.add(rel)
        if Path(rel).suffix.lower() == ".py":
            py_rels.append(rel)
        else:
            non_py_count += 1

    all_funcs: list[dict] = []
    syntax_errors: list[dict] = []
    read_errors: list[str] = []
    syntax_error_count = 0
    py_scanned = 0
    oversize_count = 0
    all_lambdas: list[dict] = []
    for rel in py_rels:
        p = target / rel
        try:
            if p.stat().st_size > _MAX_FILE_BYTES:
                oversize_count += 1
                read_errors.append(rel)
                continue
            text = read_text(p, limit=_MAX_FILE_BYTES)
        except OSError:
            read_errors.append(rel)
            continue
        res = analyze_python_source(text, rel)
        if not res["ok"]:
            syntax_error_count += 1
            if len(syntax_errors) < _TOP_LIST_LIMIT:
                syntax_errors.append({"path": rel, "error": res["error"]})
            continue
        py_scanned += 1
        all_funcs.extend(res["functions"])
        all_lambdas.extend(res.get("lambdas") or [])

    long_c = sum(1 for f in all_funcs if f["body_lines"] > th["body_lines"])
    deep_c = sum(1 for f in all_funcs if f["max_nesting"] >= th["nesting_depth"])
    cyc_c = sum(1 for f in all_funcs if f["cyclomatic"] > th["cyclomatic"])
    flagged_c = sum(1 for f in all_funcs if _reasons_for(f, th))
    lam_sorted = sorted(all_lambdas, key=lambda f: (-f["cyclomatic"], -f["body_lines"], f["path"], f["lineno"]))[:_TOP_LIST_LIMIT]
    lambda_functions = [{**f, "reasons": _reasons_for(f, th)} for f in lam_sorted]

    return {
        "supported_language": "python",
        "python_files_listed": len(py_rels),
        "python_files_scanned": py_scanned,
        "max_file_bytes": _MAX_FILE_BYTES,
        "oversize_python_files_count": oversize_count,
        "non_python_code_files_not_covered": non_py_count,
        "unreadable_or_oversize_files": read_errors[:_TOP_LIST_LIMIT],
        "unreadable_or_oversize_count": len(read_errors),
        "lambdas_total": len(all_lambdas),
        "lambdas_listed": len(lambda_functions),
        "lambdas_flagged_count": sum(1 for f in all_lambdas if _reasons_for(f, th)),
        "lambda_functions": lambda_functions,
        "lambda_policy": "lambda 按表达式单独测量指标并列入 lambda_functions（按圈复杂度与行数排序最多列前 20 个，总数见 lambdas_total）；不并入 functions_total 也不并入外层函数",
        "syntax_error_count": syntax_error_count,
        "syntax_error_files": syntax_errors,
        "functions_total": len(all_funcs),
        "thresholds": th,
        "thresholds_note": "启发式默认值，非行业标准：body_lines>80、max_nesting>=4、cyclomatic>10",
        "long_function_count": long_c,
        "deep_nesting_count": deep_c,
        "high_cyclomatic_count": cyc_c,
        "flagged_function_count": flagged_c,
        "long_functions": _top_items(all_funcs, th, "body_lines", lambda f: f["body_lines"] > th["body_lines"]),
        "deep_nesting_functions": _top_items(all_funcs, th, "max_nesting", lambda f: f["max_nesting"] >= th["nesting_depth"]),
        "high_cyclomatic_functions": _top_items(all_funcs, th, "cyclomatic", lambda f: f["cyclomatic"] > th["cyclomatic"]),
        "metrics_definition": "body_lines=首语句至末行跨度；max_nesting=if/for/async for/while/try（含 TryStar/except*）最大嵌套（elif 同级、不跨嵌套定义/lambda）；cyclomatic=1+分支/循环/异常处理（含 except*）/三元/布尔额外分支/推导式过滤；>max_file_bytes 的 .py 不读取并记入 oversize/unreadable 计数；lambda 单独测量并列入 lambda_functions",
        "note": "仅作函数级臃肿/复杂度确定性线索（Python 非测试源码），不直接扣分、不改门禁；非 Python 代码未覆盖须如实说明；命中须回代码核实，不为清零指标做无关重构",
    }
