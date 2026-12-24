#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.15.1 冻结哈希/样本哈希内容复算与 scores.json 边界覆盖绑定回归（含真实子进程 CLI 拒绝断言）。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME / "tools"))
sys.path.insert(0, str(HOME / "tests"))

from _cli_runner import run_cli_fast  # noqa: E402


def _build_project(tmp: Path, cover_all: bool, declare_boundaries: bool = True) -> dict:
    home = tmp / "home"
    (home / "rubric").mkdir(parents=True, exist_ok=True)
    for name in ("rubric.v1.json", "acceptance.v1.json"):
        shutil.copy(HOME / "rubric" / name, home / "rubric" / name)
    (home / "learning").mkdir(exist_ok=True)
    shutil.copy(HOME / "learning" / "glossary.jsonl", home / "learning" / "glossary.jsonl")
    proj = tmp / "app"
    (proj / "outputs").mkdir(parents=True, exist_ok=True)
    (proj / "README.md").write_text("# demo\n", encoding="utf-8")
    (proj / "tidy.py").write_text("def run(x):\n    return x\n", encoding="utf-8")
    (proj / "outputs" / "main.md").write_text("normal\n", encoding="utf-8")
    (proj / "outputs" / "empty.md").write_text("empty result\n", encoding="utf-8")
    (proj / "outputs" / "max.md").write_text("max result\n", encoding="utf-8")

    def cli(*args, check=True):
        p = run_cli_fast(home, *args, expect=None)
        if check and p.returncode != 0:
            raise RuntimeError(f"{args} failed: {p.stderr}")
        return p

    def j(*args):
        return json.loads(cli(*args).stdout)

    cli("scan", "--target", str(proj), "--slug", "app")
    cli("flags", "--slug", "app")
    if declare_boundaries:
        cli("acceptance", "--slug", "app", "--boundaries", "empty_input", "max_size")
    else:
        cli("acceptance", "--slug", "app")
    cli("checklist", "--slug", "app", "--force")
    cli("deepchecks", "--slug", "app", "--target", str(proj))
    if declare_boundaries:
        es_args = ["evalset", "--slug", "app", "--name", "main", "--files", "outputs/main.md",
                   "--dir", str(proj), "--boundary", f"empty_input={proj / 'outputs' / 'empty.md'}"]
        if cover_all:
            es_args += ["--boundary", f"max_size={proj / 'outputs' / 'max.md'}"]
    else:
        es_args = ["evalset", "--slug", "app", "--name", "main", "--files", "outputs/main.md", "--dir", str(proj)]
    cli(*es_args)
    adir = home / "audits" / "app"
    acc = json.loads((adir / "acceptance.json").read_text(encoding="utf-8"))
    es_p = adir / "evalsets" / "main.json"
    es = json.loads(es_p.read_text(encoding="utf-8"))
    res = [{"sample": s["rel"], "criterion": c["id"], "verdict": "pass", "evidence": ["E-001"], "note": "r"}
           for s in es["samples"] for c in acc["criteria"]]
    rp = tmp / "results.json"
    rp.write_text(json.dumps({"results": res}, ensure_ascii=False), encoding="utf-8")
    cli("evaluate", "--slug", "app", "--evalset", "main", "--results", str(rp), "--apply")

    sc_p = adir / "scoring.json"
    sc = json.loads(sc_p.read_text(encoding="utf-8"))
    evs = [{"id": "E-001", "claim": "评测结果证据", "kind": "test_run", "locator": "tidy.py:1", "excerpt": "1 passed",
            "tier": 2, "status": "confirmed_present", "confidence": "high", "collector": "tool:pytest",
            "created_at": "2026-12-24T18:30:00+08:00"}]
    for i, dim in enumerate(sc["dimensions"].values()):
        for j2, it in enumerate(dim["items"]):
            eid = f"E-{i:02d}-{j2:02d}"
            it.update({"state": "scored", "level": 3, "evidence": [eid]})
            evs.append({"id": eid, "claim": "维度项测试证据", "kind": "test_run", "locator": "tidy.py:1", "excerpt": "1 passed",
                        "tier": 2, "status": "confirmed_present", "confidence": "high", "collector": "tool:pytest",
                        "created_at": "2026-12-24T18:30:00+08:00"})
    sc["proportionality"] = {"review": {"overengineering_checked": True, "underengineering_checked": True,
                                        "five_questions_completed": True, "evidence": ["E-P"]}, "oe": [], "ug": []}
    evs.append({"id": "E-P", "claim": "C 审查证据", "kind": "test_run", "locator": "tidy.py:1", "excerpt": "1 passed",
                "tier": 2, "status": "confirmed_present", "confidence": "high",
                "supports": ["overengineering", "underengineering"], "collector": "tool:pytest",
                "created_at": "2026-12-24T18:30:00+08:00"})
    (adir / "evidence.jsonl").write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in evs) + "\n", encoding="utf-8")
    sc_p.write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
    scores = j("score", "--slug", "app")
    s = scores["scores"]
    tpl = (HOME / "templates" / "report.md").read_text(encoding="utf-8")
    repl = {"{{PROJECT_NAME}}": "app", "{{DATE}}": "2026-12-24", "{{MODE}}": "AUDIT", "{{SLUG}}": "app",
            "{{RUBRIC_VERSION}}": scores.get("rubric_version") or "1.2", "{{MODEL_CHANNEL}}": "test-fixture",
            "{{A}}": f"{s['A']['value']:.1f}", "{{B}}": f"{s['B']['value']:.1f}", "{{C}}": f"{s['C']['value']:.1f}", "{{S}}": f"{s['S']['value']:.1f}",
            "{{A_COVERAGE}}": "100%", "{{B_COVERAGE}}": "100%", "{{A_CONFIDENCE}}": "high", "{{B_CONFIDENCE}}": "high",
            "{{PRESET}}": "default", "{{ALERTS}}": "无", "{{TOP_RECOMMENDATIONS}}": "保持现状", "{{UNVERIFIED_SUMMARY}}": "无"}
    for k, v in repl.items():
        tpl = tpl.replace(k, v)
    tpl = re.sub(r"\{\{[A-Z_]+\}\}", "—", tpl)
    (adir / "report.md").write_text(tpl, encoding="utf-8")

    def run_cli_proc(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(HOME / "tools" / "auditkit.py"), "--home", str(home), *args],
            cwd=str(HOME), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )

    return {"home": home, "adir": adir, "proj": proj, "rp": rp, "cli": cli, "j": j,
            "es_p": es_p, "sc_p": sc_p, "run": run_cli_proc}


class FreezeHashContentRecomputeTests(unittest.TestCase):
    def test_attack_a_frozen_hash_tamper_rejected_by_evaluate_score_validate_cli(self):
        with tempfile.TemporaryDirectory() as td:
            ctx = _build_project(Path(td), cover_all=True)
            v0 = ctx["run"]("validate", "--slug", "app")
            self.assertEqual(v0.returncode, 0, v0.stdout + v0.stderr)
            self.assertTrue(json.loads(v0.stdout)["valid"])

            acc_p = ctx["adir"] / "acceptance.json"
            orig_acc = acc_p.read_text(encoding="utf-8")
            acc = json.loads(orig_acc)

            # 篡改 1：删掉 max_size 边界要求，frozen_hash 原封不动
            acc["boundary_requirements"] = ["empty_input"]
            acc_p.write_text(json.dumps(acc, ensure_ascii=False, indent=2), encoding="utf-8")

            ve = ctx["run"]("evaluate", "--slug", "app", "--evalset", "main", "--results", str(ctx["rp"]), "--apply")
            self.assertNotEqual(ve.returncode, 0, "手改 acceptance.json 后 evaluate 必须拒绝")
            self.assertIn("frozen_hash", ve.stderr)

            vs = ctx["run"]("score", "--slug", "app")
            self.assertNotEqual(vs.returncode, 0, "手改 acceptance.json 后 score 必须拒绝")
            self.assertIn("frozen_hash", vs.stderr)

            vv = ctx["run"]("validate", "--slug", "app")
            self.assertEqual(vv.returncode, 1)
            vdoc = json.loads(vv.stdout)
            self.assertFalse(vdoc["valid"])
            self.assertTrue(any("frozen_hash" in e for e in vdoc["errors"]), vdoc["errors"])

            # 篡改 2：恢复后再改准则权重而保留 frozen_hash → 同样拒绝
            acc = json.loads(orig_acc)
            acc["criteria"][0]["weight"] = 99.0
            acc_p.write_text(json.dumps(acc, ensure_ascii=False, indent=2), encoding="utf-8")
            vv2 = ctx["run"]("validate", "--slug", "app")
            self.assertEqual(vv2.returncode, 1)
            self.assertTrue(any("frozen_hash" in e for e in json.loads(vv2.stdout)["errors"]))

            # 预览 evaluate（不加 --apply）也不能用被手改的基准算分
            vp = ctx["run"]("evaluate", "--slug", "app", "--evalset", "main", "--results", str(ctx["rp"]))
            self.assertNotEqual(vp.returncode, 0)
            self.assertIn("frozen_hash", vp.stderr)

    def test_legacy_v1_frozen_hash_formula_and_legacy_v1_samples_compat(self):
        from auditlib.core import _canonical_hash
        with tempfile.TemporaryDirectory() as td:
            # 未声明边界的项目：frozen_hash 必须与旧公式逐字节一致，v1 samples_hash 可正常走完全流程（仅 warning）
            ctx = _build_project(Path(td), cover_all=False, declare_boundaries=False)
            acc = json.loads((ctx["adir"] / "acceptance.json").read_text(encoding="utf-8"))
            legacy_core = {k: acc[k] for k in ("template", "template_name", "criteria", "level_anchors", "sampling")}
            self.assertEqual(acc["frozen_hash"], _canonical_hash(legacy_core), "未声明边界时 frozen_hash 不得偏离旧公式")

            # 把样本集转换为历史 v1 格式（无 samples_hash_version，v1 哈希）并重新评测 → 合法通过
            es = json.loads(ctx["es_p"].read_text(encoding="utf-8"))
            es["samples_hash"] = _canonical_hash([[s["rel"], s["sha256"]] for s in es["samples"]])
            es.pop("samples_hash_version", None)
            ctx["es_p"].write_text(json.dumps(es, ensure_ascii=False, indent=2), encoding="utf-8")

            pe = ctx["run"]("evaluate", "--slug", "app", "--evalset", "main", "--results", str(ctx["rp"]), "--apply")
            self.assertEqual(pe.returncode, 0, pe.stderr)
            ps = ctx["run"]("score", "--slug", "app")
            self.assertEqual(ps.returncode, 0, ps.stderr)
            pv = ctx["run"]("validate", "--slug", "app")
            vdoc = json.loads(pv.stdout)
            self.assertEqual(pv.returncode, 0, vdoc["errors"])
            self.assertTrue(vdoc["valid"])
            self.assertTrue(any("v1 旧样本哈希" in w for w in vdoc["warnings"]), vdoc["warnings"])


class SamplesHashAndBoundaryCoverageBindingTests(unittest.TestCase):
    def test_attack_b_boundaries_label_and_coverage_tamper_rejected_by_cli(self):
        from auditlib.boundary_eval import compute_boundary_coverage
        with tempfile.TemporaryDirectory() as td:
            ctx = _build_project(Path(td), cover_all=False)
            s0 = ctx["j"]("score", "--slug", "app")
            self.assertEqual(s0["completeness"]["status"], "incomplete")
            self.assertTrue(any("业务边界" in r for r in s0["completeness"]["reasons"]))

            # scores.json 已回写 boundary_coverage（可直接看到 missing=['max_size']）
            sf = json.loads((ctx["adir"] / "scores.json").read_text(encoding="utf-8"))
            self.assertEqual((sf.get("output") or {}).get("boundary_coverage", {}).get("missing"), ["max_size"])
            v0 = ctx["run"]("validate", "--slug", "app")
            self.assertEqual(v0.returncode, 0, v0.stdout)

            # Attack B：改 evalsets boundaries 标签 + 同步改 scoring/evaluation/scores 三处的 boundary_coverage，samples_hash 不动
            es = json.loads(ctx["es_p"].read_text(encoding="utf-8"))
            self.assertEqual(es.get("samples_hash_version"), 2)
            for srow in es["samples"]:
                if srow["rel"].endswith("main.md"):
                    srow["boundaries"] = sorted(set(srow.get("boundaries") or []) | {"max_size"})
            ctx["es_p"].write_text(json.dumps(es, ensure_ascii=False, indent=2), encoding="utf-8")
            new_bc = compute_boundary_coverage(json.loads((ctx["adir"] / "acceptance.json").read_text(encoding="utf-8")), es["samples"])
            self.assertEqual(new_bc["missing"], [])

            sc = json.loads(ctx["sc_p"].read_text(encoding="utf-8"))
            sc["output"]["boundary_coverage"] = new_bc
            ctx["sc_p"].write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
            ev_p = ctx["adir"] / "evaluation.json"
            evd = json.loads(ev_p.read_text(encoding="utf-8"))
            evd["boundary_coverage"] = new_bc
            ev_p.write_text(json.dumps(evd, ensure_ascii=False, indent=2), encoding="utf-8")
            sf["output"]["boundary_coverage"] = new_bc
            (ctx["adir"] / "scores.json").write_text(json.dumps(sf, ensure_ascii=False, indent=2), encoding="utf-8")

            # score 拒绝（即便所有 boundary_coverage 已同步成新值，evalsets 的 samples_hash 复算仍拦截）
            ps = ctx["run"]("score", "--slug", "app")
            self.assertNotEqual(ps.returncode, 0)
            self.assertIn("samples_hash", ps.stderr)

            # validate 独立拒绝（不依赖先跑 score，也不因手改了 scores.json 而漏掉）
            pv = ctx["run"]("validate", "--slug", "app")
            self.assertEqual(pv.returncode, 1)
            vdoc = json.loads(pv.stdout)
            self.assertFalse(vdoc["valid"])
            self.assertTrue(any("samples_hash" in e for e in vdoc["errors"]), vdoc["errors"])

            # 重跑 evaluate 也拒绝在样本哈希不一致的样本集上落盘
            pe = ctx["run"]("evaluate", "--slug", "app", "--evalset", "main", "--results", str(ctx["rp"]), "--apply")
            self.assertNotEqual(pe.returncode, 0)
            self.assertIn("samples_hash", pe.stderr)

    def test_scores_json_boundary_coverage_tamper_and_evalset_rel_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            ctx = _build_project(Path(td), cover_all=True)
            scores_p = ctx["adir"] / "scores.json"
            orig_sf = scores_p.read_text(encoding="utf-8")

            # 1) 手改 scores.json 的 boundary_coverage（scoring.json 保持不动）→ validate 拒绝
            sf = json.loads(orig_sf)
            sf["output"]["boundary_coverage"]["missing"] = ["fake_boundary"]
            scores_p.write_text(json.dumps(sf, ensure_ascii=False, indent=2), encoding="utf-8")
            pv = ctx["run"]("validate", "--slug", "app")
            self.assertEqual(pv.returncode, 1)
            self.assertTrue(any("output.boundary_coverage" in e for e in json.loads(pv.stdout)["errors"]))

            # 2) 删除 scores.json 的 boundary_coverage → validate 同样拒绝
            sf = json.loads(orig_sf)
            del sf["output"]["boundary_coverage"]
            scores_p.write_text(json.dumps(sf, ensure_ascii=False, indent=2), encoding="utf-8")
            pv2 = ctx["run"]("validate", "--slug", "app")
            self.assertEqual(pv2.returncode, 1)
            self.assertTrue(any("output.boundary_coverage" in e for e in json.loads(pv2.stdout)["errors"]))

            # 3) 恢复 scores.json，手改 evalsets 的 rel 字段不改 samples_hash → validate 拒绝
            scores_p.write_text(orig_sf, encoding="utf-8")
            es = json.loads(ctx["es_p"].read_text(encoding="utf-8"))
            es["samples"][0]["rel"] = "renamed.md"
            ctx["es_p"].write_text(json.dumps(es, ensure_ascii=False, indent=2), encoding="utf-8")
            pv3 = ctx["run"]("validate", "--slug", "app")
            self.assertEqual(pv3.returncode, 1)
            self.assertTrue(any("samples_hash" in e for e in json.loads(pv3.stdout)["errors"]))

    def test_downgrade_to_v1_samples_hash_attack_rejected_by_all_cli(self):
        """复评 R-002 打回项：已声明业务边界时不得降级到 v1 哈希绕过 boundaries 绑定。"""
        from auditlib.core import _canonical_hash
        from auditlib.boundary_eval import compute_boundary_coverage
        with tempfile.TemporaryDirectory() as td:
            ctx = _build_project(Path(td), cover_all=False)
            s0 = ctx["j"]("score", "--slug", "app")
            self.assertEqual(s0["completeness"]["status"], "incomplete")

            # 完整降级攻击：改 boundaries 标签 + 删掉 samples_hash_version + 改 v1 哈希，
            # 并同步改 scoring/evaluation/scores 三处的哈希引用与 boundary_coverage，不跑 evalset/evaluate
            es = json.loads(ctx["es_p"].read_text(encoding="utf-8"))
            for srow in es["samples"]:
                if srow["rel"].endswith("main.md"):
                    srow["boundaries"] = sorted(set(srow.get("boundaries") or []) | {"max_size"})
            es.pop("samples_hash_version", None)
            es["boundary_labels"] = sorted({b for s in es["samples"] for b in (s.get("boundaries") or [])})
            v1_hash = _canonical_hash([[s["rel"], s["sha256"]] for s in es["samples"]])
            es["samples_hash"] = v1_hash
            ctx["es_p"].write_text(json.dumps(es, ensure_ascii=False, indent=2), encoding="utf-8")

            new_bc = compute_boundary_coverage(json.loads((ctx["adir"] / "acceptance.json").read_text(encoding="utf-8")), es["samples"])
            self.assertEqual(new_bc["missing"], [])
            sc = json.loads(ctx["sc_p"].read_text(encoding="utf-8"))
            sc["output"]["evalset"]["samples_hash"] = v1_hash
            sc["output"]["boundary_coverage"] = new_bc
            ctx["sc_p"].write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
            ev_p = ctx["adir"] / "evaluation.json"
            ev = json.loads(ev_p.read_text(encoding="utf-8"))
            ev["evalset_hash"] = v1_hash
            ev["boundary_coverage"] = new_bc
            ev_p.write_text(json.dumps(ev, ensure_ascii=False, indent=2), encoding="utf-8")
            sf_p = ctx["adir"] / "scores.json"
            sf = json.loads(sf_p.read_text(encoding="utf-8"))
            sf["output"]["boundary_coverage"] = new_bc
            sf_p.write_text(json.dumps(sf, ensure_ascii=False, indent=2), encoding="utf-8")

            ps = ctx["run"]("score", "--slug", "app")
            self.assertNotEqual(ps.returncode, 0, "降级到 v1 哈希后 score 不得放行")
            self.assertIn("v1", ps.stderr)
            pv = ctx["run"]("validate", "--slug", "app")
            self.assertEqual(pv.returncode, 1)
            vdoc = json.loads(pv.stdout)
            self.assertFalse(vdoc["valid"])
            self.assertTrue(any("v1 旧样本哈希" in e for e in vdoc["errors"]), vdoc["errors"])
            pe = ctx["run"]("evaluate", "--slug", "app", "--evalset", "main", "--results", str(ctx["rp"]), "--apply")
            self.assertNotEqual(pe.returncode, 0)
            self.assertIn("v1 旧样本哈希", pe.stderr)

    def test_legacy_v15_boundary_archive_v1_hash_rejected_and_upgrade_path_works(self):
        from auditlib.core import _canonical_hash
        with tempfile.TemporaryDirectory() as td:
            # 真实 v1.15.0 边界档案升级：因 v1 哈希本身不绑定 boundaries，score/validate 一律要求先升级 v2（防降级）
            ctx = _build_project(Path(td), cover_all=True)
            es = json.loads(ctx["es_p"].read_text(encoding="utf-8"))
            v1_hash = _canonical_hash([[s["rel"], s["sha256"]] for s in es["samples"]])
            es["samples_hash"] = v1_hash
            es.pop("samples_hash_version", None)
            ctx["es_p"].write_text(json.dumps(es, ensure_ascii=False, indent=2), encoding="utf-8")
            sc = json.loads(ctx["sc_p"].read_text(encoding="utf-8"))
            sc["output"]["evalset"]["samples_hash"] = v1_hash
            ctx["sc_p"].write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
            ev_p = ctx["adir"] / "evaluation.json"
            ev = json.loads(ev_p.read_text(encoding="utf-8"))
            ev["evalset_hash"] = v1_hash
            ev_p.write_text(json.dumps(ev, ensure_ascii=False, indent=2), encoding="utf-8")

            self.assertNotEqual(ctx["run"]("score", "--slug", "app").returncode, 0)
            pv = ctx["run"]("validate", "--slug", "app")
            self.assertEqual(pv.returncode, 1)
            self.assertTrue(any("v1 旧样本哈希" in e for e in json.loads(pv.stdout)["errors"]))

            # 正规升级路径：用官方 evalset --force 重建 v2 样本集 → evaluate --apply → score → validate 全通
            re_es = ctx["run"]("evalset", "--slug", "app", "--name", "main", "--force",
                               "--files", "outputs/main.md", "--dir", str(ctx["proj"]),
                               "--boundary", f"empty_input={ctx['proj'] / 'outputs' / 'empty.md'}",
                               "--boundary", f"max_size={ctx['proj'] / 'outputs' / 'max.md'}")
            self.assertEqual(re_es.returncode, 0, re_es.stderr)
            self.assertEqual(json.loads(re_es.stdout).get("evalset"), "main")
            es2 = json.loads(ctx["es_p"].read_text(encoding="utf-8"))
            self.assertEqual(es2.get("samples_hash_version"), 2)
            self.assertEqual(ctx["run"]("evaluate", "--slug", "app", "--evalset", "main", "--results", str(ctx["rp"]), "--apply").returncode, 0)
            ps_ok = ctx["run"]("score", "--slug", "app")
            self.assertEqual(ps_ok.returncode, 0, ps_ok.stderr)
            self.assertEqual(json.loads(ps_ok.stdout)["completeness"]["status"], "complete")
            pv_ok = ctx["run"]("validate", "--slug", "app")
            self.assertEqual(pv_ok.returncode, 0, pv_ok.stdout)
            self.assertTrue(json.loads(pv_ok.stdout)["valid"])


if __name__ == "__main__":
    unittest.main()
