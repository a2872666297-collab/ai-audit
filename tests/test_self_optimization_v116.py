#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.16.0 自身缺陷修复回归测试：结构健康线索、运行期排除与授权建议、findings 重存保留复核关联。"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from _cli_runner import run_cli_fast

HOME = Path(__file__).resolve().parent.parent


def make_home(tmp: Path) -> Path:
    home = tmp / "home"
    (home / "rubric").mkdir(parents=True, exist_ok=True)
    shutil.copy(HOME / "rubric" / "rubric.v1.json", home / "rubric" / "rubric.v1.json")
    shutil.copy(HOME / "rubric" / "acceptance.v1.json", home / "rubric" / "acceptance.v1.json")
    (home / "learning").mkdir(exist_ok=True)
    shutil.copy(HOME / "learning" / "glossary.jsonl", home / "learning" / "glossary.jsonl")
    return home


def run_json(home: Path, *args: str, expect: int = 0):
    p = run_cli_fast(home, *args, expect=expect)
    return json.loads(p.stdout)


def write_authorize_entry(home: Path, name: str, allowed: list, runtime_excludes=None) -> Path:
    entry = {
        "scope": "v1.16 回归测试授权",
        "allowed_paths": allowed,
        "acceptance": ["越界必须被拦截"],
        "authorized_by": "unit-test",
        "rollback_point": "baseline",
    }
    if runtime_excludes is not None:
        entry["runtime_excludes"] = runtime_excludes
    p = home / name
    p.write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
    return p


class FindingsResaveTests(unittest.TestCase):
    def test_resave_preserves_closed_by_review_and_new_value_wins(self):
        with tempfile.TemporaryDirectory() as td:
            home = make_home(Path(td))
            adir = home / "audits" / "app"
            adir.mkdir(parents=True)
            (adir / "evidence.jsonl").write_text(
                json.dumps({"id": "E-1", "claim": "c", "kind": "static_check", "locator": "x", "excerpt": "x"}, ensure_ascii=False) + "\n",
                encoding="utf-8")
            f1 = {
                "id": "F-001", "priority": "P3", "title": "旧问题", "description": "desc", "status": "fixed",
                "evidence": ["E-1"], "closed_by_review": "R-1", "verified_by": "rv-1",
                "verified_at": "2026-12-25T00:00:00+08:00", "found_by_review": "R-0",
            }
            e1 = Path(td) / "e1.json"
            e1.write_text(json.dumps({"findings": [f1], "anti_patterns": []}, ensure_ascii=False), encoding="utf-8")
            run_json(home, "findings", "--slug", "app", "--entry", str(e1))
            saved = json.loads((adir / "findings.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["findings"][0]["closed_by_review"], "R-1")

            # 增补新 finding 时同 ID 关单字段缺失 -> 沿用旧 closed_by_review/verified_by/found_by_review
            f1_no_closure = {k: v for k, v in f1.items() if k not in ("closed_by_review", "verified_by", "verified_at", "found_by_review")}
            f2 = {"id": "F-002", "priority": "P3", "title": "新增项", "description": "d", "status": "open", "evidence": ["E-1"]}
            e2 = Path(td) / "e2.json"
            e2.write_text(json.dumps({"findings": [f1_no_closure, f2], "anti_patterns": []}, ensure_ascii=False), encoding="utf-8")
            out2 = run_json(home, "findings", "--slug", "app", "--entry", str(e2))
            self.assertIn("F-001", out2.get("preserved_review_links", []))
            saved2 = {f["id"]: f for f in json.loads((adir / "findings.json").read_text(encoding="utf-8"))["findings"]}
            self.assertEqual(saved2["F-001"]["closed_by_review"], "R-1")
            self.assertEqual(saved2["F-001"]["verified_by"], "rv-1")
            self.assertEqual(saved2["F-001"]["found_by_review"], "R-0")
            self.assertIsNone(saved2["F-002"].get("closed_by_review"))

            # 显式提供的新关单记录优先，不被旧值覆盖
            f1_new = dict(f1_no_closure, closed_by_review="R-9", verified_by="rv-9")
            e3 = Path(td) / "e3.json"
            e3.write_text(json.dumps({"findings": [f1_new], "anti_patterns": []}, ensure_ascii=False), encoding="utf-8")
            run_json(home, "findings", "--slug", "app", "--entry", str(e3))
            saved3 = json.loads((adir / "findings.json").read_text(encoding="utf-8"))["findings"][0]
            self.assertEqual(saved3["closed_by_review"], "R-9")
            self.assertEqual(saved3["verified_by"], "rv-9")

            # 同内容但状态改回 open：关单清空，且不进入 preserved_review_links
            f1_open = dict(f1_no_closure, status="open")
            e_open = Path(td) / "e_open.json"
            e_open.write_text(json.dumps({"findings": [f1_open], "anti_patterns": []}, ensure_ascii=False), encoding="utf-8")
            out_open = run_json(home, "findings", "--slug", "app", "--entry", str(e_open))
            self.assertNotIn("F-001", out_open.get("preserved_review_links", []))
            saved_open = json.loads((adir / "findings.json").read_text(encoding="utf-8"))["findings"][0]
            self.assertIsNone(saved_open.get("closed_by_review"))

            # 显式 closed_by_review: "" 视为清空关单（不沿用旧值）
            f1_clear = dict(f1_no_closure, closed_by_review="")
            e4 = Path(td) / "e4.json"
            e4.write_text(json.dumps({"findings": [f1_clear], "anti_patterns": []}, ensure_ascii=False), encoding="utf-8")
            out4 = run_json(home, "findings", "--slug", "app", "--entry", str(e4))
            self.assertNotIn("F-001", out4.get("preserved_review_links", []))
            saved4 = json.loads((adir / "findings.json").read_text(encoding="utf-8"))["findings"][0]
            self.assertIsNone(saved4.get("closed_by_review"))

            # 内容被改写（title 变化）后不再自动继承旧关单
            run_json(home, "findings", "--slug", "app", "--entry", str(e3))  # 恢复 R-9 关单
            f1_changed = dict(f1_no_closure, title="旧问题（改写后）")
            e5 = Path(td) / "e5.json"
            e5.write_text(json.dumps({"findings": [f1_changed], "anti_patterns": []}, ensure_ascii=False), encoding="utf-8")
            out5 = run_json(home, "findings", "--slug", "app", "--entry", str(e5))
            self.assertNotIn("F-001", out5.get("preserved_review_links", []))
            saved5 = json.loads((adir / "findings.json").read_text(encoding="utf-8"))["findings"][0]
            self.assertIsNone(saved5.get("closed_by_review"))


class ScopeRuntimeExcludeTests(unittest.TestCase):
    def test_runtime_excludes_and_suggested_patterns(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "app.py").write_text("v = 1\n", encoding="utf-8")
            home = make_home(root)
            slug = "app"
            adir = home / "audits" / slug
            adir.mkdir(parents=True, exist_ok=True)
            e1 = write_authorize_entry(home, "auth1.json", ["src/app.py"])
            run_json(home, "authorize", "--slug", slug, "--entry", str(e1))
            run_json(home, "baseline", "--slug", slug, "--target", str(proj))

            (proj / "src" / "app.py").write_text("v = 2\n", encoding="utf-8")
            (proj / "logs").mkdir()
            (proj / "logs" / "run.log").write_text("runtime log line\n", encoding="utf-8")

            # 未声明 runtime_excludes：越界，并给出建议排除模式
            p = run_cli_fast(home, "apply-check", "--slug", slug, "--target", str(proj), expect=1)
            doc = json.loads(p.stdout)
            self.assertFalse(doc["within_scope"])
            self.assertIn("logs/run.log", doc["violations"])
            self.assertIn("logs/*", doc.get("suggested_excludes") or [])
            self.assertEqual(doc.get("runtime_excludes_applied"), [])

            # 越界的新源码文件不应被建议进 runtime_excludes（避免诱导把源码目录加入豁免）
            (proj / "src" / "extra.py").write_text("hidden_value = 1\n", encoding="utf-8")
            p1 = run_cli_fast(home, "apply-check", "--slug", slug, "--target", str(proj), expect=1)
            doc1 = json.loads(p1.stdout)
            self.assertIn("src/extra.py", doc1["violations"])
            self.assertNotIn("src/*", doc1.get("suggested_excludes") or [])
            self.assertIn("logs/*", doc1.get("suggested_excludes") or [])
            (proj / "src" / "extra.py").unlink()

            # 无差别通配或与 allowed_paths 重叠的 runtime_excludes 必须被 authorize 拒绝
            e_bad1 = write_authorize_entry(home, "auth_bad1.json", ["src/app.py"], runtime_excludes=["*"])
            p_bad1 = run_cli_fast(home, "authorize", "--slug", slug, "--entry", str(e_bad1), expect=None)
            self.assertNotEqual(p_bad1.returncode, 0)
            e_bad2 = write_authorize_entry(home, "auth_bad2.json", ["src/app.py"], runtime_excludes=["src/*"])
            p_bad2 = run_cli_fast(home, "authorize", "--slug", slug, "--entry", str(e_bad2), expect=None)
            self.assertNotEqual(p_bad2.returncode, 0)
            if os.name == "nt":  # Windows 文件系统大小写不敏感：SRC/* 与 src/app.py 重叠应拒绝；POSIX 大小写敏感不构成重叠
                e_bad3 = write_authorize_entry(home, "auth_bad3.json", ["src/app.py"], runtime_excludes=["SRC/*"])
                p_bad3 = run_cli_fast(home, "authorize", "--slug", slug, "--entry", str(e_bad3), expect=None)
                self.assertNotEqual(p_bad3.returncode, 0)

            # 显式声明 runtime_excludes 后不再误报，且报告透明列出所应用的声明项
            e2 = write_authorize_entry(home, "auth2.json", ["src/app.py"], runtime_excludes=["logs/*"])
            run_json(home, "authorize", "--slug", slug, "--entry", str(e2))
            p2 = run_cli_fast(home, "apply-check", "--slug", slug, "--target", str(proj), expect=0)
            doc2 = json.loads(p2.stdout)
            self.assertTrue(doc2["within_scope"])
            self.assertEqual(doc2["violations"], [])
            self.assertEqual(doc2["runtime_excludes_applied"], ["logs/*"])
            self.assertIn("logs/run.log", doc2["ignored_paths"])
            self.assertEqual(doc2.get("ignored_source_like"), [])
            # 无扩展名但内容像源码的文件也被识别为源码类豁免（内容嗅探）；二进制日志不误报
            (proj / "logs" / "helper").write_text("def hidden_helper():\n    return 1\n", encoding="utf-8")
            (proj / "logs" / "blob.bin").write_bytes(b"\x00\x01binary\x02")
            p2b = run_cli_fast(home, "apply-check", "--slug", slug, "--target", str(proj), expect=0)
            doc2b = json.loads(p2b.stdout)
            self.assertIn("logs/helper", doc2b.get("ignored_source_like") or [])
            self.assertNotIn("logs/blob.bin", doc2b.get("ignored_source_like") or [])

            # 非法 runtime_excludes 必须被 authorize 拒绝
            e3 = write_authorize_entry(home, "auth3.json", ["src/app.py"], runtime_excludes="logs/*")
            p3 = run_cli_fast(home, "authorize", "--slug", slug, "--entry", str(e3), expect=None)
            self.assertNotEqual(p3.returncode, 0)

    def test_authorize_suggest_is_readonly_and_lists_diff(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "app.py").write_text("v = 1\n", encoding="utf-8")
            home = make_home(root)
            slug = "app"
            adir = home / "audits" / slug
            adir.mkdir(parents=True, exist_ok=True)
            e1 = write_authorize_entry(home, "auth1.json", ["src/app.py"], runtime_excludes=["logs/*"])
            run_json(home, "authorize", "--slug", slug, "--entry", str(e1))
            run_json(home, "baseline", "--slug", slug, "--target", str(proj))
            auth_before = (adir / "authorization.json").read_text(encoding="utf-8")

            (proj / "src" / "app.py").write_text("v = 3\n", encoding="utf-8")
            (proj / "logs").mkdir()
            (proj / "logs" / "run.log").write_text("log line here\n", encoding="utf-8")
            # 不传 --exclude：应自动继承授权里既有的 runtime_excludes，不把 logs/run.log 当 allowed_paths 候选
            sug = run_json(home, "authorize", "--slug", slug, "--suggest", "--target", str(proj))
            self.assertTrue(sug.get("suggestion_only"))
            self.assertIn("src/app.py", sug["suggested_allowed_paths"])
            self.assertNotIn("logs/run.log", sug["suggested_allowed_paths"])
            self.assertEqual((adir / "authorization.json").read_text(encoding="utf-8"), auth_before)


class StructureHealthTests(unittest.TestCase):
    @staticmethod
    def _dup_body() -> str:
        return (
            "def compute_alpha_metrics(rows):\n"
            "    total_value = 0\n"
            "    item_count = 0\n"
            "    for current_row in rows:\n"
            "        total_value += current_row.get(\"value\", 0)\n"
            "        item_count += 1\n"
            "    mean_value = total_value / item_count if item_count else 0\n"
            "    peak_entry = max(rows, key=lambda r: r.get(\"value\", 0)) if rows else None\n"
            "    result_bundle = {\"total\": total_value, \"count\": item_count, \"mean\": mean_value}\n"
            "    normalized_rows = sorted(rows, key=lambda r: r.get(\"value\", 0), reverse=True)\n"
            "    summary_text = f\"total={total_value} count={item_count} mean={mean_value}\"\n"
            "    audit_notes = [summary_text, str(peak_entry), str(len(normalized_rows))]\n"
            "    return result_bundle, normalized_rows, summary_text, audit_notes\n"
        )

    def test_detects_part_split_duplicate_dead_clue_and_line_gate(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "a.py").write_text(self._dup_body(), encoding="utf-8")
            (proj / "src" / "b.py").write_text(self._dup_body(), encoding="utf-8")
            (proj / "src" / "orphan.py").write_text(
                "def never_referenced_orphan(value):\n    return value * 2\n", encoding="utf-8")
            (proj / "src" / "tasks.part-01.mjs").write_text(
                "export function taskAlpha() {\n    return \"alpha task\";\n}\n", encoding="utf-8")
            (proj / "src" / "tasks.part-02.mjs").write_text(
                "export function taskBeta() {\n    return \"beta task\";\n}\n", encoding="utf-8")
            (proj / "src" / "gate_cfg.py").write_text("MAX_LINES = 400\n", encoding="utf-8")
            (proj / "docs").mkdir()
            (proj / "docs" / "report.part-01.md").write_text("# part one\nline alpha\nline beta\n", encoding="utf-8")
            (proj / "docs" / "report.part-02.md").write_text("# part two\nline gamma\nline delta\n", encoding="utf-8")
            (proj / "data" / "tmp" / "pytest-precommit").mkdir(parents=True)
            (proj / "data" / "tmp" / "pytest-precommit" / "copy.py").write_text(self._dup_body(), encoding="utf-8")
            (proj / ".workbuddy").mkdir()
            (proj / ".workbuddy" / "clip.part-01.py").write_text("hidden_clip_value = 1\n", encoding="utf-8")
            (proj / ".workbuddy" / "clip.part-02.py").write_text("hidden_clip_value = 2\n", encoding="utf-8")
            (proj / "solution-package").mkdir()
            (proj / "solution-package" / "copy.py").write_text(self._dup_body(), encoding="utf-8")
            home = make_home(root)
            slug = "app"
            (home / "audits" / slug).mkdir(parents=True, exist_ok=True)
            printed = run_json(home, "deepchecks", "--slug", slug, "--target", str(proj))
            payload = json.loads((home / "audits" / slug / "deepchecks.json").read_text(encoding="utf-8"))
            sh = payload.get("structure_health") or {}
            self.assertTrue(sh.get("heuristic"))
            mech = sh["mechanical_split"]
            self.assertEqual(mech["group_count"], 2)
            self.assertEqual(mech["file_count"], 4)
            docs_g = [g for g in mech["groups"] if g["stem"] == "docs/report.md"]
            self.assertTrue(docs_g and docs_g[0]["lines_total"] >= 4, docs_g)
            dup = sh["duplicate_code"]
            self.assertGreaterEqual(dup["group_count"], 1)
            locs = {(loc["path"], loc["line"]) for g in dup["groups"] for loc in g["locations"]}
            self.assertIn("src/a.py", {p for p, _ in locs})
            self.assertIn("src/b.py", {p for p, _ in locs})
            self.assertFalse(any(p.startswith("data/tmp/") for p, _ in locs), locs)
            self.assertFalse(any(p.startswith("solution-package/") for p, _ in locs), locs)
            self.assertFalse(any(p.startswith(".workbuddy/") for p, _ in locs), locs)
            self.assertIn("truncated", dup)
            dead = sh["dead_code_candidates"]
            # export 导出的 taskAlpha/taskBeta 不再列为零引用候选，仅剩真正的未引用函数
            self.assertEqual(dead["candidate_count"], 1, dead)
            self.assertEqual({c["name"] for c in dead["candidates"]}, {"never_referenced_orphan"})
            self.assertIn("src/orphan.py", {c["path"] for c in dead["candidates"]})
            self.assertGreaterEqual(sh["line_count_gate_clues"]["hit_count"], 1)
            # 可选线索不改变必评深水项集合
            self.assertEqual(len(payload["required_deep_checks"]), 10)
            self.assertNotIn("structure_health", [x["id"] for x in payload["required_deep_checks"]])
            self.assertEqual(printed["structure_health"]["mechanical_split_groups"], 2)

    def test_long_duplicate_block_counted_once(self):
        body = "def compute_long_duplicate():\n" + "".join(
            f"    long_value_{i} = {i} + {i + 1}\n" for i in range(30)) + "    return long_value_0\n"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "long_a.py").write_text(body, encoding="utf-8")
            (proj / "src" / "long_b.py").write_text(body, encoding="utf-8")
            home = make_home(root)
            slug = "app"
            (home / "audits" / slug).mkdir(parents=True, exist_ok=True)
            run_json(home, "deepchecks", "--slug", slug, "--target", str(proj))
            payload = json.loads((home / "audits" / slug / "deepchecks.json").read_text(encoding="utf-8"))
            dup = payload["structure_health"]["duplicate_code"]
            self.assertEqual(dup["group_count"], 1, dup)
            grp = dup["groups"][0]
            self.assertEqual(grp["occurrences"], 2)
            self.assertGreaterEqual(grp["window_lines"], 30)
            self.assertEqual({loc["path"] for loc in grp["locations"]}, {"src/long_a.py", "src/long_b.py"})

    def test_overlapping_duplicate_groups_not_double_counted(self):
        body = "\n".join(f"    nested_value_{i} = {i} + {i + 1}" for i in range(15))
        content = ("def alpha_named_one():\n" + body + "\n    return nested_value_0\n\n"
                   "def alpha_named_two():\n" + body + "\n    return nested_value_0\n")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "copy_a.py").write_text(content, encoding="utf-8")
            (proj / "src" / "copy_b.py").write_text(content, encoding="utf-8")
            home = make_home(root)
            slug = "app"
            (home / "audits" / slug).mkdir(parents=True, exist_ok=True)
            run_json(home, "deepchecks", "--slug", slug, "--target", str(proj))
            payload = json.loads((home / "audits" / slug / "deepchecks.json").read_text(encoding="utf-8"))
            dup = payload["structure_health"]["duplicate_code"]
            self.assertEqual(dup["group_count"], 1, dup["groups"])

    def test_clean_small_project_has_no_structure_noise(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "clean.py").write_text(
                "def helper_used_now():\n    return 42\n\n\ndef run_clean():\n    return helper_used_now()\n\n\nprint(run_clean())\n",
                encoding="utf-8")
            home = make_home(root)
            slug = "app"
            (home / "audits" / slug).mkdir(parents=True, exist_ok=True)
            run_json(home, "deepchecks", "--slug", slug, "--target", str(proj))
            payload = json.loads((home / "audits" / slug / "deepchecks.json").read_text(encoding="utf-8"))
            sh = payload["structure_health"]
            self.assertEqual(sh["mechanical_split"]["group_count"], 0)
            self.assertEqual(sh["duplicate_code"]["group_count"], 0)
            self.assertEqual(sh["dead_code_candidates"]["candidate_count"], 0, sh["dead_code_candidates"])
            self.assertEqual(sh["line_count_gate_clues"]["hit_count"], 0)


class HousekeepingTests(unittest.TestCase):
    def test_dry_run_and_apply_only_moves_test_artifacts_not_registered(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = make_home(root)
            audits = home / "audits"
            audits.mkdir(parents=True)
            for nm in ("app-abcdef", "rw-bench-x-1", "good-app-aa0026", "real-slug"):
                (audits / nm).mkdir()
                (audits / nm / "f.txt").write_text("x" * 10, encoding="utf-8")
            real_target = root / "real-target"
            real_target.mkdir()
            (audits / "registry.json").write_text(json.dumps({"version": 1, "targets": {"t": {"slug": "real-slug", "target": str(real_target)}}}), encoding="utf-8")
            dry = run_json(home, "housekeeping")
            self.assertEqual(dry["mode"], "dry-run")
            self.assertEqual(set(dry["candidates"]), {"app-abcdef", "rw-bench-x-1", "good-app-aa0026"})
            self.assertTrue((audits / "app-abcdef").exists())
            app = run_json(home, "housekeeping", "--apply")
            self.assertEqual(app["mode"], "apply")
            self.assertEqual(app["moved_count"], 3)
            self.assertTrue((audits / "real-slug" / "f.txt").exists())
            self.assertFalse((audits / "app-abcdef").exists())
            trash = Path(app["trash_dir"])
            self.assertTrue((trash / "manifest.json").exists())
            self.assertTrue((trash / "app-abcdef" / "f.txt").exists())
            (audits / "app-123456").mkdir()
            (audits / "app-123456" / "x.json").write_text("{}", encoding="utf-8")
            (audits / "registry.json").write_text(json.dumps({"version": 1, "targets": {}, "slugs": ["app-123456", "real-slug"]}), encoding="utf-8")
            dry2 = run_json(home, "housekeeping")
            self.assertNotIn("app-123456", dry2["candidates"])
            # registry 登记 slug 无论目标是否存在一律保护（不得因旧目标目录消失就移走真实审计档案）
            (audits / "app-999999").mkdir()
            (audits / "app-999999" / "x.json").write_text("{}", encoding="utf-8")
            (audits / "registry.json").write_text(json.dumps({"version": 1, "targets": {}, "slugs": {"app-999999": str(root / "gone-temp-dir")}}), encoding="utf-8")
            dry3 = run_json(home, "housekeeping")
            self.assertNotIn("app-999999", dry3["candidates"])
            # registry 不可解析时拒绝执行（避免把登记档案当垃圾移动）
            (audits / "registry.json").write_text("{broken-json", encoding="utf-8")
            p_bad = run_cli_fast(home, "housekeeping", expect=None)
            self.assertNotEqual(p_bad.returncode, 0)
            # 未登记但带 report.md 等真实审计标记的目录不列为候选
            (audits / "app-abcabc").mkdir()
            (audits / "app-abcabc" / "report.md").write_text("# report\n", encoding="utf-8")
            (audits / "registry.json").write_text(json.dumps({"version": 1, "targets": {}, "slugs": {}}), encoding="utf-8")
            dry_mark = run_json(home, "housekeeping")
            self.assertNotIn("app-abcabc", dry_mark["candidates"])
            # 直接 scan 创建（未走 precheck、未登记 registry）的档案也因含 scan.json 审计产物标记而受保护
            rtarget = root / "scan-target"
            rtarget.mkdir()
            (rtarget / "main.py").write_text("print(1)\n", encoding="utf-8")
            run_json(home, "scan", "--slug", "app-77aa77", "--target", str(rtarget))
            dry_scan = run_json(home, "housekeeping")
            self.assertNotIn("app-77aa77", dry_scan["candidates"])
            # 可解析但字段类型非法的 registry 同样必须拒绝，不能把仍列名的目录当垃圾移走
            for bad_reg in (
                {"version": 1, "targets": {}, "slugs": "app-aaaaaa"},
                {"version": 1, "targets": "bad", "slugs": {}},
                {"version": 1, "targets": {"k": "app-aaaaaa"}, "slugs": {}},
            ):
                (audits / "app-aaaaaa").mkdir(exist_ok=True)
                (audits / "registry.json").write_text(json.dumps(bad_reg), encoding="utf-8")
                p_struct = run_cli_fast(home, "housekeeping", "--apply", expect=None)
                self.assertNotEqual(p_struct.returncode, 0, bad_reg)
                self.assertTrue((audits / "app-aaaaaa").exists(), bad_reg)


class PrecheckSiblingSlugTests(unittest.TestCase):
    def test_precheck_reports_other_slugs_for_same_target(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = make_home(root)
            proj = root / "proj"
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "app.py").write_text("def run_app():\n    return 1\n\nprint(run_app())\n", encoding="utf-8")
            (proj / "README.md").write_text("# demo\n", encoding="utf-8")
            old = home / "audits" / "old-slug"
            old.mkdir(parents=True)
            (old / "profile.json").write_text(json.dumps({"target": str(proj), "slug": "old-slug"}), encoding="utf-8")
            out = run_json(home, "precheck", "--target", str(proj), "--slug", "app2")
            self.assertIn("old-slug", out.get("other_slugs_for_target") or [])
            self.assertTrue(any("old-slug" in c for c in out.get("cues", [])), out.get("cues"))
            self.assertIn("structure_health", out)


if __name__ == "__main__":
    unittest.main()
