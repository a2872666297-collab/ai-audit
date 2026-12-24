#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run the OpenCodeReview NATIVE arm on the 12 published cases against a local OpenAI-compatible server.

Native mode = OCR runs its own review agent (file selection, rules, tool loop, positioning,
reflection) with the configured model provider. This is the mode that the first experiment could
not measure; it is NOT delegation.

Writes `<results>/comments/ocr-<opaque>.json` (same shape the delegation arm used) plus
`<results>/native-runs.json` with status, OCR-reported token usage and wall clock per case.

Environment:
  OCR_BIN   path to the `ocr` executable (default: `ocr` on PATH)
  OCR_HOME  isolated OCR config dir that already points at the model provider
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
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


def _clean_local(text: str) -> str:
    for needle, rep in ((str(ROOT), "<REPO_ROOT>"), (ROOT.as_posix(), "<REPO_ROOT>"),
                        (str(Path.home()), "<HOME>"), (Path.home().as_posix(), "<HOME>")):
        text = text.replace(needle, rep)
    return text


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=str(DEFAULT_RESULTS))
    ap.add_argument("--manifest", default=None, help="manifest to read (default: <results>/manifest.json)")
    ap.add_argument("--timeout-min", type=int, default=20)
    ap.add_argument("--max-tokens", type=int, default=12000)
    ap.add_argument("--max-tokens-budget", type=int, default=200000)
    ap.add_argument("--only", help="comma separated opaque ids")
    args = ap.parse_args()

    results = Path(args.results).resolve()
    manifest_path = Path(args.manifest).resolve() if args.manifest else results / "manifest.json"
    cases = json.loads(manifest_path.read_text(encoding="utf-8"))["cases"]
    if args.only:
        wanted = set(args.only.split(","))
        cases = [c for c in cases if c["opaque_id"] in wanted]
    comments_dir = results / "comments"
    comments_dir.mkdir(parents=True, exist_ok=True)
    ocr = os.environ.get("OCR_BIN") or "ocr"
    env = dict(os.environ)
    if os.environ.get("OCR_HOME"):
        env["OCR_HOME"] = os.environ["OCR_HOME"]

    runs = []
    for c in cases:
        oid = c["opaque_id"]
        repo = resolve(c["repo_path"])
        out_file = results / "native" / f"{oid}.ocr.json"
        out_file.parent.mkdir(parents=True, exist_ok=True)
        argv = [ocr, "review", "--repo", str(repo), "--commit", c["commit"], "--format", "json",
                "--output", str(out_file), "--audience", "agent", "--effort", "low",
                "--timeout", str(args.timeout_min), "--max-tokens", str(args.max_tokens),
                "--max-tokens-budget", str(args.max_tokens_budget), "--background", c["goal"]]
        t0 = time.time()
        entry = {"opaque_id": oid, "case_id": c["case_id"], "commit": c["commit"],
                 "started_at": datetime.now(timezone(timedelta(hours=8))).isoformat()}
        try:
            p = subprocess.run(argv, cwd=str(repo), env=env, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=args.timeout_min * 60 + 120)
            entry["exit_code"] = p.returncode
            entry["stderr_tail"] = _clean_local((p.stderr or "")[-800:])
        except subprocess.TimeoutExpired:
            entry["exit_code"] = None
            entry["error"] = "ocr review timeout"
        entry["wall_sec"] = round(time.time() - t0, 3)
        if out_file.is_file():
            data = json.loads(out_file.read_text(encoding="utf-8"))
            entry["status"] = data.get("status")
            entry["message"] = data.get("message")
            entry["summary"] = data.get("summary")
            manifest = data.get("manifest") or {}
            entry["terminal_state"] = manifest.get("terminal_state")
            entry["llm"] = data.get("llm")
            comments = data.get("comments")
            entry["comments_field_type"] = type(comments).__name__
            # 只有真正 complete 且返回 comments 列表才算 ok；skipped/partial/failed/null 一律标 not_run，
            # 绝不把“跳过未审/跑失败”写成“审了且 0 评论”。
            completed = (entry["status"] in ("complete", "success")
                         and entry["terminal_state"] not in ("failed", "partial", "skipped")
                         and isinstance(comments, list) and not entry.get("error"))
            if completed:
                result = {"status": "ok", "run_status": entry["status"], "comments": comments}
            else:
                reason = f"status={entry['status']} terminal_state={entry['terminal_state']}：{entry.get('message') or entry.get('error') or ''}"
                result = {"status": "not_run", "reason": reason, "comments": [],
                          "note": "本次运行未完成或未选到可审文件，不计入评论，不当作 0 问题"}
            (comments_dir / f"ocr-{oid}.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        else:
            entry["error"] = entry.get("error") or "no output file"
            (comments_dir / f"ocr-{oid}.json").write_text(
                json.dumps({"status": "not_run", "reason": "OCR 未产出结果文件", "comments": []},
                           ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        runs.append(entry)
        print(oid, entry.get("status"), "comments", entry.get("comments_field_type"),
              "wall", entry["wall_sec"], "tokens", (entry.get("summary") or {}).get("total_tokens"), flush=True)

    (results / "native-runs.json").write_text(json.dumps({
        "schema": "ocr-native-runs/v1",
        "mode": "native (OCR's own review agent; not delegation)",
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "settings": {"effort": "low", "timeout_min": args.timeout_min, "max_tokens": args.max_tokens,
                     "max_tokens_budget": args.max_tokens_budget},
        "runs": runs,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
