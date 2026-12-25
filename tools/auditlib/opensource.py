#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""auditkit opensource 命令编排：预设配置 → 扫描计划 → staging 落盘 → 报告。

实现按职责拆分，依赖单向：
- opensource_scan.py  ：规则匹配、敏感扫描、只读计划（build_plan）
- opensource_apply.py ：LICENSE 模板、preflight、落盘、git init、zip
- opensource.py       ：CLI 编排、`.opensource.json` 预设、报告与退出码

默认只读演练；--apply 才写 staging；源目录始终不动。
"""
from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

from .core import AuditError, now_iso
from .opensource_scan import build_plan, summarize_plan, readiness, _review_cues
from .opensource_apply import preflight, stage_plan, finalize_repo

SCHEMA_VERSION = 1
PRESET_NAME = ".opensource.json"

_PRESET_KEYS = {
    "license", "license_holder", "license_year", "out", "zip", "report",
    "git_init", "git_name", "git_email", "branch", "commit_message",
    "exclude", "include", "allow_hits", "redact_secrets", "redact_local_paths",
    "max_file_mb", "use_gitignore",
}


def _load_preset(target: Path) -> dict:
    p = target / PRESET_NAME
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise AuditError(f"{PRESET_NAME} 无法解析: {exc}") from None
    if not isinstance(data, dict):
        raise AuditError(f"{PRESET_NAME} 必须是 JSON 对象")
    unknown = sorted(set(data) - _PRESET_KEYS)
    if unknown:
        raise AuditError(f"{PRESET_NAME} 含未知字段: {', '.join(unknown)}")
    _validate_preset(data)
    return data


def _validate_preset(data: dict) -> None:
    """预设是不可信输入：枚举、类型、数值范围都在开始扫描前严格校验。"""
    if "license" in data and data["license"] not in ("none", "mit", "bsd-3-clause"):
        raise AuditError(f"{PRESET_NAME} license 只能是 none / mit / bsd-3-clause")
    for key in ("git_init", "redact_secrets", "redact_local_paths", "use_gitignore"):
        if key in data and not isinstance(data[key], bool):
            raise AuditError(f"{PRESET_NAME} {key} 必须是 true/false")
    for key in ("exclude", "include", "allow_hits"):
        if key in data and (not isinstance(data[key], list)
                            or not all(isinstance(x, str) for x in data[key])):
            raise AuditError(f"{PRESET_NAME} {key} 必须是字符串数组")
    for key in ("out", "zip", "report", "license_holder", "branch", "commit_message",
                "git_name", "git_email"):
        if key in data and not isinstance(data[key], str):
            raise AuditError(f"{PRESET_NAME} {key} 必须是字符串")
    if "license_year" in data and (isinstance(data["license_year"], bool)
                                   or not isinstance(data["license_year"], (str, int))):
        raise AuditError(f"{PRESET_NAME} license_year 必须是四位年份")
    if "max_file_mb" in data:
        try:
            value = float(data["max_file_mb"])
        except (TypeError, ValueError):
            raise AuditError(f"{PRESET_NAME} max_file_mb 必须是正数") from None
        if not math.isfinite(value) or value <= 0:
            raise AuditError(f"{PRESET_NAME} max_file_mb 必须是正数")


def _preset_path(args, attr: str, value) -> None:
    if getattr(args, attr) is not None or value is None:
        return
    if not isinstance(value, str) or not value.strip():
        raise AuditError(f"{PRESET_NAME} 的 {attr} 必须是非空相对路径")
    target = Path(args.target).expanduser().resolve()
    p = Path(value).expanduser()
    if p.is_absolute():
        raise AuditError(f"{PRESET_NAME} 的 {attr} 必须是相对 target 的路径（不允许绝对路径）: {value}")
    resolved = (target / p).resolve()
    try:
        resolved.relative_to(target)
    except ValueError:
        raise AuditError(f"{PRESET_NAME} 的 {attr} 越出 target 目录: {value}") from None
    setattr(args, attr, str(resolved))


def _apply_preset(args, target: Path) -> None:
    """把 .opensource.json 中未在命令行显式指定的值填入 args；相对路径以 target 为根。"""
    if getattr(args, "no_preset", False):
        return
    data = _load_preset(target)
    if not data:
        return
    if args.license is None:
        args.license = data.get("license", "none")
    if args.license_holder is None and data.get("license_holder") is not None:
        args.license_holder = str(data["license_holder"])
    if args.license_year is None and data.get("license_year") is not None:
        args.license_year = str(data["license_year"])
    for attr, key in (("out", "out"), ("zip_path", "zip"), ("report", "report")):
        _preset_path(args, attr, data.get(key))
    if not args.git_init:
        args.git_init = bool(data.get("git_init", False))
    if args.git_name is None and data.get("git_name"):
        args.git_name = str(data["git_name"])
    if args.git_email is None and data.get("git_email"):
        args.git_email = str(data["git_email"])
    if not args.redact_secrets:
        args.redact_secrets = bool(data.get("redact_secrets", False))
    if not args.redact_local_paths:
        args.redact_local_paths = bool(data.get("redact_local_paths", False))
    if args.branch is None:
        args.branch = data.get("branch") or "main"
    if args.commit_message is None:
        args.commit_message = data.get("commit_message") or "Initial commit"
    if args.max_file_mb is None:
        args.max_file_mb = float(data.get("max_file_mb", 50.0))
    if data.get("use_gitignore") is False:
        args.no_gitignore = True
    args.exclude = list(data.get("exclude") or []) + list(args.exclude or [])
    args.include = list(data.get("include") or []) + list(args.include or [])
    args.allow_hit = list(data.get("allow_hits") or []) + list(args.allow_hit or [])


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _nearest_existing_ancestor(path: Path) -> Path | None:
    cur = path.parent
    while True:
        if cur.exists():
            return cur
        if cur == cur.parent:
            return None
        cur = cur.parent


def _validate_artifact_paths(target: Path, out: Path, args) -> None:
    """--apply 时校验 report/zip 的安全落点：不覆盖已有文件，不往源树里写数据。"""
    seen: set[Path] = set()
    out_inside_target = _is_inside(out, target)
    for label, raw in (("--zip", args.zip_path), ("--report", args.report)):
        if not raw:
            continue
        p = Path(raw).expanduser().resolve()
        if p.exists():
            raise AuditError(f"{label} 目标已存在，拒绝覆盖: {p}")
        if p == out.parent or p in out.parents:
            raise AuditError(f"{label} 不能是 --out 的父目录或其祖先目录: {p}")
        ancestor = _nearest_existing_ancestor(p)
        if ancestor is not None and not ancestor.is_dir():
            raise AuditError(f"{label} 的父路径不是目录: {ancestor}")
        if p == out or _is_inside(p, out):
            raise AuditError(f"{label} 不能放在 --out 目录里: {p}")
        if _is_inside(p, target):
            # 只有 out 本身在 target 的子树里（如 dist/staging）时，才允许在同级输出目录写报告/zip；
            # 且 out 必须是 target 的下级目录（out.parent != target），否则等于放行写 target 根。
            if (not out_inside_target or out.parent == target
                    or not _is_inside(p, out.parent)):
                raise AuditError(f"{label} 不能写进目标源目录（除非与 --out 同处其上级输出目录下）: {p}")
        if p in seen:
            raise AuditError(f"--zip 与 --report 不能是同一个路径: {p}")
        seen.add(p)


def _discard_staging(out: Path, args) -> None:
    """失败时清理本轮新建的 staging 与半成品 zip（调用前已确认 zip 原先不存在）。"""
    try:
        if out.exists() and out.is_dir():
            shutil.rmtree(out, ignore_errors=True)
    finally:
        if getattr(args, "zip_path", None):
            try:
                Path(args.zip_path).expanduser().resolve().unlink(missing_ok=True)
            except OSError:
                pass


def cmd_opensource(args) -> int:
    target = Path(args.target).expanduser().resolve()
    if not target.exists() or not target.is_dir():
        raise AuditError(f"目标目录不存在或不是目录: {args.target}")

    _apply_preset(args, target)
    if args.license is None:
        args.license = "none"
    if args.max_file_mb is None:
        args.max_file_mb = 50.0

    out = None
    if args.out:
        out = Path(args.out).expanduser().resolve()
        if out == target:
            raise AuditError("--out 不能等于 --target（不会原地改写源项目）")
        try:
            target.relative_to(out)
            raise AuditError("--out 不能是 --target 的上级目录")
        except ValueError:
            pass
        if out.exists() and not out.is_dir():
            raise AuditError(f"--out 已存在且不是目录: {out}")
        if args.apply and out.exists() and any(out.iterdir()):
            raise AuditError(f"--out 已存在且非空，拒绝覆盖: {out}")
    if args.apply and out is None:
        raise AuditError("--apply 需要 --out DIR（默认只读演练不需要）")
    if args.apply:
        _validate_artifact_paths(target, out, args)

    ctx = preflight(args, target, out)

    max_bytes = int(float(args.max_file_mb) * 1024 * 1024)
    if max_bytes <= 0:
        raise AuditError("--max-file-mb 必须大于 0")

    plan = build_plan(
        target, exclude_patterns=args.exclude or [], include_patterns=args.include or [],
        allow_hits=args.allow_hit or [],
        use_gitignore=not args.no_gitignore, out_path=out, max_file_bytes=max_bytes,
        redact_secrets=bool(args.redact_secrets), redact_local_paths=bool(args.redact_local_paths),
    )
    summary = summarize_plan(plan)
    ready = readiness(plan, args.license)
    report = {
        "schema_version": SCHEMA_VERSION,
        "command": "opensource",
        "mode": "apply" if args.apply else "dry-run",
        "applied": False,
        "target": str(target),
        "out": str(out) if out else None,
        "generated_at": now_iso(),
        "summary": summary,
        "readiness": ready,
        "included": plan["included"],
        "excluded": plan["excluded"],
        "findings": plan["findings"],
        "review_cues": list(plan.get("review_cues") or []),
        "actions_taken": [],
        "git": None,
        "zip": None,
        "post_scan": None,
        "next_steps": [],
    }

    if args.git_init and args.commit_message:
        report["review_cues"].extend(_review_cues(args.commit_message, "<commit-message>", limit=5))

    blocked = summary["blocking"] > 0
    if args.apply and not blocked:
        staged = None
        try:
            staged = stage_plan(target, out, plan, args, ctx)
            report["actions_taken"] = staged["actions"]
            # 在 git commit / zip 之前先复扫 staging：只接受 --allow-hit 明确放行的命中。
            post = build_plan(
                out, exclude_patterns=[], allow_hits=args.allow_hit or [],
                use_gitignore=False, out_path=None, max_file_bytes=max_bytes,
                redact_secrets=False, redact_local_paths=False,
            )
            post_summary = summarize_plan(post)
            report["post_scan"] = {
                "summary": post_summary,
                "blocking_findings": [f for f in post["findings"] if f["action"] == "blocking"][:200],
                "review_cues": list(post.get("review_cues") or [])[:200],
            }
            if post_summary["blocking"] > 0:
                report["error"] = "写入后复扫仍有未处理命中；已清理 staging，请检查 post_scan。"
                blocked = True
                _discard_staging(out, args)
                report["actions_taken"] = staged["actions"] + [
                    "discarded staging after post-scan failure"]
            else:
                final = finalize_repo(out, args, ctx)
                report.update({
                    "applied": True,
                    "git": final["git"],
                    "zip": final["zip"],
                })
                report["actions_taken"] = staged["actions"] + final["actions"]
        except Exception:
            _discard_staging(out, args)
            raise

    if report["applied"]:
        steps = []
        if report["git"] is None:
            steps.append(f'git -C "{out}" init -b main')
            steps.append(f'git -C "{out}" add -A')
            steps.append(f'git -C "{out}" commit -m "Initial commit"')
        else:
            steps.append(f'git -C "{out}" remote add origin <your-repo-url>')
            steps.append(f'git -C "{out}" push -u origin {report["git"]["branch"]}')
        steps.append("推送前再人工检查 findings（尤其 allowed 的显式放行项）")
        steps.append("人工复核 review_cues：不要公开内部过程用语（内部仓库/清洗/已脱敏）、占位符、内部项目名或 AI 工具名；README、CHANGELOG 与提交信息保持中性")
        report["next_steps"] = steps
    elif not args.apply:
        report["next_steps"] = [
            "这是只读演练，没有写任何文件（包括 --report；报告只在 --apply 时写盘）。",
            "确认 findings 后加 --apply --out DIR；blocking 用 --allow-hit PATH::RULE 或 --redact-secrets 处理。",
            "同时查看 review_cues：内部过程用语/占位符线索（仅提示人工复核，不阻断）。",
        ]
    elif report.get("post_scan") and report["post_scan"]["summary"]["blocking"] > 0:
        report["next_steps"] = [
            "写入后复扫未通过：已清理 staging，不会留下 git 提交或 zip。",
            "检查 post_scan.blocking_findings，调整排除/脱敏/allow-hit 后重跑。",
        ]
    else:
        report["next_steps"] = [
            "存在 blocking findings，未生成 staging。",
            "可加 --redact-secrets / --redact-local-paths 自动处理；确认是假密钥用 --allow-hit PATH::RULE 放行。",
        ]

    report_write_error = None
    if args.report and args.apply:
        rp = Path(args.report).expanduser().resolve()
        try:
            rp.parent.mkdir(parents=True, exist_ok=True)
            with rp.open("x", encoding="utf-8") as fh:
                fh.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        except OSError as exc:
            # report 写失败不丢 JSON 摘要，结构化返回非零；状态文案要区分是否真的留下 staging。
            report_write_error = f"{type(exc).__name__}: {exc}"
            if report.get("applied"):
                state_note = "staging 已完成未清理"
            elif report.get("post_scan"):
                state_note = "复扫失败已清理 staging"
            else:
                state_note = "本次未生成 staging"
            report["report_write_error"] = f"--report 写入失败；{state_note}: {report_write_error}"

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report_write_error or (args.apply and blocked):
        return 1
    return 0
