#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""可选 SonarQube 体检灯：只读汇总 SonarQube `api/issues/search` 结果，给健康提醒与排查线索。

边界（与 v1.13 hotspots / external-review 一致）：
- 只读，不安装/不启动/不调用 scanner 或 Docker；在线模式仅在用户显式给 `--url` 时读其 Web API。
- 结果写 `audits/<slug>/sonar.json`，带 `advisory_only=True`、`affects_scores=False`、
  `affects_gate=False`、`affects_sarif=False`、`affects_adjudicate=False`。
- 体检灯不是分数、不是门禁、不是漏洞证明：red 成功生成时退出码仍为 0。
- 灯只看**非测试源码 + 路径未能映射部分**的未解决 VULNERABILITY / BUG（未映射的不敢保证不在源码，
  宁亮红/黄也不误给绿），不看 SonarQube 的 BLOCKER/CRITICAL 严重度——避免 S3776 / S3516 坏味把灯刷红。
- 数据未看全时不给绿灯（gray），防“只看了第一页就报 0 问题”。
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .core import (
    AuditError, home_dir, is_test_path, now_iso, read_text, redact_text,
    safe_join, safe_relative_path, slug_ok_or_raise, write_json,
)
from .core_base import VERSION

SCHEMA = "sonar-health-light/v1"
OUTPUT_FILENAME = "sonar.json"
SEVERITIES = ("BLOCKER", "CRITICAL", "MAJOR", "MINOR", "INFO")
TYPES = ("BUG", "VULNERABILITY", "CODE_SMELL")
MAX_LIMIT = 100
MAX_API_RESULTS = 10000  # SonarQube api/issues/search 深分页上限（p * ps <= 10000）
_MAX_INPUT_BYTES = 50 * 1024 * 1024
_PAGE_SIZE = 500
_MAX_MESSAGE_CHARS = 300
# 环境变量名与 project key 刻意只允许 ASCII：\w 会放进中文等 Unicode 字符（有意不采纳 S6353 建议）。
_PROJECT_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,400}$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_SAFE_OPENER = None


def _boundary() -> dict:
    return {
        "advisory_only": True,
        "affects_scores": False,
        "affects_gate": False,
        "affects_sarif": False,
        "affects_adjudicate": False,
        "counts_as_shared_audit_evidence": False,
    }


def _nonneg_int(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _clean(value, limit: int = _MAX_MESSAGE_CHARS) -> str | None:
    if not isinstance(value, str):
        return None
    text, _ = redact_text(value)
    if len(text) > limit:
        text = text[:limit].rstrip() + " …[truncated]"
    return text


def _positive_line(value) -> int | None:
    n = _nonneg_int(value)
    return n if n and n > 0 else None


def _issue_line(issue: dict) -> int | None:
    line = _positive_line(issue.get("line"))
    if line:
        return line
    tr = issue.get("textRange")
    return _positive_line(tr.get("startLine")) if isinstance(tr, dict) else None


def _is_unresolved(issue: dict) -> bool:
    """是否未解决：服务端 `resolved` 显式字段优先，避免把 resolved=False 的项按状态名误排。"""
    if issue.get("resolved") is True or issue.get("resolution"):
        return False
    if issue.get("resolved") is False:
        return True
    status = issue.get("status")
    if isinstance(status, str) and status.upper() in ("CLOSED", "RESOLVED"):
        return False
    return True


def _safe_rel(raw: str) -> str | None:
    candidate = raw.strip().replace("\\", "/")
    while candidate.startswith("./"):
        candidate = candidate[2:]
    try:
        return safe_relative_path(candidate, "SonarQube issue 路径")
    except AuditError:
        return None


def _component_paths(payload: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    comps = payload.get("components")
    if not isinstance(comps, list):
        return out
    for c in comps:
        if not isinstance(c, dict) or c.get("qualifier") not in (None, "FIL"):
            continue
        key, path = c.get("key"), c.get("path")
        if not isinstance(key, str) or not isinstance(path, str):
            continue
        norm = _safe_rel(path)
        if norm is not None:
            out[key] = norm
    return out


def _candidate_from_component(comp: str, issue: dict, project_key: str | None) -> list[str]:
    """component 形如 '<projectKey>:<rel>'；project_key 本身可能含 ':'，不能盲目 split(':', 1)。"""
    candidates = []
    prefixes = []
    for pk in (project_key, issue.get("project")):
        if isinstance(pk, str) and pk and pk not in prefixes:
            prefixes.append(pk)
    for pk in prefixes:
        prefix = pk + ":"
        if comp.startswith(prefix):
            candidates.append(comp[len(prefix):])
    if ":" in comp:
        # 兜底取最后一个冒号后部分（覆盖 components 未带、project 字段也缺的分页后段）
        candidates.append(comp.rsplit(":", 1)[1])
    return candidates


def _issue_rel_path(issue: dict, component_paths: dict[str, str], project_key: str | None = None) -> str | None:
    comp = issue.get("component")
    if isinstance(comp, str) and comp in component_paths:
        return _safe_rel(component_paths[comp])
    if isinstance(issue.get("path"), str):
        found = _safe_rel(issue["path"])
        if found is not None:
            return found
    if isinstance(comp, str):
        for cand in _candidate_from_component(comp, issue, project_key):
            found = _safe_rel(cand)
            if found is not None:
                return found
    return None


def _empty_type_counts() -> dict:
    return dict.fromkeys((*TYPES, "OTHER"), 0)


def _inc_type(counts: dict, itype) -> str:
    key = itype if isinstance(itype, str) and itype in TYPES else "OTHER"
    counts[key] += 1
    return key


def _issue_identity(item: dict) -> str:
    k = item.get("key")
    if isinstance(k, str) and k:
        return "key:" + k
    raw = json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
    return "fp:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _as_int(value, name: str) -> int:
    if isinstance(value, bool):
        raise AuditError(f"sonar {name} 必须是整数")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise AuditError(f"sonar {name} 必须是整数") from None


def _validate_limit(value, name: str = "--limit", max_value: int = MAX_LIMIT) -> int:
    value = _as_int(value, name)
    if value < 1 or value > max_value:
        raise AuditError(f"sonar {name} 必须是 1 到 {max_value} 的整数")
    return value


def _partition_issues(raw_issues: list) -> tuple:
    """按 key（缺 key 时按规范化指纹）去重并分离已解决项。"""
    seen: set[str] = set()
    active: list[dict] = []
    status_counts: dict[str, int] = {}
    duplicate_keys = 0
    resolved_excluded = 0
    for item in raw_issues:
        if not isinstance(item, dict):
            raise AuditError("SonarQube issues 数组元素必须是 JSON 对象")
        ident = _issue_identity(item)
        if ident in seen:
            duplicate_keys += 1
            continue
        seen.add(ident)
        st = item.get("status") if isinstance(item.get("status"), str) else "UNSPECIFIED"
        status_counts[st] = status_counts.get(st, 0) + 1
        if _is_unresolved(item):
            active.append(item)
        else:
            resolved_excluded += 1
    loaded_unique = len(active) + resolved_excluded
    return active, duplicate_keys, status_counts, resolved_excluded, loaded_unique


def _accumulate_active(active: list[dict], component_paths: dict[str, str], project_key: str | None) -> dict:
    acc = {
        "source_counts": _empty_type_counts(), "test_counts": _empty_type_counts(),
        "unmapped_counts": _empty_type_counts(),
        "by_severity": dict.fromkeys((*SEVERITIES, "OTHER"), 0),
        "rule_stats": {}, "file_stats": {},
        "s3516_samples": [], "s3776_count": 0,
    }
    for issue in active:
        rel = _issue_rel_path(issue, component_paths, project_key)
        if rel is None:
            _inc_type(acc["unmapped_counts"], issue.get("type"))
            continue
        if is_test_path(rel):
            _inc_type(acc["test_counts"], issue.get("type"))
            continue
        _accumulate_source_issue(issue, rel, acc)
    return acc


def _accumulate_source_issue(issue: dict, rel: str, acc: dict) -> None:
    itype = issue.get("type") if issue.get("type") in TYPES else "OTHER"
    sev = issue.get("severity") if issue.get("severity") in SEVERITIES else "OTHER"
    rule = issue.get("rule") if isinstance(issue.get("rule"), str) and issue["rule"] else "unknown"
    acc["by_severity"][sev] += 1
    _inc_type(acc["source_counts"], issue.get("type"))

    rs = acc["rule_stats"].setdefault(rule, {"rule": rule, "count": 0, "by_type": {}, "sample_message": None})
    rs["count"] += 1
    rs["by_type"][itype] = rs["by_type"].get(itype, 0) + 1
    if rs["sample_message"] is None:
        rs["sample_message"] = _clean(issue.get("message"))

    ent = acc["file_stats"].setdefault(rel, {
        "path": rel, "total": 0, "vulnerability": 0, "bug": 0, "code_smell": 0, "_rules": {},
    })
    ent["total"] += 1
    if itype in ("VULNERABILITY", "BUG", "CODE_SMELL"):
        ent[itype.lower()] += 1
    ent["_rules"][rule] = ent["_rules"].get(rule, 0) + 1

    line = _issue_line(issue)
    if rule.endswith(":S3516") and len(acc["s3516_samples"]) < 3:
        acc["s3516_samples"].append({"path": rel, "line": line})
    if rule.endswith(":S3776"):
        acc["s3776_count"] += 1


def _decide_light(source_counts: dict, unmapped_counts: dict, details_complete: bool,
                  loaded_total: int, server_total: int) -> tuple[str, str]:
    v_src, v_un = source_counts["VULNERABILITY"], unmapped_counts["VULNERABILITY"]
    b_src, b_un = source_counts["BUG"], unmapped_counts["BUG"]
    if v_src + v_un > 0:
        extra = f"（其中路径未能映射、无法排除在源码外的 {v_un} 条）" if v_un else ""
        return "red", f"已读取未解决问题中共有 {v_src + v_un} 条 VULNERABILITY 线索{extra}，需优先打开看代码核实"
    if b_src + b_un > 0:
        extra = f"（含路径未能映射的 {b_un} 条）" if b_un else ""
        return "yellow", f"未发现 VULNERABILITY 线索，但有 {b_src + b_un} 条 BUG 线索待核实{extra}"
    if not details_complete:
        return "gray", (
            f"只读取了 {loaded_total} / 服务端 {server_total} 条未解决问题明细，未看到的部分不能当作 0，"
            "因此不给绿灯；可用更大 --max-issues 或拆范围重跑"
        )
    return "green", "已完整读取未解决问题，源码（非测试文件）中 SonarQube 未报 VULNERABILITY 或 BUG"


def _top_source_files(file_stats: dict, target: Path | None, limit: int) -> list[dict]:
    ordered = sorted(
        file_stats.values(),
        key=lambda e: (-e["vulnerability"], -e["bug"], -e["code_smell"], -e["total"], e["path"]),
    )
    files_out = []
    for ent in ordered[:limit]:
        top_r = sorted(ent["_rules"].items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        exists_in_target = None
        if target is not None:
            try:
                exists_in_target = bool(safe_join(target, ent["path"], "SonarQube 文件路径").is_file())
            except AuditError:
                exists_in_target = False
        files_out.append({
            "path": ent["path"], "total": ent["total"], "vulnerability": ent["vulnerability"],
            "bug": ent["bug"], "code_smell": ent["code_smell"],
            "top_rules": [{"rule": k, "count": c} for k, c in top_r],
            "exists_in_target": exists_in_target,
        })
    return files_out


def _hotspot_overlap(home: Path | None, slug: str, files_out: list[dict], limit: int) -> dict:
    result = {"available": False, "reason": "no_hotspots_json", "files": []}
    if home is None:
        return result
    hp = home / "audits" / slug / "hotspots.json"
    if not hp.is_file():
        return result
    try:
        hdata = json.loads(read_text(hp))
    except (ValueError, OSError):
        return result
    if not (isinstance(hdata, dict) and hdata.get("available") is True and isinstance(hdata.get("hotspots"), list)):
        return result
    hmap = {h["path"]: h for h in hdata["hotspots"] if isinstance(h, dict) and isinstance(h.get("path"), str)}
    overlaps = []
    for f in files_out:
        h = hmap.get(f["path"])
        if h is not None:
            overlaps.append({
                "path": f["path"], "sonar_total": f["total"], "sonar_bug": f["bug"],
                "sonar_vulnerability": f["vulnerability"],
                "hotspot_rank_index": h.get("hotspot_rank_index"),
                "commit_count": h.get("commit_count"), "current_loc": h.get("current_loc"),
            })
    overlaps.sort(key=lambda x: (-(x["sonar_bug"] + x["sonar_vulnerability"]), -x["sonar_total"], x["path"]))
    return {
        "available": True, "reason": None, "files": overlaps[:limit],
        "note": "同时出现在 SonarQube 源码问题 Top 与热点 Top 中的文件，优先人工排查；交集为空不代表没问题（--limit 截断或窗口不同）。",
    }


def summarize_sonar_payload(
    payload,
    *,
    slug: str,
    source_kind: str,
    source_label: str,
    limit: int = 15,
    target: Path | None = None,
    home: Path | None = None,
    project_key: str | None = None,
    server_type_totals: dict | None = None,
    fetch_meta: dict | None = None,
) -> dict:
    """把 `api/issues/search` 响应规整成体检灯 JSON（纯内存、确定性）。"""
    limit = _validate_limit(limit)
    slug = slug_ok_or_raise(slug)
    if project_key is not None:
        _validate_project_key(project_key)
    if not isinstance(payload, dict) or not isinstance(payload.get("issues"), list):
        raise AuditError("SonarQube 输入必须是含 issues 数组的 JSON 对象（api/issues/search 输出）")
    server_total = _nonneg_int(payload.get("total"))
    if server_total is None:
        server_total = len(payload["issues"])

    active, duplicate_keys, status_counts, resolved_excluded, loaded_unique = _partition_issues(payload["issues"])
    details_complete = loaded_unique >= server_total and not (fetch_meta or {}).get("stopped_early", False)
    acc = _accumulate_active(active, _component_paths(payload), project_key)
    source_counts, test_counts, unmapped_counts = acc["source_counts"], acc["test_counts"], acc["unmapped_counts"]
    unmapped_active = sum(unmapped_counts.values())
    light_level, light_reason = _decide_light(
        source_counts, unmapped_counts, details_complete, loaded_unique, server_total,
    )
    top_rules = sorted(acc["rule_stats"].values(), key=lambda r: (-r["count"], r["rule"]))[:limit]
    files_out = _top_source_files(acc["file_stats"], target, limit)
    hotspot_overlap = _hotspot_overlap(home, slug, files_out, limit)
    s3516_total = sum(rs["count"] for r, rs in acc["rule_stats"].items() if r.endswith(":S3516"))
    total_active = len(active)

    return {
        "schema": SCHEMA, "slug": slug, "generated_at": now_iso(),
        "tool": "ai-audit sonar (SonarQube 只读体检灯汇总器)", "version": VERSION,
        **_boundary(), "available": True,
        "source": {
            "kind": source_kind, "label": _clean(source_label, 500), "project_key_hint": project_key,
            "server_total_reported": server_total, "issues_loaded_unique": loaded_unique,
            "duplicate_keys_skipped": duplicate_keys, "details_complete": details_complete,
            "server_type_totals_unresolved_all_files": server_type_totals, "fetch": fetch_meta,
            "note": "server_type_totals（若有）含测试文件，是全查询精确计数；源码/测试/未映射拆分只按已加载明细统计。",
        },
        "light": {
            "level": light_level, "reason": light_reason,
            "basis": (
                "非测试源码未解决 VULNERABILITY 或路径未映射的 VULNERABILITY > 0 → red；"
                "否则上述范围（源码+未映射）BUG > 0 → yellow；否则已完整读取 → green；未看全 → gray。"
                "路径未映射的项不敢断定不在源码，宁亮灯不误给绿灯。"
            ),
            "exit_code": 0, "not_a_gate": True,
        },
        "source_issues": {
            "loaded_unresolved_total": sum(source_counts.values()),
            "by_type": source_counts, "by_severity": acc["by_severity"],
            "note": "by_type / by_severity 只统计已加载、路径合法、非测试的未解决明细；severity 含代码坏味严重度，不直接触发灯变色。",
        },
        "test_file_issues": {
            "loaded_unresolved_total": sum(test_counts.values()), "by_type": test_counts,
            "note": "测试文件里的问题单独列出，不触发体检灯变色，但仍值得修（本仓实测 BUG 均在测试里）。",
        },
        "other_accounting": {
            "resolved_excluded": resolved_excluded, "unmapped_path_active": unmapped_active,
            "unmapped_by_type": unmapped_counts, "status_counts_in_input": status_counts,
            "invariant_check": (sum(source_counts.values()) + sum(test_counts.values()) + unmapped_active) == total_active,
        },
        "noise_cues": {
            "s3516_same_return_value": {
                "loaded_source_count": s3516_total, "sample_locations": acc["s3516_samples"],
                "hint": "S3516（总是返回同一值）对 CLI 入口函数 cmd_* 恒 return 0 常是误报；本仓实测 SonarQube 13 条 BLOCKER 全部来自它。须看代码确认，不当真 bug。",
            },
            "s3776_cognitive_complexity": {
                "loaded_source_count": acc["s3776_count"],
                "hint": "S3776 认知复杂度偏高属于可维护性线索，不是功能缺陷；可结合 hotspot_overlap 找‘又大又常改’的文件优先人工评估，不为清零而拆函数。",
            },
        },
        "top_rules": top_rules, "top_source_files": files_out, "hotspot_overlap": hotspot_overlap,
        "limitations": [
            "体检灯只是外部工具的提醒灯：不进 A/B/C/S 评分、不进 validate / adjudicate / SARIF，也不阻断 PR（red 退出码也是 0）。",
            "SonarQube Community Build 对 Python 安全规则覆盖有限：VULNERABILITY=0 不等于项目安全。",
            "SAST 规则会有误报（如 S3516 对 CLI 退出码）也会漏报；灯的颜色只表示‘值不值得去看一眼’，结论必须回到代码与测试证据。",
            "路径未能映射的未解决 VULN/BUG 无法证明不在源码里，因此也触发红/黄灯（宁亮灯不误给绿）；未映射的 CODE_SMELL 不影响灯色。",
            "源码/测试拆分只基于已加载明细；服务端精确类型总数（若有）含测试文件，未加载页的归属以 gray 保守提示。",
        ],
        "note": (
            f"源码代码坏味（CODE_SMELL）当前加载到 {source_counts['CODE_SMELL']} 条，仅作复杂度/可维护性体检线索，"
            "不参与灯颜色判定。不要为‘把灯变绿/清零坏味’做无关重构。"
        ),
    }


def _validate_base_url(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise AuditError("sonar --url 不能为空")
    raw = raw.strip()
    if any(ord(ch) <= 32 or ord(ch) > 127 for ch in raw):
        raise AuditError("sonar --url 只允许不含空白/控制字符的 ASCII 地址（如 http://127.0.0.1:9000）")
    try:
        parts = urllib.parse.urlsplit(raw)
        _ = parts.port
    except ValueError:
        raise AuditError("sonar --url 格式非法（IPv6 括号或端口不合法）") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise AuditError("sonar --url 只支持 http/https 且必须带主机名")
    if parts.username or parts.password:
        raise AuditError("sonar --url 不得内嵌用户名/密码；请用 --token-env 指定环境变量名传 token")
    if parts.query or parts.fragment:
        raise AuditError("sonar --url 请只给 SonarQube 基础地址（不带 ?query 或 #fragment）")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))


def _validate_project_key(key) -> str:
    if not isinstance(key, str) or not _PROJECT_KEY_RE.match(key):
        raise AuditError("sonar --project-key 只能是 1-400 位字母、数字、._:-")
    return key


class _closing:
    def __init__(self, obj):
        self.obj = obj

    def __enter__(self):
        return self.obj

    def __exit__(self, *exc):
        close = getattr(self.obj, "close", None)
        if callable(close):
            close()


def _origin(parts: urllib.parse.SplitResult) -> tuple:
    try:
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    except ValueError:
        raise AuditError("sonar 收到端口非法的重定向地址，拒绝跟随") from None
    return (parts.scheme.lower(), (parts.hostname or "").lower(), port)


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    """同源跳转照常跟随；跨源/跨端口/https→http 降级一律拒绝，防 Basic token 被转发给第三方。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old_parts = urllib.parse.urlsplit(req.full_url)
        new_parts = urllib.parse.urlsplit(newurl)
        if new_parts.scheme.lower() not in ("http", "https") or _origin(new_parts) != _origin(old_parts):
            raise AuditError("sonar 拒绝跨源或非 http(s) 重定向，防止 Authorization token 外泄")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_opener():
    global _SAFE_OPENER
    if _SAFE_OPENER is None:
        _SAFE_OPENER = urllib.request.build_opener(_SameOriginRedirectHandler())
    return _SAFE_OPENER


def _http_get_issues(base_url: str, params: dict, token: str | None, timeout: int, opener=None) -> dict:
    req_url = f"{base_url}/api/issues/search?{urllib.parse.urlencode(params)}"
    headers = {"Accept": "application/json", "User-Agent": f"ai-audit-sonar-light/{VERSION}"}
    if token:
        basic = base64.b64encode(f"{token}:".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {basic}"
    req = urllib.request.Request(req_url, headers=headers, method="GET")
    open_fn = opener if opener is not None else _default_opener().open
    try:
        resp = open_fn(req, timeout=timeout)
        with _closing(resp) as r:
            body = r.read(_MAX_INPUT_BYTES + 1)
    except AuditError:
        raise
    except urllib.error.HTTPError as exc:
        raise AuditError(f"SonarQube API 返回 HTTP {exc.code}（请检查地址、project-key 与 token 权限）") from None
    except OSError as exc:
        # URLError、TimeoutError 均是 OSError 子类
        reason, _ = redact_text(str(getattr(exc, "reason", exc))[:200])
        raise AuditError(f"无法连接 SonarQube（请确认服务已启动、地址可达）：{reason}") from None
    except (http.client.HTTPException, ValueError) as exc:
        msg, _ = redact_text(str(exc)[:200])
        raise AuditError(f"读取 SonarQube 响应失败：{msg}") from None
    if len(body) > _MAX_INPUT_BYTES:
        raise AuditError("SonarQube 单次响应超过大小上限（50MB），请缩小查询范围")
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        raise AuditError("SonarQube 返回的不是合法 UTF-8 JSON 或嵌套过深") from None
    if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
        raise AuditError("SonarQube 响应缺少 issues 数组，拒绝当作空结果")
    return data


def _append_page_items(page_items: list, seen: set[str], collected: list[dict], max_issues: int) -> None:
    for item in page_items:
        if not isinstance(item, dict):
            continue
        ident = _issue_identity(item)
        if ident in seen:
            continue
        seen.add(ident)
        collected.append(item)
        if len(collected) >= max_issues:
            return


def _merge_page_components(components_map: dict, data: dict) -> None:
    comps = data.get("components")
    if isinstance(comps, list):
        for c in comps:
            if isinstance(c, dict) and isinstance(c.get("key"), str):
                components_map.setdefault(c["key"], c)


def _fetch_detail_pages(base_url: str, common: dict, token: str | None, timeout: int, max_issues: int, opener) -> tuple:
    collected: list[dict] = []
    seen: set[str] = set()
    components_map: dict = {}
    server_total = None
    pages_fetched = 0
    stopped_early = False
    pages_cap = min(math.ceil(max_issues / _PAGE_SIZE), MAX_API_RESULTS // _PAGE_SIZE)
    for page in range(1, pages_cap + 1):
        data = _http_get_issues(base_url, {**common, "ps": _PAGE_SIZE, "p": page}, token, timeout, opener)
        pages_fetched += 1
        if server_total is None:
            st = _nonneg_int(data.get("total"))
            server_total = st if st is not None else len(data["issues"])
        _merge_page_components(components_map, data)
        if not data["issues"]:
            stopped_early = len(collected) < server_total
            break
        _append_page_items(data["issues"], seen, collected, max_issues)
        if len(collected) >= min(server_total, max_issues) or len(collected) >= MAX_API_RESULTS:
            stopped_early = len(collected) < server_total
            break
    return collected, list(components_map.values()), server_total, pages_fetched, stopped_early


def fetch_sonar_issues(
    url: str,
    project_key: str,
    *,
    token_env: str = "SONAR_TOKEN",
    max_issues: int = 2000,
    timeout: int = 15,
    opener=None,
) -> tuple[dict, dict, dict]:
    """显式 --url 模式下分页只读拉取 api/issues/search，并查 3 次 ps=1 取服务端按类型精确总数。"""
    base_url = _validate_base_url(url)
    _validate_project_key(project_key)
    max_issues = _validate_limit(max_issues, "--max-issues", MAX_API_RESULTS)
    timeout = _validate_limit(timeout, "--timeout", 120)
    if not isinstance(token_env, str) or not _ENV_NAME_RE.match(token_env):
        raise AuditError("sonar --token-env 必须是合法环境变量名（默认 SONAR_TOKEN；不接受直接传 token 字符串）")
    token = (os.environ.get(token_env) or "").strip() or None

    common = {"componentKeys": project_key, "resolved": "false"}
    collected, components, server_total, pages_fetched, stopped_early = _fetch_detail_pages(
        base_url, common, token, timeout, max_issues, opener,
    )
    server_type_totals = {}
    for t in TYPES:
        d = _http_get_issues(base_url, {**common, "types": t, "ps": 1, "p": 1}, token, timeout, opener)
        st = _nonneg_int(d.get("total"))
        server_type_totals[t] = st if st is not None else 0

    payload = {"total": server_total, "issues": collected, "components": components}
    meta = {
        "mode": "live_api_readonly", "base_url": base_url, "project_key": project_key, "resolved": False,
        "pages_fetched": pages_fetched, "max_issues": max_issues, "stopped_early": stopped_early,
        "token_env_used": token_env if token else None, "token_recorded": False,
        "detail_counts_note": "issues 只取未解决（resolved=false）的前 max_issues 条；server_type_totals 是服务端按类型精确总数（含测试文件）。",
    }
    return payload, server_type_totals, meta


def read_sonar_input_file(path_str: str) -> tuple[dict, str]:
    try:
        p = Path(path_str).expanduser().resolve()
        if not p.is_file():
            raise AuditError(f"sonar --input 文件不存在：{p}")
        size = p.stat().st_size
        if size > _MAX_INPUT_BYTES:
            raise AuditError(f"sonar --input 文件超过 50MB 上限（{size} 字节）")
        raw = p.read_text(encoding="utf-8")
    except AuditError:
        raise
    except (OSError, ValueError, RuntimeError):
        raise AuditError(f"sonar --input 文件无法读取或路径非法：{path_str!r}") from None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise AuditError(f"sonar --input 不是合法 UTF-8 JSON 或嵌套过深：{p}") from None
    if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
        raise AuditError(f"sonar --input 缺少 issues 数组，拒绝当作 0 问题处理：{p}")
    return data, str(p)


def cmd_sonar(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    has_input = bool(getattr(args, "input", None))
    has_url = bool(getattr(args, "url", None))
    if has_input == has_url:
        raise AuditError("sonar 必须且只能指定 --input FILE（离线导出 JSON）或 --url URL（在线只读查询）之一")

    limit = _validate_limit(args.limit)
    project_key_hint = getattr(args, "project_key", None) or None
    if project_key_hint is not None:
        _validate_project_key(project_key_hint)
    target = None
    if getattr(args, "target", None):
        try:
            target = Path(args.target).expanduser().resolve()
            is_dir = target.is_dir()
        except (OSError, ValueError, RuntimeError):
            raise AuditError(f"sonar --target 路径非法：{args.target!r}") from None
        if not is_dir:
            raise AuditError(f"sonar --target 目录不存在：{target}")

    if has_input:
        payload, label = read_sonar_input_file(args.input)
        source_kind, server_type_totals = "input_file", None
        fetch_meta = {"mode": "offline_file"}
    else:
        if not project_key_hint:
            raise AuditError("sonar --url 模式必须同时提供 --project-key")
        max_issues = _validate_limit(args.max_issues, "--max-issues", MAX_API_RESULTS)
        payload, server_type_totals, fetch_meta = fetch_sonar_issues(
            args.url, project_key_hint, token_env=args.token_env,
            max_issues=max_issues, timeout=_as_int(args.timeout, "--timeout"),
        )
        label, source_kind = fetch_meta["base_url"], "live_api"

    report = summarize_sonar_payload(
        payload, slug=slug, source_kind=source_kind, source_label=label,
        limit=limit, target=target, home=home, project_key=project_key_hint,
        server_type_totals=server_type_totals, fetch_meta=fetch_meta,
    )
    out = home / "audits" / slug / OUTPUT_FILENAME
    write_json(out, report)

    view = {
        "slug": slug, "out": str(out), "light": report["light"],
        "source_by_type": report["source_issues"]["by_type"],
        "test_file_by_type": report["test_file_issues"]["by_type"],
        "details_complete": report["source"]["details_complete"],
        "top_source_files": [
            {k: f[k] for k in ("path", "total", "vulnerability", "bug", "code_smell")}
            for f in report["top_source_files"][:5]
        ],
        **_boundary(), "note": report["limitations"][0],
    }
    print(json.dumps(view, ensure_ascii=False, indent=2))
    return 0
