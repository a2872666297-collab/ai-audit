#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""产出验收业务边界样本的纯辅助函数（与 evaluation 共用，独立成模块以保持文件内聚精简）。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .core import AuditError, sha256_file


def clean_boundary_label(raw) -> str:
    """业务边界标签：1-40 字符、不含空白与 '='，便于 LABEL=PATH 解析且无歧义。"""
    label = str(raw or "").strip()
    if not label or len(label) > 40 or "=" in label or any(ch.isspace() for ch in label):
        raise AuditError(f"业务边界标签非法（须为 1-40 字符、不含空白与 = 的短标签）: {raw!r}")
    return label


def normalize_boundary_labels(raw_labels) -> list[str]:
    out: list[str] = []
    for raw in (raw_labels or []):
        label = clean_boundary_label(raw)
        if label not in out:
            out.append(label)
    return out


def parse_boundary_spec(spec: str) -> tuple[str, str]:
    label, sep, path_str = str(spec or "").partition("=")
    if not sep or not path_str.strip():
        raise AuditError(f"--boundary 需要 LABEL=PATH 格式（如 empty_input=empty.md），收到: {spec!r}")
    return clean_boundary_label(label), path_str.strip()


def sample_from_file(path_str: str, base: Path, role: str) -> dict:
    raw = Path(path_str)
    cands = [raw] if raw.is_absolute() else [base / raw, Path.cwd() / raw]
    p = next((c.resolve() for c in cands if c.is_file()), None)
    if p is None:
        raise AuditError(f"样本文件不存在: {path_str}")
    try:
        rel = p.relative_to(base).as_posix()
    except ValueError:
        rel = p.as_posix()
    st = p.stat()
    return {
        "rel": rel, "path": str(p), "sha256": sha256_file(p), "role": role, "boundaries": [],
        "size": st.st_size,
        "mtime": datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds"),
    }


def compute_boundary_coverage(acceptance: dict, samples: list) -> dict:
    """从冻结验收要求与固定样本集标签计算边界覆盖（纯函数，evaluate 与 binding 共用）。"""
    boundary_reqs = [str(b) for b in (acceptance.get("boundary_requirements") or [])]
    present_labels = sorted({str(b) for s in samples for b in (s.get("boundaries") or [])})
    missing_b = [b for b in boundary_reqs if b not in present_labels]
    return {
        "required": boundary_reqs,
        "covered": [b for b in boundary_reqs if b not in missing_b],
        "missing": missing_b,
        "labels_present": present_labels,
        "status": ("not_declared" if not boundary_reqs else ("missing_samples" if missing_b else "covered")),
    }
