#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit 拆分模块：audit_deepchecks（由 audit.py 按职责拆出，经 audit 门面导出）。"""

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
from .agent_practice import agent_practice_payload
from .audit_complexity import _complexity_cost_payload  # noqa: F401
from .audit_graph import build_import_graph  # noqa: F401
from .func_complexity import scan_function_complexity  # noqa: F401
from .structure_health import _structure_health_payload  # noqa: F401



DELIVERY_INDEX_CANDIDATES = ("runs/current.json", "current.json", "delivery.json", "delivery-index.json", "audits/index.json")
_DELIVERY_KEYS = ("artifacts", "evidence", "outputs", "files", "deliverables")
_DOC_COMMAND_RE = re.compile(
    r"^(?:npm (?:run [\w:.-]+|test|ci|audit)|node [\w./\\:-]+\.(?:mjs|js|cjs|ts)(?:\s[^\x60]*)?|"
    r"python3? -m (?:unittest|pytest)(?:\s[^\x60]*)?|python3? [\w./\\:-]+\.py(?:\s[^\x60]*)?|pytest(?:\s[^\x60]*)?)$"
)
_VERIFY_KEYWORDS = re.compile(
    r"(?:^|[\s:./_-])(verify|check|test|tests|unittest|pytest|gate|typecheck|lint|secrets|audit:deps|health|status|dry|validate|review)(?:$|[\s:./_-])",
    re.I,
)


def _delivery_paths_from_manifest(m: dict) -> list[str]:
    out: list[str] = []
    if not isinstance(m, dict):
        return out
    for key in _DELIVERY_KEYS:
        rows = m.get(key)
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and isinstance(row.get("path"), str) and row["path"].strip():
                    out.append(row["path"].replace("\\", "/").strip())
                elif isinstance(row, str) and row.strip():
                    out.append(row.replace("\\", "/").strip())
    return out


def _deepchecks_payload(target: Path, slug: str, home: Path | None = None, adir: Path | None = None) -> dict:
    files = []
    for p in iter_files(target):
        rel = p.relative_to(target).as_posix()
        try:
            st = p.stat()
        except OSError:
            continue
        files.append({"rel": rel, "size": st.st_size, "mtime": st.st_mtime})
    by_rel = {f["rel"]: f for f in files}
    output_tops = {d.lower() for d in OUTPUT_DIR_NAMES}
    excluded_tops = output_tops | {"archive", "demo_raw", "runs", "docs", "audits"}

    # ---- A. 模块内聚/耦合确定性指标 ----
    code_rels = []
    for f in files:
        rel = f["rel"]
        ext = Path(rel).suffix.lower()
        top = rel.split("/", 1)[0].lower() if "/" in rel else ""
        if ext in CODE_EXTS and not is_test_path(rel) and top not in excluded_tops and f["size"] <= 600_000:
            code_rels.append(rel)
    graph = build_import_graph(target, code_rels)
    fan_out = {}
    fan_in = {}
    for e in graph.get("edges") or []:
        fan_out[e["from"]] = fan_out.get(e["from"], 0) + 1
        fan_in[e["to"]] = fan_in.get(e["to"], 0) + 1
    lines = {rel: count_lines(read_text(target / rel, limit=600_000)) for rel in code_rels}
    oversized = [{"path": rel, "lines": lines[rel], "local_imports": fan_out.get(rel, 0), "imported_by": fan_in.get(rel, 0)}
                 for rel in sorted(code_rels, key=lambda x: -lines.get(x, 0)) if lines.get(rel, 0) > 400][:40]
    god = [x for x in oversized if x["lines"] >= 800][:20]
    high_fanout = [{"path": rel, "local_imports": fan_out[rel], "lines": lines.get(rel, 0)}
                   for rel in sorted(fan_out, key=lambda x: -fan_out[x]) if fan_out[rel] >= 25][:20]
    top_fanin = [{"path": rel, "imported_by": fan_in[rel], "lines": lines.get(rel, 0)}
                 for rel in sorted(fan_in, key=lambda x: -fan_in[x])][:15]
    modules = {
        "code_files": len(code_rels), "edges": len(graph.get("edges") or []), "total_lines": sum(lines.values()),
        "max_lines": max(lines.values()) if lines else 0,
        "thresholds": {"oversized": 400, "god": 800, "high_fanout": 25},
        "oversized_count": sum(1 for v in lines.values() if v > 400), "god_count": sum(1 for v in lines.values() if v >= 800),
        "high_fanout_count": sum(1 for v in fan_out.values() if v >= 25),
        "oversized_modules": oversized, "god_modules": god, "high_fanout_modules": high_fanout, "top_fanin": top_fanin,
        # v1.15.1：给 function_complexity 的路径不预过滤 600KB（原 code_rels 保持给依赖图/行数统计不变），
        # 使超限 .py 进入 python_files_listed 与 oversize/unreadable 计数而非被静默漏掉
        "function_complexity": scan_function_complexity(
            target,
            [f["rel"] for f in files
             if Path(f["rel"]).suffix.lower() in CODE_EXTS and not is_test_path(f["rel"])
             and (f["rel"].split("/", 1)[0].lower() if "/" in f["rel"] else "") not in excluded_tops],
        ),
    }

    # ---- B. 子项目覆盖 ----
    manifests = []
    for f in files:
        rel = f["rel"]
        name = Path(rel).name.lower()
        if name in MANIFEST_NAMES or name.endswith(".csproj"):
            manifests.append(rel)
    root_manifests = [m for m in manifests if "/" not in m]
    sub_dirs = sorted({m.rsplit("/", 1)[0] for m in manifests if "/" in m and m.split("/", 1)[0].lower() not in excluded_tops})
    subprojects = []
    for d in sub_dirs[:30]:
        mf = next((m for m in manifests if m.startswith(d + "/")), "")
        tests = [f["rel"] for f in files if f["rel"].startswith(d + "/") and is_test_path(f["rel"])]
        subprojects.append({"dir": d, "manifest": mf, "test_files": len(tests), "has_tests": bool(tests)})

    # ---- C. 交付索引与游离产出 ----
    index_files = [f["rel"] for f in files if f["rel"] in DELIVERY_INDEX_CANDIDATES]
    manifest_files = sorted(f["rel"] for f in files if f["rel"].lower().endswith("manifest.json") and f["rel"].split("/", 1)[0] == "runs")
    indexed_paths: set[str] = set()
    current_index = None
    primary_deliverables: list[str] = []
    for idx_rel in index_files:
        if "current" not in Path(idx_rel).name.lower() and idx_rel != "audits/index.json":
            continue
        try:
            idx = json.loads(read_text(target / idx_rel))
        except Exception:
            continue
        current_index = idx_rel
        if isinstance(idx, dict) and isinstance(idx.get("audits"), dict):
            for info in idx["audits"].values():
                if not isinstance(info, dict):
                    continue
                for k in ("manifest", "report", "scores_path"):
                    v = info.get(k)
                    if isinstance(v, str) and v.strip():
                        indexed_paths.add(v.replace("\\", "/").strip())
        topics = idx.get("topics") if isinstance(idx, dict) else None
        if isinstance(topics, dict):
            for t in topics.values():
                mp = t.get("manifestPath") if isinstance(t, dict) else None
                if not isinstance(mp, str):
                    continue
                mp = mp.replace("\\", "/")
                if mp not in by_rel and not (target / mp).is_file():
                    indexed_paths.add(mp)
                    continue
                try:
                    m = json.loads(read_text(target / mp))
                except Exception:
                    continue
                for row in (m.get("artifacts") or []):
                    if isinstance(row, dict) and isinstance(row.get("path"), str):
                        primary_deliverables.append(row["path"].replace("\\", "/"))
                indexed_paths.update(_delivery_paths_from_manifest(m))
                indexed_paths.add(mp)
    for mrel in manifest_files:
        try:
            m = json.loads(read_text(target / mrel))
        except Exception:
            continue
        indexed_paths.update(_delivery_paths_from_manifest(m))
    unindexed = []
    if current_index:
        for f in files:
            rel = f["rel"]
            top = rel.split("/", 1)[0].lower() if "/" in rel else ""
            low = rel.lower()
            if top not in output_tops:
                continue
            if not low.endswith((".md", ".html", ".htm")) or f["size"] < 800:
                continue
            if any(x in low for x in ("/backup/", "/snapshots/", "/archive/", "/cache/", "/node_modules/")):
                continue
            if Path(rel).name.lower() in {"readme.md", "changelog.md", "license.md"} or is_test_path(rel):
                continue
            if rel in indexed_paths or any(rel.startswith(ip.rstrip("/") + "/") for ip in indexed_paths):
                continue
            unindexed.append({"path": rel, "bytes": f["size"], "mtime": datetime.fromtimestamp(f["mtime"]).astimezone().isoformat(timespec="seconds")})
        unindexed.sort(key=lambda x: x["mtime"], reverse=True)
    delivery_index = {
        "index_found": bool(current_index), "current_index": current_index, "manifests_found": len(manifest_files),
        "indexed_path_count": len(indexed_paths), "primary_deliverables": sorted(set(primary_deliverables))[:60],
        "unindexed_output_count": len(unindexed), "unindexed_outputs": unindexed[:40],
    }

    # ---- D. 兄弟交付物分组（同目录多种格式并存的报告） ----
    groups: dict[str, list] = {}
    for f in files:
        rel = f["rel"]
        top = rel.split("/", 1)[0].lower() if "/" in rel else ""
        low = rel.lower()
        if top not in output_tops or any(x in low for x in ("/backup/", "/snapshots/", "/archive/", "/cache/")):
            continue
        ext = Path(rel).suffix.lower()
        if ext in {".md", ".html", ".htm"} and f["size"] >= 800 and Path(rel).name.lower() not in {"readme.md", "changelog.md"}:
            groups.setdefault(rel.rsplit("/", 1)[0] if "/" in rel else ".", []).append(f)
    sibling_groups = []
    for d, fs in groups.items():
        if len(fs) < 2:
            continue
        newest = max(x["mtime"] for x in fs)
        sibling_groups.append({"dir": d, "newest_mtime": datetime.fromtimestamp(newest).astimezone().isoformat(timespec="seconds"),
                               "files": [{"path": x["rel"], "bytes": x["size"]} for x in sorted(fs, key=lambda y: y["rel"])][:12]})
    sibling_groups.sort(key=lambda g: g["newest_mtime"], reverse=True)

    # ---- E. 文档中声明的命令（验真/自检类） ----
    doc_candidates = []
    for f in files:
        rel = f["rel"]
        low = rel.lower()
        name = Path(rel).name.lower()
        size = f["size"]
        if size > 500_000 or not low.endswith(".md"):
            continue
        if not (name.startswith("readme") or name in {"agents.md", "contributing.md"} or rel.startswith("docs/")):
            continue
        if "/archive/" in low or "/reviews/" in low or "/adr/" in low or "/validation/" in low:
            continue
        doc_candidates.append(rel)
    doc_candidates.sort(key=lambda r: (0 if "/" not in r else 1, r))
    commands = []
    seen_cmd = set()
    span_re = re.compile(r"\x60([^\x60\n]{3,180})\x60")
    for rel in doc_candidates[:80]:
        text = read_text(target / rel, limit=400_000)
        for lineno, line in enumerate(text.splitlines(), 1):
            cands = [m.group(1).strip() for m in span_re.finditer(line)]
            stripped = line.strip().lstrip("$").strip()
            if stripped and stripped not in cands:
                cands.append(stripped)  # 也识别围栏代码块中的整行命令
            for cmd in cands:
                if not _DOC_COMMAND_RE.match(cmd) or not _VERIFY_KEYWORDS.search(cmd):
                    continue
                cmd_norm = re.sub(r"\s+", " ", cmd)
                if cmd_norm in seen_cmd:
                    continue
                seen_cmd.add(cmd_norm)
                commands.append({"doc": rel, "line": lineno, "command": cmd_norm[:180]})
                if len(commands) >= 60:
                    break
            if len(commands) >= 60:
                break
        if len(commands) >= 60:
            break

    required = [
        {"id": "module_cohesion", "item": "arch-cohesion", "what": "上帝文件、超大模块、扇入扇出、职责混杂"},
        {"id": "state_coupling", "item": "arch-state-coupling", "what": "全局共享状态、隐式时序耦合、循环依赖例外"},
        {"id": "delivery_index", "item": "data-delivery-index", "what": "游离于交付索引外的输出、未登记的轮次"},
        {"id": "delivery_verify", "item": "rel-delivery-verify", "what": "实际执行仓库的验真/自检命令并核对同轮 md/html/json"},
        {"id": "test_delivery_gap", "item": "test-delivery-gap", "what": "测试是否覆盖交付物一致性与验真（而非只跑单测）"},
        {"id": "subprojects", "item": "req-subprojects", "what": "子项目/独立清单逐一覆盖并说明测试是否执行"},
        {"id": "security_history", "item": "sec-history", "what": "全历史密钥扫描、锁文件依赖漏洞扫描（未跑则降级）"},
        {"id": "external_egress", "item": "sec-egress", "what": "外部文本发往第三方模型/服务的数据边界"},
        {"id": "documented_claims", "item": "doc-claims-executed", "what": "文档声明的验真/自检命令逐条实测（见 documented_commands）"},
        {"id": "cost_recompute", "item": "eff-cost-recompute", "what": "报告/清单中的成本与计数复算对账"},
    ]
    complexity_cost = _complexity_cost_payload(target, files, modules, commands, home, adir)
    structure_health = _structure_health_payload(target, code_rels, files, lines, excluded_tops)
    return {
        "slug": slug, "target": str(target), "checked_at": now_iso(),
        "modules": modules, "subprojects": subprojects, "root_manifests": root_manifests,
        "delivery_index": delivery_index, "sibling_deliverable_groups": sibling_groups[:25],
        "documented_commands": commands,
        "complexity_cost": complexity_cost,
        "agent_practice": agent_practice_payload(target),
        "structure_health": structure_health,
        "required_deep_checks": required,
        "note": "以上是确定性线索，必须逐项在评分/证据/报告中给出结论；缺失 deepchecks 或必评项未评会让完整度变为 incomplete；agent_practice 与 structure_health 段为可选线索，不计分、不改门槛",
    }


def cmd_deepchecks(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    target = _target_for_slug(home, slug, args)
    adir = audit_dir(home, slug)
    payload = _deepchecks_payload(target, slug, home=home, adir=adir)
    write_json(adir / "deepchecks.json", payload)
    m = payload["modules"]
    di = payload["delivery_index"]
    cc = payload.get("complexity_cost") or {}
    ap = payload.get("agent_practice") or {}
    printed = {
        "slug": slug, "out": str(adir / "deepchecks.json"),
        "modules": {k: m[k] for k in ("code_files", "edges", "max_lines", "oversized_count", "god_count", "high_fanout_count")},
        "god_modules": m["god_modules"][:8],
        "top_fanin": m["top_fanin"][:6],
        "subprojects": payload["subprojects"][:10],
        "delivery_index": {"index_found": di["index_found"], "current_index": di["current_index"],
                           "unindexed_output_count": di["unindexed_output_count"], "unindexed_outputs": di["unindexed_outputs"][:8]},
        "sibling_group_count": len(payload["sibling_deliverable_groups"]),
        "documented_command_count": len(payload["documented_commands"]),
        "documented_commands": payload["documented_commands"][:10],
        "complexity_cost": {"metrics": {k: {"value": v.get("value"), "level": v.get("level")} for k, v in (cc.get("metrics") or {}).items()},
                            "cues": cc.get("cues", []), "not_measured": cc.get("not_measured", [])},
        "agent_practice": {"scanned_files": ap.get("scanned_files"), "cue_found_count": ap.get("cue_found_count"),
                           "cues": [{"id": c["id"], "status": c["status"], "hit_count": c["hit_count"],
                                      "non_test": c["non_test_hit_count"], "test": c["test_hit_count"],
                                      "maps_to": c["maps_to"], "files": c["files"][:4]} for c in (ap.get("cues") or [])]},
        "structure_health": {
            "mechanical_split_groups": ((payload.get("structure_health") or {}).get("mechanical_split") or {}).get("group_count"),
            "duplicate_code_groups": ((payload.get("structure_health") or {}).get("duplicate_code") or {}).get("group_count"),
            "dead_code_candidate_count": ((payload.get("structure_health") or {}).get("dead_code_candidates") or {}).get("candidate_count"),
            "line_count_gate_clue_count": ((payload.get("structure_health") or {}).get("line_count_gate_clues") or {}).get("hit_count"),
        },
        "required_deep_checks": [x["id"] for x in payload["required_deep_checks"]],
    }
    print(json.dumps(printed, ensure_ascii=False, indent=2))
    return 0
