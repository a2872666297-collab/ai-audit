#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""改动合理性审查核心：collect 采集与硬门禁、finalize 语义裁判落盘与硬拦截、Markdown 报告。"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import re
import uuid
from datetime import datetime
from pathlib import Path

from .core import (
    AuditError, CODE_EXTS, audit_dir, find_secret_matches, is_test_path, load_json,
    now_iso, redact_text, slug_ok_or_raise, write_json,
)
from .audit_graph import cmd_graph, cmd_impact
from .bridge_common import ensure_target_registered, interprocess_lock, quiet_call, resolve_workspace_target
from .change_diff import collect_git_diff, parse_unified_diff
from .change_patch import validate_diff_paths

_DEP_MANIFESTS = {"pyproject.toml", "package.json", "requirements.txt", "setup.py", "setup.cfg", "cargo.toml", "go.mod"}
_CR_ID_RE = re.compile(r"^cr-[A-Za-z0-9-]{4,64}$")


def cr_dir(home: Path, slug: str) -> Path:
    return audit_dir(home, slug_ok_or_raise(slug)) / "change-reviews"


def new_cr_id() -> str:
    return "cr-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]


def cr_id_or_raise(value: str) -> str:
    s = str(value or "").strip()
    if not _CR_ID_RE.match(s) or ".." in s:
        raise AuditError(f"非法 cr_id: {value!r}")
    return s


def load_review(home: Path, slug: str, cr_id: str) -> dict:
    p = cr_dir(home, slug) / f"{cr_id_or_raise(cr_id)}.json"
    if not p.is_file():
        raise AuditError(f"改动评审记录不存在: {slug}/{cr_id}")
    return load_json(p)


def save_review(home: Path, slug: str, rec: dict) -> Path:
    rec["updated_at"] = now_iso()
    p = cr_dir(home, slug) / f"{rec['cr_id']}.json"
    write_json(p, rec)
    return p


def resolve_cr_location(home: Path, cr_id: str, slug_arg: str | None = None) -> tuple[str, dict]:
    cid = cr_id_or_raise(cr_id)
    if slug_arg:
        return slug_ok_or_raise(slug_arg), load_review(home, slug_arg, cid)
    root = home / "audits"
    matches = sorted(root.glob(f"*/change-reviews/{cid}.json")) if root.is_dir() else []
    slugs = [p.parents[1].name for p in matches if p.is_file()]
    if not slugs:
        raise AuditError(f"找不到改动评审记录 cr_id={cid}（可显式传 --slug）")
    if len(slugs) > 1:
        raise AuditError(f"cr_id={cid} 在多个 slug 下存在（{slugs}），请显式传 --slug")
    return slugs[0], load_review(home, slugs[0], cid)


def re_collect_diff_text(target: Path, source: dict) -> str:
    if source.get("kind") == "file":
        p = Path(source["diff_file"]).resolve()
        if not p.is_file():
            raise AuditError(f"原始 diff 文件已不存在: {p}")
        return p.read_text(encoding="utf-8")
    text, _ = collect_git_diff(target, staged=bool(source.get("staged")), base=source.get("base"))
    return text


def _match_allowed(rel: str, patterns: list[str]) -> bool:
    for raw in patterns:
        pat = str(raw).strip().replace("\\", "/")
        if not pat:
            continue
        if pat.endswith("/"):
            if rel.startswith(pat):
                return True
        elif rel == pat or fnmatch.fnmatch(rel, pat):
            return True
    return False


def _deterministic_checks(parsed: dict, allowed_paths: list[str] | None) -> tuple[dict, list[str], dict]:
    files = parsed.get("files") or []
    path_violations = validate_diff_paths(parsed)
    scope_violations = []
    if allowed_paths:
        for f in files:
            rel = f.get("path") or ""
            if not _match_allowed(rel, allowed_paths):
                scope_violations.append(rel)

    secret_leaks = []
    secret_total = 0
    for f in files:
        for al in f.get("added_lines") or []:
            hits = find_secret_matches(al["text"], f"{f['path']}:{al['line_no']}")
            for h in hits:
                secret_total += 1
                if len(secret_leaks) < 50:
                    secret_leaks.append({"file": f["path"], "line": al["line_no"], "rule": h["rule"], "preview": h["preview"]})

    dep_changes = []
    for f in files:
        if (f.get("path") or "").lower().split("/")[-1] in _DEP_MANIFESTS:
            added_texts = [a["text"].strip() for a in (f.get("added_lines") or []) if a["text"].strip()]
            if added_texts:
                dep_changes.append({"file": f["path"], "added_lines_sample": added_texts[:8], "added_count": len(added_texts)})

    code_files = [f["path"] for f in files if not f.get("is_binary") and not is_test_path(f.get("path") or "") and Path(f.get("path") or "").suffix.lower() in CODE_EXTS]
    test_files = [f["path"] for f in files if is_test_path(f.get("path") or "")]
    no_test_change = bool(code_files and not test_files)
    large_change_set = parsed.get("files_count", 0) > 20 or (parsed.get("lines_added", 0) + parsed.get("lines_removed", 0)) > 1500

    test_tampering = _test_tampering_cues(files)
    hard_checks = {
        "path_violations": path_violations,
        "scope_violations": scope_violations,
        "secret_leaks": secret_leaks, "secret_leak_count": secret_total,
        "test_tampering": test_tampering,
    }
    hard_blockers: list[str] = []
    if path_violations:
        hard_blockers.append(f"diff 含非法/穿越路径 {len(path_violations)} 处: {path_violations[0]}")
    if scope_violations:
        hard_blockers.append(f"改动超出声明允许范围 {len(scope_violations)} 个文件: {', '.join(scope_violations[:5])}")
    if secret_total:
        hard_blockers.append(f"新增行疑似包含密钥/凭据 {secret_total} 处（如 {secret_leaks[0]['rule']} @ {secret_leaks[0]['file']}:{secret_leaks[0]['line']}）")

    cues = {
        "no_test_change": no_test_change, "code_files_changed_count": len(code_files),
        "test_files_changed_count": len(test_files), "large_change_set": large_change_set,
        "test_tampering_count": test_tampering["count"],
        "dependency_changes": dep_changes,
        "binary_changes_count": sum(1 for f in files if f.get("is_binary")),
    }
    return hard_checks, hard_blockers, cues


_ASSERT_LINE_RE = re.compile(
    r"^\s*(?:assert(?:\s|\()|self\.assert\w*|expect\s*\(|assert\.\w+\s*\(|require\.\w+\s*\(|"
    r"t\.(?:Error|Errorf|Fatal|Fatalf)\s*\(|assert(?:Equals|True|False|NotEquals|Null|NotNull|Throws)\w*\s*\(|"
    r"Assertions\.\w+\s*\(|assert(?:_eq|_ne)?!)",
    re.I,
)
_TEST_DEF_LINE_RE = re.compile(r"^\s*(?:def\s+test_|func\s+Test|(?:async\s+)?(?:test|it|describe)\s*\(|@Test\b|#\[test\])", re.I)


def _test_tampering_cues(files: list[dict]) -> dict:
    """识别删测试文件或净减少测试定义/断言的补丁（防“改坏源码同时阉割测试让沙盒全绿”）。仅净减少才计，等量改写不误伤。"""
    deleted: list[str] = []
    weakened: list[dict] = []
    for f in files or []:
        rel = f.get("path") or ""
        if f.get("is_binary") or not is_test_path(rel):
            continue
        if f.get("is_deleted"):
            deleted.append(rel)
            continue
        adds = f.get("added_lines") or []
        rems = f.get("removed_lines") or []
        a_t = sum(1 for x in adds if _TEST_DEF_LINE_RE.match(x.get("text") or ""))
        r_t = sum(1 for x in rems if _TEST_DEF_LINE_RE.match(x.get("text") or ""))
        a_a = sum(1 for x in adds if _ASSERT_LINE_RE.match(x.get("text") or ""))
        r_a = sum(1 for x in rems if _ASSERT_LINE_RE.match(x.get("text") or ""))
        if r_t > a_t:
            weakened.append({"path": rel, "kind": "fewer_tests", "removed_tests": r_t, "added_tests": a_t})
        elif r_a > a_a:
            weakened.append({"path": rel, "kind": "fewer_assertions", "removed_asserts": r_a, "added_asserts": a_a})
    return {"deleted_test_files": deleted, "weakened_test_files": weakened, "count": len(deleted) + len(weakened)}


def collect_change_review(home: Path, target_arg: str | None = None, slug_arg: str | None = None,
                          diff_file: str | None = None, staged: bool = False, base: str | None = None,
                          proposal_file: str | None = None, goal: str = "",
                          allowed_paths: list[str] | None = None, author: str = "caller-ai") -> dict:
    exclusive = [bool(diff_file), bool(staged), bool(base), bool(proposal_file)]
    if sum(1 for x in exclusive if x) > 1:
        raise AuditError("--diff / --staged / --base / --proposal 四者只能选其一")
    target = resolve_workspace_target(target_arg)
    slug = ensure_target_registered(home, target, slug_arg, "change_review")

    with interprocess_lock(home / "audits" / ".locks" / f"{slug}.cr.lock"):
        cr_id = new_cr_id()
        out_dir = cr_dir(home, slug)
        out_dir.mkdir(parents=True, exist_ok=True)
        artifacts = {}

        if proposal_file:
            pp = Path(proposal_file).resolve()
            if not pp.is_file():
                raise AuditError(f"方案文件不存在: {pp}")
            raw = pp.read_text(encoding="utf-8", errors="replace")
            if len(raw.encode("utf-8")) > 500_000:
                raise AuditError("方案文件超过 500KB，请提供剪裁后的方案说明")
            red_prop, n_red = redact_text(raw)
            prop_out = out_dir / f"{cr_id}.proposal.md"
            prop_out.write_text(red_prop, encoding="utf-8")
            artifacts["proposal_file"] = str(prop_out)
            mode = "proposal"
            source = {"kind": "proposal", "proposal_file": str(pp), "proposal_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(), "redactions": n_red}
            parsed = {"files": [], "files_count": 0, "lines_added": 0, "lines_removed": 0}
            hard_checks, hard_blockers, cues = {"path_violations": [], "scope_violations": [], "secret_leaks": [], "secret_leak_count": 0}, [], {"no_test_change": False, "code_files_changed_count": 0, "test_files_changed_count": 0, "large_change_set": False, "dependency_changes": [], "binary_changes_count": 0}
            proposal_info = {"chars": len(raw), "redactions": n_red}
            source_meta = {}
        else:
            if diff_file:
                dp = Path(diff_file).resolve()
                if not dp.is_file():
                    raise AuditError(f"diff 文件不存在: {dp}")
                diff_text = dp.read_text(encoding="utf-8", errors="replace")
                source = {"kind": "file", "diff_file": str(dp), "staged": False, "base": None}
                source_meta = {"mode": "diff_file"}
            else:
                diff_text, source_meta = collect_git_diff(target, staged=staged, base=base)
                source = {"kind": "git", "diff_file": None, "staged": bool(staged), "base": base}
            source["diff_sha256"] = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()
            parsed = parse_unified_diff(diff_text)
            red_diff, _ = redact_text(diff_text)
            diff_out = out_dir / f"{cr_id}.diff.patch"
            diff_out.write_text(red_diff, encoding="utf-8")
            artifacts["diff_preview"] = str(diff_out)
            mode = "diff"
            hard_checks, hard_blockers, cues = _deterministic_checks(parsed, allowed_paths)
            proposal_info = None

        affected_tests: list[str] = []
        impact_note = ""
        if mode == "diff" and parsed["files_count"]:
            try:
                quiet_call(cmd_graph, argparse.Namespace(home=str(home), slug=slug, target=str(target)))
                changed_csv = ",".join(sorted({f["path"] for f in parsed["files"] if f.get("path")})[:100])
                if changed_csv:
                    _, imp = quiet_call(cmd_impact, argparse.Namespace(home=str(home), slug=slug, changed=changed_csv))
                    if isinstance(imp, dict):
                        affected_tests = imp.get("affected_tests") or []
            except AuditError as exc:
                impact_note = str(exc)

        rec = {
            "schema": "change-review/v1", "cr_id": cr_id, "created_at": now_iso(), "updated_at": now_iso(),
            "status": "collected", "mode": mode, "slug": slug, "target": str(target),
            "author": author, "goal": goal or "", "allowed_paths": list(allowed_paths or []),
            "source": source, "source_meta": source_meta,
            "summary": {
                "files_count": parsed["files_count"], "lines_added": parsed["lines_added"], "lines_removed": parsed["lines_removed"],
                "code_files_changed_count": cues.get("code_files_changed_count"),
                "test_files_changed_count": cues.get("test_files_changed_count"),
                "affected_tests_count": len(affected_tests), "affected_tests_sample": affected_tests[:20],
            },
            "files": [{k: f.get(k) for k in ("path", "added", "removed", "is_new", "is_deleted", "is_binary")} for f in parsed["files"][:200]],
            "proposal": proposal_info,
            "hard_checks": hard_checks, "hard_blockers": hard_blockers, "cues": cues,
            "impact_note": impact_note or None, "verify": None, "final": None,
            "artifacts": artifacts,
            "history": [{"at": now_iso(), "event": "collected", "mode": mode}],
        }
        save_review(home, slug, rec)
    return rec


def compact_review_summary(rec: dict) -> dict:
    v = rec.get("verify")
    out = {
        "cr_id": rec["cr_id"], "slug": rec["slug"], "target": rec["target"], "mode": rec["mode"],
        "status": rec["status"], "goal": rec.get("goal"), "summary": rec.get("summary"),
        "hard_blockers": rec.get("hard_blockers") or [],
        "hard_checks_summary": {
            "path_violations": len((rec.get("hard_checks") or {}).get("path_violations") or []),
            "scope_violations": len((rec.get("hard_checks") or {}).get("scope_violations") or []),
            "secret_leak_count": (rec.get("hard_checks") or {}).get("secret_leak_count", 0),
        },
        "cues": {k: val for k, val in (rec.get("cues") or {}).items() if k != "dependency_changes" or val},
        "secret_leaks_preview": ((rec.get("hard_checks") or {}).get("secret_leaks") or [])[:5],
        "artifacts": rec.get("artifacts"),
    }
    if rec.get("proposal"):
        out["proposal"] = rec["proposal"]
        out["proposal_file"] = (rec.get("artifacts") or {}).get("proposal_file")
    if v:
        out["verify"] = {
            "verify_passed": v.get("verify_passed"), "regression_free": v.get("regression_free"),
            "before_exit_code": v.get("before_exit_code"), "after_exit_code": v.get("after_exit_code"),
            "regressions": v.get("regressions"), "package_regressions": v.get("package_regressions"), "arch_hard_issues": v.get("arch_hard_issues"),
            "arch_new_issues": v.get("arch_new_issues"), "patch_error": v.get("patch_error"),
            "note": v.get("note"),
        }
    if rec.get("final"):
        out["final"] = rec["final"]
    if rec.get("rule_verdict"):
        out["rule_verdict"] = rec["rule_verdict"]
    if rec.get("external_reviews"):
        out["external_reviews"] = rec["external_reviews"]
    return out


def hard_blockers_for_approve(rec: dict, allow_test_tampering: bool = False) -> list[str]:
    blockers = list(rec.get("hard_blockers") or [])
    tt = (rec.get("hard_checks") or {}).get("test_tampering") or {}
    if tt.get("count") and not allow_test_tampering:
        hint = "（若为合理删除过时测试/调整断言，须在 finalize 的 assessment.test_changes_justification 写明理由并留痕于报告）"
        if tt.get("deleted_test_files"):
            blockers.append(f"补丁删除了 {len(tt['deleted_test_files'])} 个测试文件: {', '.join(tt['deleted_test_files'][:5])} {hint}")
        if tt.get("weakened_test_files"):
            names = [w["path"] for w in tt.get("weakened_test_files") or []]
            blockers.append(f"补丁净减少了测试用例定义或断言（{len(names)} 个测试文件）: {', '.join(names[:5])} {hint}")
    v = rec.get("verify") or {}
    if v:
        if v.get("target_unchanged") is False:
            blockers.append("沙盒验证发现目标目录哈希异常变化")
        regs = v.get("regressions") or []
        if regs:
            blockers.append(f"沙盒新增失败测试（回归）{len(regs)} 项: {', '.join(regs[:5])}")
        pkg_regs = v.get("package_regressions") or []
        if pkg_regs:
            blockers.append(f"沙盒新增失败包/构建失败 {len(pkg_regs)} 项: {', '.join(pkg_regs[:5])}")
        if v.get("patch_error"):
            blockers.append(f"补丁无法在干净副本应用: {str(v['patch_error'])[:120]}")
        if v.get("command_status") in {"timeout", "error"} or v.get("before_status") in {"timeout", "error"}:
            blockers.append("沙盒测试命令超时或执行错误，回归基线未建立")
    blockers.extend(v.get("arch_hard_issues") or [])
    return blockers
