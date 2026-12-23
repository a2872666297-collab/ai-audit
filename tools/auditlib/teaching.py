#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""教学模块：术语库、教学日志与跨项目经验库。"""

from __future__ import annotations

import json
import re

from pathlib import Path
from .core import (
    AuditError, _active_flags, audit_dir, home_dir, load_json, now_iso, redact_text, slug_ok_or_raise,
    today_str,
)

GLOSSARY_STATUSES = {"industry_standard", "standard_spec", "common_practice"}

GLOSSARY_SOURCE_MARKER = re.compile(
    r"(https?://|doi:|arXiv:|IEEE|ISO/IEC|ISO\s+\d|NIST|OWASP|ISTQB|IETF|RFC\s+\d|CEBM|EU\s+AI\s+Act)",
    re.IGNORECASE,
)


def _validate_sources(sources) -> list[str]:
    """教学术语必须给出可核查的一手出处（标准/论文/官方文档链接）。"""
    if not isinstance(sources, list) or not sources:
        raise AuditError("术语条目必须在 sources 中提供至少一个可核查出处（标准/论文/官方文档链接）")
    out = []
    for s in sources:
        if not isinstance(s, str) or len(s.strip()) < 12:
            raise AuditError("sources 每项必须是可核查的具体出处字符串（标准编号、文献或 URL）")
        item = s.strip()
        if not GLOSSARY_SOURCE_MARKER.search(item):
            raise AuditError(f"sources 出处缺少可核查标识（URL/DOI/标准编号/文献）：{item}")
        out.append(item)
    return out


GLOSSARY_DEPTHS = {"deep", "brief"}


def load_glossary(home: Path) -> list[dict]:
    p = home / "learning" / "glossary.jsonl"
    if not p.exists():
        return []
    out = []
    for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise AuditError(f"glossary.jsonl 第 {i} 行不是合法 JSON: {exc}")
    return out


def cmd_glossary(args) -> int:
    home = home_dir(args)
    action = args.glossary_action
    terms = load_glossary(home)
    if action == "list":
        rows = [{"id": t.get("id"), "en": t.get("en"), "zh": t.get("zh"), "ipa": t.get("ipa"), "status": t.get("status")} for t in terms]
        print(json.dumps({"count": len(rows), "terms": rows}, ensure_ascii=False, indent=2))
        return 0
    if action == "get":
        q = (args.term or "").strip().lower()
        for t in terms:
            if q and (str(t.get("en", "")).lower() == q or str(t.get("zh", "")).lower() == q or str(t.get("id", "")).lower() == q):
                print(json.dumps(t, ensure_ascii=False, indent=2))
                return 0
        raise AuditError(f"术语库中没有: {args.term}")
    if action == "search":
        q = (args.query or "").strip().lower()
        hits = [t for t in terms if q and any(q in str(t.get(k, "")).lower() for k in ("en", "zh", "plain", "technical", "domain"))]
        print(json.dumps({"query": q, "count": len(hits), "terms": hits[:20]}, ensure_ascii=False, indent=2))
        return 0
    if action == "add":
        entry = load_json(Path(args.entry).resolve())
        if not isinstance(entry, dict):
            raise AuditError("术语条目必须是 JSON 对象")
        for req in ("en", "zh", "ipa", "plain", "technical", "domain", "purpose"):
            if not isinstance(entry.get(req), str) or not entry[req].strip():
                raise AuditError(f"术语条目缺少必填字段或为空: {req}" + ("（英语术语音标，如 /ˈeɪdʒənt/）" if req == "ipa" else ""))
        if not isinstance(entry.get("scenarios"), list) or not entry["scenarios"]:
            raise AuditError("术语条目的 scenarios 必须是非空数组")
        if entry.get("related") is not None and not isinstance(entry.get("related"), list):
            raise AuditError("related 必须是数组")
        if entry.get("sources") is not None and not isinstance(entry.get("sources"), list):
            raise AuditError("sources 必须是数组")
        status = entry.get("status")
        if status not in GLOSSARY_STATUSES:
            raise AuditError("status 只能是 AI 与工程化通用知识地位: " + " / ".join(sorted(GLOSSARY_STATUSES)))
        depth = entry.get("depth", "deep")
        if depth not in GLOSSARY_DEPTHS:
            raise AuditError("depth 必须是 deep 或 brief")
        sources = _validate_sources(entry.get("sources"))
        if any(str(t.get("en", "")).strip().lower() == entry["en"].strip().lower() for t in terms):
            raise AuditError(f"术语已存在: {entry['en']}；请先使用 glossary get/search")
        entry.setdefault("id", "T" + str(len(terms) + 1).zfill(3))
        if any(t.get("id") == entry["id"] for t in terms):
            nums = [int(m.group(1)) for t in terms for m in [re.match(r"T(\d+)$", str(t.get("id", "")))] if m]
            entry["id"] = "T" + str((max(nums) if nums else len(terms)) + 1).zfill(3)
        entry["related"] = entry.get("related") or []
        entry["sources"] = sources
        entry.setdefault("first_seen", today_str())
        entry["depth"] = depth
        p = home / "learning" / "glossary.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        print(json.dumps({"added": entry["id"], "en": entry["en"], "status": status}, ensure_ascii=False))
        return 0
    raise AuditError("未知 glossary 动作")


LESSON_CATEGORIES = {"overengineering", "underengineering", "security", "output", "reliability", "cost", "process"}


def _jsonl_load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise AuditError(f"{path.name} 第 {i} 行不是合法 JSON: {exc}")
    return out


def _teaching_stats(entries: list, glossary: list):
    stats: dict = {}
    weak: dict = {}
    for e in entries:
        seen_at = e.get("logged_at")
        for t in e.get("terms") or []:
            key = t.get("id") or ("name:" + str(t.get("term", "")).strip().lower())
            st = stats.setdefault(key, {"id": t.get("id"), "term": t.get("term"), "zh": t.get("zh"),
                                        "encounters": 0, "deep": 0, "brief": 0, "last_seen": None, "weak_count": 0})
            st["encounters"] += 1
            if t.get("depth") == "deep":
                st["deep"] += 1
            else:
                st["brief"] += 1
            st["last_seen"] = seen_at
            if t.get("note"):
                st["note"] = t.get("note")
        for wp in e.get("weak_points") or []:
            w = weak.setdefault(wp, {"text": wp, "count": 0, "last_seen": None})
            w["count"] += 1
            w["last_seen"] = seen_at
    for key, st in stats.items():
        g = None
        for item in glossary:
            if (st.get("id") and item.get("id") == st.get("id")) or str(item.get("en", "")).lower() == str(st.get("term", "")).lower():
                g = item
                break
        if g:
            st["id"] = g.get("id")
            st["zh"] = g.get("zh")
            st["term"] = g.get("en") or st.get("term")
        names = [str(x).lower() for x in [st.get("id"), st.get("term"), st.get("zh")] if x]
        wc = 0
        for wp in weak:
            low = wp.lower()
            if any(n and n in low for n in names):
                wc += 1
        st["weak_count"] = wc
        st["suggested_depth"] = "deep" if (wc > 0 or st["encounters"] < 2) else "brief"
    terms_sorted = sorted(stats.values(), key=lambda x: (-x["encounters"], str(x.get("term"))))
    weak_sorted = sorted(weak.values(), key=lambda x: (-x["count"], x["text"]))
    return terms_sorted, weak_sorted


def cmd_teaching(args) -> int:
    home = home_dir(args)
    glossary = load_glossary(home)
    log_path = home / "learning" / "learning-log.jsonl"
    entries = _jsonl_load(log_path)
    if args.entry:
        if not args.slug:
            raise AuditError("记录教学日志需要 --slug")
        slug = slug_ok_or_raise(args.slug)
        doc = load_json(Path(args.entry).resolve())
        if not isinstance(doc, dict):
            raise AuditError("教学日志条目必须是 JSON 对象")
        raw_terms = doc.get("terms") or []
        if not isinstance(raw_terms, list):
            raise AuditError("terms 必须是数组")
        unknown = []
        terms = []
        for t in raw_terms:
            if not isinstance(t, dict):
                raise AuditError("terms 中每项必须是对象")
            depth = t.get("depth", "brief")
            if depth not in GLOSSARY_DEPTHS:
                raise AuditError("depth 必须是 deep 或 brief")
            tid = t.get("id")
            term = t.get("term") or t.get("en")
            g = None
            for item in glossary:
                if (tid and item.get("id") == tid) or (term and (str(item.get("en", "")).lower() == str(term).lower() or str(item.get("zh", "")) == str(term))):
                    g = item
                    break
            if term is None and g is not None:
                term = g.get("en")
            if tid is None and g is not None:
                tid = g.get("id")
            if term is None and tid is not None:
                term = tid
            if term is None:
                raise AuditError("terms 中每项需要 term 或 id")
            if g is None:
                unknown.append(term)
            terms.append({"term": str(term), "id": tid, "zh": g.get("zh") if g else t.get("zh"),
                          "depth": depth, "note": str(t.get("note") or "")})
        weak = doc.get("weak_points") or []
        if isinstance(weak, str):
            weak = [weak]
        if not isinstance(weak, list):
            raise AuditError("weak_points 必须是数组")
        weak = [str(x).strip() for x in weak if str(x).strip()]
        entry = {"logged_at": now_iso(), "slug": slug, "terms": terms, "weak_points": weak}
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        entries.append(entry)
        tstats, wstats = _teaching_stats(entries, glossary)
        lines = [
            "# 术语教学日志", "",
            "> 本文件由 auditkit teaching 自动重建；原始记录在 learning-log.jsonl。", "",
            "## 术语学习统计", "",
            "| 术语 | 中文 | 出现次数 | 深度解释 | 一句话 | 薄弱标记 | 建议深度 | 最近出现 |",
            "|---|---|---:|---:|---:|---:|---|---|",
        ]
        for st in tstats:
            lines.append(f"| {st.get('id') or '-'} {st.get('term') or ''} | {st.get('zh') or ''} | {st['encounters']} | {st['deep']} | {st['brief']} | {st['weak_count']} | {st['suggested_depth']} | {st.get('last_seen') or ''} |")
        lines += ["", "## 薄弱项", ""]
        if wstats:
            for w in wstats:
                lines.append(f"- {w['text']}（出现 {w['count']} 次，最近 {w.get('last_seen') or ''}）")
        else:
            lines.append("- （暂无）")
        lines += ["", "## 最近记录", ""]
        for e in entries[-10:]:
            tlist = "、".join(f"{t.get('term')}({t.get('depth')})" for t in (e.get("terms") or [])) or "无"
            tail = f"；薄弱项：{'；'.join(e.get('weak_points') or [])}" if e.get("weak_points") else ""
            lines.append(f"- {e.get('logged_at')} [{e.get('slug')}] {tlist}{tail}")
        md_path = home / "learning" / "learning-log.md"
        md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(json.dumps({"logged": True, "slug": slug, "terms": len(terms), "unknown_terms": unknown,
                          "weak_points": weak, "log": str(log_path), "summary_md": str(md_path)}, ensure_ascii=False, indent=2))
        return 0
    slug = slug_ok_or_raise(args.slug) if args.slug else None
    scoped = [e for e in entries if slug is None or e.get("slug") == slug]
    tstats, wstats = _teaching_stats(scoped, glossary)
    print(json.dumps({"scope": slug or "all", "entries": len(scoped), "terms": tstats, "weak_points": wstats},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_library(args) -> int:
    home = home_dir(args)
    path = home / "learning" / "lessons.jsonl"
    lessons = _jsonl_load(path)
    if args.add:
        if not args.entry:
            raise AuditError("library --add 需要 --entry FILE")
        e = load_json(Path(args.entry).resolve())
        if not isinstance(e, dict):
            raise AuditError("经验条目必须是 JSON 对象")
        for req in ("title", "symptom", "recommendation", "verification"):
            if not str(e.get(req) or "").strip():
                raise AuditError(f"经验条目缺少必填字段: {req}")
        cat = e.get("category")
        if cat not in LESSON_CATEGORIES:
            raise AuditError("category 必须是: " + " / ".join(sorted(LESSON_CATEGORIES)))
        flags = e.get("applicable_flags") or []
        types = e.get("applicable_types") or []
        if not isinstance(flags, list) or not isinstance(types, list):
            raise AuditError("applicable_flags / applicable_types 必须是数组")
        status = e.get("status", "candidate")
        if status not in {"candidate", "verified"}:
            raise AuditError("status 必须是 candidate 或 verified")
        if any(str(x.get("title", "")).strip().lower() == str(e["title"]).strip().lower() for x in lessons):
            raise AuditError("经验条目已存在相同标题")
        _, n = redact_text(json.dumps(e, ensure_ascii=False))
        if n > 0:
            raise AuditError("经验条目疑似包含密钥/敏感凭据，拒绝写入跨项目经验库")
        nums = [int(m.group(1)) for x in lessons for m in [re.match(r"L(\d+)$", str(x.get("id", "")))] if m]
        lid = "L" + str((max(nums) if nums else len(lessons)) + 1).zfill(3)
        rec = {"id": lid, "created_at": now_iso(), "category": cat, "title": str(e["title"]).strip(),
               "symptom": str(e["symptom"]).strip(), "recommendation": str(e["recommendation"]).strip(),
               "verification": str(e["verification"]).strip(), "applicable_flags": flags,
               "applicable_types": types, "status": status, "source_note": str(e.get("source_note") or "anonymized")}
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(json.dumps({"added": lid, "title": rec["title"], "category": cat, "status": status}, ensure_ascii=False, indent=2))
        return 0
    if getattr(args, "list_lessons", False):
        print(json.dumps({"count": len(lessons), "lessons": [{k: x.get(k) for k in ("id", "category", "title", "status", "applicable_flags", "applicable_types")} for x in lessons]}, ensure_ascii=False, indent=2))
        return 0
    if getattr(args, "get", None):
        for x in lessons:
            if x.get("id") == args.get:
                print(json.dumps(x, ensure_ascii=False, indent=2))
                return 0
        raise AuditError(f"经验库中没有: {args.get}")
    if args.match:
        if not args.slug:
            raise AuditError("library --match 需要 --slug")
        slug = slug_ok_or_raise(args.slug)
        profile = load_json(audit_dir(home, slug) / "profile.json")
        active = _active_flags(profile)
        ptype = profile.get("type", "")
        matches = [x for x in lessons if (set(x.get("applicable_flags") or []) & active) or (ptype and ptype in (x.get("applicable_types") or []))]
        print(json.dumps({"slug": slug, "type": ptype, "active_flags": sorted(active), "count": len(matches), "matches": matches}, ensure_ascii=False, indent=2))
        return 0
    raise AuditError("library 需要 --add / --list / --get ID / --match 之一")
