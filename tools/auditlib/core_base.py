#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core 拆分模块：core_base（由 core.py 按职责拆出，经 core 门面导出）。"""

from __future__ import annotations

import hashlib
import json
import os
import re

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path


VERSION = "1.12.0"


TOOL_HOME = Path(__file__).resolve().parents[2]


class AuditError(Exception):
    """可预期的用户/数据错误。"""


IGNORE_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "venv", ".venv", "env", "__pycache__",
    ".pytest_cache", ".pytest_tmp", ".mypy_cache", ".ruff_cache", ".tox", ".idea", ".vscode", "bench_work",
    ".next", "dist", "build", "coverage", ".cache", ".eggs", "site-packages",
    ".gradle", ".mvn", "target",
}


CODE_EXTS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".java", ".go", ".rs",
    ".rb", ".php", ".cs", ".kt", ".swift", ".c", ".cpp", ".h", ".hpp", ".sh",
    ".ps1", ".bat", ".sql",
}


TEXT_EXTS = CODE_EXTS | {
    ".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".html",
    ".css", ".xml", ".csv", ".tsv", ".env", ".example", ".rst",
}


CONTENT_OUTPUT_EXTS = {
    ".md", ".txt", ".html", ".docx", ".pdf", ".pptx", ".mp4", ".mov", ".png",
    ".jpg", ".jpeg", ".webp", ".mp3", ".wav", ".csv", ".xlsx",
}


MANIFEST_NAMES = {
    "package.json", "requirements.txt", "pyproject.toml", "setup.py", "setup.cfg",
    "pipfile", "environment.yml", "pom.xml", "build.gradle", "build.gradle.kts",
    "go.mod", "cargo.toml", "composer.json", "gemfile",
}


OUTPUT_DIR_NAMES = {
    "output", "outputs", "out", "result", "results", "report", "reports",
    "generated", "exports", "export", "publish", "published", "articles",
    "deliverables", "产物", "产出", "输出",
}


IGNORE_FILE_NAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock"}


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def today_str() -> str:
    return datetime.now().astimezone().date().isoformat()


def d(x) -> Decimal:
    return Decimal(str(x))


def round1(x: Decimal) -> float:
    return float(x.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def to_float(x) -> float:
    return float(x)


def load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise AuditError(f"文件不存在: {path}")
    except json.JSONDecodeError as exc:
        raise AuditError(f"JSON 解析失败: {path}: {exc}")


def write_json(path: Path, obj) -> None:
    """原子写入 JSON：先写同目录唯一临时文件，再 os.replace 原子替换，避免并发读到空文件或半截 JSON。"""
    import time as _time
    import uuid as _uuid
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    tmp = path.parent / f".{path.name}.{os.getpid()}.{_uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(data, encoding="utf-8")
        last_err = None
        for _ in range(25):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:  # Windows 下读者短暂占用句柄时重试
                last_err = exc
                _time.sleep(0.02)
        raise last_err or AuditError(f"写入 JSON 失败: {path}")
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def read_text(path: Path, limit: int | None = None) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            if limit is None:
                return fh.read()
            return fh.read(limit)
    except OSError:
        return ""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def slug_ok_or_raise(slug: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", slug or ""):
        raise AuditError("slug 只能包含字母、数字、点、下划线和连字符，长度 1-64，且不能以符号开头")
    return slug


def home_dir(args) -> Path:
    return Path(getattr(args, "home", None) or TOOL_HOME).resolve()


def audit_dir(home: Path, slug: str) -> Path:
    slug_ok_or_raise(slug)
    return home / "audits" / slug


def iter_files(target: Path):
    """稳定顺序遍历目标目录（只读，忽略依赖/缓存/版本控制目录与符号链接）。"""
    for root, dirs, files in os.walk(target, followlinks=False):
        keep = []
        for name in sorted(dirs):
            p = Path(root) / name
            if name.lower() in IGNORE_DIRS:
                continue
            if p.is_symlink():
                continue
            keep.append(name)
        dirs[:] = keep
        for name in sorted(files):
            p = Path(root) / name
            if p.is_symlink():
                continue
            try:
                if p.is_file():
                    yield p
            except OSError:
                continue


def resolve_target(raw: str) -> Path:
    p = Path(raw).expanduser().resolve()
    if not p.exists() or not p.is_dir():
        raise AuditError(f"目标目录不存在或不是目录: {raw}")
    return p


def count_lines(text: str) -> int:
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def test_file_re():
    return re.compile(
        r"(^|/)(tests?|__tests__)/|(^|/)test_[^/]+\.py$|_test\.(py|go|rs)$|"
        r"\.(test|spec)\.(js|jsx|ts|tsx|mjs|cjs)$|[A-Za-z0-9_]Tests?\.(java|kt|cs)$|"
        r"(^|/)conftest\.py$",
        re.IGNORECASE,
    )


def is_test_path(rel: str) -> bool:
    return bool(test_file_re().search(rel))
