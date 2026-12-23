#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core 拆分模块：core_util（由 core.py 按职责拆出，经 core 门面导出）。"""

from __future__ import annotations

import hashlib
import json
import os
import re

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from .core_base import AuditError, audit_dir, iter_files, load_json, read_text, resolve_target, sha256_file, sha256_text  # noqa: F401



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
            m2 = re.search(r"(?s)\[project\.optional-dependencies\](.*?)(?:\n\[|\Z)", txt)
            if m2:
                for arr in re.findall(r"=\s*\[(.*?)\]", m2.group(1), re.S):
                    for dep in re.findall(r"[\"']([^\"']+)[\"']", arr):
                        mod = re.split(r"[\s<>=!~\[;]", dep.strip())[0]
                        add(mod, rel + ":optional-dependencies")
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


def _instrument_hashes(home: Path, adir: Path, rubric: dict | None = None) -> dict:
    if rubric is None:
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


def _resolve_command_approval(args) -> tuple[bool, str | None]:
    """统一解析命令执行审批：--approve NAME 一步等价于 --approve-commands --approved-by NAME。"""
    one = getattr(args, "approve", None)
    by = str(getattr(args, "approved_by", None) or one or "").strip() or None
    ok = bool(getattr(args, "approve_commands", False) or str(one or "").strip()) and bool(by)
    return ok, by


def _archive_rubric(home: Path, adir: Path, scoring: dict, scores_file: dict | None = None) -> tuple[dict, dict, str | None]:
    """选择评分/校验所用的 rubric。

    同一版本号永远用当前 rubric（被篡改则由哈希比对报错）；只有跨版本归档（如 rubric 1.1 归档在 1.2 下）
    才查历史快照，且快照 canonical hash 必须与 scores.json 记录的 instrument.rubric_hash 完全一致。
    """
    cur = load_json(home / "rubric" / "rubric.v1.json")
    cur_ver = cur.get("version")
    want_ver = scoring.get("rubric_version")
    want_hash = ((scores_file or {}).get("instrument") or {}).get("rubric_hash")
    info_cur = {"mode": "current", "version": cur_ver, "rubric_hash": _canonical_hash(cur)}
    if want_ver == cur_ver:
        return cur, info_cur, None

    candidates = [adir / "rubric.snapshot.json", home / "rubric" / "history" / f"rubric-{want_ver}.json"]
    seen_err: list[str] = []
    for p in candidates:
        if not p.is_file():
            continue
        try:
            cand = load_json(p)
        except AuditError as exc:
            seen_err.append(f"{p.name} 无法解析: {exc}")
            continue
        ch = _canonical_hash(cand)
        if cand.get("version") != want_ver:
            seen_err.append(f"{p.name} 版本 {cand.get('version')} != {want_ver}")
            continue
        if not want_hash or ch != want_hash:
            seen_err.append(f"{p.name} canonical hash 与 scores.json 记录不符或缺记录（拒绝使用）")
            continue
        return cand, {"mode": "historical_snapshot", "version": cand.get("version"), "rubric_hash": ch, "snapshot": str(p)}, None

    detail = "；".join(seen_err) if seen_err else "未找到快照文件"
    msg = (f"归档 rubric 版本为 {want_ver}，当前 rubric 为 {cur_ver}：历史档案保护规则不允许自动按新规则重评历史档案；"
           f"请提供经哈希验证的 audits/{adir.name}/rubric.snapshot.json 或 rubric/history/rubric-{want_ver}.json（{detail}）")
    return cur, {"mode": "missing_snapshot", "version": cur_ver}, msg
