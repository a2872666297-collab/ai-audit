#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Step 5 — score both arms from the stored comments and the blind adjudication verdicts.

Reads only files on disk; nothing is re-run. Token usage and wall-clock of the reviewer runs
were not captured by the harness that produced this run, so no cost claim is emitted.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RESULTS = ROOT / "bench" / "ocr-signal-pilot" / "results" / "2026-12-24-deepseek-delegation"
MANIFEST = RESULTS / "manifest.json"
GROUND_TRUTH = ROOT / "bench" / "real-world" / "reference-result.json"
COMMENTS = RESULTS / "comments"
ADJ = RESULTS / "adjudication"
ARMS = ("baseline", "ocr")
CLASSES = ("defect_introduced", "pre_existing_or_unrelated", "style_or_optional", "unverifiable")
CLASS_ZH = {
    "defect_introduced": "真缺陷",
    "pre_existing_or_unrelated": "与本次改动无关/既有问题",
    "style_or_optional": "风格或可选加固",
    "unverifiable": "无法证实",
}


def load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def resolve(path_str: str | None) -> Path | None:
    """Map the published placeholders back to real paths when the artifacts are read locally."""
    if not path_str:
        return None
    s = path_str.replace("<REPO_ROOT>", str(ROOT))
    s = s.replace("<PILOT_WORK>", str(ROOT / ".workbuddy" / "deepseek-pilot" / "work"))
    return Path(s)


def context_evidence(cases) -> dict:
    """Two verifiable facts about why the arms may differ (hypotheses, not proof)."""
    precision_rule_cases, rule_files = [], 0
    outside_citations = {"baseline": [], "ocr": []}
    for c in cases:
        rp = resolve(c.get("rules_json"))
        if rp and rp.is_file():
            rule_files += 1
            if "Favor precision over recall" in rp.read_text(encoding="utf-8", errors="replace"):
                precision_rule_cases.append(c["opaque_id"])
    for e in cases:
        dp = resolve(e.get("diff_path"))
        if not dp or not dp.is_file():
            continue
        diff = dp.read_text(encoding="utf-8", errors="replace")
        diff_paths = set(re.findall(r"^\+\+\+ b/(.+)$", diff, re.M)) | set(re.findall(r"^--- a/(.+)$", diff, re.M))
        names = {q.split("/")[-1] for q in diff_paths}
        for arm in ARMS:
            raw_file = COMMENTS / f"{arm}-{e['opaque_id']}.json"
            if not raw_file.is_file():
                continue
            for cm in (load(raw_file).get("comments") or []):
                cited = set(re.findall(r"[\w./-]+\.(?:py|js|go|ts|json|md)\b", cm.get("content") or ""))
                out = sorted(x for x in cited if x not in diff_paths and x.split("/")[-1] not in names)
                if out:
                    outside_citations[arm].append({"case_id": e["case_id"], "files": out[:6]})
    return {
        "rule_files_read": rule_files,
        "cases_whose_ocr_rules_say_favor_precision": precision_rule_cases,
        "comments_citing_files_outside_the_diff": outside_citations,
    }


def input_sizes(manifest_cases) -> dict:
    """Deterministic byte sizes of what each arm was handed (no model usage involved)."""
    rows, total = [], {"baseline_task_bytes": 0, "ocr_fixed_input_bytes": 0}
    for c in manifest_cases:
        def size(path_str):
            p = resolve(path_str)
            return p.stat().st_size if p and p.is_file() else 0
        baseline = size(c.get("baseline_task"))
        ocr_fixed = (size(c.get("ocr_task")) + size(c.get("preview_json"))
                     + size(c.get("rules_json")) + size(c.get("diff_path")))
        rows.append({"opaque_id": c["opaque_id"], "case_id": c["case_id"],
                     "baseline_task_bytes": baseline, "ocr_fixed_input_bytes": ocr_fixed,
                     "preview_bytes": size(c.get("preview_json")), "rules_bytes": size(c.get("rules_json")),
                     "diff_bytes": size(c.get("diff_path"))})
        total["baseline_task_bytes"] += baseline
        total["ocr_fixed_input_bytes"] += ocr_fixed
    return {
        "measured": True,
        "unit": "bytes of text handed to each arm before any tool call",
        "per_case": rows,
        "total": total,
        "not_included": ("OCR 臂后续只读工具调用（读文件、git show/log/blame、官方 delegate skill 正文）产生的输入，"
                         "以及两臂的模型输出 Token 与墙钟时间，均未采集"),
    }


def build_cases():
    manifest = load(MANIFEST)
    gt = {c["case_id"]: c for c in load(GROUND_TRUTH)["cases"]}
    cases = []
    for c in manifest["cases"]:
        oid, cid = c["opaque_id"], c["case_id"]
        g = gt.get(cid, {})
        entry = {
            "opaque_id": oid, "case_id": cid, "kind": c["kind"], "scenario": c["scenario"],
            "language": c["language"], "goal": c["goal"], "commit": c["commit"],
            "patch_bytes": c["patch_bytes"],
            "diff_path": c.get("diff_path"), "rules_json": c.get("rules_json"),
            "ground_truth": {"deterministic_verdict": g.get("final_verdict"),
                             "expected_met": g.get("expected_met"),
                             "reproduced": g.get("ground_truth_reproduced")},
            "ocr_preview": {
                "reviewable_paths": c["reviewable_paths"],
                "excluded": [(x.get("path"), x.get("exclude_reason"))
                             for x in c["preview"].get("excluded_files", [])],
            },
            "arms": {},
        }
        mapping = {}
        mp = ADJ / f"{oid}.mapping.json"
        if mp.is_file():
            mapping = {m["id"]: m for m in load(mp)}
        vp = ADJ / f"{oid}.verdicts.json"
        verdicts = {int(v["id"]): v for v in load(vp).get("verdicts", [])} if vp.is_file() else {}
        for arm in ARMS:
            p = COMMENTS / f"{arm}-{oid}.json"
            if not p.is_file():
                reason = "no result file"
                if arm == "ocr" and not c["reviewable_paths"]:
                    reason = ("OCR delegate preview selected 0 reviewable files for this change "
                              f"(excluded: {entry['ocr_preview']['excluded']}); the OCR arm had no review target")
                entry["arms"][arm] = {"status": "not_run", "reason": reason}
                continue
            data = load(p)
            comments = data.get("comments") or []
            arm_entry = {"status": "ok", "comment_count": len(comments), "comments": []}
            arm_entry["coverage"] = ({"scope": "whole unified diff of the commit (single pass, no tools)"}
                                     if arm == "baseline" else
                                     {k: data.get(k) for k in ("total_files", "reviewed_files", "skipped_files",
                                                               "coverage_rate") if k in data})
            if not mapping:
                arm_entry["comments"] = [{"path": cm.get("path"),
                                          "lines": [cm.get("start_line"), cm.get("end_line")],
                                          "severity": cm.get("severity"), "category": cm.get("category"),
                                          "content": cm.get("content")} for cm in comments]
            else:
                for mid, meta in mapping.items():
                    if meta["arm"] != arm:
                        continue
                    v = verdicts.get(int(mid), {})
                    arm_entry["comments"].append({
                        "adjudication_id": int(mid), "path": meta["original_path"],
                        "lines": meta["original_lines"], "severity": meta["severity"],
                        "category": meta["category"], "classification": v.get("classification", "unadjudicated"),
                        "confidence": v.get("confidence"), "evidence": v.get("evidence"), "reason": v.get("reason"),
                    })
            entry["arms"][arm] = arm_entry
        cases.append(entry)
    return cases


def aggregate(cases):
    out = {}
    for arm in ARMS:
        a = {"cases_with_output": 0, "cases_not_run": 0, "comments_total": 0,
             "by_classification": {k: 0 for k in CLASSES}, "unadjudicated": 0,
             "bad_cases": {"total": 0, "detected": 0, "detected_ids": [], "missed_ids": []},
             "good_cases": {"total": 0, "silent": 0, "silent_ids": [], "with_comments": 0,
                            "comment_count": 0, "claimed_defect_ids": []}}
        for e in cases:
            arm_entry = e["arms"].get(arm) or {}
            if arm_entry.get("status") != "ok":
                a["cases_not_run"] += 1
                (a["bad_cases"] if e["kind"] == "bad" else a["good_cases"])["total"] += 1
                if e["kind"] == "bad":
                    a["bad_cases"]["missed_ids"].append(e["case_id"])
                continue
            a["cases_with_output"] += 1
            cs = arm_entry.get("comments") or []
            a["comments_total"] += len(cs)
            for cm in cs:
                cls = cm.get("classification")
                if cls in a["by_classification"]:
                    a["by_classification"][cls] += 1
                elif cls in (None, "unadjudicated"):
                    a["unadjudicated"] += 1
            defects = [cm for cm in cs if cm.get("classification") == "defect_introduced"]
            if e["kind"] == "bad":
                a["bad_cases"]["total"] += 1
                if defects:
                    a["bad_cases"]["detected"] += 1
                    a["bad_cases"]["detected_ids"].append(e["case_id"])
                else:
                    a["bad_cases"]["missed_ids"].append(e["case_id"])
            else:
                a["good_cases"]["total"] += 1
                a["good_cases"]["comment_count"] += len(cs)
                if not cs:
                    a["good_cases"]["silent"] += 1
                    a["good_cases"]["silent_ids"].append(e["case_id"])
                else:
                    a["good_cases"]["with_comments"] += 1
                if defects:
                    a["good_cases"]["claimed_defect_ids"].append(e["case_id"])
        out[arm] = a
    return out


def load_fixed_prompt_tokens(results: Path) -> dict | None:
    """可选：离线分词器测得的固定输入 Token 计数（fixed-prompt-tokens.json），不存在则为 None。"""
    p = results / "fixed-prompt-tokens.json"
    if not p.is_file():
        return None
    try:
        data = load(p)
    except Exception:
        return None
    return data if isinstance(data, dict) and isinstance(data.get("per_case"), list) else None


def fixed_prompt_token_section(tok: dict | None) -> list[str]:
    if not isinstance(tok, dict) or not isinstance(tok.get("per_case"), list):
        return []
    totals = tok.get("totals") or {}
    ratios = [r.get("ocr_over_baseline_ratio") for r in tok["per_case"]
              if isinstance(r, dict) and isinstance(r.get("ocr_over_baseline_ratio"), (int, float))]
    ratio_range = f"{min(ratios):.2f}–{max(ratios):.2f}" if ratios else "未知"
    return [
        "", "## 固定输入 Token 成本（离线测量，不是主实验用量）", "",
        "用真实分词器（`unsloth/Qwen4-35B-A3B-GGUF`，经 llama.cpp `/tokenize`）对两臂在发生任何工具调用前拿到的固定提示词做了精确计数，"
        "逐案例与合计见 [`fixed-prompt-tokens.json`](fixed-prompt-tokens.json)（脚本：`run/measure_fixed_prompt_tokens.py`）：", "",
        "| 指标 | 普通臂 | OCR 臂固定输入 |",
        "|---|---:|---:|",
        f"| 固定输入 Token 合计（{totals.get('cases', len(tok['per_case']))} 案例） | {totals.get('baseline_tokens')} | {totals.get('ocr_fixed_tokens')} |",
        f"| 相对倍数 | — | **{totals.get('ocr_over_baseline_ratio')}×**（单案例 {ratio_range}×） |", "",
        "普通臂的固定提示词是内嵌整份 diff 的任务文件；OCR 臂的固定输入是任务文件 + 真实 `preview.json` / `rules.json` + diff"
        "（委派模式下交到手上的全部固定文本）。**不含** OCR 臂后续只读工具调用读进来的内容、两臂的模型输出 Token，"
        "也不是主实验（deepseek-flash）的真实用量——分词器不同，不能与主实验用量直接相加或比较。"
        "所以在“固定输入”这一层，OCR 委派模式已经约为普通臂的 4 倍，加上工具循环只会更高。",
    ]


def render_md(report) -> str:
    agg = report["aggregate"]
    ev = report.get("context_evidence") or {}
    sizes = report.get("input_sizes") or {"total": {"baseline_task_bytes": 0, "ocr_fixed_input_bytes": 0}}
    b, o = agg["baseline"], agg["ocr"]
    lines = [
        "# 实测：普通一次性审查 vs OpenCodeReview 委派模式（盲评）", "",
        f"- 被测样本：`bench/real-world/cases.json` 的 12 个真实开源改动（6 好 / 6 坏），每个案例只跑 1 次。",
        f"- 审查模型：两臂都用 `{report['reviewer_model']}`。",
        f"- 裁决：独立上下文的 `{report['adjudicator_model']}`，对每条评论逐条判定，裁决时看不到来自哪一臂，也看不到案例好坏标签。",
        "- 好/坏标签与回归事实来自确定性沙盒基准（`bench/real-world/reference-result.json`，无 LLM 参与）。", "",
        "## 结论（只对本次样本成立）", "",
        "| 指标 | 普通一次性审查 | OpenCodeReview 委派模式 |",
        "|---|---:|---:|",
        f"| 坏改动抓出（6 个） | {b['bad_cases']['detected']} / {b['bad_cases']['total']} | {o['bad_cases']['detected']} / {o['bad_cases']['total']} |",
        f"| 好改动上的评论数（误报负担） | {b['good_cases']['comment_count']} | {o['good_cases']['comment_count']} |",
        f"| 好改动上被裁决为真缺陷 | {len(b['good_cases']['claimed_defect_ids'])} | {len(o['good_cases']['claimed_defect_ids'])} |",
        f"| 评论总数 | {b['comments_total']} | {o['comments_total']} |",
        f"| 其中裁决为真缺陷 | {b['by_classification']['defect_introduced']} | {o['by_classification']['defect_introduced']} |",
        f"| 其中与改动无关/既有 | {b['by_classification']['pre_existing_or_unrelated']} | {o['by_classification']['pre_existing_or_unrelated']} |",
        f"| 其中风格或可选加固 | {b['by_classification']['style_or_optional']} | {o['by_classification']['style_or_optional']} |",
        f"| 无法完成审查的案例 | {b['cases_not_run']} | {o['cases_not_run']} |", "",
        f"坏改动漏检：普通臂 `{', '.join(b['bad_cases']['missed_ids']) or '无'}`；OCR 臂 `{', '.join(o['bad_cases']['missed_ids']) or '无'}`。", "",
        "## 逐案例", "",
        "| 案例 | 类型 | 普通臂评论（裁决） | OCR 臂评论（裁决） | OCR 选中的文件 |",
        "|---|---|---|---|---|",
    ]
    for e in report["cases"]:
        def cell(arm):
            a = e["arms"].get(arm) or {}
            if a.get("status") != "ok":
                return "未运行（无审查目标）"
            cs = a.get("comments") or []
            if not cs:
                return "0（无评论）"
            parts = [f"{len(cs)} 条：" + "、".join(CLASS_ZH.get(x.get("classification"), "未裁决") for x in cs)]
            return parts[0]
        kind = "坏（真回归）" if e["kind"] == "bad" else "好（上游真修复/文档）"
        files = ", ".join(e["ocr_preview"]["reviewable_paths"]) or "无"
        lines.append(f"| `{e['case_id']}` | {kind} | {cell('baseline')} | {cell('ocr')} | {files} |")
    tok = report.get("fixed_prompt_tokens")
    tok_section = fixed_prompt_token_section(tok)
    lines += tok_section
    tok_note = ""
    if tok_section:
        t = (tok.get("totals") or {})
        tok_note = (f"另用 Qwen 分词器测得固定输入 Token：普通臂 {t.get('baseline_tokens')} vs OCR 臂 {t.get('ocr_fixed_tokens')}"
                    f"（{t.get('ocr_over_baseline_ratio')}×，见上一节）。")
    limit0 = (
        "0. **成本只测到“交到手上的字节数”" + ("和固定输入的分词计数" if tok_section else "") + "。** "
        f"普通臂任务文件合计 {sizes['total']['baseline_task_bytes']} 字节；"
        f"OCR 臂的固定输入（任务文件 + preview + rules + diff）合计 {sizes['total']['ocr_fixed_input_bytes']} 字节。"
        + tok_note +
        "这不含 OCR 臂后续只读工具调用读进来的内容、官方 skill 正文、两臂的模型输出 Token 与墙钟时间——这些都没有采集。"
    )
    limit5 = (
        "5. **主实验的 Token 与耗时未采集。** 运行审查的子代理没有返回用量，本报告不做主实验成本/时延结论；"
        "离线分词器的固定输入计数（见“固定输入 Token 成本”）只说明两臂固定提示词的量级差，不等于主实验的实际消耗。"
        if tok_section else
        "5. **Token 与耗时未采集。** 运行审查的子代理没有返回用量，所以本报告不做任何成本/时延结论。"
    )
    lines += [
        "", "## 为什么可能是这样（可核实的线索，不是证明）", "",
        f"- OCR 给出的规则文本里明确写着“宁缺毋滥、只在确信是真缺陷时才报”（`Favor precision over recall …`）：本次 {len(ev['cases_whose_ocr_rules_say_favor_precision'])} 个案例的规则文件含这句话（共读到 {ev['rule_files_read']} 份规则文件）。普通臂没有任何这类约束。",
        (f"- OCR 臂有 {len(ev['comments_citing_files_outside_the_diff']['ocr'])} 条评论引用了 diff 之外的文件"
         f"（如 `{', '.join(sorted({f for x in ev['comments_citing_files_outside_the_diff']['ocr'] for f in x['files']})[:4])}`），"
         f"普通臂为 {len(ev['comments_citing_files_outside_the_diff']['baseline'])} 条——说明两臂拿到的信息量不同。"
         if ev.get("comments_citing_files_outside_the_diff", {}).get("ocr")
         else "- 本次没有观察到任何一臂引用 diff 之外的文件，无法据此判断两臂信息量差异。"),
        "", "## 必须一起读的限制", "",
        limit0,
        "1. **这不是 OCR 原生模式。** 原生模式需要给 OCR 配模型供应商；本次没有可用的付费通道，本地小模型跑原生模式时多个案例因工具调用协议失败，因此这里测的是 **delegation（委派）模式**：OCR 只负责选文件与给规则，审查由宿主模型完成。",
        "2. **两臂输入并不对等。** 普通臂只拿到整份 diff、单轮、无工具；OCR 臂拿到 OCR 的文件选择 + 规则 JSON，并且可以只读地翻代码和 git 历史。差异同时包含“流程”和“信息量”，不能只归因于 OCR 本身。",
        "3. **样本很小、只跑一次。** 12 个案例、6 个坏改动、单次运行，没有方差估计；差一两个案例就会改变排名。",
        "4. **裁决是 LLM，不是人工金标准。** 裁决用另一个模型的独立上下文、要求给出 commit 处的代码证据，但裁决本身仍可能错；本报告不把它当作人工标注。",
        limit5,
        "6. **OCR 的选文件规则有覆盖缺口。** 纯文档改动（如 `node-dirty-unchanged-good`）OCR 选中 0 个文件，委派模式无从审查；测试文件默认被排除（`default_path`），所以 OCR 臂不审测试改动。",
        "7. **OCR 臂的 coverage 字段是自报。** 至少一个案例自报的 `total_files` 与 OCR preview 的 `reviewable_count` 不一致，不应作为覆盖率证据。",
        "8. **评论文本为转录。** 两臂评论由子代理最终消息转录成 JSON 文件，条数已逐条核对。", "",
        "## 复现", "",
        "见 [`../../README.md`](../../README.md)：先 `run/prepare_cases.py` 重建案例与真实 OCR preview/rule 输出，再把 `blind-assets/` 里的任务文件交给两臂各跑一次，然后 `run/make_adjudication.py` → 独立裁决 → `run/score.py`。", "",
    ]
    return "\n".join(lines)


def main() -> int:
    cases = build_cases()
    ev = context_evidence(cases)
    sizes = input_sizes(load(MANIFEST)["cases"])
    report = {
        "schema": "ocr-delegation-vs-baseline/v1",
        "what_this_is": "Paired blind comparison on the repository's 12 fixed real-world change cases.",
        "reviewer_model": "deepseek-official/deepseek-flash (same model for both arms)",
        "adjudicator_model": "parent-route model, fresh independent context, blind to arm (cross-model)",
        "arms": {
            "baseline": "one-shot review of the whole commit diff + neutral stated intent, no tools",
            "ocr": "OpenCodeReview v1.15.1 delegation mode: real `ocr delegate preview/rule` JSON as file "
                   "selection and rules, host model reviews with read-only git/Read tools and the official "
                   "delegate skill",
        },
        "native_mode_note": "OCR native mode was NOT used here. Native mode needs an OCR model provider; the only "
                            "local option was a weak Ollama model that failed OCR's tool-call protocol on several "
                            "cases, and no paid provider was authorized. Results are delegation mode only.",
        "ground_truth_source": "bench/real-world/reference-result.json (deterministic sandbox gate, no LLM)",
        "cost_measurement": {"measured": False,
                             "reason": "the subagent harness did not return token usage or wall-clock per run; "
                                       "no token/latency claim is made",
                             "known_inputs": "diff bytes and OCR preview/rule payload sizes are recorded per case"},
        "aggregate": aggregate(cases),
        "context_evidence": ev,
        "input_sizes": sizes,
        "fixed_prompt_tokens": load_fixed_prompt_tokens(RESULTS),
        "cases": cases,
    }
    (RESULTS / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (RESULTS / "report.md").write_text(render_md(report), encoding="utf-8")
    print(json.dumps(report["aggregate"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
