#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""intake 可选周期巡检：用 agent-reach 检查官方文档/论文页面变化，只产出待用户确认的候选清单，绝不自动改规则。"""

from __future__ import annotations

import hashlib
import json
import subprocess
import uuid
from datetime import datetime
from pathlib import Path

from .core import AuditError, TOOL_HOME, load_json, now_iso, redact_text, write_json
from .intake_base import intake_dir


def _fetch_agent_reach(argv: list[str], timeout: int) -> dict:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
    except (FileNotFoundError, OSError) as exc:
        raise AuditError(f"无法执行 agent-reach（未安装或不在 PATH）: {exc}")
    except subprocess.TimeoutExpired:
        raise AuditError(f"agent-reach 调用超时（>{timeout}s）: {' '.join(argv[:4])}")
    try:
        data = json.loads(proc.stdout or "")
    except json.JSONDecodeError:
        raise AuditError(f"agent-reach 输出不是合法 JSON（exit={proc.returncode}）: {(proc.stderr or proc.stdout or '')[:300]}")
    if proc.returncode != 0 or not isinstance(data, dict) or not data.get("ok"):
        raise AuditError(f"agent-reach 返回失败（exit={proc.returncode}）: {json.dumps(data, ensure_ascii=False)[:400]}")
    return data


def run_patrol(home: Path, urls: list[str] | None = None, query: str | None = None,
               from_file: str | None = None, limit: int = 5, timeout: int = 60,
               approve_web: bool = False, approved_by: str | None = None) -> int:
    urls = [u.strip() for u in (urls or []) if u and u.strip()]
    if len(urls) > 5:
        raise AuditError("单次巡检最多 5 个 URL（控制外发与抓取成本）")
    query = (query or "").strip()
    limit = max(1, min(int(limit or 5), 20))
    timeout = max(5, min(int(timeout or 60), 300))

    cfg_path = home / "config.json"
    if not cfg_path.is_file():
        cfg_path = TOOL_HOME / "config.json"
    cfg = load_json(cfg_path) if cfg_path.is_file() else {}
    ku = cfg.get("knowledge_update") or {}
    allow_web = ku.get("allow_web_verification") is True

    collected: list[dict] = []
    errors: list[str] = []
    web_approval = None

    if from_file:
        p = Path(from_file).resolve()
        doc = load_json(p)
        raw_items = doc.get("items") if isinstance(doc, dict) else doc
        if not isinstance(raw_items, list):
            raise AuditError("--from-file 必须是 agent-reach JSON 对象（含 items 数组）或条目数组")
        for it in raw_items:
            if isinstance(it, dict):
                collected.append({"raw": it, "source_command": f"replay:{p}"})
        mode = "replay_from_file"
    else:
        if not urls and not query:
            raise AuditError("patrol 需要 --url（最多 5 个，可重复）或 --query，或 --from-file 离线回放")
        if not allow_web:
            if not approve_web or not str(approved_by or "").strip():
                raise AuditError("config allow_web_verification=false：联网巡检须先经用户明确同意（加 --approve-web --approved-by <确认人>）")
            web_approval = {"approved_by": str(approved_by).strip(), "approved_at": now_iso(), "reason": "config=false 时用户显式授权本次巡检"}
        mode = "agent-reach"
        tasks = [(["agent-reach", "read", u], f"url:{u}") for u in urls]
        if query:
            tasks.append((["agent-reach", "web", "search", query, "--limit", str(limit)], f"query:{query}"))
        for argv, label in tasks:
            try:
                data = _fetch_agent_reach(argv, timeout)
                for it in data.get("items") or []:
                    if isinstance(it, dict):
                        collected.append({"raw": it, "source_command": " ".join(argv)})
            except AuditError as exc:
                errors.append(f"{label}: {exc}")

    seen_p = intake_dir(home) / "patrol-seen.json"
    seen_doc = load_json(seen_p) if seen_p.is_file() else {"version": 1, "items": {}}
    if not isinstance(seen_doc, dict) or not isinstance(seen_doc.get("items"), dict):
        seen_doc = {"version": 1, "items": {}}
    seen_items = seen_doc["items"]
    now = now_iso()

    rows = []
    seen_in_run = set()
    for entry in collected:
        raw = entry["raw"]
        url = str(raw.get("url") or "").strip()
        if not url:
            errors.append("跳过一条缺少 url 的返回结果")
            continue
        text = str(raw.get("text") or "")
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        excerpt, n_red = redact_text(text[:600])
        prev = seen_items.get(url)
        state = "new" if not prev else ("changed" if prev.get("text_sha256") != digest else "unchanged")
        seen_items[url] = {"text_sha256": digest, "last_seen_at": now, "title": str(raw.get("title") or "")[:300]}
        if url in seen_in_run and state == "unchanged":
            continue
        seen_in_run.add(url)
        rows.append({
            "url": url, "title": str(raw.get("title") or "")[:300],
            "published_at": raw.get("published_at"), "state": state, "text_sha256": digest,
            "excerpt": excerpt, "redactions": n_red, "source_command": entry["source_command"],
            "trust_note": "外部抓取文本按不可信输入对待；仅为候选线索，须经 intake ingest→check→sandbox→独立 review→merge 才可入库",
        })

    write_json(seen_p, seen_doc)
    new_or_changed = [r for r in rows if r["state"] in {"new", "changed"}]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_p = intake_dir(home) / f"patrol-{stamp}-{uuid.uuid4().hex[:4]}.json"
    doc_out = {
        "schema": "intake-patrol/v1", "created_at": now, "mode": mode, "status": "awaiting_user_confirmation",
        "auto_merge": False, "rule_modified": False, "allow_web_verification_config": allow_web,
        "web_approval": web_approval, "total_items": len(rows), "new_or_changed_count": len(new_or_changed),
        "new_or_changed": new_or_changed, "items": rows, "errors": errors,
        "note": "仅产出候选清单供用户确认，不自动 ingest / merge / 修改 glossary、lessons 或 rubric。确认后整理为 entry.json 再运行 auditkit intake ingest。",
    }
    write_json(out_p, doc_out)
    print(json.dumps({
        "file": str(out_p), "mode": mode, "total": len(rows),
        "new": sum(1 for r in rows if r["state"] == "new"),
        "changed": sum(1 for r in rows if r["state"] == "changed"),
        "unchanged": sum(1 for r in rows if r["state"] == "unchanged"),
        "new_or_changed": len(new_or_changed), "errors": errors,
        "auto_merge": False, "rule_modified": False,
    }, ensure_ascii=False, indent=2))
    return 1 if (not rows and errors) else 0
