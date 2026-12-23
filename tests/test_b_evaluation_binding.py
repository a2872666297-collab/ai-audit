#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B 类（产出符合度）防手改绑定回归测试。

复现 2026-12-24 在隔离副本抓到的真实漏洞：样本全 fail 后，宿主只手改
scoring.json 里 B 准则 level=3 再重跑 score，旧版 validate 仍 valid=True。
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent


def make_home(tmp: Path) -> Path:
    home = tmp / "home"
    (home / "rubric").mkdir(parents=True, exist_ok=True)
    shutil.copy(HOME / "rubric" / "rubric.v1.json", home / "rubric" / "rubric.v1.json")
    shutil.copy(HOME / "rubric" / "acceptance.v1.json", home / "rubric" / "acceptance.v1.json")
    (home / "learning").mkdir(exist_ok=True)
    shutil.copy(HOME / "learning" / "glossary.jsonl", home / "learning" / "glossary.jsonl")
    return home


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def run_cli(home: Path, *args: str, expect: int | None = 0):
    from _cli_runner import run_cli_fast
    return run_cli_fast(home, *args, expect=expect)


def run_json(home: Path, *args: str, expect: int = 0):
    return json.loads(run_cli(home, *args, expect=expect).stdout)


class BEvaluationBindingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def _prepare(self, verdict: str = "fail"):
        p = self.tmp / "app"
        write(p / "README.md", "# 文件整理小工具\n\n按扩展名整理下载目录并输出整理报告。\n")
        write(p / "tidy.py", "def tidy(src, dst):\n    return dst\n")
        for i in range(1, 4):
            write(p / "outputs" / f"report{i}.txt", f"整理完成：第 {i} 份报告\n")
        for args in (
            ("scan", "--target", str(p), "--slug", "app"),
            ("flags", "--slug", "app"),
            ("acceptance", "--slug", "app"),
            ("evalset", "--slug", "app", "--name", "main", "--dir", str(p / "outputs"), "--count", "3", "--seed", "7"),
            ("checklist", "--slug", "app"),
            ("deepchecks", "--slug", "app", "--target", str(p)),
        ):
            run_json(self.home, *args)
        adir = self.home / "audits" / "app"
        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        for dim in sc["dimensions"].values():
            for it in dim["items"]:
                it.update({"state": "scored", "level": 3, "evidence": ["E-001"]})
        sc["proportionality"] = {"review": {"overengineering_checked": True, "underengineering_checked": True,
                                            "five_questions_completed": True, "evidence": ["E-001"]},
                                 "oe": [], "ug": []}
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        ev = {"id": "E-001", "claim": "存在可运行测试并已执行", "kind": "test_run", "locator": "tidy.py:1",
              "excerpt": "Ran 3 tests ... OK", "tier": 2, "status": "confirmed_present", "confidence": "high",
              "supports": ["overengineering", "underengineering"],
              "collector": "tool:unittest", "created_at": "2026-12-24T10:00:00+08:00"}
        (adir / "evidence.jsonl").write_text(json.dumps(ev, ensure_ascii=False) + "\n", encoding="utf-8")
        acc = json.loads((adir / "acceptance.json").read_text(encoding="utf-8"))
        evalset = json.loads((adir / "evalsets" / "main.json").read_text(encoding="utf-8"))
        results = []
        for s in evalset["samples"]:
            for c in acc["criteria"]:
                results.append({"sample": s["rel"], "criterion": c["id"], "verdict": verdict,
                                "evidence": ["E-001"], "note": "probe"})
        rpath = self.tmp / "audit-results.json"
        write(rpath, json.dumps({"results": results}, ensure_ascii=False))
        self.ev = run_json(self.home, "evaluate", "--slug", "app", "--evalset", "main",
                           "--results", str(rpath), "--apply")
        scores = run_json(self.home, "score", "--slug", "app")
        tpl = (HOME / "templates" / "report.md").read_text(encoding="utf-8")
        s = scores["scores"]
        repl = {
            "{{PROJECT_NAME}}": "app", "{{DATE}}": "2026-12-24", "{{MODE}}": "AUDIT",
            "{{SLUG}}": "app", "{{RUBRIC_VERSION}}": scores.get("rubric_version") or "1.2",
            "{{MODEL_CHANNEL}}": "test-fixture",
            "{{A}}": f"{s['A']['value']:.1f}", "{{B}}": f"{s['B']['value']:.1f}",
            "{{C}}": f"{s['C']['value']:.1f}", "{{S}}": f"{s['S']['value']:.1f}",
            "{{A_COVERAGE}}": "100%", "{{B_COVERAGE}}": "100%",
            "{{A_CONFIDENCE}}": "high", "{{B_CONFIDENCE}}": "high",
            "{{PRESET}}": "default", "{{ALERTS}}": "无",
            "{{TOP_RECOMMENDATIONS}}": "保持现状", "{{UNVERIFIED_SUMMARY}}": "无",
        }
        for k, v in repl.items():
            tpl = tpl.replace(k, v)
        import re
        tpl = re.sub(r"\{\{[A-Z_]+\}\}", "—", tpl)
        write(adir / "report.md", tpl)
        return adir, rpath, evalset, acc, scores

    def test_all_fail_manual_b_raise_is_rejected_by_score_and_validate(self):
        adir, _, _, acc, scores = self._prepare("fail")
        self.assertEqual(scores["scores"]["B"]["value"], 0.0)
        self.assertEqual(scores["scores"]["S"]["value"], 41.3)
        # 原样（样本全 fail）validate 应通过
        before = run_json(self.home, "validate", "--slug", "app")
        self.assertTrue(before["valid"], before["errors"])

        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        for c in sc["output"]["criteria"]:
            c["level"] = 3  # 模拟宿主只手改 B 等级，不动原始结果
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")

        proc = run_cli(self.home, "score", "--slug", "app", expect=2)
        self.assertIn("suggested_level=0", proc.stderr)
        self.assertIn("禁止手改 B 等级", proc.stderr)
        # 就算绕过 score 只改 scores.json，validate 也必须独立抓住
        res = run_json(self.home, "validate", "--slug", "app", expect=1)
        joined = "\n".join(res["errors"])
        self.assertFalse(res["valid"])
        self.assertIn("B 准则", joined)
        self.assertIn("suggested_level=0", joined)

    def test_stale_sample_after_evaluate_is_rejected(self):
        adir, _, evalset, _, _ = self._prepare("pass")
        target = Path(evalset["samples"][0]["path"])
        target.write_text("被改动过的产出内容\n", encoding="utf-8")
        proc = run_cli(self.home, "score", "--slug", "app", expect=2)
        self.assertIn("sha256 不再新鲜", proc.stderr)
        res = run_json(self.home, "validate", "--slug", "app", expect=1)
        self.assertTrue(any("sha256 不再新鲜" in e for e in res["errors"]), res["errors"])

    def test_tampered_evaluation_json_is_rejected(self):
        adir, _, _, acc, _ = self._prepare("fail")
        evj = adir / "evaluation.json"
        doc = json.loads(evj.read_text(encoding="utf-8"))
        doc["criteria"][acc["criteria"][0]["id"]]["suggested_level"] = 3
        evj.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        res = run_json(self.home, "validate", "--slug", "app", expect=1)
        self.assertTrue(any("evaluation.json 中准则" in e and "suggested_level" in e for e in res["errors"]), res["errors"])

    def test_tampered_results_snapshot_cannot_be_used(self):
        adir, _, _, acc, _ = self._prepare("fail")
        snap = adir / "evaluation-results.json"
        doc = json.loads(snap.read_text(encoding="utf-8"))
        for r in doc["results"]:
            r["verdict"] = "pass"
        snap.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = run_cli(self.home, "score", "--slug", "app", expect=2)
        self.assertIn("results_hash", proc.stderr)

    def test_unbound_manual_b_without_any_evaluation_is_rejected(self):
        p = self.tmp / "plain"
        write(p / "README.md", "# plain\n")
        for args in (("scan", "--target", str(p), "--slug", "plain"), ("flags", "--slug", "plain"),
                     ("acceptance", "--slug", "plain"), ("checklist", "--slug", "plain")):
            run_json(self.home, *args)
        adir = self.home / "audits" / "plain"
        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        for c in sc["output"]["criteria"]:
            c.update({"state": "scored", "level": 3, "evidence": ["E-001"]})
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = run_cli(self.home, "score", "--slug", "plain", expect=2)
        self.assertIn("缺少 evaluate 绑定", proc.stderr)

    def test_preview_evaluate_without_apply_does_not_break_existing_binding(self):
        adir, rpath, _, _, _ = self._prepare("pass")
        self.assertTrue(run_json(self.home, "validate", "--slug", "app")["valid"])
        ev_before = (adir / "evaluation.json").read_text(encoding="utf-8")
        snap_before = (adir / "evaluation-results.json").read_text(encoding="utf-8")
        # 相同 results 的预览：不得改 evaluation.json / 原始结果快照
        prev = run_json(self.home, "evaluate", "--slug", "app", "--evalset", "main", "--results", str(rpath))
        self.assertTrue(prev["preview_only"])
        self.assertEqual(prev["applied"], [])
        self.assertEqual((adir / "evaluation.json").read_text(encoding="utf-8"), ev_before)
        self.assertEqual((adir / "evaluation-results.json").read_text(encoding="utf-8"), snap_before)
        self.assertTrue(run_json(self.home, "validate", "--slug", "app")["valid"])
        self.assertTrue((adir / "evaluation-preview.json").exists())
        # 不同 results（全 fail）的预览：仍不能破坏已绑定评分
        doc = json.loads(rpath.read_text(encoding="utf-8"))
        for r in doc["results"]:
            r["verdict"] = "fail"
        alt = self.tmp / "preview-results.json"
        alt.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        prev2 = run_json(self.home, "evaluate", "--slug", "app", "--evalset", "main", "--results", str(alt))
        self.assertEqual(prev2["criteria"][next(iter(prev2["criteria"]))]["suggested_level"], 0)
        self.assertEqual((adir / "evaluation.json").read_text(encoding="utf-8"), ev_before)
        self.assertTrue(run_json(self.home, "validate", "--slug", "app")["valid"])

    def _append_evidence(self, adir, ev):
        with (adir / "evidence.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")

    def test_extra_evidence_added_only_to_scoring_is_rejected(self):
        # 复核意见的绕过：evaluate 已定级后用低可信证据，宿主只往 scoring 追加一条 E3 过门槛
        adir, _, _, acc, _ = self._prepare("pass")
        cid = acc["criteria"][0]["id"]
        self._append_evidence(adir, {"id": "E-400", "claim": "额外 E3", "kind": "test_run", "locator": "x:1",
                                     "excerpt": "ok", "tier": 4, "status": "confirmed_present",
                                     "confidence": "high", "collector": "test", "created_at": "2026-12-24T11:00:00+08:00"})
        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        c = next(x for x in sc["output"]["criteria"] if x["id"] == cid)
        c["evidence"].append("E-400")
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = run_cli(self.home, "score", "--slug", "app", expect=2)
        self.assertIn("单侧追加", proc.stderr)
        res = run_json(self.home, "validate", "--slug", "app", expect=1)
        self.assertTrue(any("单侧追加" in e or "之外的证据" in e for e in res["errors"]), res["errors"])

    def test_deleting_results_file_cannot_downgrade_to_evidence_superset_bypass(self):
        # 复核意见的绕过：删掉可任意删除的 results_file 字段，退化到旧的“证据超集兼容”
        # 后单方面追加 E4。必须仍然拒绝：B 等级门槛只能由 evaluate 原始证据自身满足。
        adir, rpath, _, _, _ = self._prepare("pass")
        doc = json.loads(rpath.read_text(encoding="utf-8"))
        for r in doc["results"]:
            r["evidence"] = ["E-LOW"]
        alt = self.tmp / "low-evidence-results.json"
        alt.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        run_json(self.home, "evaluate", "--slug", "app", "--evalset", "main", "--results", str(alt), "--apply")
        self._append_evidence(adir, {"id": "E-LOW", "claim": "只是文档声明", "kind": "doc", "locator": "README.md:1",
                                     "excerpt": "声明有测试", "tier": 0, "status": "confirmed_present",
                                     "confidence": "high", "collector": "test", "created_at": "2026-12-24T11:00:00+08:00"})
        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        self.assertTrue(all(c["evidence"] == ["E-LOW"] for c in sc["output"]["criteria"]))
        # 原样分数会因 E0 撑不起 L3 被拒（先确认前提）
        proc = run_cli(self.home, "score", "--slug", "app", expect=2)
        self.assertIn("原始证据不足以支撑", proc.stderr)
        # 攻击：追加 E4 到 scoring evidence，并删掉两处 results_file 试图降级
        self._append_evidence(adir, {"id": "E-400", "claim": "真实使用指标", "kind": "metric", "locator": "dash:1",
                                     "excerpt": "30 天活跃用户 120", "tier": 4, "status": "confirmed_present",
                                     "confidence": "high", "collector": "test", "created_at": "2026-12-24T11:00:00+08:00"})
        for c in sc["output"]["criteria"]:
            c["evidence"].append("E-400")
            c["level"] = 4  # 连同等级一起抬：旧兼容不能同时信任 got_ev 并豁免等级
        sc["output"]["evalset"].pop("results_file", None)
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        evj = json.loads((adir / "evaluation.json").read_text(encoding="utf-8"))
        evj.pop("results_file", None)
        (adir / "evaluation.json").write_text(json.dumps(evj, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = run_cli(self.home, "score", "--slug", "app", expect=2)
        self.assertIn("原始证据不足以支撑", proc.stderr)
        res = run_json(self.home, "validate", "--slug", "app", expect=1)
        self.assertTrue(any("原始证据不足以支撑" in e for e in res["errors"]), res["errors"])

    def test_legacy_archive_l4_without_override_still_supported_when_evidence_is_e4(self):
        # 旧档案（无 results_file、无 level_override）原有合法 L4 仍要通过；前提是证据本身有 E4
        adir, rpath, _, acc, _ = self._prepare("pass")
        cid = acc["criteria"][0]["id"]
        self._append_evidence(adir, {"id": "E-400", "claim": "持续 30 天真实使用指标", "kind": "metric", "locator": "dash:1",
                                     "excerpt": "活跃用户 120，成功率 96%", "tier": 4, "status": "confirmed_present",
                                     "confidence": "high", "collector": "test", "created_at": "2026-12-24T11:00:00+08:00"})
        # 让 evaluate 原始结果本身就带 E-400（模拟旧档案里 evaluate 证据已包含 E4）
        doc = json.loads(rpath.read_text(encoding="utf-8"))
        for r in doc["results"]:
            if r["criterion"] == cid and "E-400" not in r["evidence"]:
                r["evidence"].append("E-400")
        alt = self.tmp / "legacy-e4-results.json"
        alt.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        run_json(self.home, "evaluate", "--slug", "app", "--evalset", "main", "--results", str(alt), "--apply")
        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        c = next(x for x in sc["output"]["criteria"] if x["id"] == cid)
        c["level"] = 4
        sc["output"]["evalset"].pop("results_file", None)
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        evj = json.loads((adir / "evaluation.json").read_text(encoding="utf-8"))
        evj.pop("results_file", None)
        (adir / "evaluation.json").write_text(json.dumps(evj, ensure_ascii=False, indent=2), encoding="utf-8")
        out = run_json(self.home, "score", "--slug", "app")
        self.assertGreater(out["scores"]["B"]["value"], 75.0)

    def test_l4_and_l1_overrides_need_reason_and_level_appropriate_evidence(self):
        adir, _, _, acc, _ = self._prepare("pass")
        cid = acc["criteria"][0]["id"]
        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        c = next(x for x in sc["output"]["criteria"] if x["id"] == cid)
        base_ev = list(c["evidence"])
        c["level"] = 4
        c["evidence"] = base_ev + ["E-400"]
        c["level_override"] = {"level": 4, "reason": "已发布并持续产生真实使用指标", "evidence": ["E-400"]}
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = run_cli(self.home, "score", "--slug", "app", expect=2)
        self.assertIn("E-400", proc.stderr)  # 还没有该证据 → 拒绝
        # 只有 E3 不够 L4
        self._append_evidence(adir, {"id": "E-400", "claim": "只是一次测试记录", "kind": "test_run", "locator": "x:1",
                                     "excerpt": "ok", "tier": 3, "status": "confirmed_present",
                                     "confidence": "high", "collector": "test", "created_at": "2026-12-24T11:00:00+08:00"})
        proc = run_cli(self.home, "score", "--slug", "app", expect=2)
        self.assertIn("需要 E4", proc.stderr)
        # 补成真实的 E4 使用/效果证据后，带 reason + evidence 的 L4 override 被接受
        lines = (adir / "evidence.jsonl").read_text(encoding="utf-8").splitlines()
        e4 = json.loads(lines[-1])
        e4.update({"tier": 4, "claim": "持续 30 天真实使用指标：活跃用户 120，任务成功率 96%"})
        lines[-1] = json.dumps(e4, ensure_ascii=False)
        (adir / "evidence.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        out = run_json(self.home, "score", "--slug", "app")
        self.assertGreater(out["scores"]["B"]["value"], 75.0)
        # 没有 reason 的 override 或把 L2 手改 L3 仍然拒绝
        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        c = next(x for x in sc["output"]["criteria"] if x["id"] == cid)
        c["level_override"].pop("reason")
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = run_cli(self.home, "score", "--slug", "app", expect=2)
        self.assertIn("reason", proc.stderr)

    def test_l1_override_still_usable_for_draft_grades(self):
        # L1（仅草稿）也仍可用：在建议 L0 的样本上用带理由+证据的 override 记 L1
        adir, _, _, acc, _ = self._prepare("fail")
        cid = acc["criteria"][0]["id"]
        sc = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        c = next(x for x in sc["output"]["criteria"] if x["id"] == cid)
        c["level"] = 1
        c["level_override"] = {"level": 1, "reason": "只有草稿，无实际交付物", "evidence": [c["evidence"][0]]}
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        out = run_json(self.home, "score", "--slug", "app")
        self.assertIsNotNone(out["scores"]["B"]["value"])
        # L1 override 没有 reason 仍拒绝
        c["level_override"].pop("reason")
        (adir / "scoring.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = run_cli(self.home, "score", "--slug", "app", expect=2)
        self.assertIn("reason", proc.stderr)


if __name__ == "__main__":
    unittest.main()
