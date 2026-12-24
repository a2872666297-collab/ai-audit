#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""竞品吸收实测记录的回归：已发布结果必须自洽、可复算、不含本机绝对路径。

只校验已落盘的事实，不重跑模型、不调用外部服务。
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
PILOT = HOME / "bench" / "ocr-signal-pilot"
RESULTS = PILOT / "results" / "2026-12-24-deepseek-delegation"
SCORE = PILOT / "run" / "score.py"
CLASSES = {"defect_introduced", "pre_existing_or_unrelated", "style_or_optional", "unverifiable"}
LOCAL_PATH_RE = re.compile(r"[A-Za-z]:(?:[\\/]|\\\\){1,2}Users(?:[\\/]|\\\\){1,2}")


def _load_score_module():
    spec = importlib.util.spec_from_file_location("ocr_pilot_score", SCORE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PublishedPilotTests(unittest.TestCase):
    def setUp(self):
        self.report = json.loads((RESULTS / "report.json").read_text(encoding="utf-8"))
        self.manifest = json.loads((RESULTS / "manifest.json").read_text(encoding="utf-8"))

    def test_manifest_covers_the_twelve_fixed_cases_with_hashes(self):
        cases = self.manifest["cases"]
        self.assertEqual(len(cases), 12)
        ids = {c["case_id"] for c in cases}
        self.assertEqual(ids, {
            "tomli-good", "tomli-bad", "packaging-good", "packaging-bad", "click-good", "click-bad",
            "pflag-good", "pflag-bad", "node-dirty-unchanged-good", "node-dirty-fix-good",
            "node-dirty-proxy-revert-bad", "tomli-test-tamper-bad",
        })
        for c in cases:
            self.assertRegex(c["patch_sha256"], r"^[0-9a-f]{64}$")
            self.assertRegex(c["commit"], r"^[0-9a-f]{40}$")
            self.assertNotIn("good", c["goal"].lower())
            self.assertNotIn("bad", c["goal"].lower())

    def test_stored_aggregate_matches_recomputation_from_files(self):
        mod = _load_score_module()
        cases = mod.build_cases()
        recomputed = mod.aggregate(cases)
        self.assertEqual(recomputed, self.report["aggregate"])

    def test_every_comment_is_adjudicated_exactly_once(self):
        for c in self.report["cases"]:
            oid = c["opaque_id"]
            mapping_path = RESULTS / "adjudication" / f"{oid}.mapping.json"
            verdict_path = RESULTS / "adjudication" / f"{oid}.verdicts.json"
            raw_total = 0
            for arm in ("baseline", "ocr"):
                p = RESULTS / "comments" / f"{arm}-{oid}.json"
                if p.is_file():
                    raw_total += len(json.loads(p.read_text(encoding="utf-8")).get("comments") or [])
            if raw_total == 0:
                self.assertFalse(mapping_path.is_file(), f"{oid} 不应有裁决包")
                continue
            mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
            verdicts = json.loads(verdict_path.read_text(encoding="utf-8"))["verdicts"]
            self.assertEqual(len(mapping), raw_total, oid)
            self.assertEqual({m["id"] for m in mapping}, {v["id"] for v in verdicts}, oid)
            for v in verdicts:
                self.assertIn(v["classification"], CLASSES)
                self.assertTrue((v.get("evidence") or "").strip(), f"{oid} 裁决缺少证据")

    def test_report_does_not_claim_measured_cost(self):
        cost = self.report["cost_measurement"]
        self.assertFalse(cost["measured"])
        self.assertIn("no token/latency claim", cost["reason"])
        self.assertIn("delegation", self.report["native_mode_note"].lower())
        self.assertNotIn("native mode was used", self.report["native_mode_note"].lower())

    def test_input_sizes_are_deterministic_and_add_up(self):
        sizes = self.report["input_sizes"]
        self.assertTrue(sizes["measured"])
        self.assertEqual(sizes["unit"], "bytes of text handed to each arm before any tool call")
        self.assertEqual(len(sizes["per_case"]), 12)
        for key in ("baseline_task_bytes", "ocr_fixed_input_bytes"):
            self.assertEqual(sizes["total"][key], sum(r[key] for r in sizes["per_case"]))
        self.assertGreater(sizes["total"]["ocr_fixed_input_bytes"], sizes["total"]["baseline_task_bytes"])
        self.assertIn("未采集", sizes["not_included"])

    def test_fixed_prompt_token_counts_recompute(self):
        data = json.loads((RESULTS / "fixed-prompt-tokens.json").read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "fixed-prompt-tokens/v1")
        self.assertTrue(data["not_the_main_experiment"])
        rows = data["per_case"]
        self.assertEqual(len(rows), 12)
        self.assertEqual(data["totals"]["cases"], 12)
        self.assertEqual(data["totals"]["baseline_tokens"], sum(r["baseline_tokens"] for r in rows))
        self.assertEqual(data["totals"]["ocr_fixed_tokens"], sum(r["ocr_fixed_tokens"] for r in rows))
        total_base = data["totals"]["baseline_tokens"]
        total_ocr = data["totals"]["ocr_fixed_tokens"]
        self.assertEqual(data["totals"]["ocr_over_baseline_ratio"], round(total_ocr / max(total_base, 1), 2))
        for r in rows:
            self.assertGreater(r["baseline_tokens"], 0)
            self.assertGreaterEqual(r["ocr_fixed_tokens"], r["baseline_tokens"])
            self.assertEqual(r["ocr_over_baseline_ratio"],
                             round(r["ocr_fixed_tokens"] / max(r["baseline_tokens"], 1), 2))

    def test_report_md_is_regenerated_with_token_section(self):
        mod = _load_score_module()
        md = mod.render_md(self.report)
        self.assertEqual(md, (RESULTS / "report.md").read_text(encoding="utf-8"),
                         "report.md 必须能由 score.py 重新生成，重跑不能丢内容")
        tok = self.report["fixed_prompt_tokens"]
        self.assertEqual(tok["totals"]["baseline_tokens"], 9185)
        self.assertEqual(tok["totals"]["ocr_fixed_tokens"], 36268)
        self.assertIn("## 固定输入 Token 成本", md)
        self.assertIn("9185", md)
        self.assertIn("36268", md)

    def test_no_machine_local_paths_are_published(self):
        checked = 0
        for p in PILOT.rglob("*"):
            if not p.is_file():
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            checked += 1
            self.assertIsNone(LOCAL_PATH_RE.search(text), f"{p} 泄露了本机绝对路径")
        self.assertGreater(checked, 50)

    def test_ocr_arm_cannot_review_the_docs_only_case(self):
        case = next(c for c in self.report["cases"] if c["case_id"] == "node-dirty-unchanged-good")
        self.assertEqual(case["ocr_preview"]["reviewable_paths"], [])
        arm = case["arms"]["ocr"]
        self.assertEqual(arm["status"], "not_run")
        self.assertIn("0 reviewable files", arm["reason"])


NATIVE_RESULTS = PILOT / "results" / "2026-12-24-mplan-native"
QWEN_RESULTS = PILOT / "results" / "2026-12-24-qwen-native"
NATIVE_SCORE = PILOT / "run" / "score_native_experiment.py"


def _load_native_score_module():
    spec = importlib.util.spec_from_file_location("ocr_pilot_native_score", NATIVE_SCORE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class NativeExperimentPublishedTests(unittest.TestCase):
    def setUp(self):
        self.results = NATIVE_RESULTS
        self.report = json.loads((self.results / "report.json").read_text(encoding="utf-8"))

    def test_stored_report_and_md_recompute_exactly_from_disk(self):
        mod = _load_native_score_module()
        recomputed = mod.build_report(self.results)
        self.assertEqual(json.loads(json.dumps(recomputed, ensure_ascii=False)), self.report,
                         "report.json 必须能由落盘原始记录复算一致")
        self.assertEqual(mod.render_md(recomputed) + "\n",
                         (self.results / "report.md").read_text(encoding="utf-8"),
                         "report.md 必须与生成器输出逐字一致")

    def test_skipped_native_case_is_not_run_not_zero_comment_success(self):
        case = next(c for c in self.report["cases"] if c["case_id"] == "node-dirty-unchanged-good")
        self.assertEqual(case["ocr_preview"]["reviewable_paths"], [])
        self.assertEqual(case["arms"]["ocr"]["status"], "not_run")
        self.assertIn("skipped", case["arms"]["ocr"]["reason"])
        self.assertEqual(self.report["aggregate"]["ocr"]["cases_not_run"], 1)
        self.assertEqual(self.report["aggregate"]["baseline"]["cases_not_run"], 0)
        self.assertIn("未运行（OCR 无可审目标）", (self.results / "report.md").read_text(encoding="utf-8"))

    def test_adjudication_one_to_one_for_ok_arms_and_unadjudicated_zero(self):
        for c in self.report["cases"]:
            oid = c["opaque_id"]
            mapping_path = self.results / "adjudication" / f"{oid}.mapping.json"
            mp_exists = mapping_path.is_file()
            reported_comments = sum(len(c["arms"][arm].get("comments") or []) for arm in ("baseline", "ocr")
                                    if c["arms"][arm].get("status") == "ok")
            if reported_comments == 0:
                self.assertFalse(mp_exists, f"{oid} 无计入评论不应有裁决包")
                continue
            mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
            verdicts = json.loads((self.results / "adjudication" / f"{oid}.verdicts.json").read_text(encoding="utf-8"))["verdicts"]
            self.assertEqual(len(mapping), reported_comments, oid)
            self.assertEqual({m["id"] for m in mapping}, {v["id"] for v in verdicts}, oid)
            for arm in ("baseline", "ocr"):
                if c["arms"][arm]["status"] == "ok":
                    self.assertEqual(len(c["arms"][arm]["comments"]), sum(1 for m in mapping if m["arm"] == arm))
        for arm in ("baseline", "ocr"):
            self.assertEqual(self.report["aggregate"][arm]["unadjudicated"], 0)

    def test_cost_totals_match_run_records_and_no_delegation_fields_leak(self):
        cost = self.report["cost"]
        self.assertTrue(cost["measured"])
        nr = json.loads((self.results / "native-runs.json").read_text(encoding="utf-8"))["runs"]
        br = json.loads((self.results / "baseline-runs.json").read_text(encoding="utf-8"))["runs"]
        self.assertEqual(len(nr), 12)
        self.assertEqual(len(br), 12)
        self.assertEqual(cost["native"]["totals"]["total_tokens"], sum(r["summary"]["total_tokens"] for r in nr))
        self.assertEqual(cost["baseline"]["totals"]["total_tokens"], sum(r["usage"]["total_tokens"] for r in br))
        self.assertEqual(cost["native"]["totals"]["total_tokens"], 1429033)
        self.assertEqual(cost["baseline"]["totals"]["total_tokens"], 11251)
        self.assertEqual(cost["status_counts"]["native"].get("skipped"), 1)
        self.assertTrue(self.report["input_sizes"]["measured"], self.report["input_sizes"])
        self.assertEqual(self.report["input_sizes"]["baseline_missing_files"], [])
        self.assertEqual(self.report["context_evidence"]["missing_diff_files"], [])
        # 委派专属口径不得出现在原生报告里
        self.assertNotIn("ocr_fixed_input_bytes", json.dumps(self.report["input_sizes"]))
        self.assertNotIn("rules_files_read", self.report["context_evidence"])

    def test_index_uses_relative_paths(self):
        idx = json.loads((self.results / "adjudication" / "index.json").read_text(encoding="utf-8"))
        for row in idx:
            for k in ("packet", "mapping"):
                v = row.get(k)
                if v is not None:
                    self.assertNotIn(":", v)
                    self.assertFalse(v.startswith(("/", "\\")))
                    self.assertTrue((self.results / "adjudication" / v).is_file(), v)

    def test_runner_scripts_mark_skipped_and_errors_explicitly(self):
        # 单测验证 runner 里标记逻辑的关键约定与源码一致（不调用真实模型/OCR）
        src = (PILOT / "run" / "run_native_arm.py").read_text(encoding="utf-8")
        self.assertIn('"not_run"', src)
        self.assertIn('("failed", "partial", "skipped")', src)
        self.assertIn("_clean_local", src)
        bsrc = (PILOT / "run" / "run_baseline_arm_local.py").read_text(encoding="utf-8")
        self.assertIn('"status": "error"', bsrc)

    def test_qwen_native_is_explicitly_archived_as_aborted(self):
        meta = json.loads((QWEN_RESULTS / "experiment.json").read_text(encoding="utf-8"))
        self.assertEqual(meta.get("status"), "aborted")
        self.assertIn("中止", meta.get("aborted_note", ""))
        self.assertFalse((QWEN_RESULTS / "report.json").exists(), "中止实验不得有伪造的汇总报告")
        self.assertFalse((QWEN_RESULTS / "report.md").exists())
        note = (QWEN_RESULTS / "README.md").read_text(encoding="utf-8")
        self.assertIn("ABORTED", note)
        self.assertIn("不具备单次配对实验的自洽性", note)


class RunnerScriptsExecutionTests(unittest.TestCase):
    """离线 mock 执行运行器主循环（不调真实模型/OCR、不联网），防变量名/分支逻辑错误漏网。"""

    def _load_runner(self, filename: str, mod_name: str):
        spec = importlib.util.spec_from_file_location(mod_name, PILOT / "run" / filename)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_baseline_runner_with_mocked_http_and_failure(self):
        import tempfile
        import unittest.mock as mock

        mod = self._load_runner("run_baseline_arm_local.py", "ocr_runner_baseline_test")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            task_file = tmp / "task.txt"
            task_file.write_text("review this diff", encoding="utf-8")
            manifest = {"cases": [
                {"opaque_id": "p01", "case_id": "c1", "baseline_task": str(task_file)},
                {"opaque_id": "p02", "case_id": "c2", "baseline_task": str(task_file)},
            ]}
            mpath = tmp / "manifest.json"
            mpath.write_text(json.dumps(manifest), encoding="utf-8")
            results_dir = tmp / "out"

            ok_payload = json.dumps({
                "choices": [{"message": {"content": json.dumps({"comments": [{"content": "x"}]}), "reasoning_content": None}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }).encode("utf-8")

            class FakeHTTPResp:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self, *a):
                    return ok_payload

            # p01 成功；p02 服务端返回非 JSON（模拟 4096 截断），必须写 status=error 而不是 status ok
            def fake_urlopen(req, timeout=None):
                url = req.full_url
                data = json.loads(req.data.decode("utf-8"))
                if data["messages"][0]["content"] == "BAD_TRIGGER":
                    raise ValueError("unexpected")  # 不会触发，占位
                return FakeHTTPResp()

            call_n = {"n": 0}

            def sequenced(req, timeout=None):
                call_n["n"] += 1
                if call_n["n"] == 2:
                    class BadResp:
                        def __enter__(self_inner):
                            return self_inner

                        def __exit__(self_inner, *a):
                            return False

                        def read(self_inner, *a):
                            return b"not json at all"
                    # 用真实 json.load 解析 b"not json at all" 会抛 JSONDecodeError，直接走真实逻辑
                    return BadResp()
                return FakeHTTPResp()

            argv = ["run_baseline_arm_local.py", "--results", str(results_dir), "--manifest", str(mpath), "--api-key", "dummy-token"]
            with mock.patch.object(sys, "argv", argv), mock.patch("urllib.request.urlopen", side_effect=sequenced):
                rc = mod.main()
            self.assertEqual(rc, 0)
            br = json.loads((results_dir / "baseline-runs.json").read_text(encoding="utf-8"))
            self.assertEqual([r["status"] for r in br["runs"]], ["ok", "error"])
            c_ok = json.loads((results_dir / "comments" / "baseline-p01.json").read_text(encoding="utf-8"))
            c_err = json.loads((results_dir / "comments" / "baseline-p02.json").read_text(encoding="utf-8"))
            self.assertEqual(c_ok["status"], "ok")
            self.assertEqual(len(c_ok["comments"]), 1)
            self.assertEqual(c_err["status"], "error")
            self.assertEqual(c_err["comments"], [])
            self.assertTrue(br["auth_used"])

    def test_native_runner_with_mocked_subprocess_skipped_and_paths_cleaned(self):
        import tempfile
        import unittest.mock as mock
        import types

        mod = self._load_runner("run_native_arm.py", "ocr_runner_native_test")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            repo_dir = tmp / "repo"
            repo_dir.mkdir()
            manifest = {"cases": [
                {"opaque_id": "p09", "case_id": "doc-only", "repo_path": str(repo_dir), "commit": "a" * 40, "goal": "doc"},
                {"opaque_id": "p01", "case_id": "code", "repo_path": str(repo_dir), "commit": "b" * 40, "goal": "code"},
            ]}
            mpath = tmp / "manifest.json"
            mpath.write_text(json.dumps(manifest), encoding="utf-8")
            results_dir = tmp / "out"
            native_dir = results_dir / "native"
            native_dir.mkdir(parents=True)

            fake_stderr = f"[ocr] Results written to {mod.ROOT}\\secret-subdir\\p01\n"

            def fake_subprocess_run(argv, **kwargs):
                out_arg = argv[argv.index("--output") + 1]
                # 模拟 skipped（p09）与 complete（p01）
                is_doc = Path(out_arg).name == "p09.ocr.json"
                payload = {
                    "status": "skipped" if is_doc else "complete",
                    "message": "Review skipped: no items were selected." if is_doc else "Review complete: 0 finding(s).",
                    "summary": {"files_reviewed": 0 if is_doc else 1, "comments": 0, "total_tokens": 0 if is_doc else 100},
                    "manifest": {"terminal_state": "skipped" if is_doc else "complete"},
                    "comments": [],
                }
                Path(out_arg).write_text(json.dumps(payload), encoding="utf-8")
                return types.SimpleNamespace(returncode=0, stdout="", stderr=fake_stderr)

            argv = ["run_native_arm.py", "--results", str(results_dir), "--manifest", str(mpath)]
            with mock.patch.object(sys, "argv", argv), mock.patch.object(mod.subprocess, "run", side_effect=fake_subprocess_run):
                rc = mod.main()
            self.assertEqual(rc, 0)
            skipped_c = json.loads((results_dir / "comments" / "ocr-p09.json").read_text(encoding="utf-8"))
            ok_c = json.loads((results_dir / "comments" / "ocr-p01.json").read_text(encoding="utf-8"))
            self.assertEqual(skipped_c["status"], "not_run")
            self.assertEqual(skipped_c["comments"], [])
            self.assertEqual(ok_c["status"], "ok")
            nr_txt = (results_dir / "native-runs.json").read_text(encoding="utf-8")
            self.assertNotIn(str(mod.ROOT), nr_txt)
            self.assertIn("<REPO_ROOT>", nr_txt)


if __name__ == "__main__":
    unittest.main()
