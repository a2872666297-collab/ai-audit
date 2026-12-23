#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review 拆分模块：review_common（由 review.py 按职责拆出，经 review 门面导出）。"""

from __future__ import annotations

import json
import re

from pathlib import Path
from .core import (
    AuditError, audit_dir, home_dir, load_json, now_iso, read_text, slug_ok_or_raise, write_json,
)



REVIEW_VERDICTS = {"pass", "reject"}

_VERDICT_ALIASES = {
    "pass": "pass", "通过": "pass",
    "reject": "reject", "打回": "reject", "打回修改": "reject",
}

_REVIEW_STAGES = {"initial", "re-review"}

_FINDING_STATUSES = {"open", "fixed", "accepted", "closed", "false_positive"}

_FINDING_ID_RE = re.compile(r"^F-(\d+)$")
_REVIEW_ID_RE = re.compile(r"^R-(\d+)$")

# 独立性档位（声明式披露，不是密码学身份证明）：
#   self_same_context          同上下文自审（作者自己）
#   same_model_independent_context  同模型独立上下文（独立子代理/会话，但底层模型相同）
#   cross_model_external       跨模型外部评审
#   human_external             外部人类评审
INDEPENDENCE_LABELS = {
    "self_same_context": "同上下文自审",
    "same_model_independent_context": "同模型独立上下文",
    "cross_model_external": "跨模型外部评审",
    "human_external": "外部人类评审",
}
INDEPENDENCE_ALIASES = {v: k for k, v in INDEPENDENCE_LABELS.items()}


def _norm_independence(value) -> str | None:
    if not isinstance(value, str):
        return None
    s = value.strip()
    return s if s in INDEPENDENCE_LABELS else INDEPENDENCE_ALIASES.get(s)


def _norm_verdict(value) -> str | None:
    if not isinstance(value, str):
        return None
    return _VERDICT_ALIASES.get(value.strip().lower()) or _VERDICT_ALIASES.get(value.strip())


def _norm_identity(value) -> str:
    """归一化身份：去掉括号/空白后的说明，例如 "MCode（主代理）" -> "mcode"、"verifier (初评)" -> "verifier"。"""
    s = str(value or "").strip().lower()
    if not s:
        return ""
    return re.split(r"[（(\s]", s, maxsplit=1)[0]


def reviews_path(adir: Path) -> Path:
    return adir / "reviews.jsonl"


def _load_reviews(adir: Path, errors: list | None = None) -> list[dict]:
    p = reviews_path(adir)
    if not p.exists():
        return []
    out: list[dict] = []
    for i, line in enumerate(read_text(p).splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as exc:
            if errors is not None:
                errors.append(f"reviews.jsonl 第 {i} 行不是合法 JSON: {exc}")
            continue
        if not isinstance(rec, dict):
            if errors is not None:
                errors.append(f"reviews.jsonl 第 {i} 行不是对象")
            continue
        out.append(rec)
    return out


def _nonempty_str(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _str_list(value, nonempty_item: bool = True) -> list[str] | None:
    if not isinstance(value, list):
        return None
    out = []
    for x in value:
        if not isinstance(x, str) or (nonempty_item and not x.strip()):
            return None
        out.append(x.strip())
    return out


def _validate_common(rec: dict, evidence_ids: set | None, errors: list, label: str,
                     require_independence: bool = False) -> None:
    author = rec.get("author")
    reviewer = rec.get("reviewer")
    if not _nonempty_str(author):
        errors.append(f"{label} 缺少 author（作者）")
    if not _nonempty_str(reviewer):
        errors.append(f"{label} 缺少 reviewer（独立评审人）")
    if _nonempty_str(author) and _nonempty_str(reviewer) and _norm_identity(author) == _norm_identity(reviewer):
        errors.append(f"{label} 评审人不能是作者本人（独立复核要求 reviewer != author）")
    if not _nonempty_str(rec.get("reviewer_context")):
        errors.append(f"{label} 缺少 reviewer_context（必须写明独立只读上下文，如“独立只读子代理，未继承作者结论”）")
    if not _nonempty_str(rec.get("notes")):
        errors.append(f"{label} 缺少 notes（通过也要写清检查了什么）")
    scope = _str_list(rec.get("scope"))
    if not scope:
        errors.append(f"{label} 缺少评审范围 scope（非空字符串数组，逐文件/逐项列出）")
    verdict = _norm_verdict(rec.get("verdict"))
    if verdict not in REVIEW_VERDICTS:
        errors.append(f"{label} 的 verdict 只能是 pass（通过）或 reject（打回修改）")
    evs = _str_list(rec.get("evidence"))
    if not evs:
        errors.append(f"{label} 缺少 evidence（关联证据 ID 数组，至少 1 条）")
    elif evidence_ids is not None:
        for ref in evs:
            if ref not in evidence_ids:
                errors.append(f"{label} 引用了不存在的证据 ID: {ref}")
    stage = rec.get("stage", "initial")
    if stage not in _REVIEW_STAGES:
        errors.append(f"{label} 的 stage 只能是 initial 或 re-review")
    ind = rec.get("independence_level")
    if ind is None or str(ind).strip() == "":
        if require_independence:
            errors.append(
                f"{label} 缺少 independence_level（必须如实披露独立性档位: "
                + " / ".join(INDEPENDENCE_LABELS) + "）"
            )
    elif _norm_independence(ind) is None:
        errors.append(f"{label} 的 independence_level={ind!r} 不在允许档位: " + " / ".join(INDEPENDENCE_LABELS))


def _next_finding_id(flist: list[dict], taken: set) -> str:
    nums = []
    for f in flist:
        m = _FINDING_ID_RE.match(str(f.get("id") or ""))
        if m:
            nums.append(int(m.group(1)))
    for fid in taken:
        m = _FINDING_ID_RE.match(str(fid))
        if m:
            nums.append(int(m.group(1)))
    n = max(nums, default=0) + 1
    while f"F-{n:03d}" in taken:
        n += 1
    return f"F-{n:03d}"


def _validate_persisted_record(rec: dict, evidence_ids: set | None, errors: list, label: str) -> None:
    _validate_common(rec, evidence_ids, errors, label, require_independence=False)
    if not _nonempty_str(rec.get("review_id")):
        errors.append(f"{label} 缺少 review_id")
    if not _nonempty_str(rec.get("reviewed_at")):
        errors.append(f"{label} 缺少 reviewed_at")
    stage = rec.get("stage", "initial")
    if stage == "re-review" and not _nonempty_str(rec.get("re_review_of")):
        errors.append(f"{label} 为复评（re-review）但缺少 re_review_of（被复评的初评 review_id）")
    if rec.get("re_review_of") is not None and not _nonempty_str(rec.get("re_review_of")):
        errors.append(f"{label} 的 re_review_of 必须是非空字符串")
    ff_ids = _str_list(rec.get("findings_found_ids"))
    if ff_ids is None:
        errors.append(f"{label} 的 findings_found_ids 必须是字符串数组")
        ff_ids = []
    vf = _str_list(rec.get("verified_findings"))
    if vf is None:
        errors.append(f"{label} 的 verified_findings 必须是字符串数组")
        vf = []
    verdict = _norm_verdict(rec.get("verdict"))
    if verdict == "reject" and not ff_ids:
        errors.append(f"{label} 结论为打回修改（reject）但没有复核发现（findings_found_ids 为空）")
