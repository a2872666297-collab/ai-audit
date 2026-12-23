#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""intake 确定性核验：结构规范化、一手出处可核查、通用术语地位、查重、密钥扫描与 rubric 影响预览。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .core import AuditError, _active_flags, load_json, now_iso, redact_text, find_secret_matches
from .teaching import (
    GLOSSARY_DEPTHS, GLOSSARY_SOURCE_MARKER, GLOSSARY_STATUSES, LESSON_CATEGORIES,
    _jsonl_load, _validate_sources, load_glossary,
)
from .intake_base import ACTIVE_DUP_STATUSES, INTAKE_KINDS, candidate_hash, list_records

_PROFILE_FLAGS = {
    "has_llm", "has_agent", "has_multi_agent", "has_rag", "has_web", "has_db",
    "has_external_api", "has_batch_outputs", "has_generated_content",
    "has_financial_calc", "has_untrusted_input",
}
_RUBRIC_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")

_ITEM_KEYS = {
    "glossary": ("kind", "en", "ipa", "zh", "plain", "technical", "domain", "purpose",
                 "scenarios", "related", "status", "depth", "sources", "project_examples"),
    "lesson": ("kind", "category", "title", "symptom", "recommendation", "verification",
               "applicable_flags", "applicable_types", "sources", "source_note"),
    "rubric": ("kind", "dimension", "id", "title", "weight", "trigger", "source",
               "source_label", "source_citation", "sources"),
}


def normalize_items(raw_items) -> tuple[list[dict], list[str]]:
    errors = []
    if not isinstance(raw_items, list) or not raw_items:
        return [], ["items 必须是非空数组（每项含 kind=glossary/lesson/rubric）"]
    if len(raw_items) > 50:
        errors.append("单次 intake 最多 50 条候选条目，请拆分")
    out = []
    for i, raw in enumerate(raw_items, 1):
        if not isinstance(raw, dict):
            errors.append(f"items[{i}] 必须是 JSON 对象")
            continue
        kind = raw.get("kind")
        if kind not in INTAKE_KINDS:
            errors.append(f"items[{i}] 的 kind 必须是 glossary / lesson / rubric，收到: {kind!r}")
            continue
        rec = {k: raw[k] for k in _ITEM_KEYS[kind] if k in raw}
        rec["kind"] = kind
        if kind == "glossary":
            rec.setdefault("related", [])
            rec.setdefault("depth", "deep")
            rec.setdefault("project_examples", [])
        elif kind == "lesson":
            rec.setdefault("applicable_flags", [])
            rec.setdefault("applicable_types", [])
            rec.setdefault("source_note", "")
        elif kind == "rubric":
            rec.setdefault("trigger", [])
        out.append(rec)
    return out, errors


def _known_flags(rubric: dict) -> set:
    flags = set(_PROFILE_FLAGS)
    for d in rubric.get("dimensions") or []:
        for it in d.get("items") or []:
            flags.update(str(t) for t in (it.get("trigger") or []))
    return flags


def _nonempty_str(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _str_list(v, allow_empty=True) -> bool:
    if not isinstance(v, list):
        return False
    if not allow_empty and not v:
        return False
    return all(isinstance(x, str) and x.strip() for x in v)


def _dup_key(item: dict):
    kind = item.get("kind")
    if kind == "glossary" and isinstance(item.get("en"), str):
        return (kind, item["en"].strip().lower())
    if kind == "lesson" and isinstance(item.get("title"), str):
        return (kind, item["title"].strip().lower())
    if kind == "rubric" and isinstance(item.get("id"), str):
        return (kind, item["id"].strip())
    return None


def _source_check(source, quote: str) -> list[str]:
    errors = []
    if not isinstance(source, dict):
        return ["source 必须是对象，且包含 url / doi / citation 至少一种可核查出处"]
    url = str(source.get("url") or "").strip()
    doi = str(source.get("doi") or "").strip()
    citation = str(source.get("citation") or "").strip()
    has_url = url.startswith(("https://", "http://")) and len(url) > 12
    has_doi = len(doi) >= 5 and bool(GLOSSARY_SOURCE_MARKER.search(doi) or re.match(r"^10\.\d{4,9}/", doi))
    has_citation = bool(citation) and bool(GLOSSARY_SOURCE_MARKER.search(citation))
    if not (has_url or has_doi or has_citation):
        errors.append("source 缺少可核查出处：须含 http(s) URL、DOI 或带标准/文献标识的 citation")
    if not _nonempty_str(quote) or len(quote.strip()) < 8:
        errors.append("quote 必须为从来源摘取的原文字面片段（去空白后至少 8 字符），不得凭印象编造")
    return errors


def verify_items(home: Path, items: list[dict], source, quote, exclude_intake_id: str | None = None) -> dict:
    errors = list(_source_check(source, quote))
    warnings: list[str] = []
    items = items if isinstance(items, list) else []
    if not items:
        errors.append("候选 items 为空")

    rp = home / "rubric" / "rubric.v1.json"
    rubric = load_json(rp) if rp.exists() else {"dimensions": [], "sources_catalog": {}}
    dim_ids = {d["id"] for d in rubric.get("dimensions") or []}
    rubric_ids = {it.get("id") for d in rubric.get("dimensions") or [] for it in (d.get("items") or [])}
    catalog = rubric.get("sources_catalog") or {}
    known_flags = _known_flags(rubric)

    glossary = load_glossary(home)
    g_by_en = {str(g.get("en") or "").strip().lower(): g for g in glossary if g.get("en")}
    g_zh = {str(g.get("zh") or "").strip() for g in glossary if g.get("zh")}
    lessons = _jsonl_load(home / "learning" / "lessons.jsonl")
    l_titles = {str(x.get("title") or "").strip().lower() for x in lessons if x.get("title")}

    other_keys: dict[tuple, str] = {}
    for rec in list_records(home):
        if rec.get("id") == exclude_intake_id or rec.get("status") not in ACTIVE_DUP_STATUSES:
            continue
        for it in rec.get("items") or []:
            k = _dup_key(it)
            if k is not None:
                other_keys[k] = str(rec.get("id"))

    seen_keys = set()
    for i, it in enumerate(items, 1):
        if not isinstance(it, dict):
            errors.append(f"items[{i}] 不是对象")
            continue
        kind = it.get("kind")
        label = f"items[{i}]({kind})"
        if kind not in INTAKE_KINDS:
            continue
        try:
            _validate_sources(it.get("sources"))
        except AuditError as exc:
            errors.append(f"{label} 缺少可核查出处 sources: {exc}")

        if kind == "glossary":
            for req in ("en", "zh", "ipa", "plain", "technical", "domain", "purpose"):
                if not _nonempty_str(it.get(req)):
                    errors.append(f"{label} 缺少非空字符串字段: {req}")
            if not _str_list(it.get("scenarios"), allow_empty=False):
                errors.append(f"{label} 的 scenarios 必须是非空字符串数组")
            if not _str_list(it.get("related")):
                errors.append(f"{label} 的 related 必须是字符串数组")
            if not _str_list(it.get("project_examples")):
                errors.append(f"{label} 的 project_examples 必须是字符串数组")
            if it.get("status") not in GLOSSARY_STATUSES:
                errors.append(f"{label} 的术语标准地位 status 只能是 {'/'.join(sorted(GLOSSARY_STATUSES))}；禁止 project_custom/unverified 冒充通用知识（生命周期 candidate 只记录在 intake 记录顶层）")
            if it.get("depth") not in GLOSSARY_DEPTHS:
                errors.append(f"{label} 的 depth 只能是 deep 或 brief")
            if _nonempty_str(it.get("en")):
                low = it["en"].strip().lower()
                if low in g_by_en:
                    errors.append(f"{label} 与现有术语库重复: {it['en']}（已有 {g_by_en[low].get('id')}）")
                elif _nonempty_str(it.get("zh")) and it["zh"].strip() in g_zh:
                    warnings.append(f"{label} 中文名与现有术语相同但英文不同（{it['zh']}），请独立复核确认是否近义词重复")
        elif kind == "lesson":
            if it.get("category") not in LESSON_CATEGORIES:
                errors.append(f"{label} 的 category 必须是 {'/'.join(sorted(LESSON_CATEGORIES))}")
            for req in ("title", "symptom", "recommendation", "verification"):
                if not _nonempty_str(it.get(req)):
                    errors.append(f"{label} 缺少非空字符串字段: {req}")
            for f in ("applicable_flags", "applicable_types"):
                if not _str_list(it.get(f)):
                    errors.append(f"{label} 的 {f} 必须是字符串数组")
            for fl in it.get("applicable_flags") or []:
                if isinstance(fl, str) and fl not in known_flags:
                    errors.append(f"{label} 的 applicable_flags 含未知画像 flag: {fl}")
            if not isinstance(it.get("source_note", ""), str):
                errors.append(f"{label} 的 source_note 必须是字符串")
            if _nonempty_str(it.get("title")) and it["title"].strip().lower() in l_titles:
                errors.append(f"{label} 与现有经验库重复（相同标题）: {it['title']}")
        elif kind == "rubric":
            if it.get("dimension") not in dim_ids:
                errors.append(f"{label} 的 dimension 不在 rubric 维度中: {it.get('dimension')!r}")
            rid = it.get("id")
            if not (isinstance(rid, str) and _RUBRIC_ID_RE.match(rid)):
                errors.append(f"{label} 的 id 必须是小写字母/数字/连字符（3-64 字符）")
            elif rid in rubric_ids:
                errors.append(f"{label} 的 rubric 检查项 id 已存在: {rid}")
            if not _nonempty_str(it.get("title")):
                errors.append(f"{label} 的 title 必须是非空字符串")
            w = it.get("weight")
            if isinstance(w, bool) or not isinstance(w, (int, float)) or not (0 < w <= 10):
                errors.append(f"{label} 的 weight 必须是 (0, 10] 区间的数字")
            trig = it.get("trigger")
            if not _str_list(trig):
                errors.append(f"{label} 的 trigger 必须是字符串数组（flags）")
            else:
                bad = [t for t in trig if t not in known_flags]
                if bad:
                    errors.append(f"{label} 的 trigger 含未知 flag: {', '.join(bad)}")
            skey = it.get("source")
            if not _nonempty_str(skey):
                errors.append(f"{label} 必须提供 source（sources_catalog 键名）")
            elif skey not in catalog:
                cit = it.get("source_citation")
                if not _nonempty_str(cit) or not GLOSSARY_SOURCE_MARKER.search(cit):
                    errors.append(f"{label} 的新 source={skey} 不在 sources_catalog 中，须提供含 URL/DOI/标准号的 source_citation")

        dk = _dup_key(it)
        if dk is not None:
            if dk in seen_keys:
                errors.append(f"{label} 在本次候选内重复: {dk[1]}")
            seen_keys.add(dk)
            if dk in other_keys:
                errors.append(f"{label} 与其他待审/已合并候选重复: {dk[1]}（见 {other_keys[dk]}）")

    affected_audits: set[str] = set()
    rub_trigs = [it.get("trigger") or [] for it in items if isinstance(it, dict) and it.get("kind") == "rubric"]
    if rub_trigs:
        aud_root = home / "audits"
        if aud_root.is_dir():
            for d in sorted(p for p in aud_root.iterdir() if p.is_dir()):
                pp = d / "profile.json"
                if not pp.is_file():
                    continue
                try:
                    prof = load_json(pp)
                except AuditError:
                    continue
                active = _active_flags(prof or {})
                for trig in rub_trigs:
                    if not trig or set(trig) & active:
                        affected_audits.add(d.name)
        if affected_audits:
            warnings.append("rubric 候选将在既有审计档案（" + ", ".join(sorted(affected_audits)) + "）中触发；merge 时会对默认 slug 重算 score 并校验 validate，不通过自动回滚")

    blob = json.dumps({"source": source, "quote": quote, "items": items}, ensure_ascii=False, default=str)
    _, n_red = redact_text(blob)
    secret_detected = bool(n_red or find_secret_matches(blob, "intake"))
    if secret_detected:
        errors.append("候选内容疑似包含密钥/令牌等敏感凭据，拒绝写入知识库与证据")

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "checked_at": now_iso(),
        "candidate_hash": candidate_hash(items),
        "secret_detected": secret_detected,
        "redactions": n_red,
        "impact_preview": {"affected_audits": sorted(affected_audits)},
    }
