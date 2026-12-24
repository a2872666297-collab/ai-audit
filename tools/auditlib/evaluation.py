#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""产出验收模块：冻结验收标准、固定样本集与逐准则评测。"""

from __future__ import annotations

import json
import random
import re

from datetime import datetime
from pathlib import Path
from .core import (
    AuditError, _active_flags, _canonical_hash, audit_dir, d, home_dir, iter_files, load_json, now_iso,
    resolve_target, sha256_file, sha256_text, slug_ok_or_raise, write_json,
)
from .scoring import normalize_weights
from .boundary_eval import compute_boundary_coverage, normalize_boundary_labels, parse_boundary_spec, sample_from_file
from .freeze_integrity import compute_frozen_hash, compute_samples_hash, verify_freeze_inputs


def _select_samples_payload(base: Path, count: int, seed: int, exts) -> dict:
    if count < 1:
        raise AuditError("--count 必须 >= 1")
    items = []
    for p in iter_files(base):
        if exts is not None and p.suffix.lower() not in exts:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        rel = p.relative_to(base).as_posix()
        items.append({"path": str(p), "rel": rel, "size": st.st_size, "mtime": st.st_mtime,
                      "mtime_iso": datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds")})
    if not items:
        return {"dir": str(base), "total": 0, "count": 0, "seed": seed, "samples": []}
    items_sorted = sorted(items, key=lambda x: (x["mtime"], x["rel"]))
    selected = []
    if len(items_sorted) <= count:
        for it in reversed(items_sorted):
            rec = dict(it); rec["role"] = "all"
            selected.append(rec)
    elif count == 1:
        rec = dict(items_sorted[-1]); rec["role"] = "latest"
        selected.append(rec)
    else:
        latest = items_sorted[-1]
        earliest = items_sorted[0]
        chosen_keys = {latest["rel"], earliest["rel"]}
        rec = dict(latest); rec["role"] = "latest"; selected.append(rec)
        rec = dict(earliest); rec["role"] = "earliest"; selected.append(rec)
        remaining = [it for it in items_sorted if it["rel"] not in chosen_keys]
        k = min(count - 2, len(remaining))
        rng = random.Random(seed)
        for it in rng.sample(remaining, k):
            rec = dict(it); rec["role"] = "random"; selected.append(rec)
    samples = []
    for it in selected:
        samples.append({"path": it["path"], "rel": it["rel"], "role": it["role"], "size": it["size"],
                        "mtime": it["mtime_iso"], "sha256": sha256_file(Path(it["path"]))})
    return {"dir": str(base), "total": len(items), "count": len(samples), "seed": seed, "samples": samples}


def cmd_acceptance(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    profile = load_json(adir / "profile.json")
    acceptance = load_json(home / "rubric" / "acceptance.v1.json")
    templates = {t["id"]: t for t in acceptance["templates"]}
    tid = args.template or profile.get("suggested_template") or "T-GENERIC"
    if tid not in templates:
        raise AuditError(f"未知验收模板: {tid}；可选: {', '.join(sorted(templates))}")
    tpl = templates[tid]
    criteria = [{"id": c["id"], "name": c["name"], "weight": float(c["weight"]),
                 "source": "template:" + tid, "basis": "inferred"} for c in tpl["criteria"]]

    if args.criteria:
        cpath = Path(args.criteria).resolve()
        payload = load_json(cpath)
        extra = payload.get("criteria") if isinstance(payload, dict) else payload
        if not isinstance(extra, list):
            raise AuditError("--criteria 文件应为数组，或形如 {\"criteria\": [...]} 的对象")
        for i, c in enumerate(extra, 1):
            if not isinstance(c, dict) or not str(c.get("name", "")).strip():
                raise AuditError(f"第 {i} 条自定义验收准则缺少 name")
            w = c.get("weight")
            if isinstance(w, bool) or not isinstance(w, (int, float)) or w <= 0:
                raise AuditError(f"第 {i} 条自定义验收准则的 weight 必须为正数")
            cid = str(c.get("id") or f"custom_{i}")
            if any(x["id"] == cid for x in criteria):
                raise AuditError(f"验收准则 id 重复: {cid}")
            basis = c.get("basis") or "explicit"
            if basis not in {"explicit", "inferred"}:
                raise AuditError("basis 必须是 explicit 或 inferred")
            criteria.append({"id": cid, "name": str(c["name"]).strip(), "weight": float(w),
                             "source": str(c.get("source") or ("requirements_file:" + cpath.name)), "basis": basis})

    active = _active_flags(profile)

    def has_any(crits, ids, keyword):
        return any(c["id"] in ids or keyword in c["name"] for c in crits)

    rules = [
        ("has_llm", "d_fact", "事实准确性（AI 生成内容核查）", 15,
         lambda t, cr: not has_any(cr, {"fact"}, "事实")),
        ("has_financial_calc", "d_numeric", "数值计算准确性（成本/利润复算）", 15,
         lambda t, cr: not has_any(cr, {"profit_accuracy", "calculation_accuracy"}, "数值")),
        ("has_generated_content", "d_compliance", "内容合规性复检", 10,
         lambda t, cr: ("has_llm" in active or "has_web" in active) and t != "T-CONTENT" and not has_any(cr, {"compliance"}, "合规")),
        ("has_external_api", "d_source", "外部数据来源可信度与完整性", 10,
         lambda t, cr: t not in {"T-SELECT", "T-DATA"} and not has_any(cr, {"cost_credibility", "source_credibility"}, "来源")),
        ("has_web", "d_stability", "服务稳定性与可用性", 10,
         lambda t, cr: t != "T-SOFT" and not has_any(cr, {"stability"}, "稳定")),
    ]
    for flag, cid, cname, w, cond in rules:
        if flag in active and not any(c["id"] == cid for c in criteria) and cond(tid, criteria):
            criteria.append({"id": cid, "name": cname, "weight": float(w),
                             "source": "derived:" + flag, "basis": "inferred"})

    norm = normalize_weights([(c["id"], d(c["weight"])) for c in criteria])
    for c in criteria:
        c["weight"] = float(norm[c["id"]])
    weight_sum = float(sum(d(c["weight"]) for c in criteria))

    boundary_reqs = normalize_boundary_labels(args.boundaries)

    frozen_core = {"template": tid, "template_name": tpl["name"], "criteria": criteria,
                   "level_anchors": acceptance.get("level_anchors", {}), "sampling": acceptance.get("sampling", {})}
    # 仅在显式声明业务边界要求时纳入 frozen_core：未声明的旧调用 frozen_hash 完全不变（向后兼容）
    if boundary_reqs:
        frozen_core["boundary_requirements"] = boundary_reqs
    fhash = compute_frozen_hash(frozen_core)
    acc_path = adir / "acceptance.json"
    prev = load_json(acc_path) if acc_path.exists() else None
    note = (args.note or "").strip()
    if prev and not args.force:
        raise AuditError("验收标准已冻结（acceptance.json 已存在）；如确需变更请加 --force 并用 --note 说明原因")
    if prev and args.force and not note:
        raise AuditError("重新冻结验收标准必须用 --note 说明原因")
    history = []
    revision = 1
    if prev:
        history = list(prev.get("history") or [])
        history.append({"revision": prev.get("revision", 1), "frozen_at": prev.get("frozen_at"),
                        "frozen_hash": prev.get("frozen_hash"), "note": prev.get("note", "")})
        revision = int(prev.get("revision", 1)) + 1
    sheet = dict(frozen_core)
    sheet.update({
        "slug": slug, "revision": revision, "frozen_at": now_iso(), "frozen_hash": fhash,
        "note": note, "history": history,
        "basis_summary": {"explicit": sum(1 for c in criteria if c["basis"] == "explicit"), "inferred": sum(1 for c in criteria if c["basis"] != "explicit")},
        "boundary_requirements": boundary_reqs,
    })
    write_json(acc_path, sheet)
    print(json.dumps({
        "slug": slug, "revision": revision, "frozen_hash": fhash, "template": tid,
        "criteria": len(criteria), "criteria_weights_sum": weight_sum,
        "basis_summary": sheet["basis_summary"],
        "boundary_requirements": boundary_reqs,
        "criteria_list": [{"id": c["id"], "name": c["name"], "weight": c["weight"], "source": c["source"], "basis": c["basis"]} for c in criteria],
        "file": str(acc_path),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_evalset(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,40}", args.name or ""):
        raise AuditError("evalset 名称只能包含字母、数字、点、下划线和连字符")
    explicit = [str(x) for x in (getattr(args, "files", None) or [])]
    boundary_specs = [parse_boundary_spec(s) for s in (getattr(args, "boundary", None) or [])]
    base = resolve_target(args.dir) if getattr(args, "dir", None) else Path.cwd().resolve()
    if explicit or boundary_specs:
        merged: dict[str, dict] = {}
        for i, item in enumerate(explicit, 1):
            try:
                rec = sample_from_file(item, base, "explicit")
            except AuditError as exc:
                raise AuditError(f"第 {i} 个样本文件不存在: {item}") from exc
            merged[rec["rel"]] = rec
        for label, path_str in boundary_specs:
            rec = sample_from_file(path_str, base, "boundary")
            target_rec = merged.get(rec["rel"]) or rec
            target_rec["boundaries"].append(label)
            merged[rec["rel"]] = target_rec
        samples_in = list(merged.values())
        payload = {"dir": str(base), "total": len(samples_in), "count": len(samples_in), "seed": args.seed, "samples": samples_in}
    else:
        if not getattr(args, "dir", None):
            raise AuditError("evalset 需要 --dir、--files 或 --boundary 之一（--files 可跨目录点名主交付物，--boundary 点名业务边界样本）")
        exts = None
        if args.ext:
            exts = {e.strip().lower() if e.strip().startswith(".") else "." + e.strip().lower() for e in args.ext.split(",") if e.strip()}
        payload = _select_samples_payload(base, args.count, args.seed, exts)
    if payload["count"] == 0:
        raise AuditError("目录中没有可抽样文件")
    path = adir / "evalsets" / (args.name + ".json")
    if path.exists() and not args.force:
        raise AuditError(f"评测样本集已存在: {args.name}；如需重建请加 --force（哈希已变，需重新评测）")
    samples = [{"rel": s["rel"], "path": s["path"], "sha256": s["sha256"], "role": s["role"],
                "boundaries": sorted(set(s.get("boundaries") or [])), "size": s["size"], "mtime": s["mtime"]} for s in payload["samples"]]
    boundary_labels = sorted({b for s in samples for b in s["boundaries"]})
    obj = {"name": args.name, "slug": slug, "created_at": now_iso(), "dir": str(base), "seed": args.seed, "ext": args.ext or "",
           "count": len(samples), "samples": samples, "boundary_labels": boundary_labels,
           "samples_hash": compute_samples_hash(samples, version=2), "samples_hash_version": 2}
    write_json(path, obj)
    missing_reqs = []
    acc_p = adir / "acceptance.json"
    if acc_p.exists():
        missing_reqs = [b for b in (load_json(acc_p).get("boundary_requirements") or []) if b not in boundary_labels]
    print(json.dumps({"slug": slug, "evalset": args.name, "count": len(samples), "roles": [s["role"] for s in samples],
                      "boundary_labels": boundary_labels, "missing_boundary_requirements": missing_reqs,
                      "samples_hash": obj["samples_hash"], "file": str(path)}, ensure_ascii=False, indent=2))
    return 0


VERDICTS = {"pass", "partial", "fail", "unknown"}


def _results_canonical_hash(doc) -> str:
    """evaluation.json / scoring.output.evalset 中 results_hash 的唯一口径。"""
    return sha256_text(json.dumps(doc, ensure_ascii=False, sort_keys=True))


def _aggregate_evaluation(acceptance: dict, evalset: dict, doc) -> dict:
    """纯函数：从冻结验收 + 固定样本集 + 原始评测结果算出准则汇总。

    evaluate 写盘与 score/validate 的防篡改复算必须共用这一实现，避免两套公式漂移。
    """
    samples = evalset.get("samples") or []
    if not samples:
        raise AuditError("评测样本集为空")
    entries = doc.get("results") if isinstance(doc, dict) else doc
    if not isinstance(entries, list):
        raise AuditError("评测结果文件应为数组，或形如 {\"results\": [...]} 的对象")
    criteria_ids = [c["id"] for c in acceptance.get("criteria") or []]
    sample_by_key = {}
    for s in samples:
        sample_by_key[s["rel"]] = s
        sample_by_key[str(s.get("path", ""))] = s
        sample_by_key[s["sha256"]] = s
    # 固定样本完整性校验：磁盘内容哈希变化或缺失 → 样本过期
    fresh = {}
    for s in samples:
        p = Path(s.get("path") or "")
        cur = sha256_file(p) if p.is_file() else None
        fresh[s["rel"]] = (cur is not None and cur == s.get("sha256"))
    stale_samples = [s["rel"] for s in samples if not fresh[s["rel"]]]

    norm_results = []
    seen_pairs = set()
    for i, r in enumerate(entries, 1):
        if not isinstance(r, dict):
            raise AuditError(f"第 {i} 条评测结果不是对象")
        skey = r.get("sample")
        s = sample_by_key.get(skey)
        if s is None:
            raise AuditError(f"第 {i} 条评测结果引用了不在样本集中的样本: {skey}")
        cid = r.get("criterion")
        if cid not in criteria_ids:
            raise AuditError(f"第 {i} 条评测结果的 criterion 不在冻结验收标准中: {cid}")
        verdict = r.get("verdict")
        if verdict not in VERDICTS:
            raise AuditError(f"第 {i} 条评测结果的 verdict 必须是 pass / partial / fail / unknown")
        ev_refs = r.get("evidence") or []
        if not isinstance(ev_refs, list):
            raise AuditError(f"第 {i} 条评测结果的 evidence 必须是数组")
        pair = (s["rel"], cid)
        if pair in seen_pairs:
            raise AuditError(f"第 {i} 条评测结果重复: {s['rel']} / {cid}（同一准则同一冻结样本只能有一个结论）")
        seen_pairs.add(pair)
        norm_results.append({"sample": s["rel"], "criterion": cid, "verdict": verdict,
                             "evidence": [str(x) for x in ev_refs], "note": str(r.get("note") or ""),
                             "fresh": fresh[s["rel"]]})

    agg = {}
    fresh_count = sum(1 for s in samples if fresh[s["rel"]])
    for cid in criteria_ids:
        counts = {"pass": 0, "partial": 0, "fail": 0, "unknown": 0}
        evidence = []
        seen_samples = set()
        answered_fresh = 0
        for r in norm_results:
            if r["criterion"] != cid or not r["fresh"]:
                continue
            answered_fresh += 1
            counts[r["verdict"]] += 1
            for e in r["evidence"]:
                if e not in evidence:
                    evidence.append(e)
            if r["verdict"] in {"pass", "partial", "fail"}:
                seen_samples.add(r["sample"])
        # 冻结样本中未提供结论的新鲜样本一律记为 unknown，不能用已检查样本替代
        counts["unknown"] += max(0, fresh_count - answered_fresh)
        known = counts["pass"] + counts["partial"] + counts["fail"]
        avg = round((counts["pass"] + 0.5 * counts["partial"]) / known, 4) if known else None
        cov = round(len(seen_samples) / len(samples), 4)
        full_coverage = counts["pass"] == len(samples)
        if known == 0:
            state, level = "not_checked", None
        elif full_coverage:
            state, level = "scored", 3
        elif avg is not None and avg >= 0.5:
            state, level = "scored", 2
        else:
            state, level = "scored", 0
        agg[cid] = {"counts": counts, "known": known, "avg": avg, "sample_coverage": cov,
                    "full_coverage": full_coverage, "state": state, "suggested_level": level,
                    "evidence": evidence}

    evaluated_samples = set()
    for r in norm_results:
        if r["fresh"] and r["verdict"] in {"pass", "partial", "fail"}:
            evaluated_samples.add(r["sample"])
    overall_cov = round(len(evaluated_samples) / len(samples), 4)
    return {"samples": len(samples), "stale_samples": stale_samples, "sample_coverage": overall_cov, "criteria": agg,
            "boundary_coverage": compute_boundary_coverage(acceptance, samples)}


def cmd_evaluate(args) -> int:
    home = home_dir(args)
    slug = slug_ok_or_raise(args.slug)
    adir = audit_dir(home, slug)
    acc_path = adir / "acceptance.json"
    if not acc_path.exists():
        raise AuditError("尚未冻结验收标准，请先运行 auditkit acceptance --slug " + slug)
    acceptance = load_json(acc_path)
    evalset = load_json(adir / "evalsets" / (args.evalset + ".json"))
    verify_freeze_inputs(acceptance, evalset, args.evalset)
    doc = load_json(Path(args.results).resolve())
    agg_doc = _aggregate_evaluation(acceptance, evalset, doc)
    agg = agg_doc["criteria"]
    stale_samples = agg_doc["stale_samples"]
    overall_cov = agg_doc["sample_coverage"]
    results_hash = _results_canonical_hash(doc)
    apply_now = bool(args.apply)
    snapshot_name = "evaluation-results.json" if apply_now else "evaluation-preview-results.json"
    evaluation_path = adir / ("evaluation.json" if apply_now else "evaluation-preview.json")
    write_json(adir / snapshot_name, doc)
    evaluation = {
        "slug": slug, "evalset": args.evalset, "evalset_hash": evalset.get("samples_hash"),
        "acceptance_hash": acceptance.get("frozen_hash"), "evaluated_at": now_iso(),
        "results_hash": results_hash, "results_file": snapshot_name,
        "samples": agg_doc["samples"], "stale_samples": stale_samples,
        "sample_coverage": overall_cov, "criteria": agg,
        "boundary_coverage": agg_doc["boundary_coverage"],
    }
    applied = []
    missing = []
    cleared_overrides: list[str] = []
    if apply_now:
        scoring_path = adir / "scoring.json"
        scoring = load_json(scoring_path)
        out = scoring.setdefault("output", {})
        crits = out.get("criteria") or []
        by_id = {c.get("id"): c for c in crits}
        for cid, a in agg.items():
            c = by_id.get(cid)
            if c is None:
                missing.append(cid)
                continue
            c["state"] = a["state"]
            c["level"] = a["suggested_level"]
            # B 的证据只能来自冻结样本的逐条评测结果；不要保留旧一轮/宿主手工
            # 追加的证据（否则可在不改 B 等级的前提下补一条 E3 绕过等级门槛）
            c["evidence"] = list(a["evidence"])
            if c.pop("level_override", None) is not None:
                cleared_overrides.append(cid)
            applied.append(cid)
        out["sample_coverage"] = overall_cov
        if agg_doc["boundary_coverage"]["required"]:
            out["boundary_coverage"] = agg_doc["boundary_coverage"]
        else:
            out.pop("boundary_coverage", None)
        out["evalset"] = {"name": args.evalset, "samples_hash": evalset.get("samples_hash"),
                          "evaluated_at": evaluation["evaluated_at"], "results_hash": results_hash,
                          "results_file": snapshot_name}
        write_json(scoring_path, scoring)
        evaluation["applied_to_scoring"] = applied
        evaluation["missing_in_scoring"] = missing
        if cleared_overrides:
            evaluation["cleared_overrides"] = cleared_overrides
    write_json(evaluation_path, evaluation)
    print(json.dumps({
        "slug": slug, "evalset": args.evalset, "samples": agg_doc["samples"], "stale_samples": stale_samples,
        "sample_coverage": overall_cov,
        "boundary_coverage": agg_doc["boundary_coverage"],
        "criteria": {cid: {"suggested_level": a["suggested_level"], "state": a["state"], "avg": a["avg"],
                           "counts": a["counts"], "sample_coverage": a["sample_coverage"],
                           "full_coverage": a["full_coverage"]} for cid, a in agg.items()},
        "applied": applied, "missing_in_scoring": missing, "cleared_overrides": cleared_overrides,
        "preview_only": not apply_now, "file": str(evaluation_path),
    }, ensure_ascii=False, indent=2))
    return 0
