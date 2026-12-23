#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit 拆分模块：audit_complexity（由 audit.py 按职责拆出，经 audit 门面导出）。"""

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



COMPLEXITY_DEFAULT_THRESHOLDS = {
    "module_count": {"medium": 200, "heavy": 400},
    "gate_count": {"medium": 10, "heavy": 20},
    "verify_wall_sec": {"medium": 60, "heavy": 180},
    "instruction_chars": {"medium": 30000, "heavy": 60000},
}


def _complexity_level(value, spec: dict) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "unknown"
    if value >= spec.get("heavy", float("inf")):
        return "heavy"
    if value >= spec.get("medium", float("inf")):
        return "medium"
    return "ok"


def _ci_gate_steps(target: Path, files: list) -> tuple[int, list]:
    """确定性统计 CI 工作流里会执行校验/测试的 run 步骤（排除纯安装/依赖步骤）。"""
    install_re = re.compile(r"^(?:python\s+-m\s+)?pip\s+install\b|^(?:npm|pnpm|yarn)\s+(?:install|ci)\b|"
                            r"^(?:apt-get|brew|choco)\b.*\binstall\b")
    total = 0
    details = []
    for f in files:
        rel = f["rel"]
        low = rel.lower()
        if not (low.startswith(".github/workflows/") and low.endswith((".yml", ".yaml"))):
            continue
        lines = read_text(target / rel, limit=200_000).splitlines()
        for i, ln in enumerate(lines):
            m = re.match(r"^(\s*)(?:-\s*)?run:\s*(.*)$", ln)
            if not m:
                continue
            indent = len(m.group(1))
            val = m.group(2).strip()
            block = []
            if val and val not in {"|", ">", "|-", ">-", "|+", ">+"}:
                block.append(val)
            else:
                for nxt in lines[i + 1:]:
                    if not nxt.strip():
                        continue
                    ind = len(nxt) - len(nxt.lstrip(" "))
                    if ind <= indent:
                        break
                    block.append(nxt.strip())
            body = " ".join(block)
            if not body or install_re.match(body):
                continue
            total += 1
            details.append({"workflow": rel, "line": i + 1, "command": body[:140]})
    return total, details


def _instruction_surface_chars(target: Path, files: list) -> tuple[int, list]:
    """指令面体量：根目录 AGENTS.md / CLAUDE.md / README.md 的字符数。"""
    picked = []
    for f in files:
        rel = f["rel"]
        if "/" in rel or rel.lower() not in {"agents.md", "claude.md", "readme.md"}:
            continue
        picked.append({"path": rel, "chars": len(read_text(target / rel, limit=600_000))})
    return sum(p["chars"] for p in picked), picked


def _latest_ledger_metric(adir: Path | None, field: str):
    if adir is None:
        return None, None
    p = adir / "ledger.jsonl"
    if not p.exists():
        return None, None
    val, src = None, None
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        v = e.get(field)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            val, src = v, f"audits/{adir.name}/ledger.jsonl#{e.get('run_id', '?')}"
    return val, src


def _complexity_cost_payload(target: Path, files: list, modules: dict, documented_commands: list,
                             home: Path | None, adir: Path | None) -> dict:
    """复杂度成本确定性线索：模块数、门禁数、单次验证耗时、指令面体量。只做线索，不直接扣分。"""
    cfg = {}
    if home is not None and (home / "config.json").exists():
        try:
            cfg = json.loads((home / "config.json").read_text(encoding="utf-8")).get("complexity_cost") or {}
        except Exception:
            cfg = {}
    thresholds = {}
    for k, default in COMPLEXITY_DEFAULT_THRESHOLDS.items():
        merged = dict(default)
        custom = (cfg.get("thresholds") or {}).get(k)
        if isinstance(custom, dict):
            for lvl in ("medium", "heavy"):
                if isinstance(custom.get(lvl), (int, float)) and not isinstance(custom.get(lvl), bool):
                    merged[lvl] = custom[lvl]
        thresholds[k] = merged

    ci_steps, ci_details = _ci_gate_steps(target, files)
    instr_chars, instr_files = _instruction_surface_chars(target, files)
    verify_sec, verify_src = _latest_ledger_metric(adir, "test_wall_sec")
    gate_count = ci_steps + len(documented_commands)

    raw = {
        "module_count": {"value": modules.get("code_files", 0),
                         "note": "生产代码文件数（不含测试与 audits/docs/runs 等运行或文档目录）"},
        "gate_count": {"value": gate_count,
                       "components": {"ci_gate_steps": ci_steps, "documented_gate_commands": len(documented_commands)},
                       "note": "门禁/验证入口数 = CI 中非安装类 run 步骤 + 文档声明的验真/自检命令（去重）"},
        "verify_wall_sec": {"value": verify_sec, "source": verify_src,
                            "note": "取审计账本最近一次 test_wall_sec（实测）；缺失记 unknown，不猜测"},
        "instruction_chars": {"value": instr_chars, "files": instr_files,
                              "note": "根目录 AGENTS.md / CLAUDE.md / README.md 字符数合计"},
    }
    metrics = {}
    cues = []
    not_measured = []
    for key in ("module_count", "gate_count", "verify_wall_sec", "instruction_chars"):
        spec = thresholds[key]
        item = dict(raw[key])
        lvl = _complexity_level(item.get("value"), spec)
        item["level"] = lvl
        item["thresholds"] = spec
        metrics[key] = item
        if lvl == "unknown":
            not_measured.append(key)
        elif lvl in {"medium", "heavy"}:
            cues.append({"kind": key, "severity": lvl, "value": item.get("value"), "threshold": spec[lvl],
                         "note": "复杂度成本候选线索：须在 C 分五问检验/报告中说明维持、简化或扣分理由；不直接扣分"})
    return {
        "note": "复杂度成本口径（不只盯 >400 行文件）：确定性线索，不直接扣分；要计入 OE 扣分请在 proportionality.oe 条目写 category 并用五问、证据、反驳支撑",
        "thresholds_source": "config.json:complexity_cost（启发式默认值，非行业标准，按实测校准）",
        "thresholds": thresholds,
        "metrics": metrics,
        "cues": cues,
        "not_measured": not_measured,
        "ci_gate_steps_detail": ci_details[:20],
    }
