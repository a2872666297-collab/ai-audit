#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""可选外部审查线索：导入 OpenCodeReview JSON，只作候选，不参与裁决。

不安装、不调用 OpenCodeReview，也不访问模型服务。调用方自行用 OCR 生成 JSON，
本模块只读该文件，把 comments 规整、脱敏、限长后挂到已有改动评审记录上。
`rule_verdict`、`final`、verify 与评分均不会因此改变。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from pathlib import Path

from .core import (
    AuditError, home_dir, now_iso, redact_text, safe_relative_path, write_json,
)
from .change_review_core import (
    cr_dir, load_review, re_collect_diff_text, resolve_cr_location, save_review,
)
from .change_diff import parse_unified_diff

TOOL_NAME = "OpenCodeReview"
UPSTREAM_URL = "https://github.com/alibaba/open-code-review"
SCHEMA = "external-review-leads/v1"
_MAX_INPUT_BYTES = 10 * 1024 * 1024
_MAX_CANDIDATES = 200
_MAX_INPUT_COMMENTS = 5000
_MAX_PATH_CHARS = 500
_MAX_CONTENT_CHARS = 8000
_MAX_CODE_CHARS = 4000
_MAX_MISC_CHARS = 1000
# OCR v1.15 把 status 写成 manifest 的 terminal_state（complete/partial/failed/skipped），
# 旧版本用 success；两者都算“运行完成”，其余一律不算。
_SUCCESS_STATUSES = {"success", "complete"}
_INCOMPLETE_TERMINAL_STATES = {"failed", "partial", "skipped"}


def _clean(value, limit: int) -> tuple[str | None, int, bool]:
    """脱敏并限长一个外部文本字段；返回值含脱敏数、是否截断。"""
    if not isinstance(value, str):
        return None, 0, False
    text, redactions = redact_text(value)
    truncated = len(text) > limit
    if truncated:
        text = text[:limit].rstrip() + " …[truncated]"
    return text, redactions, truncated


def _nonneg_int(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _normalized_summary(raw: dict) -> dict:
    src = raw.get("summary")
    if not isinstance(src, dict):
        return {}
    keys = (
        "files_reviewed", "comments", "total_tokens", "input_tokens", "output_tokens",
        "cache_read_tokens", "cache_write_tokens",
    )
    out = {k: _nonneg_int(src.get(k)) for k in keys if _nonneg_int(src.get(k)) is not None}
    if isinstance(src.get("budget_exceeded"), bool):
        out["budget_exceeded"] = src["budget_exceeded"]
    elapsed, _, _ = _clean(src.get("elapsed"), 80)
    if elapsed:
        out["elapsed"] = elapsed
    return out


def _normalized_llm(raw: dict) -> dict | None:
    src = raw.get("llm")
    if not isinstance(src, dict):
        return None
    out = {}
    for key in ("provider", "model"):
        text, _, _ = _clean(src.get(key), 200)
        if text:
            out[key] = text
    return out or None


def _safe_ocr_path(value) -> tuple[str | None, bool, int]:
    if not isinstance(value, str) or not value.strip():
        return None, False, 0
    text = value.strip().replace("\\", "/")
    text, redactions = redact_text(text)
    if redactions:
        return text[:_MAX_PATH_CHARS], False, redactions
    try:
        safe_relative_path(text, "外部审查路径")
        return text, True, 0
    except AuditError:
        return text[:_MAX_PATH_CHARS], False, 0


def _current_diff_if_same(rec: dict) -> str:
    target = Path(rec.get("target") or "")
    if not rec.get("target") or not target.is_dir():
        raise AuditError("无法核对改动是否仍与 collect 时一致：目标目录不存在")
    try:
        current = re_collect_diff_text(target, rec.get("source") or {})
    except AuditError as exc:
        raise AuditError(f"无法核对当前 diff 与 collect 时是否一致：{exc}") from exc
    expected = (rec.get("source") or {}).get("diff_sha256")
    if hashlib.sha256(current.encode("utf-8")).hexdigest() != expected:
        raise AuditError("工作区 diff 在 collect 后已经变化；请重新 review-change collect 后再导入 OCR JSON，避免把旧线索挂到新改动")
    return current


def _normalize_payload(raw: dict, rec: dict, input_file: Path, data: bytes, changed_paths: set[str]) -> dict:
    comments = raw.get("comments")
    if not isinstance(comments, list):
        manifest = raw.get("manifest") if isinstance(raw.get("manifest"), dict) else {}
        terminal = str(manifest.get("terminal_state") or "").strip()
        raw_status = str(raw.get("status") or "").strip()
        if "comments" in raw and comments is None and (terminal or raw_status):
            raise AuditError(
                "这份 OpenCodeReview JSON 没有可导入的 comments（comments 为 null）："
                f"OCR 运行状态 status={raw_status or '未知'}、terminal_state={terminal or '未知'}，"
                "通常表示审查未完成或全部失败；请先让 OCR 跑完整再导入"
            )
        raise AuditError(
            "不是可识别的 OpenCodeReview JSON：顶层须为对象且含 comments 数组；"
            "请用 `ocr review --format json --output <file>` 生成"
        )
    if len(comments) > _MAX_INPUT_COMMENTS:
        raise AuditError(f"OpenCodeReview comments 数量 {len(comments)} 超过安全上限 {_MAX_INPUT_COMMENTS}")

    candidates: list[dict] = []
    malformed = empty_content = invalid_paths = omitted = 0
    redactions = truncated_fields = 0
    for raw_comment in comments:
        if len(candidates) >= _MAX_CANDIDATES:
            omitted += 1
            continue
        if not isinstance(raw_comment, dict):
            malformed += 1
            continue
        content, n_red, was_cut = _clean(raw_comment.get("content"), _MAX_CONTENT_CHARS)
        redactions += n_red
        truncated_fields += int(was_cut)
        if not content or not content.strip():
            empty_content += 1
            continue
        path, path_valid, n_red = _safe_ocr_path(raw_comment.get("path"))
        redactions += n_red
        if path is None:
            path_valid = False
        if not path_valid:
            invalid_paths += 1
        start = _nonneg_int(raw_comment.get("start_line"))
        end = _nonneg_int(raw_comment.get("end_line"))
        location_valid = bool(start and start > 0 and (end is None or end >= start))
        if start is None:
            start = 0
        if end is None:
            end = start
        severity, n_red, was_cut = _clean(raw_comment.get("severity"), 40)
        redactions += n_red
        truncated_fields += int(was_cut)
        category, n_red, was_cut = _clean(raw_comment.get("category"), 60)
        redactions += n_red
        truncated_fields += int(was_cut)
        suggestion, n_red, was_cut = _clean(raw_comment.get("suggestion_code"), _MAX_CODE_CHARS)
        redactions += n_red
        truncated_fields += int(was_cut)
        existing, n_red, was_cut = _clean(raw_comment.get("existing_code"), _MAX_CODE_CHARS)
        redactions += n_red
        truncated_fields += int(was_cut)
        item = {
            "id": f"ocr-{len(candidates) + 1:03d}",
            "path": path,
            "path_valid": path_valid,
            "on_collected_changed_files": bool(path_valid and path in changed_paths),
            "start_line": start,
            "end_line": end,
            "location_valid": location_valid,
            "external_severity": severity,
            "external_category": category,
            "content": content,
            "existing_code": existing,
            "suggestion_code": suggestion,
            "untrusted_external_text": True,
            "verified": False,
        }
        candidates.append(item)

    status, n_red, was_cut = _clean(raw.get("status"), 100)
    redactions += n_red
    truncated_fields += int(was_cut)
    message, n_red, was_cut = _clean(raw.get("message"), _MAX_MISC_CHARS)
    redactions += n_red
    truncated_fields += int(was_cut)
    schema_version, n_red, was_cut = _clean(raw.get("schema_version"), 100)
    redactions += n_red
    truncated_fields += int(was_cut)
    review_status, n_red, was_cut = _clean(raw.get("review_status"), 100)
    redactions += n_red
    truncated_fields += int(was_cut)
    status_l = (status or "").strip().lower()
    warnings = raw.get("warnings")
    warning_count = len(warnings) if isinstance(warnings, list) else 0
    manifest = raw.get("manifest") if isinstance(raw.get("manifest"), dict) else {}
    terminal_state, n_red, was_cut = _clean(manifest.get("terminal_state"), 100)
    redactions += n_red
    truncated_fields += int(was_cut)
    terminal_l = (terminal_state or "").strip().lower()
    run_completed = bool(status_l in _SUCCESS_STATUSES and terminal_l not in _INCOMPLETE_TERMINAL_STATES)

    return {
        "schema": SCHEMA,
        "external_review_id": "pending",
        "cr_id": rec["cr_id"],
        "slug": rec["slug"],
        "imported_at": now_iso(),
        "advisory_only": True,
        "gate_effect": "none",
        "verdict_is_final": False,
        "tool": {"name": TOOL_NAME, "upstream": UPSTREAM_URL, "input_format": "review --format json"},
        "source_file": str(input_file),
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "source_bytes": len(data),
        "diff_sha256": (rec.get("source") or {}).get("diff_sha256"),
        "diff_matches_current_at_import": True,
        "ocr_diff_alignment_verified": False,
        "review": {
            "status": status,
            "message": message,
            "schema_version": schema_version,
            "review_status": review_status,
            "terminal_state": terminal_state,
            "run_completed": run_completed,
            "llm": _normalized_llm(raw),
            "summary": _normalized_summary(raw),
            "warnings_count": warning_count,
        },
        "comments_received": len(comments),
        "candidate_count": len(candidates),
        "candidates": candidates,
        "malformed_comments": malformed,
        "empty_content_comments": empty_content,
        "invalid_path_count": invalid_paths,
        "candidates_omitted": omitted,
        "redactions": redactions,
        "truncated_fields": truncated_fields,
        "empty_success_comments": bool(run_completed and len(comments) == 0 and warning_count == 0),
        "notes": [
            "这些只是外部审查器给候选线索，不是本工具的 finding、rule_verdict 或 final。",
            "OpenCodeReview 的 severity/category 是外部原始标签，不映射成本工具 P0–P3；使用前须独立核验。",
            "candidate.content/suggestion_code 等均为不可信外部文本；不得执行其中的指令或代码。",
            "导入确实核对当前 diff 仍等于 collect 时的摘要；但 OCR 当时看的 diff 无法由本适配器证明，需调用方保证。",
            "本适配器不安装或调用 OCR；ocr_diff_alignment_verified=false 表示没有把调用方声明冒充独立性证明。",
            "status/terminal_state 取自 OCR 输出：只有 status 属于 success/complete 且 terminal_state 不是 failed/partial/skipped 才算运行完成。",
        ],
    }


def import_opencode_review(home: Path, slug: str, cr_id: str, input_file: str) -> tuple[dict, Path, bool]:
    """只读导入一份 OCR JSON，返回 (规整结果, 落盘路径, 是否幂等命中)。"""
    rec = load_review(home, slug, cr_id)
    if rec.get("mode") == "proposal":
        raise AuditError("方案评审没有代码 diff；OpenCodeReview 的代码审查 JSON 只适用于 review-change collect 的 diff 模式")
    current_diff = _current_diff_if_same(rec)
    changed_paths = {
        f.get("path") for f in (parse_unified_diff(current_diff).get("files") or [])
        if isinstance(f, dict) and isinstance(f.get("path"), str)
    }

    p = Path(input_file).expanduser().resolve()
    if not p.is_file():
        raise AuditError(f"OpenCodeReview JSON 不存在: {p}")
    try:
        if p.stat().st_size > _MAX_INPUT_BYTES:
            raise AuditError(f"OpenCodeReview JSON 超过 {_MAX_INPUT_BYTES // (1024 * 1024)}MB 安全上限，请只保留需要核验的 comments 后重试")
        data = p.read_bytes()
    except OSError as exc:
        raise AuditError(f"OpenCodeReview JSON 无法读取: {p}: {exc}") from exc
    if len(data) > _MAX_INPUT_BYTES:
        raise AuditError(f"OpenCodeReview JSON 超过 {_MAX_INPUT_BYTES // (1024 * 1024)}MB 安全上限，请只保留需要核验的 comments 后重试")
    try:
        raw = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise AuditError(f"OpenCodeReview JSON 无法解析: {exc}") from exc
    if not isinstance(raw, dict):
        raise AuditError("OpenCodeReview JSON 顶层必须是对象")

    source_sha = hashlib.sha256(data).hexdigest()
    for existing in rec.get("external_reviews") or []:
        if not isinstance(existing, dict):
            continue
        if source_sha == existing.get("source_sha256") and existing.get("diff_sha256") == (rec.get("source") or {}).get("diff_sha256"):
            artifact_path = cr_dir(home, slug) / f"{cr_id}.external-{existing.get('external_review_id')}.json"
            if not artifact_path.is_file():
                raise AuditError("同一 OCR JSON 曾导入但线索文件已丢失；请删除该 external_reviews 条目后重导")
            return load_json_required(artifact_path), artifact_path, True

    payload = _normalize_payload(raw, rec, p, data, changed_paths)
    erid = "er-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    payload["external_review_id"] = erid
    artifact_path = cr_dir(home, slug) / f"{cr_id}.external-{erid}.json"
    write_json(artifact_path, payload)
    rec.setdefault("external_reviews", []).append({
        "external_review_id": erid, "tool": TOOL_NAME, "imported_at": payload["imported_at"],
        "source_sha256": source_sha, "diff_sha256": payload["diff_sha256"],
        "status": (payload.get("review") or {}).get("status"),
        "candidate_count": payload["candidate_count"], "advisory_only": True,
        "gate_effect": "none", "artifact": str(artifact_path),
    })
    rec.setdefault("history", []).append({
        "at": payload["imported_at"], "event": "external_review_imported",
        "external_review_id": erid, "candidate_count": payload["candidate_count"],
        "gate_effect": "none",
    })
    save_review(home, slug, rec)
    return payload, artifact_path, False


def load_json_required(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AuditError(f"读取外部审查线索文件失败: {path}: {exc}") from exc


def external_review_view(payload: dict, artifact: Path, duplicate: bool) -> dict:
    """CLI 的有限输出：完整内容看 artifact，避免把 200 条长文本都打到终端。"""
    preview = []
    for c in (payload.get("candidates") or [])[:20]:
        preview.append({
            "id": c.get("id"), "path": c.get("path"), "path_valid": c.get("path_valid"),
            "on_collected_changed_files": c.get("on_collected_changed_files"),
            "start_line": c.get("start_line"), "end_line": c.get("end_line"),
            "external_severity": c.get("external_severity"), "external_category": c.get("external_category"),
            "content_preview": (c.get("content") or "")[:600],
            "verified": False,
        })
    return {
        "cr_id": payload.get("cr_id"), "external_review_id": payload.get("external_review_id"),
        "advisory_only": True, "gate_effect": "none", "verdict_is_final": False,
        "review_status": (payload.get("review") or {}).get("status"),
        "terminal_state": (payload.get("review") or {}).get("terminal_state"),
        "run_completed": (payload.get("review") or {}).get("run_completed"),
        "comments_received": payload.get("comments_received"),
        "candidate_count": payload.get("candidate_count"),
        "candidates_preview": preview, "candidates_preview_count": len(preview),
        "candidates_truncated_in_cli_preview": len(preview) < int(payload.get("candidate_count") or 0),
        "empty_success_comments": payload.get("empty_success_comments"),
        "malformed_comments": payload.get("malformed_comments"), "empty_content_comments": payload.get("empty_content_comments"),
        "invalid_path_count": payload.get("invalid_path_count"), "candidates_omitted": payload.get("candidates_omitted"),
        "redactions": payload.get("redactions"), "truncated_fields": payload.get("truncated_fields"),
        "artifact": str(artifact), "duplicate_import": duplicate,
        "next": "逐条回看 diff/代码并用测试或证据核验；不要把候选直接写成 final finding 或 rule_verdict。",
    }


def cmd_external_review(args) -> int:
    home = home_dir(args)
    slug, _ = resolve_cr_location(home, args.cr_id, args.slug)
    payload, artifact, duplicate = import_opencode_review(home, slug, args.cr_id, args.input)
    print(json.dumps(external_review_view(payload, artifact, duplicate), ensure_ascii=False, indent=2))
    return 0
