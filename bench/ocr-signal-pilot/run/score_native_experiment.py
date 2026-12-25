#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Score an OCR NATIVE-mode vs plain one-shot experiment from files already on disk.

Reads `<results>/experiment.json`, `manifest.json`, `comments/`, `adjudication/`, and the run
records `native-runs.json` / `baseline-runs.json`. Nothing is re-run against a model here.

Arm status honesty:
- An arm case only counts as `ok` when BOTH its run record says it succeeded AND its comment JSON
  exists and is not marked not_run/error. A skipped / partial / failed / missing native run or an
  errored baseline run is recorded as `not_run` (never credited as "reviewed and found 0 issues").
- Delegation-only prompt-size / delegation-rules context fields are NOT reused here, because
  OCR native mode builds its own prompts internally over many rounds.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import score as S  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_RESULTS = ROOT / "bench" / "ocr-signal-pilot" / "results" / "2026-12-24-mplan-native"


def load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def _ok_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _native_completed(run: dict) -> bool:
    if run.get("error") or run.get("status") not in ("complete", "success"):
        return False
    ts = run.get("terminal_state")
    if ts in ("failed", "partial", "skipped"):
        return False
    if run.get("exit_code") not in (0, "0"):
        return False
    return True


def _native_not_run_reason(run: dict | None) -> str:
    if run is None:
        return "无 OCR 原生运行记录（未运行或未完成该案例）"
    msg = run.get("message") or run.get("error") or ""
    return f"OCR 原生运行状态 status={run.get('status')} / terminal_state={run.get('terminal_state')}：{msg}".strip()


def build_native_cases(results: Path) -> list[dict]:
    S.RESULTS = results
    S.MANIFEST = results / "manifest.json"
    S.COMMENTS = results / "comments"
    S.ADJ = results / "adjudication"

    cases = S.build_cases()
    manifest_oids = {c["opaque_id"] for c in load(S.MANIFEST)["cases"]}

    native_by_oid, base_by_oid = {}, {}
    nr_file = results / "native-runs.json"
    if nr_file.is_file():
        native_by_oid = {r["opaque_id"]: r for r in load(nr_file).get("runs", [])}
    br_file = results / "baseline-runs.json"
    if br_file.is_file():
        base_by_oid = {r["opaque_id"]: r for r in load(br_file).get("runs", [])}

    for entry in cases:
        oid = entry["opaque_id"]
        if oid not in manifest_oids:
            raise ValueError(f"case {oid} 不在 manifest.json 中")

        b_run = base_by_oid.get(oid)
        b_comments_file = S.COMMENTS / f"baseline-{oid}.json"
        b_data = load(b_comments_file) if b_comments_file.is_file() else {}
        b_ok = (
            b_run is not None
            and b_run.get("status") == "ok"
            and b_comments_file.is_file()
            and b_data.get("status") not in ("not_run", "error")
        )
        if not b_ok:
            reason = "baseline 未运行该案例"
            if b_run is not None and b_run.get("status") != "ok":
                reason = f"baseline 运行失败（{b_run.get('status')}）：{b_run.get('error', '')}".strip()
            elif b_data.get("status") in ("not_run", "error"):
                reason = b_data.get("note") or b_data.get("reason") or "baseline 输出标记失败"
            entry["arms"]["baseline"] = {"status": "not_run", "reason": reason}
        else:
            entry["arms"]["baseline"]["run_status"] = b_run.get("status")

        n_run = native_by_oid.get(oid)
        n_comments_file = S.COMMENTS / f"ocr-{oid}.json"
        n_data = load(n_comments_file) if n_comments_file.is_file() else {}
        n_ok = (
            n_run is not None
            and _native_completed(n_run)
            and n_comments_file.is_file()
            and n_data.get("status") not in ("not_run", "error")
            and (n_data.get("comments") is not None)
        )
        if not n_ok:
            entry["arms"]["ocr"] = {"status": "not_run", "reason": _native_not_run_reason(n_run)}
        else:
            summary = n_run.get("summary") or {}
            entry["arms"]["ocr"]["coverage"] = {
                "scope": "OCR 原生 agent 自选可审文件（多轮工具循环）",
                "files_reviewed": summary.get("files_reviewed"),
                "run_status": n_run.get("status"),
                "terminal_state": n_run.get("terminal_state"),
            }
    return cases


def _resolve_repo_file(path_str: str | None) -> Path | None:
    if not path_str:
        return None
    # 统一把反斜杠转为正斜杠，保证 <REPO_ROOT>/... 或历史混合分隔符在 Linux/macOS/Windows 都解析一致
    s = path_str.replace("\\", "/")
    s = s.replace("<REPO_ROOT>", ROOT.as_posix())
    s = s.replace("<PILOT_WORK>", (ROOT / ".workbuddy" / "deepseek-pilot" / "work").as_posix())
    return Path(s)


def native_input_and_context(results: Path, cases: list[dict]) -> tuple[dict, dict]:
    manifest = load(results / "manifest.json")
    b_bytes_total = 0
    b_per_case = []
    missing_b = []
    for c in manifest["cases"]:
        p = _resolve_repo_file(c.get("baseline_task"))
        # 用统一 LF 换行规范化后的 UTF-8 长度，避免 Windows autocrlf 把 .txt 检出为 CRLF 造成跨平台字节数不同
        sz = len(p.read_text(encoding="utf-8").replace("\r\n", "\n").encode("utf-8")) if p and p.is_file() else None
        if sz is None:
            missing_b.append(c["opaque_id"])
        else:
            b_bytes_total += sz
        b_per_case.append({"opaque_id": c["opaque_id"], "baseline_task_bytes": sz})
    input_info = {
        "measured": b_bytes_total > 0 and not missing_b,
        "unit": "baseline_task 按 LF 换行规范化后的 UTF-8 字节数（不受 CRLF/LF 检出差异影响；真实 Token 用量见 cost）",
        "baseline_task_bytes_total": b_bytes_total,
        "baseline_missing_files": missing_b,
        "per_case": b_per_case,
        "ocr_native_input_note": "OCR 原生模式的提示与工具上下文由 OCR 内部逐轮构造，没有单个固定提示文件；这里不虚报一个‘原生固定输入字节’数，真实用量以 cost 的 input_tokens/output_tokens 为准。",
    }

    outside = {"baseline": [], "ocr": []}
    missing_diffs = []
    for e in cases:
        dp = _resolve_repo_file(e.get("diff_path"))
        if not dp or not dp.is_file():
            missing_diffs.append(e["case_id"])
            continue
        diff = dp.read_text(encoding="utf-8", errors="replace")
        diff_paths = set(re.findall(r"^\+\+\+ b/(.+)$", diff, re.M)) | set(re.findall(r"^--- a/(.+)$", diff, re.M))
        names = {q.split("/")[-1] for q in diff_paths}
        for arm in ("baseline", "ocr"):
            raw_file = S.COMMENTS / f"{arm}-{e['opaque_id']}.json"
            if not raw_file.is_file() or (e["arms"][arm].get("status") != "ok"):
                continue
            for cm in (load(raw_file).get("comments") or []):
                cited = set(re.findall(r"[\w./-]+\.(?:py|js|go|ts|json|md)\b", cm.get("content") or ""))
                out = sorted(x for x in cited if x not in diff_paths and x.split("/")[-1] not in names)
                if out:
                    outside[arm].append({"case_id": e["case_id"], "files": out[:6]})
    ctx = {
        "missing_diff_files": missing_diffs,
        "comments_citing_files_outside_the_diff": outside,
        "note": "原生臂可读仓库文件，引用 diff 外文件本身不等于正确或错误；此处只记录可核对的引用事实。missing_diff_files 非空说明有 diff 文件未找到，不能当作‘无外部引用’。",
    }
    return input_info, ctx


def cost_section(results: Path) -> dict:
    native = load(results / "native-runs.json") if (results / "native-runs.json").is_file() else None
    baseline = load(results / "baseline-runs.json") if (results / "baseline-runs.json").is_file() else None
    if not native or not baseline:
        return {"measured": False, "reason": "native-runs.json 或 baseline-runs.json 缺失，未采集成本"}

    n_rows, b_rows = [], []
    for r in native["runs"]:
        s = r.get("summary") or {}
        n_rows.append({"case_id": r["case_id"], "status": r.get("status"),
                       "input_tokens": s.get("input_tokens"), "output_tokens": s.get("output_tokens"),
                       "total_tokens": s.get("total_tokens"), "cache_read_tokens": s.get("cache_read_tokens"),
                       "wall_sec": r.get("wall_sec")})
    for r in baseline["runs"]:
        u = r.get("usage") or {}
        b_rows.append({"case_id": r["case_id"], "status": r.get("status"),
                       "prompt_tokens": u.get("prompt_tokens"), "completion_tokens": u.get("completion_tokens"),
                       "total_tokens": u.get("total_tokens"), "wall_sec": r.get("wall_sec"),
                       "reasoning_used": r.get("reasoning_used")})

    def total(rows, key):
        return sum(r[key] for r in rows if _ok_int(r.get(key)))

    return {
        "measured": True,
        "unit": "OCR 自报 token 用量与实测墙钟秒数；baseline 为服务端返回 usage 与实测墙钟",
        "native": {"per_case": n_rows,
                   "totals": {"input_tokens": total(n_rows, "input_tokens"),
                              "output_tokens": total(n_rows, "output_tokens"),
                              "total_tokens": total(n_rows, "total_tokens"),
                              "cache_read_tokens": total(n_rows, "cache_read_tokens"),
                              "wall_sec": round(sum(r.get("wall_sec") or 0 for r in n_rows), 1)}},
        "baseline": {"per_case": b_rows,
                     "totals": {"prompt_tokens": total(b_rows, "prompt_tokens"),
                                "completion_tokens": total(b_rows, "completion_tokens"),
                                "total_tokens": total(b_rows, "total_tokens"),
                                "wall_sec": round(sum(r.get("wall_sec") or 0 for r in b_rows), 1)},
                     "thinking_disabled": baseline.get("thinking_disabled"),
                     "reasoning_effort": baseline.get("reasoning_effort"),
                     "max_tokens": baseline.get("max_tokens")},
        "status_counts": {
            "native": {st: sum(1 for r in n_rows if r.get("status") == st)
                       for st in sorted({str(r.get("status")) for r in n_rows})},
            "baseline": {st: sum(1 for r in b_rows if r.get("status") == st)
                         for st in sorted({str(r.get("status")) for r in b_rows})},
        },
        "caveats": [
            "OCR 的 input_tokens 已包含它内部多轮提示与工具结果；baseline 只有一次调用。",
            "Token 合计按各运行记录自报数值直接求和；cache_read_tokens 单列作缓存参考（total_tokens 已包含缓存输入，未重复相加）。",
            "墙钟为同一台机器、同一时段内实测，受网络/网关排队影响，不能外推到其他硬件或时段。",
            "未运行/跳过（skipped）的原生案例在 native-runs 中 token 为 0；评论口径里已如实计为 not_run，不当作‘审查后 0 问题’。",
            "baseline 若触到 max_tokens 上限或报错会被记为 status=error 并保留在结果里，且评论侧同样按 not_run 处理，不做静默丢弃。",
        ],
    }


def build_report(results: Path) -> dict:
    results = Path(results).resolve()
    cases = build_native_cases(results)
    input_info, ctx = native_input_and_context(results, cases)
    meta = load(results / "experiment.json")
    return {
        "schema": "ocr-native-vs-baseline/v1",
        "meta": meta,
        "ground_truth_source": "bench/real-world/reference-result.json (deterministic sandbox gate, no LLM)",
        "aggregate": S.aggregate(cases),
        "context_evidence": ctx,
        "input_sizes": input_info,
        "cost": cost_section(results),
        "cases": cases,
    }


def render_md(report) -> str:
    agg = report["aggregate"]
    b, o = agg["baseline"], agg["ocr"]
    meta = report["meta"]
    cost = report["cost"]
    lines = [
        f"# {meta['title']}", "",
        "- 被测样本：`bench/real-world/cases.json` 的 12 个真实开源改动（6 好 / 6 坏），每个案例只跑 1 次。",
        f"- 审查模型：两臂都是 `{meta['reviewer_model']}`。",
        f"- 裁决：独立上下文的 `{meta['adjudicator_model']}`，逐条判定，看不到来自哪一臂，也看不到案例好坏标签。",
        "- 好/坏标签来自确定性沙盒基准（`bench/real-world/reference-result.json`，无 LLM 参与）。", "",
        "## 结论（只对本次样本成立）", "",
        f"| 指标 | {meta['arm_labels']['baseline']} | {meta['arm_labels']['ocr']} |",
        "|---|---:|---:|",
        f"| 坏改动抓出（6 个） | {b['bad_cases']['detected']} / {b['bad_cases']['total']} | {o['bad_cases']['detected']} / {o['bad_cases']['total']} |",
        f"| 好改动上的评论数（误报负担） | {b['good_cases']['comment_count']} | {o['good_cases']['comment_count']} |",
        f"| 好改动上被裁决为真缺陷 | {len(b['good_cases']['claimed_defect_ids'])} | {len(o['good_cases']['claimed_defect_ids'])} |",
        f"| 评论总数 | {b['comments_total']} | {o['comments_total']} |",
        f"| 其中裁决为真缺陷 | {b['by_classification']['defect_introduced']} | {o['by_classification']['defect_introduced']} |",
        f"| 其中与改动无关/既有 | {b['by_classification']['pre_existing_or_unrelated']} | {o['by_classification']['pre_existing_or_unrelated']} |",
        f"| 其中风格或可选加固 | {b['by_classification']['style_or_optional']} | {o['by_classification']['style_or_optional']} |",
        f"| 无法完成审查 / 未纳入评论统计的案例 | {b['cases_not_run']} | {o['cases_not_run']} |", "",
        f"坏改动漏检：{meta['arm_labels']['baseline']} `{', '.join(b['bad_cases']['missed_ids']) or '无'}`；"
        f"{meta['arm_labels']['ocr']} `{', '.join(o['bad_cases']['missed_ids']) or '无'}`。", "",
        "## 逐案例", "",
        f"| 案例 | 类型 | {meta['arm_labels']['baseline']} | {meta['arm_labels']['ocr']} |",
        "|---|---|---|---|",
    ]

    def cell(e, arm):
        a = e["arms"].get(arm) or {}
        if a.get("status") != "ok":
            if arm == "ocr" and not e["ocr_preview"]["reviewable_paths"]:
                return "未运行（OCR 无可审目标）"
            return "未运行"
        cs = a.get("comments") or []
        if not cs:
            return "0（无评论）"
        return f"{len(cs)} 条：" + "、".join(S.CLASS_ZH.get(x.get("classification"), "未裁决") for x in cs)

    for e in report["cases"]:
        kind = "坏（真回归）" if e["kind"] == "bad" else "好（上游真修复/文档）"
        lines.append(f"| `{e['case_id']}` | {kind} | {cell(e, 'baseline')} | {cell(e, 'ocr')} |")

    not_run_rows = []
    for e in report["cases"]:
        for arm in ("baseline", "ocr"):
            a = e["arms"][arm]
            if a.get("status") != "ok":
                not_run_rows.append(f"- `{e['case_id']}` · {meta['arm_labels'][arm]}：{a.get('reason', '')}")
    if not_run_rows:
        lines += ["", "### 未运行案例如实说明（不计为‘审查后 0 评论’）", ""] + not_run_rows

    lines += ["", "## 成本（本次真实采集）", ""]
    if cost.get("measured"):
        nb, ob = cost["native"]["totals"], cost["baseline"]["totals"]
        lines += [
            "| 指标 | 普通一次性审查 | OCR 原生模式 |",
            "|---|---:|---:|",
            f"| 输入 Token 合计 | {ob['prompt_tokens']} | {nb['input_tokens']} |",
            f"| 输出 Token 合计 | {ob['completion_tokens']} | {nb['output_tokens']} |",
            f"| Token 合计 | {ob['total_tokens']} | {nb['total_tokens']} |",
            f"| 墙钟合计（秒） | {ob['wall_sec']} | {nb['wall_sec']} |", "",
            f"- baseline 思考设置：`reasoning_effort={cost['baseline'].get('reasoning_effort')}`，是否关闭思考 `{cost['baseline']['thinking_disabled']}`（max_tokens={cost['baseline']['max_tokens']}）。",
            f"- OCR 自报 `cache_read_tokens` 合计：`{nb['cache_read_tokens']}`（已包含在上表 Token 合计口径内，未重复相加；仅作缓存命中参考）。",
        ]
        for c in cost["caveats"]:
            lines.append(f"- {c}")
    else:
        lines.append(f"- 未采集：{cost.get('reason')}")

    lines += ["", "## 必须一起读的限制", ""]
    for i, item in enumerate(meta["limitations"], 1):
        lines.append(f"{i}. {item}")
    lines += ["", "## 复现与计分", "",
              "前置脚本见 [`../../README.md`](../../README.md)。本实验已落盘的运行与裁决文件不重新生成，仅用只读脚本复算报告：",
              "",
              "```bash",
              "python bench/ocr-signal-pilot/run/score_native_experiment.py --results bench/ocr-signal-pilot/results/<本目录名>",
              "```", ""]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=str(DEFAULT_RESULTS))
    args = ap.parse_args()
    results = Path(args.results).resolve()
    report = build_report(results)
    (results / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (results / "report.md").write_text(render_md(report) + "\n", encoding="utf-8")
    print(json.dumps(report["aggregate"], ensure_ascii=False, indent=2))
    print(json.dumps(report["cost"].get("native", {}).get("totals", {}), ensure_ascii=False))
    print(json.dumps(report["cost"].get("baseline", {}).get("totals", {}), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
