#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""共享基础层：常量、错误、JSON/哈希/路径安全、脱敏与文件遍历。"""

from __future__ import annotations

import hashlib
import json
import os
import re

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

VERSION = "1.4.0"


TOOL_HOME = Path(__file__).resolve().parents[2]


class AuditError(Exception):
    """可预期的用户/数据错误。"""


IGNORE_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "venv", ".venv", "env", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".idea", ".vscode",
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
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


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


def is_secret_like_name(name: str) -> bool:
    low = name.lower()
    if low in {".env", ".env.local", ".env.production", ".env.development"}:
        return True
    if low.startswith(".env.") and low not in {".env.example", ".env.sample", ".env.template"}:
        return True
    if low.endswith((".pem", ".key", ".p12", ".pfx", ".keystore", ".jks")):
        return True
    if low.startswith(("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")):
        return True
    if low in {"credentials", "credentials.json", ".netrc"} or low.startswith("secrets."):
        return True
    return False


SECRET_RULES = [
    ("private_key_block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")),
    ("private_key_header", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("openai_style_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("bearer_token", re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-]{12,}")),
    ("generic_assignment", re.compile(
        r"(?i)\b((?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|client[_-]?secret)\s*[:=]\s*[\"']?)([^\s\"',;]{8,})"
    )),
]


def redact_text(text: str) -> tuple[str, int]:
    count = 0

    def _sub_keep_prefix(m: re.Match) -> str:
        return m.group(1) + "[REDACTED]"

    for name, rx in SECRET_RULES:
        if name in {"bearer_token", "generic_assignment"}:
            text, n = rx.subn(_sub_keep_prefix, text)
        else:
            text, n = rx.subn("[REDACTED]", text)
        count += n
    return text, count


def find_secret_matches(text: str, path_label: str) -> list[dict]:
    """返回命中列表（不包含完整密钥值）。"""
    hits = []
    for name, rx in SECRET_RULES:
        for m in rx.finditer(text):
            line_no = text.count("\n", 0, m.start()) + 1
            full = m.group(0)
            masked = full[:6] + "…[MASKED]" if len(full) > 6 else "[MASKED]"
            hits.append({"rule": name, "locator": f"{path_label}:{line_no}", "preview": masked})
            if len(hits) >= 300:
                return hits
    return hits


def safe_relative_path(rel: str, what: str = "路径") -> str:
    """严格校验清单/规则中的项目内相对 POSIX 路径，拒绝穿越、绝对路径与歧义分隔符。"""
    if not isinstance(rel, str):
        raise AuditError(f"{what} 必须是字符串: {rel!r}")
    s = rel
    if not s or "\x00" in s:
        raise AuditError(f"{what} 为空或包含非法字符: {rel!r}")
    if "\\" in s:
        raise AuditError(f"{what} 必须使用 / 分隔的项目内相对路径: {rel}")
    if s.startswith("/") or re.match(r"^[A-Za-z]:", s) or ":" in s:
        raise AuditError(f"{what} 不得为绝对路径、盘符路径或包含冒号: {rel}")
    parts = s.split("/")
    if any(p in {"", ".", ".."} for p in parts):
        raise AuditError(f"{what} 不得包含空段、. 或 ..: {rel}")
    return s


def safe_join(root: Path, rel: str, what: str = "路径") -> Path:
    """把已校验的相对路径安全拼接到 root 下，拒绝符号链接与解析后越界。"""
    rel = safe_relative_path(rel, what)
    root_res = root.resolve()
    cur = root
    for part in rel.split("/"):
        cur = cur / part
        try:
            if cur.is_symlink():
                raise AuditError(f"{what} 包含符号链接，拒绝操作: {rel}")
        except OSError as exc:
            raise AuditError(f"{what} 无法检查符号链接: {rel}: {exc}")
    candidate = root / rel
    try:
        cand_res = candidate.resolve(strict=False)
        cand_res.relative_to(root_res)
    except ValueError:
        raise AuditError(f"{what} 解析后越出目标目录: {rel}")
    except OSError as exc:
        raise AuditError(f"{what} 解析失败: {rel}: {exc}")
    return candidate


def scan_file_secret_rules(path: Path) -> list[str]:
    """扫描文本文件内容中的密钥命中规则（只返回规则名，不返回值）。二进制文件跳过。"""
    rules = set()
    try:
        with path.open("rb") as fh:
            head = fh.read(8192)
            if b"\x00" in head:
                return []
            fh.seek(0)
            carry = "\n"
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                text = carry + chunk.decode("utf-8", errors="ignore")
                for name, rx in SECRET_RULES:
                    if name not in rules and rx.search(text):
                        rules.add(name)
                if len(rules) == len(SECRET_RULES):
                    break
                carry = text[-65536:]
    except OSError:
        return []
    return sorted(rules)


def walk_and_hash(target: Path):
    """返回 (files_info, digest, file_count, total_bytes)。
    files_info: rel -> {size, sha256, mtime}
    """
    files_info: dict[str, dict] = {}
    agg = hashlib.sha256()
    total_bytes = 0
    for p in iter_files(target):
        rel = p.relative_to(target).as_posix()
        try:
            st = p.stat()
            digest = sha256_file(p)
        except OSError:
            continue
        files_info[rel] = {"size": st.st_size, "sha256": digest, "mtime": st.st_mtime}
        total_bytes += st.st_size
        agg.update(rel.encode("utf-8"))
        agg.update(b"\0")
        agg.update(digest.encode("ascii"))
        agg.update(b"\n")
    return files_info, agg.hexdigest(), total_bytes


def parse_dependencies(target: Path, files_info: dict):
    """从常见清单文件提取依赖名（小写）与来源。"""
    deps: dict[str, str] = {}

    def add(name: str, src: str):
        name = name.strip().strip("\"'").lower()
        if not name or len(name) > 80:
            return
        deps.setdefault(name, src)

    pkg_json = target / "package.json"
    if pkg_json.is_file():
        try:
            data = json.loads(read_text(pkg_json))
            for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                sec = data.get(section) or {}
                if isinstance(sec, dict):
                    for k in sec:
                        add(k, "package.json:" + section)
        except Exception:
            pass
    for rel, info in files_info.items():
        if rel.count("/") > 2:
            continue
        name = Path(rel).name.lower()
        if name == "requirements.txt" or (name.startswith("requirements") and name.endswith(".txt")):
            for line in read_text(target / rel).splitlines():
                line = line.split("#", 1)[0].strip()
                if not line or line.startswith("-"):
                    continue
                mod = re.split(r"[\s<>=!~\[;]", line)[0]
                add(mod, rel)
        elif name == "pyproject.toml":
            txt = read_text(target / rel)
            m = re.search(r"(?s)\[project\].*?dependencies\s*=\s*\[(.*?)\]", txt)
            if m:
                for dep in re.findall(r"[\"']([^\"']+)[\"']", m.group(1)):
                    mod = re.split(r"[\s<>=!~\[;]", dep.strip())[0]
                    add(mod, rel + ":project.dependencies")
            for dep in re.findall(r"[\"']([A-Za-z0-9_.\-]+)\s*(?:[<>=!~][^\"']*)?[\"']", txt):
                if len(dep) > 1:
                    deps.setdefault(dep.lower(), rel)
        elif name == "pom.xml":
            txt = read_text(target / rel)
            for g in re.findall(r"<artifactId>([^<]+)</artifactId>", txt):
                add(g, rel)
        elif name in {"go.mod"}:
            for line in read_text(target / rel).splitlines():
                line = line.strip()
                if line.startswith("require") or line.startswith("\t"):
                    parts = line.replace("require", " ").split()
                    if parts:
                        add(parts[0], rel)
        elif name in {"pipfile"}:
            txt = read_text(target / rel)
            sec = re.search(r"(?s)\[packages\](.*?)(?:\n\[|\Z)", txt)
            if sec:
                for line in sec.group(1).splitlines():
                    m = re.match(r"\s*([A-Za-z0-9_.\-]+)\s*=", line)
                    if m:
                        add(m.group(1), rel)
    return deps


def _instrument_hashes(home: Path, adir: Path) -> dict:
    rp = home / "rubric" / "rubric.v1.json"
    rubric = load_json(rp) if rp.exists() else {}
    out = {"rubric_version": rubric.get("version"), "rubric_hash": _canonical_hash(rubric)}
    ap = adir / "acceptance.json"
    if ap.exists():
        out["acceptance_hash"] = load_json(ap).get("frozen_hash")
    pp = adir / "plan.json"
    if pp.exists():
        out["plan_hash"] = sha256_text(pp.read_text(encoding="utf-8"))
    bp = adir / "baseline.json"
    if bp.exists():
        out["baseline_digest"] = load_json(bp).get("digest")
    for name, key in (("scoring.json", "scoring_hash"), ("evidence.jsonl", "evidence_hash"), ("findings.json", "findings_hash")):
        p = adir / name
        if p.exists():
            out[key] = sha256_text(p.read_text(encoding="utf-8"))
    return out


def _target_for_slug(home: Path, slug: str, args) -> Path:
    if getattr(args, "target", None):
        return resolve_target(args.target)
    adir = audit_dir(home, slug)
    for name in ("profile.json", "scan.json"):
        p = adir / name
        if p.exists():
            t = load_json(p).get("target")
            if t:
                return resolve_target(t)
    raise AuditError("无法确定目标目录，请提供 --target")


def _canonical_hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _active_flags(profile: dict) -> set:
    flags = profile.get("flags") or {}
    return {k for k, v in flags.items() if (v.get("value") if isinstance(v, dict) else v)}


def _norm_rel_path(p: str) -> str:
    s = str(p).strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s
