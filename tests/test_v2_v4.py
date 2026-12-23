#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""V2–V4 功能测试：动态验收、固定样本评测、多轮对比与一致性、授权实施与验证、教学与增量。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
TOOL = HOME / "tools" / "auditkit.py"


def make_home(tmp: Path) -> Path:
    home = tmp / "home"
    (home / "rubric").mkdir(parents=True, exist_ok=True)
    shutil.copy(HOME / "rubric" / "rubric.v1.json", home / "rubric" / "rubric.v1.json")
    shutil.copy(HOME / "rubric" / "acceptance.v1.json", home / "rubric" / "acceptance.v1.json")
    (home / "learning").mkdir(exist_ok=True)
    shutil.copy(HOME / "learning" / "glossary.jsonl", home / "learning" / "glossary.jsonl")
    return home


def run_cli(home: Path, *args: str, expect: int | None = 0):
    from _cli_runner import run_cli_fast
    return run_cli_fast(home, *args, expect=expect)


def run_json(home: Path, *args: str, expect: int = 0):
    proc = run_cli(home, *args, expect=expect)
    return json.loads(proc.stdout)


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_simple(tmp: Path, name: str = "simple") -> Path:
    p = tmp / name
    write(p / "README.md", "# 文件整理小工具\n\n把下载目录的文件按扩展名整理到不同文件夹，并输出整理报告。\n")
    write(p / "tidy.py", "import logging\nlogging.basicConfig(level=logging.INFO)\ndef tidy(src, dst):\n    logging.info('tidy %s', src)\n    return dst\nif __name__ == '__main__':\n    tidy('in', 'out')\n")
    write(p / "outputs" / "readme_old.md", "# 旧版说明\n")
    base = time.time() - 5000
    for i in range(1, 6):
        f = p / "outputs" / f"report{i}.txt"
        write(f, f"整理完成：第 {i} 份报告\n")
        os.utime(f, (base + i * 100, base + i * 100))
    return p


def make_content(tmp: Path) -> Path:
    p = tmp / "content"
    write(p / "requirements.txt", "openai>=1.0\nrequests>=2.31\n")
    write(p / "app.py", "import openai\nimport requests\n\nPROMPT = '生成一篇小红书文案，包含选题与改写建议'\n\ndef generate(topic):\n    resp = requests.get('https://example.com/search')\n    r = openai.chat.completions.create(model='x', messages=[{'role':'user','content': PROMPT + topic}])\n    return r\n\ndef auto_publish(text):\n    return text\n")
    write(p / "outputs" / "note1.md", "# 春季露营清单\n")
    write(p / "outputs" / "note2.md", "# 通勤包推荐\n")
    return p


def make_workflow(tmp: Path) -> Path:
    p = tmp / "workflow"
    write(p / "README.md", "# API 汇总脚本\n\n定时抓取合作方接口并输出汇总文件。\n")
    write(p / "requirements.txt", "requests\n")
    write(p / "main.py", "import requests\n\ndef run():\n    return requests.get('https://api.example.com/data')\n")
    write(p / "outputs" / "summary.txt", "汇总完成\n")
    return p


def fill_scoring(adir: Path, level: int = 3, evidence: str = "E-1"):
    scoring = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
    for dim in scoring["dimensions"].values():
        for it in dim["items"]:
            it.update({"state": "scored", "level": level, "evidence": [evidence]})
    for c in scoring["output"]["criteria"]:
        # evaluate 可产生的 B 等级上限是 3（全样本 pass）；A/C 仍可手填 4 级
        c.update({"state": "scored", "level": min(level, 3), "evidence": [evidence]})
    scoring["output"]["sample_coverage"] = 1.0
    scoring["proportionality"] = {
        "review": {"overengineering_checked": True, "underengineering_checked": True,
                   "five_questions_completed": True, "evidence": [evidence]},
        "oe": [], "ug": [],
    }
    (adir / "scoring.json").write_text(json.dumps(scoring, ensure_ascii=False, indent=2), encoding="utf-8")
    from _eval_fixture import bind_manual_b
    return bind_manual_b(adir, scoring)


class V2Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def test_acceptance_freeze_derived_custom_and_checklist(self):
        c = make_content(self.tmp)
        run_json(self.home, "scan", "--target", str(c), "--slug", "content")
        run_json(self.home, "flags", "--slug", "content")
        out = run_json(self.home, "acceptance", "--slug", "content")
        self.assertEqual(out["template"], "T-CONTENT")
        # 内容项目调用了外部检索接口（requests.get），因此额外派生“外部数据来源可信度与完整性”准则
        self.assertEqual(out["criteria"], 8)
        self.assertIn("d_source", [x["id"] for x in out["criteria_list"]])
        self.assertAlmostEqual(out["criteria_weights_sum"], 100.0, places=6)
        self.assertEqual(len(out["frozen_hash"]), 64)
        self.assertEqual(out["basis_summary"], {"explicit": 0, "inferred": 8})
        adir = self.home / "audits" / "content"
        acc = json.loads((adir / "acceptance.json").read_text(encoding="utf-8"))
        self.assertEqual(acc["revision"], 1)
        self.assertEqual(acc["template"], "T-CONTENT")
        # 冻结后不允许无说明修改
        run_cli(self.home, "acceptance", "--slug", "content", expect=2)
        run_cli(self.home, "acceptance", "--slug", "content", "--force", expect=2)
        out2 = run_json(self.home, "acceptance", "--slug", "content", "--force", "--note", "业务方补充说明")
        self.assertEqual(out2["revision"], 2)
        acc2 = json.loads((adir / "acceptance.json").read_text(encoding="utf-8"))
        self.assertEqual(len(acc2["history"]), 1)
        self.assertEqual(acc2["note"], "业务方补充说明")

        # 派生准则：工作流项目（外部 API + 自动产出）使用 T-GENERIC 时追加数据来源与内容合规准则
        w = make_workflow(self.tmp)
        run_json(self.home, "scan", "--target", str(w), "--slug", "workflow")
        f = run_json(self.home, "flags", "--slug", "workflow")
        self.assertEqual(f["suggested_template"], "T-SOFT")
        outw = run_json(self.home, "acceptance", "--slug", "workflow")
        ids = [x["id"] for x in outw["criteria_list"]]
        self.assertIn("d_source", ids)
        self.assertNotIn("d_compliance", ids)  # 非 AI 生成、无发布通道的普通脚本不强加内容合规准则
        self.assertEqual(outw["criteria"], 7)
        self.assertAlmostEqual(outw["criteria_weights_sum"], 100.0, places=6)
        # 自定义（明示）准则
        custom = self.tmp / "custom.json"
        custom.write_text(json.dumps({"criteria": [{"name": "老板指定：重点关注转化率", "weight": 30, "source": "用户访谈"}]}, ensure_ascii=False), encoding="utf-8")
        outc = run_json(self.home, "acceptance", "--slug", "workflow", "--criteria", str(custom), "--force", "--note", "补充明示标准")
        self.assertEqual(outc["basis_summary"]["explicit"], 1)
        self.assertEqual(outc["criteria"], 8)
        self.assertAlmostEqual(outc["criteria_weights_sum"], 100.0, places=6)
        c1 = next(x for x in outc["criteria_list"] if x["id"] == "custom_1")
        # 自定义权重 30 与模板原始权重合计 140 一同归一化：30/140*100 ≈ 21.4
        self.assertAlmostEqual(c1["weight"], 21.4, places=1)

        # checklist 使用冻结验收表
        run_json(self.home, "checklist", "--slug", "workflow")
        scoring = json.loads((self.home / "audits" / "workflow" / "scoring.json").read_text(encoding="utf-8"))
        self.assertEqual(scoring["output"]["template"], "T-SOFT")
        self.assertEqual(scoring["output"]["acceptance_hash"], outc["frozen_hash"])
        self.assertEqual([x["id"] for x in scoring["output"]["criteria"]], [x["id"] for x in outc["criteria_list"]])

    def test_evalset_evaluate_apply_and_stale_samples(self):
        p = make_simple(self.tmp)
        run_json(self.home, "scan", "--target", str(p), "--slug", "simple")
        run_json(self.home, "flags", "--slug", "simple")
        acc = run_json(self.home, "acceptance", "--slug", "simple")
        self.assertEqual(acc["template"], "T-SOFT")
        es = run_json(self.home, "evalset", "--slug", "simple", "--name", "main", "--dir", str(p / "outputs"), "--count", "3", "--seed", "7")
        self.assertEqual(es["count"], 3)
        self.assertIn("latest", es["roles"])
        self.assertIn("earliest", es["roles"])
        run_cli(self.home, "evalset", "--slug", "simple", "--name", "main", "--dir", str(p / "outputs"), "--count", "3", expect=2)
        run_json(self.home, "evalset", "--slug", "simple", "--name", "main", "--dir", str(p / "outputs"), "--count", "3", "--seed", "7", "--force")
        adir = self.home / "audits" / "simple"
        evalset = json.loads((adir / "evalsets" / "main.json").read_text(encoding="utf-8"))
        run_json(self.home, "checklist", "--slug", "simple")
        scoring = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(c["id"] for c in scoring["output"]["criteria"]), sorted(c["id"] for c in acc["criteria_list"]))

        crit_ids = [c["id"] for c in acc["criteria_list"]]
        results = []
        for s in evalset["samples"]:
            for cid in crit_ids:
                if cid == "performance":
                    verdict = {"earliest": "partial", "latest": "partial"}.get(s["role"], "pass")
                else:
                    verdict = "pass"
                results.append({"sample": s["rel"], "criterion": cid, "verdict": verdict, "evidence": ["E-301"], "note": "fixture"})
        rpath = self.tmp / "results.json"
        rpath.write_text(json.dumps({"results": results}, ensure_ascii=False), encoding="utf-8")
        ev = run_json(self.home, "evaluate", "--slug", "simple", "--evalset", "main", "--results", str(rpath), "--apply")
        self.assertEqual(ev["stale_samples"], [])
        self.assertEqual(ev["sample_coverage"], 1.0)
        for cid in crit_ids:
            self.assertEqual(ev["criteria"][cid]["suggested_level"], 2 if cid == "performance" else 3)
        self.assertEqual(len(ev["applied"]), 6)
        s2 = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        crit_map = {c["id"]: c for c in s2["output"]["criteria"]}
        self.assertEqual(crit_map["functional_correctness"]["level"], 3)
        self.assertEqual(crit_map["performance"]["level"], 2)
        self.assertIn("E-301", crit_map["functional_correctness"]["evidence"])
        self.assertEqual(s2["output"]["sample_coverage"], 1.0)
        # 结果引用的证据必须真实存在（v1.12 起 B 等级门槛只认 evaluate 原始证据）
        ev301 = {"id": "E-301", "claim": "逐样本对照冻结验收准则的实际交付物检查记录", "kind": "delivery_check",
                 "locator": "outputs/report1.txt:1", "excerpt": "核对通过", "tier": 2,
                 "status": "confirmed_present", "confidence": "high", "collector": "unit-test",
                 "created_at": "2026-12-23T10:00:00+08:00"}
        with (adir / "evidence.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev301, ensure_ascii=False) + "\n")
        scores = run_json(self.home, "score", "--slug", "simple")
        self.assertEqual(scores["scores"]["B"]["value"], 72.5)  # 90% 权重 L3 + 10% 权重 L2
        self.assertIsNone(scores["scores"]["A"]["value"])

        # 样本内容变化 → 判为过期并排除；覆盖不足 60% 时全通过准则降为 L2
        target = evalset["samples"][0]
        Path(target["path"]).write_text("被改动过的报告内容\n", encoding="utf-8")
        ev2 = run_json(self.home, "evaluate", "--slug", "simple", "--evalset", "main", "--results", str(rpath))
        self.assertEqual(ev2["stale_samples"], [target["rel"]])
        self.assertAlmostEqual(ev2["sample_coverage"], 0.6667, places=3)
        # 少查 1 份样本（3 份中只有 2 份新鲜通过）也不能拿到 L3
        self.assertEqual(ev2["criteria"]["functional_correctness"]["suggested_level"], 2)
        self.assertFalse(ev2["criteria"]["functional_correctness"]["full_coverage"])
        target2 = evalset["samples"][1]
        Path(target2["path"]).write_text("第二份被改动\n", encoding="utf-8")
        ev3 = run_json(self.home, "evaluate", "--slug", "simple", "--evalset", "main", "--results", str(rpath))
        self.assertEqual(len(ev3["stale_samples"]), 2)
        self.assertAlmostEqual(ev3["sample_coverage"], 0.3333, places=3)
        self.assertEqual(ev3["criteria"]["functional_correctness"]["suggested_level"], 2)

    def test_round_compare_trend_and_consistency(self):
        p = make_simple(self.tmp)
        run_json(self.home, "scan", "--target", str(p), "--slug", "simple")
        run_json(self.home, "flags", "--slug", "simple")
        run_json(self.home, "acceptance", "--slug", "simple")
        run_json(self.home, "checklist", "--slug", "simple")
        adir = self.home / "audits" / "simple"
        fill_scoring(adir, 3)
        evidence = {"id": "E-1", "claim": "存在实现与可重复检查结果", "kind": "test_run", "locator": "tidy.py:1",
                    "excerpt": "ok", "tier": 2, "status": "confirmed_present", "confidence": "high",
                    "supports": ["overengineering", "underengineering"],
                    "collector": "fixture", "created_at": "2026-12-18T10:00:00+08:00"}
        (adir / "evidence.jsonl").write_text(json.dumps(evidence, ensure_ascii=False) + "\n", encoding="utf-8")
        s1 = run_json(self.home, "score", "--slug", "simple")
        self.assertEqual(s1["scores"]["S"]["value"], 78.8)  # 轻量工具预设
        r1 = run_json(self.home, "round", "--slug", "simple", "--save", "--note", "首轮")
        self.assertEqual(r1["saved"]["round"], 1)
        self.assertEqual(r1["saved"]["scores"]["A"], 75.0)
        self.assertTrue(Path(r1["snapshot"]).exists())

        fill_scoring(adir, 4)
        run_json(self.home, "score", "--slug", "simple")
        r2 = run_json(self.home, "round", "--slug", "simple", "--save", "--note", "补齐证据后")
        self.assertEqual(r2["saved"]["round"], 2)
        # B 类等级只能由样本验收产生，上限 L3；A/C 到 L4 后 S=87.5
        self.assertEqual(r2["saved"]["scores"]["S"], 87.5)
        lst = run_json(self.home, "round", "--slug", "simple", "--list")
        self.assertEqual(lst["count"], 2)
        cmp12 = run_json(self.home, "round", "--slug", "simple", "--compare", "1", "2")
        self.assertTrue(cmp12["comparable"])
        self.assertEqual(cmp12["score_delta"]["A"], 25.0)
        self.assertEqual(cmp12["score_delta"]["S"], 8.7)
        self.assertEqual(cmp12["dimension_deltas"]["requirements"]["delta"], 25.0)

        # 验收口径变化 → 不可直接比较
        custom = self.tmp / "custom.json"
        custom.write_text(json.dumps([{"name": "新增转化率准则", "weight": 10}], ensure_ascii=False), encoding="utf-8")
        run_json(self.home, "acceptance", "--slug", "simple", "--criteria", str(custom), "--force", "--note", "口径调整")
        from _eval_fixture import bind_manual_b
        bind_manual_b(adir)
        run_json(self.home, "score", "--slug", "simple")
        r3 = run_json(self.home, "round", "--slug", "simple", "--save", "--note", "口径调整后")
        self.assertEqual(r3["saved"]["round"], 3)
        cmp23 = run_json(self.home, "round", "--slug", "simple", "--compare", "2", "3")
        self.assertFalse(cmp23["comparable"])
        self.assertEqual(cmp23["reasons"][0]["field"], "acceptance_hash")
        trend = run_json(self.home, "round", "--slug", "simple", "--trend")
        self.assertEqual(trend["count"], 3)
        self.assertEqual(trend["trend"][1]["delta_from_previous"]["A"], 25.0)

        # 评分一致性：轻微漂移（1 级且分数差小）可接受；大幅漂移报不一致
        base = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        fa, fb, fc = self.tmp / "a.json", self.tmp / "b.json", self.tmp / "c.json"
        fa.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
        import copy
        b = copy.deepcopy(base)
        for it in b["dimensions"]["requirements"]["items"]:
            if it["id"] == "req-scope":
                it["level"] = 3  # 相对基准 L4 仅漂移 1 级
        fb.write_text(json.dumps(b, ensure_ascii=False), encoding="utf-8")
        ok = run_json(self.home, "consistency", "--files", str(fa), str(fb), "--max-score-range", "10", "--max-level-drift", "1")
        self.assertTrue(ok["consistent"])
        c = copy.deepcopy(base)
        for it in c["dimensions"]["testing_evals"]["items"]:
            it["level"] = 0
        fc.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
        proc = run_cli(self.home, "consistency", "--files", str(fa), str(fc), expect=1)
        bad = json.loads(proc.stdout)
        self.assertFalse(bad["consistent"])
        types = {i["type"] for i in bad["issues"]}
        self.assertIn("score_range", types)
        self.assertIn("level_drift", types)


    def test_evaluate_partial_coverage_cannot_reach_l3(self):
        p = make_simple(self.tmp)
        run_json(self.home, "scan", "--target", str(p), "--slug", "simple")
        run_json(self.home, "flags", "--slug", "simple")
        acc = run_json(self.home, "acceptance", "--slug", "simple")
        run_json(self.home, "evalset", "--slug", "simple", "--name", "all", "--dir", str(p / "outputs"), "--count", "5", "--seed", "11")
        run_json(self.home, "checklist", "--slug", "simple")
        adir = self.home / "audits" / "simple"
        evalset = json.loads((adir / "evalsets" / "all.json").read_text(encoding="utf-8"))
        self.assertEqual(len(evalset["samples"]), 5)
        crit_ids = [c["id"] for c in acc["criteria_list"]]

        def make_results(sample_indices, verdict="pass"):
            rows = []
            for idx in sample_indices:
                s = evalset["samples"][idx]
                for cid in crit_ids:
                    if verdict == "mixed":
                        v = "unknown" if idx >= 3 else "pass"
                    else:
                        v = verdict
                    rows.append({"sample": s["rel"], "criterion": cid, "verdict": v, "evidence": ["E-301"]})
            return {"results": rows}

        # 5 份冻结样本只查 3 份，全部 pass：未查的 2 份记为 unknown，不能拿 L3（最高 L2）
        r3 = self.tmp / "r3.json"
        r3.write_text(json.dumps(make_results([0, 1, 2]), ensure_ascii=False), encoding="utf-8")
        ev = run_json(self.home, "evaluate", "--slug", "simple", "--evalset", "all", "--results", str(r3), "--apply")
        self.assertAlmostEqual(ev["sample_coverage"], 0.6, places=3)
        for cid in crit_ids:
            a = ev["criteria"][cid]
            self.assertEqual(a["counts"], {"pass": 3, "partial": 0, "fail": 0, "unknown": 2})
            self.assertEqual(a["suggested_level"], 2)
            self.assertFalse(a["full_coverage"])

        # 5 份全部 pass 才给 L3
        r5 = self.tmp / "r5.json"
        r5.write_text(json.dumps(make_results([0, 1, 2, 3, 4]), ensure_ascii=False), encoding="utf-8")
        ev2 = run_json(self.home, "evaluate", "--slug", "simple", "--evalset", "all", "--results", str(r5), "--apply")
        self.assertEqual(ev2["sample_coverage"], 1.0)
        for cid in crit_ids:
            self.assertEqual(ev2["criteria"][cid]["suggested_level"], 3)
            self.assertTrue(ev2["criteria"][cid]["full_coverage"])

        # 显式 unknown 与缺失同样不能拿 L3
        rm = self.tmp / "rmix.json"
        rm.write_text(json.dumps(make_results([0, 1, 2, 3, 4], verdict="mixed"), ensure_ascii=False), encoding="utf-8")
        evm = run_json(self.home, "evaluate", "--slug", "simple", "--evalset", "all", "--results", str(rm))
        self.assertEqual(evm["criteria"][crit_ids[0]]["suggested_level"], 2)
        self.assertFalse(evm["criteria"][crit_ids[0]]["full_coverage"])

        # 重复的（样本，准则）结果直接拒绝
        doc5 = make_results([0, 1, 2, 3, 4])
        doc5["results"].append(dict(doc5["results"][0]))
        rdup = self.tmp / "rdup.json"
        rdup.write_text(json.dumps(doc5, ensure_ascii=False), encoding="utf-8")
        proc = run_cli(self.home, "evaluate", "--slug", "simple", "--evalset", "all", "--results", str(rdup), expect=2)
        self.assertIn("重复", proc.stderr)


class V3Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def _basic_audit(self, target: Path, slug: str = "simple"):
        run_json(self.home, "scan", "--target", str(target), "--slug", slug)
        run_json(self.home, "flags", "--slug", slug)
        run_json(self.home, "baseline", "--slug", slug, "--target", str(target))
        return self.home / "audits" / slug

    def test_authorize_plan_and_apply_check(self):
        p = make_simple(self.tmp)
        adir = self._basic_audit(p)
        auth = self.tmp / "auth.json"
        auth.write_text(json.dumps({"scope": "修复整理脚本未记录运行日志的问题", "allowed_paths": ["tidy.py"],
                                    "acceptance": ["整理脚本运行后输出可见日志"], "authorized_by": "Jin", "note": "测试授权"}, ensure_ascii=False), encoding="utf-8")
        a = run_json(self.home, "authorize", "--slug", "simple", "--entry", str(auth))
        self.assertTrue(a["authorization_id"].startswith("auth-"))
        self.assertEqual(a["allowed_paths"], ["tidy.py"])
        # 非法授权路径
        bad_auth = self.tmp / "bad_auth.json"
        bad_auth.write_text(json.dumps({"scope": "x", "allowed_paths": ["../outside.py"], "acceptance": ["a"], "authorized_by": "Jin"}), encoding="utf-8")
        proc = run_cli(self.home, "authorize", "--slug", "simple", "--entry", str(bad_auth), expect=2)
        self.assertIn("相对路径", proc.stderr)

        bad_plan = self.tmp / "bad_plan.json"
        bad_plan.write_text(json.dumps({"tasks": [{"id": "T1", "priority": "P1", "title": "改 README", "files": ["README.md"]}]}, ensure_ascii=False), encoding="utf-8")
        proc = run_cli(self.home, "plan", "--slug", "simple", "--entry", str(bad_plan), expect=2)
        self.assertIn("README.md", proc.stderr)
        good_plan = self.tmp / "plan.json"
        good_plan.write_text(json.dumps({"tasks": [{"id": "T1", "priority": "P1", "title": "补充日志", "files": ["tidy.py"],
                                                    "verification": {"tests": ["unit"], "replay": [], "regression": []},
                                                    "acceptance": ["日志可查"], "rollback": "git 或备份恢复"}]}, ensure_ascii=False), encoding="utf-8")
        pl = run_json(self.home, "plan", "--slug", "simple", "--entry", str(good_plan))
        self.assertEqual(pl["tasks"], 1)
        self.assertEqual(pl["counts_by_priority"]["P1"], 1)
        self.assertEqual(pl["authorization_id"], a["authorization_id"])

        ac = run_json(self.home, "apply-check", "--slug", "simple")
        self.assertTrue(ac["within_scope"])
        self.assertEqual(ac["counts"], {"added": 0, "modified": 0, "removed": 0})
        tidy = p / "tidy.py"
        tidy.write_text(tidy.read_text(encoding="utf-8") + "\n# implement change\n", encoding="utf-8")
        ac2 = run_json(self.home, "apply-check", "--slug", "simple")
        self.assertTrue(ac2["within_scope"])
        self.assertEqual(ac2["modified"], ["tidy.py"])
        (p / "README.md").write_text("# 被越权修改\n", encoding="utf-8")
        proc = run_cli(self.home, "apply-check", "--slug", "simple", expect=1)
        ac3 = json.loads(proc.stdout)
        self.assertFalse(ac3["within_scope"])
        self.assertEqual(ac3["violations"], ["README.md"])

        # 没有授权的项目必须拒绝
        p2 = make_simple(self.tmp, "noauth")
        self._basic_audit(p2, "noauth")
        proc = run_cli(self.home, "apply-check", "--slug", "noauth", expect=2)
        self.assertIn("授权", proc.stderr)

    def test_backup_and_rollback(self):
        p = make_simple(self.tmp)
        adir = self._basic_audit(p)
        b = run_json(self.home, "backup", "--slug", "simple", "--tag", "before-implement")
        self.assertGreaterEqual(b["files_total"], 8)
        run_cli(self.home, "backup", "--slug", "simple", "--tag", "before-implement", expect=2)

        tidy_original = (p / "tidy.py").read_text(encoding="utf-8")
        (p / "tidy.py").write_text("# changed\n", encoding="utf-8")
        write(p / "added_file.py", "x = 1\n")
        (p / "outputs" / "report3.txt").unlink()
        # 没有有效授权时，默认禁止破坏性回滚
        proc = run_cli(self.home, "rollback", "--slug", "simple", "--tag", "before-implement", "--confirm", expect=2)
        self.assertIn("没有有效授权", proc.stderr)
        self.assertIn("# changed", (p / "tidy.py").read_text(encoding="utf-8"))
        # 显式授权整个快照恢复后才能恢复全部变更
        dry = run_json(self.home, "rollback", "--slug", "simple", "--tag", "before-implement",
                       "--authorize-full-restore", "--authorized-by", "Jin")
        self.assertTrue(dry["dry_run"])
        self.assertIn("tidy.py", dry["restored"])
        self.assertIn("outputs/report3.txt", dry["restored"])
        self.assertEqual(dry["deleted"], ["added_file.py"])
        self.assertTrue((p / "added_file.py").exists())  # dry-run 不改动
        self.assertIn("# changed", (p / "tidy.py").read_text(encoding="utf-8"))
        res = run_json(self.home, "rollback", "--slug", "simple", "--tag", "before-implement",
                       "--confirm", "--authorize-full-restore", "--authorized-by", "Jin")
        self.assertFalse(res["dry_run"])
        self.assertTrue(res["digest_matches"])
        self.assertEqual(res["restored_count"], 2)
        self.assertEqual(res["deleted_count"], 1)
        self.assertEqual((p / "tidy.py").read_text(encoding="utf-8"), tidy_original)
        self.assertFalse((p / "added_file.py").exists())
        self.assertTrue((p / "outputs" / "report3.txt").exists())

        # 有授权范围时：范围外新增文件不被回滚删除
        run_json(self.home, "backup", "--slug", "simple", "--tag", "point2")
        (p / "tidy.py").write_text("# changed again\n", encoding="utf-8")
        write(p / "added_inside.py", "y = 1\n")
        write(p / "outside_note.md", "keep me\n")
        auth = self.tmp / "auth.json"
        auth.write_text(json.dumps({"scope": "x", "allowed_paths": ["tidy.py", "added_inside.py"], "acceptance": ["a"], "authorized_by": "Jin"}, ensure_ascii=False), encoding="utf-8")
        run_json(self.home, "authorize", "--slug", "simple", "--entry", str(auth))
        res2 = run_json(self.home, "rollback", "--slug", "simple", "--tag", "point2", "--confirm")
        self.assertEqual(res2["deleted"], ["added_inside.py"])
        self.assertEqual(res2["kept_outside_scope"], ["outside_note.md"])
        self.assertTrue((p / "outside_note.md").exists())
        self.assertFalse((p / "added_inside.py").exists())
        self.assertFalse(res2["digest_matches"])

    def test_backup_excludes_sensitive_and_rollback_checks_target(self):
        p = make_simple(self.tmp)
        write(p / ".env", "SECRET=supersecret123\n")
        write(p / "certs" / "server.key", "-----BEGIN PRIVATE KEY-----\nabc\n")
        adir = self._basic_audit(p)
        b = run_json(self.home, "backup", "--slug", "simple", "--tag", "before")
        self.assertIn(".env", b["excluded_sensitive"])
        self.assertIn("certs/server.key", b["excluded_sensitive"])
        self.assertFalse(b["includes_sensitive"])
        backup_root = adir / "backups" / "before"
        self.assertFalse((backup_root / "files" / ".env").exists())
        self.assertFalse((backup_root / "files" / "certs" / "server.key").exists())
        manifest = json.loads((backup_root / "manifest.json").read_text(encoding="utf-8"))
        self.assertNotIn(".env", manifest["files"])
        self.assertIn(".env", manifest["excluded_sensitive"])

        # 目标路径不一致必须拒绝回滚
        other = self.tmp / "other_target"
        write(other / "other.txt", "other\n")
        proc = run_cli(self.home, "rollback", "--slug", "simple", "--tag", "before", "--target", str(other), expect=2)
        self.assertIn("不一致", proc.stderr)

        # 回滚：恢复被改文件、删除新增普通文件，但绝不删除被备份排除的敏感文件
        (p / "tidy.py").write_text("# changed\n", encoding="utf-8")
        write(p / "added.py", "a = 1\n")
        res = run_json(self.home, "rollback", "--slug", "simple", "--tag", "before", "--confirm",
                       "--authorize-full-restore", "--authorized-by", "Jin")
        self.assertTrue(res["target_matches"])
        self.assertIn("tidy.py", res["restored"])
        self.assertEqual(res["deleted"], ["added.py"])
        self.assertIn(".env", res["kept_sensitive_excluded"])
        self.assertIn("certs/server.key", res["kept_sensitive_excluded"])
        self.assertTrue((p / ".env").exists())
        self.assertTrue((p / "certs" / "server.key").exists())
        self.assertTrue(res["digest_matches"])

        # 显式 --include-sensitive 才把敏感文件复制进备份
        b2 = run_json(self.home, "backup", "--slug", "simple", "--tag", "withsensitive", "--include-sensitive")
        self.assertTrue(b2["includes_sensitive"])
        self.assertEqual(b2["excluded_sensitive"], [])
        self.assertTrue((adir / "backups" / "withsensitive" / "files" / ".env").exists())

        # 备份文件被篡改时拒绝恢复
        (p / "tidy.py").write_text("# changed again\n", encoding="utf-8")
        (adir / "backups" / "withsensitive" / "files" / "tidy.py").write_text("# tampered\n", encoding="utf-8")
        proc = run_cli(self.home, "rollback", "--slug", "simple", "--tag", "withsensitive", "--confirm",
                       "--authorize-full-restore", "--authorized-by", "Jin", expect=2)
        self.assertIn("校验失败", proc.stderr)

    def test_verify_before_after_and_regression(self):
        p = self.tmp / "vproj"
        good_calc = "def profit(price, cost, fee):\n    return price - cost - fee\n"
        bad_calc = "def profit(price, cost, fee):\n    return price - cost\n"
        write(p / "calc.py", good_calc)
        write(p / "tests" / "test_calc.py", "import unittest\nfrom calc import profit\n\nclass T(unittest.TestCase):\n    def test_profit(self):\n        self.assertEqual(profit(10, 3, 2), 5)\n\nif __name__ == '__main__':\n    unittest.main()\n")
        write(p / "checks" / "replay.py", "print('replay ok')\n")
        write(p / "README.md", "# calc\n")
        adir = self._basic_audit(p, "vproj")
        steps = {"steps": [
            {"name": "unit", "kind": "test", "cmd": [sys.executable, "-m", "unittest", "discover", "-s", "tests"], "expect_exit": 0},
            {"name": "replay", "kind": "replay", "cmd": [sys.executable, "checks/replay.py"]},
            {"name": "selective_calc", "kind": "regression", "cmd": [sys.executable, "-c", "import sys; sys.exit(0)"], "when_changed": ["calc.py"]},
            {"name": "selective_other", "kind": "regression", "cmd": [sys.executable, "-c", "import pathlib; pathlib.Path('marker.txt').write_text('ran')"], "when_changed": ["other.py"]},
        ]}
        steps_path = self.tmp / "steps.json"
        steps_path.write_text(json.dumps(steps, ensure_ascii=False), encoding="utf-8")

        write(p / "calc.py", bad_calc)
        run_json(self.home, "diff", "--slug", "vproj")
        before = json.loads(run_cli(self.home, "verify", "--slug", "vproj", "--steps", str(steps_path), "--label", "before", "--approve-commands", "--approved-by", "test-user", "--model-channel", "unit-test", expect=1).stdout)
        self.assertFalse(before["run"]["passed"])
        self.assertFalse(before["exit_ok"])
        st = {s["name"]: s for s in before["run"]["steps"]}
        self.assertEqual(st["unit"]["status"], "failed")
        self.assertEqual(st["replay"]["status"], "passed")
        self.assertEqual(st["selective_calc"]["status"], "passed")
        self.assertEqual(st["selective_other"]["status"], "skipped_unaffected")
        self.assertFalse((p / "marker.txt").exists())
        self.assertIsNone(before["comparison"])
        self.assertIsNone(before["verified"])

        write(p / "calc.py", good_calc)
        after = run_json(self.home, "verify", "--slug", "vproj", "--steps", str(steps_path), "--label", "after", "--approve-commands", "--approved-by", "test-user")
        self.assertTrue(after["run"]["passed"])
        self.assertTrue(after["compared_to"].endswith("latest-before.json"))
        comp = after["comparison"]
        self.assertEqual(comp["fixed"], ["unit"])
        self.assertEqual(comp["regressions"], [])
        self.assertFalse(comp["regression"])
        self.assertTrue(after["verified"])
        self.assertTrue(after["exit_ok"])

        # 回归检测：以刚通过的 after 为基准，再次引入 bug
        after_latest = str(adir / "verification" / "latest-after.json")
        write(p / "calc.py", bad_calc)
        bad = json.loads(run_cli(self.home, "verify", "--slug", "vproj", "--steps", str(steps_path), "--label", "regressed", "--compare", after_latest, "--approve-commands", "--approved-by", "test-user", expect=1).stdout)
        self.assertFalse(bad["run"]["passed"])
        self.assertIn("unit", bad["comparison"]["regressions"])
        self.assertTrue(bad["comparison"]["regression"])
        self.assertFalse(bad["verified"])
        self.assertFalse(bad["exit_ok"])
        self.assertIn("存在回归", bad["failure_reason"])


class V4Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def test_teaching_log_and_status(self):
        e1 = self.tmp / "teach1.json"
        e1.write_text(json.dumps({"terms": [{"term": "Checkpoint", "depth": "deep", "note": "首次讲解"},
                                            {"term": "Idempotency", "depth": "brief"}],
                                  "weak_points": ["幂等性理解不牢"]}, ensure_ascii=False), encoding="utf-8")
        out1 = run_json(self.home, "teaching", "--slug", "simple", "--entry", str(e1))
        self.assertTrue(out1["logged"])
        self.assertEqual(out1["terms"], 2)
        self.assertEqual(out1["unknown_terms"], [])
        self.assertTrue((self.home / "learning" / "learning-log.md").exists())
        self.assertIn("Checkpoint", (self.home / "learning" / "learning-log.md").read_text(encoding="utf-8"))
        e2 = self.tmp / "teach2.json"
        e2.write_text(json.dumps({"terms": [{"term": "Checkpoint", "depth": "brief"}, {"term": "幂等性", "depth": "brief"}], "weak_points": []}, ensure_ascii=False), encoding="utf-8")
        run_json(self.home, "teaching", "--slug", "simple", "--entry", str(e2))
        status = run_json(self.home, "teaching", "--slug", "simple", "--status")
        self.assertEqual(status["entries"], 2)
        terms = {t["term"]: t for t in status["terms"]}
        self.assertEqual(terms["Checkpoint"]["encounters"], 2)
        self.assertEqual(terms["Checkpoint"]["deep"], 1)
        self.assertEqual(terms["Checkpoint"]["suggested_depth"], "brief")
        self.assertEqual(terms["Idempotency"]["encounters"], 2)
        self.assertEqual(terms["Idempotency"]["weak_count"], 1)
        self.assertEqual(terms["Idempotency"]["suggested_depth"], "deep")
        self.assertEqual(status["weak_points"][0]["text"], "幂等性理解不牢")
        self.assertEqual(status["weak_points"][0]["count"], 1)

    def test_library_add_match_and_secret_rejection(self):
        c = make_content(self.tmp)
        run_json(self.home, "scan", "--target", str(c), "--slug", "content")
        run_json(self.home, "flags", "--slug", "content")
        s = make_simple(self.tmp)
        run_json(self.home, "scan", "--target", str(s), "--slug", "simple")
        run_json(self.home, "flags", "--slug", "simple")

        l1 = self.tmp / "lesson1.json"
        l1.write_text(json.dumps({"category": "security", "title": "发布前必须有合规词表检查", "symptom": "自动发布内容可能含违规词",
                                  "recommendation": "发布前运行确定性合规词表校验", "verification": "固定样本合规检查通过",
                                  "applicable_flags": ["has_llm"], "status": "candidate"}, ensure_ascii=False), encoding="utf-8")
        a1 = run_json(self.home, "library", "--add", "--entry", str(l1))
        self.assertEqual(a1["added"], "L001")
        run_cli(self.home, "library", "--add", "--entry", str(l1), expect=2)
        bad = self.tmp / "lesson_bad.json"
        bad.write_text(json.dumps({"category": "security", "title": "带密钥的经验", "symptom": "x",
                                   "recommendation": "api_key = \"sk-abcdefghijklmnopqrstuvwx123456\"", "verification": "x"}, ensure_ascii=False), encoding="utf-8")
        proc = run_cli(self.home, "library", "--add", "--entry", str(bad), expect=2)
        self.assertIn("密钥", proc.stderr)
        l2 = self.tmp / "lesson2.json"
        l2.write_text(json.dumps({"category": "overengineering", "title": "简单脚本无需引入数据库", "symptom": "无并发却想迁数据库",
                                  "recommendation": "维持文件型实现", "verification": "运行稳定且有输出验收",
                                  "applicable_types": ["general-software"]}, ensure_ascii=False), encoding="utf-8")
        a2 = run_json(self.home, "library", "--add", "--entry", str(l2))
        self.assertEqual(a2["added"], "L002")
        m1 = run_json(self.home, "library", "--match", "--slug", "content")
        self.assertEqual(m1["count"], 1)
        self.assertEqual(m1["matches"][0]["id"], "L001")
        m2 = run_json(self.home, "library", "--match", "--slug", "simple")
        self.assertEqual(m2["count"], 1)
        self.assertEqual(m2["matches"][0]["id"], "L002")
        got = run_json(self.home, "library", "--get", "L001")
        self.assertEqual(got["title"], "发布前必须有合规词表检查")
        lst = run_json(self.home, "library", "--list")
        self.assertEqual(lst["count"], 2)

    def test_incremental_invalidation_and_rescore(self):
        p = self.tmp / "incproj"
        write(p / "pkg" / "__init__.py", "")
        write(p / "pkg" / "util.py", "def f():\n    return 1\n")
        write(p / "pkg" / "core.py", "from .util import f\n\ndef g():\n    return f() + 1\n")
        write(p / "pkg" / "app.py", "from .core import g\n\ndef h():\n    return g()\n")
        write(p / "tests" / "test_app.py", "from pkg.app import h\n\ndef test_h():\n    assert h() == 2\n")
        write(p / "unrelated.py", "def u():\n    return 2\n")
        write(p / "outputs" / "report.txt", "done\n")
        run_json(self.home, "scan", "--target", str(p), "--slug", "inc")
        run_json(self.home, "flags", "--slug", "inc")
        run_json(self.home, "acceptance", "--slug", "inc")
        run_json(self.home, "baseline", "--slug", "inc", "--target", str(p))
        run_json(self.home, "graph", "--slug", "inc")
        run_json(self.home, "checklist", "--slug", "inc")
        adir = self.home / "audits" / "inc"
        scoring = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        total_items = 0
        for did, dim in scoring["dimensions"].items():
            for it in dim["items"]:
                ev = ["E-CORE"] if it["id"] in {"arch-entry", "arch-boundaries"} else ["E-UNREL"]
                it.update({"state": "scored", "level": 3, "evidence": ev})
                total_items += 1
        for c in scoring["output"]["criteria"]:
            c.update({"state": "scored", "level": 3, "evidence": ["E-UNREL"]})
        (adir / "scoring.json").write_text(json.dumps(scoring, ensure_ascii=False, indent=2), encoding="utf-8")
        evs = [
            {"id": "E-CORE", "claim": "pkg/core.py 有单元测试覆盖", "kind": "test_run", "locator": "pkg/core.py:1", "excerpt": "ok", "tier": 2, "status": "confirmed_present", "confidence": "high", "collector": "fixture", "created_at": "2026-12-18T10:00:00+08:00"},
            {"id": "E-UNREL", "claim": "unrelated.py 有静态证据", "kind": "code", "locator": "unrelated.py:1", "excerpt": "ok", "tier": 2, "status": "confirmed_present", "confidence": "high", "collector": "fixture", "created_at": "2026-12-18T10:00:00+08:00"},
        ]
        (adir / "evidence.jsonl").write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in evs) + "\n", encoding="utf-8")
        from _eval_fixture import bind_manual_b
        bind_manual_b(adir, scoring)
        s_first = run_json(self.home, "score", "--slug", "inc")
        self.assertEqual(s_first["scores"]["A"]["value"], 75.0)
        cov_before = s_first["scores"]["A"]["coverage"]

        write(p / "pkg" / "util.py", "def f():\n    return 2\n")  # 只改下游上游 util.py
        plan = run_json(self.home, "incremental", "--slug", "inc")
        self.assertTrue(plan["graph_used"])
        self.assertEqual(plan["changed"]["modified"], ["pkg/util.py"])
        for f in ("pkg/util.py", "pkg/core.py", "pkg/app.py", "tests/test_app.py"):
            self.assertIn(f, plan["affected_files"])
        self.assertNotIn("unrelated.py", plan["affected_files"])
        self.assertEqual(plan["stale_evidence"], ["E-CORE"])
        self.assertIn("dimension:architecture/arch-entry", plan["stale_items"])
        self.assertIn("dimension:architecture/arch-boundaries", plan["stale_items"])
        self.assertEqual(plan["cached_items_count"], total_items + 6 - 2)
        self.assertEqual(plan["invalidated"], [])
        # 未加 --invalidate 时 scoring.json 不变
        sc_now = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        arch = {it["id"]: it for it in sc_now["dimensions"]["architecture"]["items"]}
        self.assertEqual(arch["arch-entry"]["state"], "scored")
        # --invalidate：过期项回到未检查，不算 0 分；重算后覆盖率下降
        inv = run_json(self.home, "incremental", "--slug", "inc", "--invalidate")
        self.assertEqual(len(inv["invalidated"]), 2)
        sc_after = json.loads((adir / "scoring.json").read_text(encoding="utf-8"))
        arch2 = {it["id"]: it for it in sc_after["dimensions"]["architecture"]["items"]}
        self.assertEqual(arch2["arch-entry"]["state"], "not_checked")
        self.assertIsNone(arch2["arch-entry"]["level"])
        self.assertEqual(arch2["arch-entry"]["stale_evidence"], ["E-CORE"])
        self.assertEqual(arch2["arch-entry"]["evidence"], [])
        self.assertEqual(arch2["arch-doc-reality"]["state"], "scored")
        s_after = run_json(self.home, "score", "--slug", "inc")
        self.assertEqual(s_after["scores"]["A"]["value"], 75.0)
        self.assertLess(s_after["scores"]["A"]["coverage"], cov_before)
        self.assertEqual(s_after["scores"]["B"]["value"], 75.0)

    def test_ledger_summary(self):
        e1 = self.tmp / "l1.json"
        e1.write_text(json.dumps({"mode": "AUDIT", "input_tokens": 1000, "output_tokens": 200, "model_calls": 2,
                                  "findings_confirmed": 2, "input_token_accuracy": "measured", "wall_time_sec": 30}), encoding="utf-8")
        e2 = self.tmp / "l2.json"
        e2.write_text(json.dumps({"mode": "AUDIT", "input_tokens": 500, "output_tokens": 100, "model_calls": 1,
                                  "findings_confirmed": 1, "input_token_accuracy": "estimated", "wall_time_sec": 10}), encoding="utf-8")
        run_json(self.home, "ledger", "--slug", "simple", "--entry", str(e1))
        run_json(self.home, "ledger", "--slug", "simple", "--entry", str(e2))
        summ = run_json(self.home, "ledger", "--slug", "simple", "--summary")
        self.assertEqual(summ["runs"], 2)
        self.assertEqual(summ["by_mode"], {"AUDIT": 2})
        self.assertEqual(summ["totals"]["input_tokens"], 1500)
        self.assertEqual(summ["totals"]["output_tokens"], 300)
        self.assertEqual(summ["total_tokens_known"], 1800)
        self.assertEqual(summ["tokens_per_confirmed_finding"], 600.0)
        self.assertEqual(summ["accuracy_counts"]["input_token_accuracy"], {"measured": 1, "estimated": 1, "unknown": 0})
        self.assertEqual(summ["avg_wall_time_sec"], 20.0)
        proc = run_cli(self.home, "ledger", "--slug", "simple", expect=2)
        self.assertIn("--entry", proc.stderr)


if __name__ == "__main__":
    unittest.main()
