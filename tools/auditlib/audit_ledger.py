#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit 拆分模块：audit_ledger（由 audit.py 按职责拆出，经 audit 门面导出）。"""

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



LEDGER_ACCURACY_FIELDS = ["input_token_accuracy", "output_token_accuracy", "cache_token_accuracy", "external_cost_accuracy",
                          "process_cost_accuracy"]


LEDGER_INT_FIELDS = ["input_tokens", "output_tokens", "cache_tokens", "model_calls", "tool_calls",
                     "external_api_calls", "wall_time_sec", "files_total", "files_read", "findings_total", "findings_confirmed"]


# 流程成本字段（v1.1+）：单次改动的命令数、测试壁钟、轮次、单次改动 Token。缺失记 null，不虚构精确值。
LEDGER_PROCESS_FIELDS = ["change_commands", "test_wall_sec", "process_rounds", "change_tokens"]
LEDGER_PROCESS_INT_FIELDS = {"change_commands", "process_rounds", "change_tokens"}


ACCURACY_VALUES = {"measured", "estimated", "unknown"}


def _ledger_process_summary(entries: list, runs: int) -> dict:
    """流程成本汇总：单次改动命令数、测试壁钟、轮次、单次改动 Token。"""
    fields = {}
    any_entries = 0
    for e in entries:
        if any(isinstance(e.get(f), (int, float)) and not isinstance(e.get(f), bool) for f in LEDGER_PROCESS_FIELDS):
            any_entries += 1
    for f in LEDGER_PROCESS_FIELDS:
        total = 0.0
        known = 0
        for e in entries:
            v = e.get(f)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                total += v
                known += 1
        fields[f] = {
            "total": round(total, 2) if isinstance(total, float) and not total.is_integer() else int(total),
            "known_runs": known,
            "missing_runs": runs - known,
            "avg_per_known_run": round(total / known, 2) if known else None,
        }
    return {
        "fields": fields,
        "runs_with_process_cost": any_entries,
        "note": "流程成本字段：change_commands 单次改动命令数 / test_wall_sec 测试壁钟秒 / process_rounds 轮次 / change_tokens 单次改动 Token；精度看 process_cost_accuracy，缺失记 null，不得虚构精确值",
    }


def _ledger_summary(adir: Path) -> dict:
    p = adir / "ledger.jsonl"
    entries = []
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    sum_fields = ["input_tokens", "output_tokens", "cache_tokens", "model_calls", "tool_calls",
                  "external_api_calls", "wall_time_sec", "files_read", "findings_total", "findings_confirmed"]
    totals = {f: 0 for f in sum_fields}
    missing = {f: 0 for f in sum_fields}
    by_mode: dict[str, int] = {}
    acc_counts = {f: {"measured": 0, "estimated": 0, "unknown": 0} for f in LEDGER_ACCURACY_FIELDS}
    for e in entries:
        m = str(e.get("mode", "UNKNOWN"))
        by_mode[m] = by_mode.get(m, 0) + 1
        for f in sum_fields:
            v = e.get(f)
            if isinstance(v, int) and not isinstance(v, bool):
                totals[f] += v
            else:
                missing[f] += 1
        for f in LEDGER_ACCURACY_FIELDS:
            a = e.get(f, "unknown")
            if a not in acc_counts[f]:
                a = "unknown"
            acc_counts[f][a] += 1
    runs = len(entries)
    total_tokens = totals["input_tokens"] + totals["output_tokens"]
    confirmed = totals["findings_confirmed"]
    out = {
        "slug": adir.name,
        "runs": runs,
        "by_mode": by_mode,
        "totals": totals,
        "missing_counts": missing,
        "accuracy_counts": acc_counts,
        "total_tokens_known": total_tokens,
        "tokens_per_run": round(total_tokens / runs, 1) if runs else None,
        "tokens_per_confirmed_finding": round(total_tokens / confirmed, 1) if confirmed > 0 else None,
        "avg_wall_time_sec": round(totals["wall_time_sec"] / max(1, runs - missing["wall_time_sec"]), 1) if runs - missing["wall_time_sec"] > 0 else None,
        "process_cost": _ledger_process_summary(entries, runs),
        "latest_timestamp": entries[-1].get("timestamp") if entries else None,
        "ledger_file": str(p),
    }
    return out


def cmd_ledger(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    if getattr(args, "summary", False):
        print(json.dumps(_ledger_summary(adir), ensure_ascii=False, indent=2))
        return 0
    if not getattr(args, "entry", None):
        raise AuditError("ledger 需要 --entry FILE 追加记录，或使用 --summary 查看汇总")
    entry = load_json(Path(args.entry).resolve())
    if not isinstance(entry, dict):
        raise AuditError("账本条目必须是 JSON 对象")
    mode = entry.get("mode")
    if mode not in {"AUDIT", "PLAN", "IMPLEMENT", "VERIFY"}:
        raise AuditError("账本 mode 必须是 AUDIT / PLAN / IMPLEMENT / VERIFY")
    for f in LEDGER_ACCURACY_FIELDS:
        acc = entry.get(f, "unknown")
        if acc not in ACCURACY_VALUES:
            raise AuditError(f"{f} 必须是 measured / estimated / unknown")
        entry[f] = acc
    if entry.get("external_cost") is not None and isinstance(entry.get("external_cost"), bool):
        raise AuditError("external_cost 必须是数字或 null")
    for f in LEDGER_INT_FIELDS:
        entry.setdefault(f, None)
        v = entry.get(f)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise AuditError(f"{f} 必须是非负整数或 null")
    for f in LEDGER_PROCESS_FIELDS:
        if f not in entry:
            continue
        v = entry.get(f)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
            raise AuditError(f"{f} 必须是非负数字或 null（流程成本字段）")
        if f in LEDGER_PROCESS_INT_FIELDS and not isinstance(v, int):
            raise AuditError(f"{f} 必须是非负整数或 null（流程成本字段）")
    if "models" in entry and entry["models"] is not None and not isinstance(entry["models"], list):
        raise AuditError("models 必须是数组")
    entry.setdefault("run_id", "r-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6])
    entry.setdefault("timestamp", now_iso())
    line = json.dumps(entry, ensure_ascii=False)
    # 防止账本夹带完整密钥
    red, n = redact_text(line)
    if n:
        line = red
    adir.mkdir(parents=True, exist_ok=True)
    with (adir / "ledger.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(json.dumps({"slug": slug, "run_id": entry["run_id"], "ledger": str(adir / "ledger.jsonl")}, ensure_ascii=False, indent=2))
    return 0
