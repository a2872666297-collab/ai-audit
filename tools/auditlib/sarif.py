#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SARIF 2.1.0 导出：只把改动评审的确定性硬门禁/规则裁决写成 error/note。

语义评审（finalize 的 notes / findings）不在这里阻断；SARIF 只服务 CI 的确定性层。
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

from .core import AuditError, VERSION, audit_dir, home_dir, load_json, now_iso, read_text, slug_ok_or_raise
from .change_review_core import compact_review_summary, cr_dir, load_review, resolve_cr_location
from .change_adjudicate import adjudicate_change_review

SCHEMA_URI = "https://json.schemastore.org/sarif-2.1.0.json"
REPO_URL = "https://github.com/a2872666297-collab/ai-audit"
DOC_URL = REPO_URL + "/blob/main/" + quote("docs/SARIF与GitHubAction.md")
DEFAULT_ANCHOR_URI = "README.md"

_RULES = [
    ("AIAUD001", "diff-illegal-path", "改动包含非法/越界路径（..、绝对路径、盘符、反斜杠等）"),
    ("AIAUD002", "diff-scope-violation", "改动超出声明的 allowed_paths 范围"),
    ("AIAUD003", "diff-secret-leak", "新增行疑似包含密钥/凭据"),
    ("AIAUD004", "diff-test-tampering", "删除测试文件或净减少测试定义/断言"),
    ("AIAUD005", "sandbox-test-regression", "沙盒回归新增失败测试"),
    ("AIAUD006", "sandbox-package-regression", "沙盒回归新增失败包/构建失败"),
    ("AIAUD007", "sandbox-patch-failed", "补丁无法在干净基线副本应用"),
    ("AIAUD008", "sandbox-arch-hard-impact", "改动新增上帝文件或 import 循环依赖等架构硬冲击"),
    ("AIAUD009", "verification-incomplete", "未完成沙盒回归、套件未全绿或规则层 BLOCKED（fail-closed）"),
    ("AIAUD010", "rule-verdict-fail", "规则层裁决 FAIL（详细硬门禁见消息）"),
    ("AIAUD011", "verify-warning", "沙盒验证非阻断提示（耗时/基线说明等）"),
    ("AIAUD012", "arch-growth-clue", "新增超大模块线索（非硬阻断）"),
]
_LEVELS = {r[0]: "error" for r in _RULES if r[0] < "AIAUD011"}
_LEVELS.update({"AIAUD011": "note", "AIAUD012": "note"})


def _rule_defs() -> list[dict]:
    out = []
    for rid, name, desc in _RULES:
        out.append({
            "id": rid, "name": name,
            "shortDescription": {"text": desc},
            "fullDescription": {"text": desc},
            "helpUri": DOC_URL,
            "defaultConfiguration": {"level": _LEVELS[rid]},
        })
    return out


def _safe_rel_uri(path: str) -> str | None:
    """转成仓库相对 POSIX URI；非法路径（绝对路径/盘符/..）返回 None，不生成假定位。"""
    s = str(path or "").replace("\\", "/").strip()
    if not s or s.startswith("/") or (len(s) > 1 and s[1] == ":"):
        return None
    parts = [p for p in s.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return quote("/".join(parts), safe="/._-~")


def _loc(uri: str | None, line: int | None = None) -> dict | None:
    if not uri:
        return None
    phys: dict = {"artifactLocation": {"uri": uri}}
    if isinstance(line, int) and line > 0:
        phys["region"] = {"startLine": line}
    return {"physicalLocation": phys}


def _logical(name: str) -> dict:
    return {"logicalLocations": [{"fullyQualifiedName": name}]}


def _res(rule_id: str, msg: str, uri: str | None = None, line: int | None = None,
         logical: str | None = None) -> dict:
    r = {"ruleId": rule_id, "level": _LEVELS[rule_id], "message": {"text": str(msg)}}
    locs = []
    phys = _loc(uri, line)
    if phys:
        locs.append(phys)
    if logical:
        locs.append(_logical(logical))
    if locs:
        r["locations"] = locs
    return r


def _anchor_uri(rec: dict, override: str | None = None) -> str:
    """GitHub Code Scanning 要求每条 result 至少有 physicalLocation（仅 logical 不算）。

    有源码位置的发现各自带真位置；整次评审级发现退回到本次改动的首个合法文件，第 1 行，
    并在消息里明确标注“仅定位锚点”。没有合法改动路径时用仓库级默认 README.md（可 --anchor-uri 覆盖）。
    """
    if override is not None and str(override).strip():
        uri = _safe_rel_uri(override)
        if not uri:
            raise AuditError("--anchor-uri 必须是非空仓库相对 POSIX 路径（不能是绝对路径、盘符或含 ..）")
        return uri
    for f in rec.get("files") or []:
        if isinstance(f, dict):
            uri = _safe_rel_uri(f.get("path") or "")
            if uri:
                return uri
    return DEFAULT_ANCHOR_URI


def _has_physical_location(result: dict) -> bool:
    for loc in result.get("locations") or []:
        phys = loc.get("physicalLocation") if isinstance(loc, dict) else None
        art = phys.get("artifactLocation") if isinstance(phys, dict) else None
        if isinstance(art, dict) and isinstance(art.get("uri"), str) and art["uri"]:
            return True
    return False


def _attach_anchor(result: dict, anchor_uri: str) -> None:
    """给无 physicalLocation 的 result 加一个诚实的定位锚点（不改已有精确定位）。"""
    if _has_physical_location(result):
        return
    phys = {"physicalLocation": {"artifactLocation": {"uri": anchor_uri}, "region": {"startLine": 1}}}
    result["locations"] = [phys] + list(result.get("locations") or [])
    result.setdefault("properties", {})["locationAnchor"] = "review-level"
    msg = result.get("message") or {}
    if isinstance(msg, dict) and isinstance(msg.get("text"), str):
        msg["text"] = msg["text"] + f"（该发现无单一源码位置；Code Scanning 定位锚点为 {anchor_uri} 第 1 行，仅用于上传承载告警）"


def build_sarif(rec: dict, anchor_uri: str | None = None) -> dict:
    """由一条 change-review 记录生成 SARIF。只读 rec，不修改。"""
    hc = rec.get("hard_checks") or {}
    v = rec.get("verify") or {}
    rv = rec.get("rule_verdict") or {}
    anchor = _anchor_uri(rec, anchor_uri)
    out: list[dict] = []

    for item in hc.get("path_violations") or []:
        out.append(_res("AIAUD001", f"非法 diff 路径: {item}"))
    for rel in hc.get("scope_violations") or []:
        out.append(_res("AIAUD002", f"改动超出 allowed_paths 范围: {rel}", _safe_rel_uri(rel)))
    for leak in hc.get("secret_leaks") or []:
        if not isinstance(leak, dict):
            continue
        uri = _safe_rel_uri(leak.get("file"))
        line = leak.get("line") if isinstance(leak.get("line"), int) else None
        out.append(_res("AIAUD003", f"新增行疑似密钥（规则 {leak.get('rule')}，已脱敏预览 {leak.get('preview')}）",
                        uri, line))
    tt = hc.get("test_tampering") or {}
    for rel in tt.get("deleted_test_files") or []:
        out.append(_res("AIAUD004", f"补丁删除了测试文件: {rel}", _safe_rel_uri(rel)))
    for w in tt.get("weakened_test_files") or []:
        if not isinstance(w, dict):
            continue
        out.append(_res("AIAUD004", f"测试文件净减少测试定义/断言（{w.get('kind')}）: {w.get('path')}",
                        _safe_rel_uri(w.get("path"))))
    for tid in v.get("regressions") or []:
        out.append(_res("AIAUD005", f"沙盒新增失败测试: {tid}", logical=str(tid)))
    for pkg in v.get("package_regressions") or []:
        out.append(_res("AIAUD006", f"沙盒新增失败包/构建失败: {pkg}", logical=str(pkg)))
    if v.get("patch_error"):
        out.append(_res("AIAUD007", f"补丁无法在干净基线副本应用: {v.get('patch_error')}"))
    for ah in v.get("arch_hard_issues") or []:
        out.append(_res("AIAUD008", str(ah)))

    status = rv.get("status")
    if status == "BLOCKED":
        reasons = "；".join(str(x) for x in (rv.get("reasons") or [])) or "规则层 BLOCKED"
        out.append(_res("AIAUD009", reasons))
    elif status == "FAIL" and not out:
        out.append(_res("AIAUD010", "；".join(str(x) for x in (rv.get("reasons") or [])) or "规则层 FAIL"))
    elif not status:
        out.append(_res("AIAUD009", "尚未生成 rule_verdict；请先运行 review-change adjudicate"))

    for w in v.get("verify_warnings") or []:
        out.append(_res("AIAUD011", str(w)))
    for clue in v.get("arch_new_issues") or []:
        out.append(_res("AIAUD012", str(clue)))
    for result in out:
        _attach_anchor(result, anchor)

    used = {r["ruleId"] for r in out}
    rules = [r for r in _rule_defs() if r["id"] in used] if used else _rule_defs()
    run = {
        "tool": {"driver": {"name": "ai-audit", "version": VERSION, "semanticVersion": VERSION,
                            "informationUri": REPO_URL, "rules": rules}},
        "automationDetails": {"id": f"ai-audit/{rec.get('slug')}/{rec.get('cr_id')}"},
        "properties": {"ruleStatus": status or None, "verdict": rv.get("verdict"),
                       "basis": rv.get("basis"), "verifiedByTests": rv.get("verified_by_tests"),
                       "deterministic": True, "semanticOpinionIncluded": False,
                       "locationAnchorUri": anchor},
        "results": out,
    }
    if not out:
        run["invocations"] = [{"executionSuccessful": True, "endTimeUtc": now_iso()}]
    if v.get("command"):
        run["properties"]["verifyCommand"] = v.get("command")
    return {"$schema": SCHEMA_URI, "version": "2.1.0", "runs": [run]}


def sarif_counts(doc: dict) -> dict:
    counts = {"error": 0, "warning": 0, "note": 0, "none": 0, "total": 0}
    for r in (doc.get("runs") or [{}])[0].get("results") or []:
        lv = str(r.get("level") or "warning")
        counts[lv] = counts.get(lv, 0) + 1
        counts["total"] += 1
    return counts


def _latest_review(home: Path, slug: str) -> dict:
    d = cr_dir(home, slug)
    files = sorted(d.glob("cr-*.json"), key=lambda p: p.stat().st_mtime, reverse=True) if d.is_dir() else []
    if not files:
        raise AuditError(f"没有任何 change-review 记录: {slug}")
    rec = load_json(files[0])
    if not isinstance(rec, dict) or not rec.get("cr_id"):
        raise AuditError("最新改动评审记录不可读")
    return rec


def cmd_sarif(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    if getattr(args, "cr_id", None):
        slug, rec = resolve_cr_location(home, args.cr_id, args.slug)
    else:
        rec = _latest_review(home, slug)
    if not rec.get("rule_verdict"):
        rec = load_review(home, slug, rec["cr_id"])
        adjudicate_change_review(home, slug, rec["cr_id"])
        rec = load_review(home, slug, rec["cr_id"])
    doc = build_sarif(rec, anchor_uri=getattr(args, "anchor_uri", None))
    out_path = Path(args.out).resolve() if getattr(args, "out", None) else (
        audit_dir(home, slug) / "ai-audit.sarif")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    counts = sarif_counts(doc)
    fail_on = getattr(args, "fail_on", "error") or "error"
    failed = counts.get("error", 0) > 0 if fail_on == "error" else (
        (counts.get("error", 0) + counts.get("warning", 0)) > 0 if fail_on == "warning" else False)
    print(json.dumps({
        "slug": slug, "cr_id": rec.get("cr_id"), "rule_status": (rec.get("rule_verdict") or {}).get("status"),
        "sarif_file": str(out_path), "counts": counts, "fail_on": fail_on, "failed": failed,
        "semantic_opinion_included": False,
    }, ensure_ascii=False, indent=2))
    return 1 if failed else 0
