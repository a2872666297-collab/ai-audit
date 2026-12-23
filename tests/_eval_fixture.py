#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""测试夹具：给手工填写的 B 准则等级补一份可由 evaluate 复算的绑定。

v1.12 起 score/validate 要求已评 B 准则必须来自 evaluate 的原始结果。
老测试大量直接手填 scoring.output.criteria；这里用同一套聚合函数生成等价的
固定样本集 + 原始结果快照，让测试继续聚焦各自原本要验证的规则。
"""

from __future__ import annotations

import json
from pathlib import Path

from auditlib.core import _canonical_hash, now_iso, sha256_file
from auditlib.evaluation import _aggregate_evaluation, _results_canonical_hash


def bind_manual_b(adir: Path, scoring: dict | None = None, name: str = "fixture") -> dict:
    adir = Path(adir)
    if scoring is None:
        scoring = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
    acceptance = json.loads((adir / "acceptance.json").read_text(encoding="utf-8"))
    out = scoring.setdefault("output", {})
    crits = out.get("criteria") or []
    # 验收标准在审计中途被 --force 重冻时，checklist 结构里可能还没有新准则；
    # 按冻结表补一个 not_checked 骨架，让绑定复算覆盖全部当前准则。
    existing = {c.get("id") for c in crits}
    for ac in acceptance.get("criteria") or []:
        if ac.get("id") not in existing:
            crits.append({"id": ac["id"], "name": ac.get("name", ""), "weight": ac["weight"],
                          "state": "not_checked", "level": None, "evidence": []})
    out["criteria"] = crits
    wanted: dict[str, tuple[str, int | None]] = {}
    for c in crits:
        state = c.get("state")
        if state is None:
            state = "scored" if c.get("level") is not None else "not_checked"
        level = c.get("level") if state == "scored" else None
        wanted[c["id"]] = (state, level)

    sample_root = adir / "_fixture_outputs"
    sample_root.mkdir(parents=True, exist_ok=True)
    samples = []
    for i in range(2):
        p = sample_root / f"sample-{i}.txt"
        p.write_text(f"fixture sample {i}\n", encoding="utf-8")
        samples.append({"rel": f"sample-{i}.txt", "path": str(p), "sha256": sha256_file(p),
                        "role": "explicit", "size": p.stat().st_size,
                        "mtime": now_iso()})
    evalset = {"name": name, "slug": adir.name, "created_at": now_iso(), "dir": str(sample_root),
               "seed": 0, "ext": "", "count": len(samples), "samples": samples,
               "samples_hash": _canonical_hash([[s["rel"], s["sha256"]] for s in samples])}
    (adir / "evalsets").mkdir(parents=True, exist_ok=True)
    (adir / "evalsets" / f"{name}.json").write_text(
        json.dumps(evalset, ensure_ascii=False, indent=2), encoding="utf-8")

    results = []
    for c in crits:
        cid = c["id"]
        state, level = wanted[cid]
        if state != "scored":
            continue
        if level not in {0, 2, 3}:
            raise AssertionError(f"手工 B 等级 {level!r} 无法由 evaluate 产生；请改用真实的 3/2/0 等级或 evaluate 夹具")
        if level == 3:
            verdicts = ["pass", "pass"]
        elif level == 2:
            verdicts = ["pass", "partial"]
        else:
            verdicts = ["fail", "fail"]
        ev = c.get("evidence") or ["E-001"]
        for s, verdict in zip(samples, verdicts):
            results.append({"sample": s["rel"], "criterion": cid, "verdict": verdict,
                            "evidence": list(ev), "note": "eval-fixture"})
    doc = {"results": results}
    agg_doc = _aggregate_evaluation(acceptance, evalset, doc)
    for c in crits:
        cid = c["id"]
        exp = agg_doc["criteria"][cid]
        want_state, want_level = wanted[cid]
        if exp["state"] != want_state or exp["suggested_level"] != want_level:
            raise AssertionError(
                f"无法为准则 {cid} 合成期望等级 {want_state}/{want_level}，复算得到 {exp['state']}/{exp['suggested_level']}")
        c["state"] = exp["state"]
        c["level"] = exp["suggested_level"]
        # 与新版 evaluate --apply 一致：B 准则 evidence 只保留本次评测结果产出的引用
        c["evidence"] = list(exp["evidence"])

    out["sample_coverage"] = agg_doc["sample_coverage"]
    out["evalset"] = {"name": name, "samples_hash": evalset["samples_hash"],
                      "evaluated_at": now_iso(), "results_hash": _results_canonical_hash(doc),
                      "results_file": "evaluation-results.json"}
    (adir / "evaluation-results.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    evaluation = {"slug": adir.name, "evalset": name, "evalset_hash": evalset["samples_hash"],
                  "acceptance_hash": acceptance.get("frozen_hash"),
                  "evaluated_at": out["evalset"]["evaluated_at"],
                  "results_hash": out["evalset"]["results_hash"],
                  "results_file": "evaluation-results.json",
                  "samples": len(samples), "stale_samples": [],
                  "sample_coverage": agg_doc["sample_coverage"], "criteria": agg_doc["criteria"],
                  "applied_to_scoring": [c["id"] for c in crits if wanted[c["id"]][0] == "scored"],
                  "missing_in_scoring": []}
    (adir / "evaluation.json").write_text(json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8")
    (adir / "scoring.json").write_text(json.dumps(scoring, ensure_ascii=False, indent=2), encoding="utf-8")
    return scoring
