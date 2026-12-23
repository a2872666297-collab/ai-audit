#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨语言测试结果解析：文本格式（pytest/unittest/Jest/Vitest/Node TAP/Go/Java/Rust）与 JUnit XML 报告对比。"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .core import IGNORE_DIRS

_SKIP_XML_DIRS = {d.lower() for d in IGNORE_DIRS} | {".git", "node_modules", ".venv", "venv", "__pycache__"}


def _max_int(pattern: str, text: str) -> int | None:
    vals = [int(m.group(1)) for m in re.finditer(pattern, text, re.MULTILINE)]
    return max(vals) if vals else None


def _last_int(pattern: str, text: str) -> int | None:
    vals = [int(m.group(1)) for m in re.finditer(pattern, text, re.MULTILINE)]
    return vals[-1] if vals else None


def parse_test_output(text: str, exit_code: int | None = None) -> dict:
    """从测试命令标准输出/错误输出解析失败用例 ID、失败数、通过数、识别到的格式。"""
    text = text or ""
    ids: set[str] = set()
    formats: list[str] = []

    # pytest: FAILED path::test - msg / ERROR path::test
    py_ids = {m.group(1) for m in re.finditer(r"(?m)^(?:FAILED|ERROR)\s+([^\s]+?)(?:\s+-\s+.*)?$", text)}
    if py_ids or re.search(r"=+\s*\d+\s+passed", text):
        formats.append("pytest")
        ids |= py_ids
    py_fail = _max_int(r"(\d+)\s+failed\b", text)
    py_pass = _max_int(r"(\d+)\s+passed\b", text)

    # unittest: FAIL: test_x (pkg.mod.Cls.test_x) / ERROR: ...
    ut_ids = set()
    for m in re.finditer(r"(?m)^(?:FAIL|ERROR):\s+([^\r\n]+)$", text):
        label = m.group(1).strip()
        pm = re.search(r"\(([^()]+)\)\s*$", label)
        if pm and "." in pm.group(1):
            ut_ids.add(pm.group(1).strip())
        else:
            ut_ids.add(label)
    if ut_ids or re.search(r"(?m)^Ran \d+ tests?\b", text):
        formats.append("unittest")
        ids |= ut_ids
    ut_ran = _last_int(r"^Ran (\d+) tests?\b", text)
    ut_fail = None
    ut_m = list(re.finditer(r"FAILED\s*\(failures=(\d+)(?:,\s*errors=(\d+))?", text))
    if ut_m:
        last = ut_m[-1]
        ut_fail = int(last.group(1)) + int(last.group(2) or 0)
    elif re.search(r"(?m)^OK\b", text):
        ut_fail = 0

    # Jest / Vitest: FAIL path（空格分隔；Go 的 FAIL\tpkg 用制表符，避免被 Jest 正则误吞进测试用例 ID）
    jest_ids = {m.group(1).strip() for m in re.finditer(r"(?m)^FAIL[ ]+([^\s\r\n]+)", text)}
    jest_bullets = {m.group(1).strip() for m in re.finditer(r"(?m)^\s*●\s+(.+)$", text)
                    if not m.group(1).strip().startswith(("Console", "Test suite failed", "Your test suite must"))}
    if jest_ids or re.search(r"(?m)^Tests:\s+.*passed", text) or jest_bullets:
        formats.append("jest/vitest")
        ids |= jest_ids | jest_bullets
    jest_fail = _max_int(r"^Tests:.*?(\d+) failed", text)

    # Node built-in test runner: TAP 'not ok N - name' 或 spec '✖ name'
    node_ids = {m.group(1).strip() for m in re.finditer(r"(?m)^not ok\s+\d+\s+-\s+(.+?)\s*$", text)}
    node_ids |= {re.sub(r"\s*\([\d.]+\s*ms\)\s*$", "", m.group(1).strip())
                 for m in re.finditer(r"(?m)^\s*(?:✖|✗)\s+(.+)$", text)
                 if "failing" not in m.group(1).lower()}
    node_fail = _last_int(r"(?m)^\s*(?:#|ℹ)\s+fail\s+(\d+)\s*$", text)
    if node_fail is not None or node_ids:
        formats.append("node:test")
        ids |= node_ids

    # Go test: --- FAIL: TestX/sub 为用例级失败；FAIL\tpkg\t0.12s / FAIL\tpkg [build failed] 为包级失败（单独入 failed_packages，不污染用例 ID 与用例失败数）
    go_ids = {m.group(1).strip() for m in re.finditer(r"(?m)^\s*--- FAIL:\s+(\S+)", text)}
    go_pkgs: set[str] = set()
    for m in re.finditer(r"(?m)^FAIL\t([^\t\r\n]+)([^\r\n]*)$", text):
        pkg = m.group(1).strip()
        bm = re.search(r"\[([^\]]*(?:failed|error)[^\]]*)\]", m.group(2), re.I)
        tag = f" [{bm.group(1)}]" if bm else ""
        if pkg:
            go_pkgs.add(f"{pkg}{tag}")
    if go_ids or go_pkgs:
        formats.append("go test")
        ids |= go_ids

    # Java Maven Surefire: [ERROR] com.x.FooTest.testBar  Time elapsed: ... <<< FAILURE!
    mvn_ids = {m.group(1).strip() for m in re.finditer(
        r"(?m)^\[ERROR\]\s+([\w.$]+(?:\s*\([^)]*\))?)\s+Time elapsed:.*?<<<\s+(?:FAILURE|ERROR)!", text)}
    mvn_summary = list(re.finditer(r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+)", text))
    mvn_fail = None
    mvn_total = None
    if mvn_summary:
        # 优先取 [ERROR] 汇总块中的最后一组（总汇总），没有则取最后一行
        last = mvn_summary[-1]
        mvn_total, mvn_fail = int(last.group(1)), int(last.group(2)) + int(last.group(3))
        formats.append("maven-surefire")
        ids |= mvn_ids

    # Gradle: com.x.FooTest > testBar() FAILED
    gradle_ids = {m.group(1).strip() for m in re.finditer(r"(?m)^([^\s>]+(?:\s+>\s+[^\s\r\n]+)+)\s+FAILED\s*$", text)}
    if gradle_ids:
        formats.append("gradle")
        ids |= gradle_ids

    # Rust cargo test: test foo::bar ... FAILED
    rust_ids = {m.group(1).strip() for m in re.finditer(r"(?m)^test\s+([\w:]+)\s+\.\.\.\s+FAILED$", text)}
    rust_summary = list(re.finditer(r"test result: (?:FAILED|ok)\.\s*(\d+) passed;\s*(\d+) failed", text))
    rust_fail = None
    if rust_summary or rust_ids:
        formats.append("cargo-test")
        ids |= rust_ids
        if rust_summary:
            rust_fail = sum(int(m.group(2)) for m in rust_summary)

    # 按优先级挑总失败数：文本明细数 > 各格式汇总值（多格式同时出现时不混加，取最大可避免低估）
    cand_counts = [c for c in (py_fail, ut_fail, jest_fail, node_fail, mvn_fail, rust_fail) if c is not None]
    if ids:
        # 文本 ID 可能含汇总行少报（如 go 包级失败），取 max(len(ids), 汇总失败数)
        reported = max(cand_counts) if cand_counts else len(ids)
        fail_count = max(len(ids), reported)
    elif cand_counts:
        fail_count = max(cand_counts)
    elif exit_code is not None:
        fail_count = 0 if exit_code == 0 else None
    else:
        fail_count = None

    passed_vals = [c for c in (py_pass,) if c is not None]
    if ut_ran is not None and ut_fail is not None:
        passed_vals.append(max(0, ut_ran - ut_fail))
    pass_m = list(re.finditer(r"test result: \w+\.\s*(\d+) passed", text))
    if pass_m:
        passed_vals.append(sum(int(m.group(1)) for m in pass_m))

    if not ids and go_pkgs and exit_code not in (0, None):
        fail_count = max(fail_count or 0, len(go_pkgs))
    return {
        "failed_ids": ids,
        "failed_packages": go_pkgs,
        "fail_count": fail_count,
        "passed_count": max(passed_vals) if passed_vals else None,
        "formats": formats,
    }


def xml_fingerprints(root: Path) -> dict[str, tuple[int, int]]:
    """记录目录下现有 XML 报告的 (size, mtime_ns) 指纹，用于只统计本次运行新产生或更新的报告。"""
    fp: dict[str, tuple[int, int]] = {}
    if not root or not root.exists():
        return fp
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_XML_DIRS]
        for name in filenames:
            if not name.lower().endswith(".xml"):
                continue
            p = Path(dirpath) / name
            try:
                st = p.stat()
            except OSError:
                continue
            fp[p.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns)
    return fp


def collect_junit_results(root: Path, before_fp: dict[str, tuple[int, int]]) -> dict:
    """解析本次运行新产生/更新的 JUnit XML（根标签 testsuite/testsuites）中的失败用例。"""
    failed: set[str] = set()
    total = 0
    used_files: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_XML_DIRS]
        for name in sorted(filenames):
            if not name.lower().endswith(".xml"):
                continue
            p = Path(dirpath) / name
            rel = p.relative_to(root).as_posix()
            try:
                st = p.stat()
            except OSError:
                continue
            if before_fp.get(rel) == (st.st_size, st.st_mtime_ns):
                continue  # 旧报告未被本次运行更新，忽略
            if st.st_size > 50 * 1024 * 1024:
                continue
            try:
                tree = ET.parse(p)
                r = tree.getroot()
            except (ET.ParseError, OSError):
                continue
            tag = r.tag.rsplit("}", 1)[-1] if r.tag else ""
            if tag not in ("testsuite", "testsuites"):
                continue
            used_files.append(rel)
            for tc in r.iter():
                if (tc.tag.rsplit("}", 1)[-1] if tc.tag else "") != "testcase":
                    continue
                total += 1
                cn = (tc.get("classname") or "").strip()
                nm = (tc.get("name") or "").strip()
                tid = f"{cn}::{nm}" if cn and nm else (nm or cn or "<unnamed>")
                for child in tc:
                    ctag = (child.tag.rsplit("}", 1)[-1] if child.tag else "")
                    if ctag in ("failure", "error"):
                        failed.add(tid)
                        break
    return {"files": used_files, "total": total, "failed_ids": failed,
            "fail_count": len(failed) if used_files else None}


def _test_id_canon_key(tid: str) -> str:
    """统一为 JUnit 的 模块.类::方法 形式：pytest 路径式 tests/a.py::C::t → tests.a.C::t，JUnit 原串保持不变。"""
    s = str(tid or "").strip()
    if ".py::" in s and "::" in s:
        p, rest = s.split(".py::", 1)
        mod = p.replace("\\", "/").removesuffix("/__init__").replace("/", ".")
        parts = rest.split("::")
        if len(parts) == 1:
            return f"{mod}::{parts[0]}"
        return f"{mod}." + ".".join(parts[:-1]) + f"::{parts[-1]}"
    return s


def combine_step_result(text: str, exit_code: int | None, root: Path, before_fp: dict) -> dict:
    t = parse_test_output(text, exit_code)
    j = collect_junit_results(root, before_fp)
    # Python 用例统一返回规范化点分 ID（pkg.mod.Class.test），保证跨文本/JUnit 去重与 before-after 差集一致
    ids = {_test_id_canon_key(x) for x in (set(t["failed_ids"]) | set(j["failed_ids"]))}
    fail_count = t["fail_count"]
    if j["files"]:
        # JUnit 报告精确到用例，若报告数为 0 说明命令真的跑了 0 失败（但退出码非 0 由退出码判断回归）
        fail_count = j["fail_count"] if t["fail_count"] is None else max(t["fail_count"], j["fail_count"])
    formats = list(t["formats"])
    if j["files"]:
        formats.append("junit-xml")
    if not formats and exit_code is not None:
        formats.append("exit-code-only")
    if ids:
        fail_count = max(fail_count or 0, len(ids))
    return {"failed_ids": ids, "failed_packages": set(t.get("failed_packages") or set()),
            "fail_count": fail_count, "passed_count": t["passed_count"], "formats": formats,
            "junit_files": j["files"], "junit_total": j["total"]}
