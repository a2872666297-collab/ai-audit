#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run the plain one-shot baseline arm against a local OpenAI-compatible server (same model as native).

Uses the exact published baseline task text, so the only difference from the first experiment is the
model/endpoint. Writes `<results>/comments/baseline-<opaque>.json` and `<results>/baseline-runs.json`
with real token usage and wall clock per case.
"""
from __future__ import annotations

import argparse
import json
import os
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_RESULTS = ROOT / "bench" / "ocr-signal-pilot" / "results" / "2026-12-24-deepseek-delegation"


def resolve(path_str: str | None) -> Path | None:
    if not path_str:
        return None
    s = path_str.replace("<REPO_ROOT>", str(ROOT))
    s = s.replace("<PILOT_WORK>", str(ROOT / ".workbuddy" / "deepseek-pilot" / "work"))
    return Path(s)


def parse_json_obj(text: str) -> dict:
    try:
        v = json.loads(text)
    except json.JSONDecodeError:
        a, b = text.find("{"), text.rfind("}")
        if a < 0 or b <= a:
            raise
        v = json.loads(text[a:b + 1])
    if not isinstance(v, dict):
        raise ValueError("top-level not object")
    return v


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=str(DEFAULT_RESULTS))
    ap.add_argument("--manifest", default=None)
    ap.add_argument("--url", default="http://127.0.0.1:8080/v1")
    ap.add_argument("--model", default="qwen4-35b-a3b")
    ap.add_argument("--max-tokens", type=int, default=8192)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--no-thinking", action="store_true",
                    help="send chat_template_kwargs.enable_thinking=false; faster, but then this arm no longer "
                         "matches a native OCR run that keeps the server default")
    ap.add_argument("--reasoning-effort", default="",
                    help="OpenAI-compatible reasoning_effort (e.g. none/low/medium/high/max); empty = omit")
    ap.add_argument("--api-key", default=None,
                    help="Bearer token for hosted OpenAI-compatible endpoints (default: env MINIMAX_API_KEY or OPENAI_API_KEY)")
    ap.add_argument("--only")
    args = ap.parse_args()
    token = args.api_key or os.environ.get("MINIMAX_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""

    results = Path(args.results).resolve()
    manifest_path = Path(args.manifest).resolve() if args.manifest else results / "manifest.json"
    cases = json.loads(manifest_path.read_text(encoding="utf-8"))["cases"]
    if args.only:
        wanted = set(args.only.split(","))
        cases = [c for c in cases if c["opaque_id"] in wanted]
    comments_dir = results / "comments"
    comments_dir.mkdir(parents=True, exist_ok=True)

    runs = []
    for c in cases:
        oid = c["opaque_id"]
        prompt = resolve(c["baseline_task"]).read_text(encoding="utf-8")
        body = {"model": args.model, "messages": [{"role": "user", "content": prompt}],
                "temperature": 0, "seed": 4242, "max_tokens": args.max_tokens,
                "response_format": {"type": "json_object"}}
        if args.no_thinking:
            body["chat_template_kwargs"] = {"enable_thinking": False}
        if args.reasoning_effort:
            body["reasoning_effort"] = args.reasoning_effort
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        entry = {"opaque_id": oid, "case_id": c["case_id"]}
        t0 = time.time()
        try:
            req = urllib.request.Request(args.url.rstrip("/") + "/chat/completions",
                                         data=json.dumps(body).encode("utf-8"),
                                         headers=headers)
            with urllib.request.urlopen(req, timeout=args.timeout) as r:
                data = json.load(r)
            text = (data["choices"][0]["message"].get("content") or "")
            entry["reasoning_used"] = bool(data["choices"][0]["message"].get("reasoning_content"))
            entry["usage"] = data.get("usage")
            parsed = parse_json_obj(text)
            comments = parsed.get("comments")
            if not isinstance(comments, list):
                raise ValueError("comments missing or not a list")
            entry["status"] = "ok"
            result = {"status": "ok", "comments": comments}
        except Exception as exc:  # keep the failure, never drop it; 明确标 error 供计分判 not_run
            entry["status"] = "error"
            err_text = str(exc).replace(str(ROOT), "<REPO_ROOT>").replace(str(Path.home()), "<HOME>")
            entry["error"] = f"{type(exc).__name__}: {err_text}"
            result = {"status": "error", "comments": [], "note": f"baseline 调用失败：{entry['error']}"}
        entry["wall_sec"] = round(time.time() - t0, 3)
        (comments_dir / f"baseline-{oid}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        runs.append(entry)
        print(oid, entry["status"], "comments", len(result["comments"]), "wall", entry["wall_sec"],
              "usage", entry.get("usage"), flush=True)

    (results / "baseline-runs.json").write_text(json.dumps({
        "schema": "baseline-runs/v1",
        "mode": "one-shot review of the whole commit diff, no tools",
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "endpoint": args.url, "model": args.model, "max_tokens": args.max_tokens,
        "thinking_disabled": bool(args.no_thinking) or args.reasoning_effort.lower() in ("none", "disabled"),
        "reasoning_effort": args.reasoning_effort or None,
        "auth_used": bool(token),
        "runs": runs,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
