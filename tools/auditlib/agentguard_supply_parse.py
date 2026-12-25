#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agentguard 供应链解析辅助：MCP 配置解析、密钥检测与脱敏（纯函数，无 I/O）。"""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qsl, urlsplit

from .core import redact_text

MAX_LABEL_CHARS = 80
_SECRET_VALUE_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|(?i:Bearer)\s+[^\s\"\',;]{1,}|(?i:Basic)\s+[A-Za-z0-9+/=]{4,}|AKIA[0-9A-Z]{16})"
)
_SENSITIVE_KEY_RE = (
    r"(?:api[_-]?key|[a-z0-9_-]*token|[a-z0-9_-]*secret|[a-z0-9_-]*passw(?:or)?d"
    r"|authorization|credential)[a-z0-9_-]*"
)
_SENSITIVE_ASSIGN_QUOTED_RE = re.compile(
    r"(?i)(" + _SENSITIVE_KEY_RE + r"[\"']?\s*[:=]\s*(?:(?:basic|bearer|token)\s+)?[\"'])"
    r"(?!(?:<hidden>|\[REDACTED\]|\$\{))([^\"'\r\n]+)([\"'])"
)
_SENSITIVE_ASSIGN_RE = re.compile(
    r"(?i)(" + _SENSITIVE_KEY_RE + r"[\"']?\s*[:=]\s*(?:(?:basic|bearer|token)\s+)?)"
    r"(?!(?:<hidden>|\[REDACTED\]|\$\{))([^\s\"',;}{]+)"
)
_URL_USERINFO_RE = re.compile(r"(?i)([a-z][a-z0-9+.-]*://[^/\s:@]*:)[^@\s/]+@")
_PKG_LAUNCHERS = {"npx", "uvx", "bunx", "pnpm", "npm"}
_PKG_SUBCOMMANDS = {"dlx", "exec", "x"}
_PKG_VALUE_FLAGS = {"-p", "--package", "--from", "--with", "-c", "--call"}
_SAFE_TRANSPORTS = {"stdio", "http", "https", "sse", "streamable-http", "streamable_http", "ws", "websocket", "unknown"}
_TOKEN_STRIP = "`'\"()[]{}<>,;:"
_EXACT_VERSION_RE = re.compile(r"^v?\d+(?:\.\d+)*(?:[-+][0-9A-Za-z.-]+)?$", re.I)


def _clean_token(text: str) -> str:
    return str(text or "").strip().strip(_TOKEN_STRIP)


def _key_words(key: str) -> list[str]:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(key or "").lstrip("-"))
    return [w for w in re.split(r"[^a-z0-9]+", s.lower()) if w]


def _is_secret_key(key: str) -> bool:
    words = _key_words(key)
    if not words:
        return False
    if words[-1] in {"token", "secret", "password", "passwd", "credential", "credentials"}:
        return True
    if "authorization" in words or ("auth" in words and "header" in words):
        return True
    if words[-1] == "key" and any(
            w in {"api", "access", "private", "secret", "auth", "client", "openai", "github"} for w in words[:-1]):
        return True
    benign = {"token", "secret", "password", "passwd", "tokens", "tokenizer", "tokenizers", "secretary", "secretaries"}
    for w in words:
        if w.endswith(("token", "secret", "password", "passwd")) and w not in benign:
            return True
        if w.endswith("key") and w[:-3] in {"api", "secret", "access", "private", "auth", "client"}:
            return True
    return False


def scrub_sensitive(text: str) -> str:
    cleaned = _SECRET_VALUE_RE.sub("[REDACTED]", str(text or ""))
    cleaned = _URL_USERINFO_RE.sub(r"\1[REDACTED]@", cleaned)
    cleaned = _SENSITIVE_ASSIGN_QUOTED_RE.sub(r"\1[REDACTED]\3", cleaned)
    return _SENSITIVE_ASSIGN_RE.sub(r"\1[REDACTED]", cleaned)


def _basename(token: str) -> str:
    raw = _clean_token(token).replace("\\", "/")
    name = raw.rsplit("/", 1)[-1].lower()
    for suffix in (".exe", ".cmd", ".bat"):
        if name.endswith(suffix) and len(name) > len(suffix):
            name = name[: -len(suffix)]
    return name


def _safe_label(text: str, limit: int = MAX_LABEL_CHARS) -> str:
    cleaned, _ = redact_text(str(text or ""))
    return scrub_sensitive(cleaned)[:limit]


def _is_placeholder(value: str) -> bool:
    v = value.strip()
    if not v:
        return True
    if "${" in v or "$env:" in v.lower() or "$" in v:
        return True
    if re.search(r"%[A-Za-z_][A-Za-z0-9_]*%", v):
        return True
    if re.fullmatch(r"<[^>]+>|change[_-]?me|your[_-].*|placeholder|example|xxx+", v, flags=re.I):
        return True
    return False


def _arg_list(raw) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw if isinstance(x, (str, int, float))]
    if isinstance(raw, str):
        return raw.split()
    return []


def _split_command(text: str) -> list[str]:
    s = text.strip()
    if len(s) >= 2 and s[0] in {'"', "'"} and s[0] in s[1:]:
        end = s.index(s[0], 1)
        return [s[1:end]] + s[end + 1:].split()
    return s.split()


def _launch_parts(server: dict) -> tuple[str, list[str]]:
    cmd = server.get("command")
    args = _arg_list(server.get("args"))
    if isinstance(cmd, list):
        parts = [str(x) for x in cmd if isinstance(x, (str, int, float))]
        if not parts:
            return "", args
        return parts[0], parts[1:] + args
    if isinstance(cmd, str) and cmd.strip():
        parts = _split_command(cmd)
        if not parts:
            return "", args
        return parts[0], parts[1:] + args
    return "", args


def _positional_args(args: list[str]) -> list[str]:
    out: list[str] = []
    skip_next = False
    for a in args:
        if skip_next:
            skip_next = False
            continue
        if a in _PKG_VALUE_FLAGS:
            skip_next = True
            continue
        if a.startswith("-"):
            continue
        out.append(a)
    return out


def _exact_version(ver: str) -> bool:
    return bool(_EXACT_VERSION_RE.match(ver.strip()))


def _pinned_package(spec: str) -> bool:
    s = _clean_token(spec)
    if not s:
        return False
    if "==" in s:
        return _exact_version(s.rsplit("==", 1)[-1])
    if s.startswith("@"):
        if s.count("@") >= 2:
            return _exact_version(s.rsplit("@", 1)[-1])
        return False
    if "@" in s:
        return _exact_version(s.rsplit("@", 1)[-1])
    return False


def _unpinned_launch_reason(command: str, args: list[str]) -> str | None:
    base = _basename(command)
    if base not in _PKG_LAUNCHERS:
        return None
    scan = list(args)
    if base in {"pnpm", "npm"}:
        idx = next((i for i, a in enumerate(scan) if a in _PKG_SUBCOMMANDS), None)
        if idx is None:
            return None
        scan = scan[:idx] + scan[idx + 1:]
    specs: list[str] = []
    i = 0
    while i < len(scan):
        a = scan[i]
        if a in {"-p", "--package", "--from", "--with"} and i + 1 < len(scan):
            specs.append(scan[i + 1])
            i += 2
            continue
        if a.startswith(("--package=", "-p=", "--from=", "--with=")):
            specs.append(a.split("=", 1)[1])
        i += 1
    if specs:
        pkgs = specs
    else:
        positionals = _positional_args(scan)
        if not positionals:
            return "启动器未给出明确包名，实际拉取内容取决于运行期"
        pkgs = positionals[:1]
    for pkg in pkgs:
        if pkg.startswith(("http://", "https://", "git+", "github:", "gitlab:")) or pkg.endswith(".git"):
            return "直接从 URL/git 拉取第三方包，版本不可复现"
        if not _pinned_package(pkg):
            return "第三方包未固定确切版本（省略版本、使用范围/标签或 latest）"
    return None


def _secret_field_hits(server: dict) -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    for section in ("env", "headers"):
        obj = server.get(section)
        if not isinstance(obj, dict):
            continue
        for key, value in sorted(obj.items(), key=lambda kv: str(kv[0])):
            if not isinstance(key, str) or not isinstance(value, str):
                continue
            if _is_placeholder(value):
                continue
            if _is_secret_key(key) or _SECRET_VALUE_RE.search(value):
                hits.append((section, key))
    return hits


def _secret_arg_indexes(args: list[str]) -> list[int]:
    hits: set[int] = set()
    for i, item in enumerate(args):
        if not isinstance(item, str):
            continue
        if _SECRET_VALUE_RE.search(item):
            hits.add(i)
            continue
        if "=" in item:
            key, val = item.split("=", 1)
            if _is_secret_key(key) and not _is_placeholder(val):
                hits.add(i)
                continue
            if "?" in val and _url_has_secret(val):
                hits.add(i)
                continue
        if item.startswith("-") and _is_secret_key(item):
            if i + 1 < len(args) and isinstance(args[i + 1], str) and not _is_placeholder(args[i + 1]):
                hits.add(i + 1)
    return sorted(hits)


def _url_has_secret(url: str) -> bool:
    try:
        parts = urlsplit(str(url or "").strip())
        if parts.password:
            return True
        query = parts.query
    except ValueError:
        return False
    for key, value in parse_qsl(query, keep_blank_values=False):
        if _is_placeholder(value):
            continue
        if _is_secret_key(key) or _SECRET_VALUE_RE.search(value):
            return True
    return False


def _safe_remote_url(url: str) -> str | None:
    text = str(url or "").strip()
    if not text:
        return None
    try:
        parts = urlsplit(text)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return "url (unparseable)"
    if parts.scheme.lower() not in {"http", "https", "sse"} or not host:
        return None
    host_display = f"[{host}]" if ":" in host else host
    if port:
        host_display = f"{host_display}:{port}"
    return f"{parts.scheme.lower()}://{host_display}"


def _strip_jsonc(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        if ch == ",":
            j = i + 1
            while j < n:
                if text[j] in " \t\r\n":
                    j += 1
                    continue
                if text[j] == "/" and j + 1 < n and text[j + 1] == "/":
                    while j < n and text[j] not in "\r\n":
                        j += 1
                    continue
                if text[j] == "/" and j + 1 < n and text[j + 1] == "*":
                    j += 2
                    while j + 1 < n and not (text[j] == "*" and text[j + 1] == "/"):
                        j += 1
                    j += 2
                    continue
                break
            if j < n and text[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def parse_mcp_text(raw: str) -> tuple[dict | None, str | None]:
    text = str(raw or "").lstrip("\ufeff")
    try:
        return json.loads(text), None
    except Exception as first:
        try:
            return json.loads(_strip_jsonc(text)), None
        except Exception:
            return None, f"{type(first).__name__}: {getattr(first, 'msg', '')}"[:200]
