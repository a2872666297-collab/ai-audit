#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic fixed-prompt token cost of both arms, measured with a real tokenizer.

This is NOT the main experiment's model usage. It answers one narrow question with exact numbers:
"how many tokens does each arm carry before any tool call, in this model's tokenizer?"

  baseline arm : the published baseline task text (diff inlined)
  OCR arm     : the published OCR task text with the real preview JSON, rules JSON and diff inlined
                 (the real OCR arm reads those through tools; here they are inlined, no tool loop)

Requires a llama.cpp server exposing POST /tokenize, e.g.
  llama-server -m <model.gguf> --host 127.0.0.1 --port 8080 -c 16384
Usage:
  python bench/ocr-signal-pilot/run/measure_fixed_prompt_tokens.py --url http://127.0.0.1:8080
"""
from __future__ import annotations

import argparse
import json
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RESULTS = ROOT / "bench" / "ocr-signal-pilot" / "results" / "2026-12-24-deepseek-delegation"
MANIFEST = RESULTS / "manifest.json"


def resolve(path_str: str | None) -> Path | None:
    if not path_str:
        return None
    s = path_str.replace("<REPO_ROOT>", str(ROOT))
    s = s.replace("<PILOT_WORK>", str(ROOT / ".workbuddy" / "deepseek-pilot" / "work"))
    return Path(s)


def token_count(url: str, text: str, timeout: int) -> int:
    body = json.dumps({"content": text}).encode("utf-8")
    req = urllib.request.Request(url.rstrip("/") + "/tokenize", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return len(json.load(r)["tokens"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--model-label", default="unsloth/Qwen4-35B-A3B-GGUF (UD-IQ4_XS) via llama.cpp /tokenize")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--out", default=str(RESULTS / "fixed-prompt-tokens.json"))
    args = ap.parse_args()

    cases = json.loads(MANIFEST.read_text(encoding="utf-8"))["cases"]
    rows = []
    for c in cases:
        base_task_path = resolve(c["baseline_task"])
        if not base_task_path or not base_task_path.is_file():
            raise SystemExit(f"{c['opaque_id']}: 缺少普通臂任务文件 baseline_task: {c.get('baseline_task')}")
        base_task = base_task_path.read_text(encoding="utf-8")
        ocr_task_path = resolve(c["ocr_task"])
        if not ocr_task_path or not ocr_task_path.is_file():
            raise SystemExit(f"{c['opaque_id']}: 缺少 OCR 任务文件 ocr_task: {c.get('ocr_task')}")
        parts = [ocr_task_path.read_text(encoding="utf-8")]
        for key, required in (("preview_json", True), ("rules_json", False), ("diff_path", True)):
            p = resolve(c.get(key))
            if p is None:
                if required:
                    raise SystemExit(f"{c['opaque_id']}: manifest 缺少必需的 {key} 字段")
                continue
            if not p.is_file():
                raise SystemExit(f"{c['opaque_id']}: 声明的 {key} 文件不存在: {p}")
            parts.append(f"\n\n--- {key} ---\n" + p.read_text(encoding="utf-8"))
        ocr_prompt = "".join(parts)
        row = {
            "opaque_id": c["opaque_id"], "case_id": c["case_id"],
            "baseline_chars": len(base_task), "ocr_fixed_chars": len(ocr_prompt),
            "baseline_tokens": token_count(args.url, base_task, args.timeout),
            "ocr_fixed_tokens": token_count(args.url, ocr_prompt, args.timeout),
        }
        row["ocr_over_baseline_ratio"] = round(row["ocr_fixed_tokens"] / max(row["baseline_tokens"], 1), 2)
        rows.append(row)
        print(row, flush=True)

    total_base = sum(r["baseline_tokens"] for r in rows)
    total_ocr = sum(r["ocr_fixed_tokens"] for r in rows)
    out = {
        "schema": "fixed-prompt-tokens/v1",
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "what_this_is": "exact token counts of each arm's fixed prompt, no tool loop, no model generation",
        "not_the_main_experiment": True,
        "tokenizer": args.model_label,
        "endpoint": args.url,
        "per_case": rows,
        "totals": {
            "baseline_tokens": total_base,
            "ocr_fixed_tokens": total_ocr,
            "ocr_over_baseline_ratio": round(total_ocr / max(total_base, 1), 2),
            "cases": len(rows),
        },
        "not_included": [
            "OCR 臂后续只读工具调用读进来的内容（源文件、git show/log/blame、官方 delegate skill 正文）",
            "两臂的模型输出 Token",
            "主实验（deepseek-flash）的真实用量——本测量用的是另一个模型的分词器",
        ],
        "caveats": [
            "分词器不同，Token 数不能与主实验模型的用量直接相加或比较。",
            "本测量只说明两臂“固定输入”的量级差；OCR 臂的真实成本还要加上工具循环读入的内容。",
        ],
    }
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out["totals"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
