#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""残余问题回归测试：回滚路径安全、备份内容脱敏、C 分证据真实性、基准独立复核校准与模块拆分。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
TOOL = HOME / "tools" / "auditkit.py"
sys.path.insert(0, str(HOME / "tools"))
import auditkit  # noqa: E402

RUBRIC = json.loads((HOME / "rubric" / "rubric.v1.json").read_text(encoding="utf-8"))
ACCEPTANCE = json.loads((HOME / "rubric" / "acceptance.v1.json").read_text(encoding="utf-8"))


def make_home(tmp: Path) -> Path:
    home = tmp / "home"
    (home / "rubric").mkdir(parents=True, exist_ok=True)
    shutil.copy(HOME / "rubric" / "rubric.v1.json", home / "rubric" / "rubric.v1.json")
    shutil.copy(HOME / "rubric" / "acceptance.v1.json", home / "rubric" / "acceptance.v1.json")
    (home / "learning").mkdir(exist_ok=True)
    shutil.copy(HOME / "learning" / "glossary.jsonl", home / "learning" / "glossary.jsonl")
    return home


def run_cli(home: Path, *args: str, expect: int | None = 0):
    proc = subprocess.run(
        [sys.executable, str(TOOL), "--home", str(home), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    if expect is not None:
        assert proc.returncode == expect, f"cmd={args} rc={proc.returncode}\nSTDOUT={proc.stdout[:1200]}\nSTDERR={proc.stderr[:1200]}"
    return proc


def run_json(home: Path, *args: str, expect: int = 0):
    return json.loads(run_cli(home, *args, expect=expect).stdout)


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_project(tmp: Path, name: str = "proj") -> Path:
    p = tmp / name
    write(p / "tidy.py", "def tidy(x):\n    return x\n")
    write(p / "README.md", "# 小工具\n")
    write(p / "outputs" / "r.txt", "ok\n")
    return p


def valid_scoring() -> dict:
    dims = {}
    for dim in RUBRIC["dimensions"]:
        dims[dim["id"]] = {"name": dim["name"], "weight": dim["weight"], "items": [
            {"id": it["id"], "title": it["title"], "weight": it["weight"], "state": "scored",
             "level": 3, "evidence": ["E-1"]} for it in dim["items"]]}
    tpl = next(t for t in ACCEPTANCE["templates"] if t["id"] == "T-SOFT")
    return {
        "project": {"slug": "unit", "composite_preset": "default"},
        "rubric_version": RUBRIC["version"],
        "dimensions": dims,
        "output": {"template": tpl["id"], "template_name": tpl["name"], "sample_coverage": 1.0,
                   "criteria": [{"id": c["id"], "name": c["name"], "weight": c["weight"], "state": "scored",
                                 "level": 3, "evidence": ["E-1"]} for c in tpl["criteria"]]},
        "proportionality": {"review": {"overengineering_checked": True, "underengineering_checked": True,
                                       "five_questions_completed": True, "evidence": ["E-1"]},
                            "oe": [], "ug": []},
    }


def good_evidence(**overrides) -> dict:
    ev = {"id": "E-1", "claim": "代码确认该能力存在且被调用", "kind": "code", "locator": "tidy.py:1",
          "excerpt": "def tidy(x):", "tier": 2, "status": "confirmed_present", "confidence": "high",
          "supports": ["overengineering", "underengineering"],
          "collector": "unit", "created_at": "2026-12-18T10:00:00+08:00"}
    ev.update(overrides)
    return ev


class BackupRollbackSecurityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def test_backup_redacts_secret_content_in_config_and_settings(self):
        p = make_project(self.tmp)
        raw_key = "sk-abcdefghijklmnopqrstuvwx123456"
        raw_password = "supersecret123"
        write(p / "config.json", json.dumps({"api_key": raw_key, "model": "demo"}))
        write(p / "settings.py", f'PASSWORD = "{raw_password}"\nDEBUG = False\n')
        write(p / ".env", f"TOKEN={raw_key}\n")
        b = run_json(self.home, "backup", "--slug", "sec", "--target", str(p), "--tag", "before")
        self.assertEqual(sorted(b["redacted_sensitive"]), ["config.json", "settings.py"])
        self.assertIn(".env", b["excluded_sensitive"])
        self.assertIn("config.json", b["excluded_sensitive"])
        self.assertIn("settings.py", b["excluded_sensitive"])
        root = self.home / "audits" / "sec" / "backups" / "before"
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        self.assertNotIn("config.json", manifest["files"])
        self.assertNotIn("settings.py", manifest["files"])
        self.assertIn("config.json", manifest["redacted_files"])
        self.assertIn("settings.py", manifest["redacted_files"])
        self.assertFalse((root / "files" / ".env").exists())
        cfg_backup = (root / "files" / "config.json").read_text(encoding="utf-8")
        py_backup = (root / "files" / "settings.py").read_text(encoding="utf-8")
        self.assertNotIn(raw_key, cfg_backup)
        self.assertNotIn(raw_password, py_backup)
        self.assertIn("[REDACTED]", cfg_backup)
        # 所有备份产物中不得残留原始密钥
        for f in (root / "files").rglob("*"):
            if f.is_file():
                txt = f.read_text(encoding="utf-8", errors="ignore")
                self.assertNotIn(raw_key, txt)
                self.assertNotIn(raw_password, txt)

        # 回滚不会用脱敏副本覆盖用户文件，也不会删除含密钥的新增文件
        write(p / "tidy.py", "# changed\n")
        write(p / "config.json", json.dumps({"api_key": raw_key, "model": "changed"}))
        write(p / "new_secret.json", json.dumps({"api_key": raw_key}))
        res = run_json(self.home, "rollback", "--slug", "sec", "--target", str(p), "--tag", "before", "--confirm",
                       "--authorize-full-restore", "--authorized-by", "Jin")
        self.assertIn("tidy.py", res["restored"])
        self.assertNotIn("config.json", res["restored"])
        self.assertIn("config.json", res["redacted_sensitive_files"])
        self.assertIn("new_secret.json", res["kept_sensitive_excluded"])
        self.assertIn(raw_key, (p / "config.json").read_text(encoding="utf-8"))
        self.assertNotIn("[REDACTED]", (p / "config.json").read_text(encoding="utf-8"))
        self.assertTrue((p / "new_secret.json").exists())

        # 显式 --include-sensitive 才保存原始内容并允许回滚
        b2 = run_json(self.home, "backup", "--slug", "sec", "--target", str(p), "--tag", "raw", "--include-sensitive")
        self.assertTrue(b2["includes_sensitive"])
        self.assertEqual(b2["redacted_sensitive"], [])
        self.assertEqual(b2["excluded_sensitive"], [])
        self.assertIn(raw_key, (self.home / "audits" / "sec" / "backups" / "raw" / "files" / "config.json").read_text(encoding="utf-8"))

    def test_rollback_rejects_manifest_path_traversal_and_bad_tag(self):
        p = make_project(self.tmp)
        run_json(self.home, "backup", "--slug", "sec", "--target", str(p), "--tag", "before")
        broot = self.home / "audits" / "sec" / "backups" / "before"
        manifest_path = broot / "manifest.json"
        original = json.loads(manifest_path.read_text(encoding="utf-8"))
        outside = p.parent / "escape.txt"
        if outside.exists():
            outside.unlink()
        malicious = ["../escape.txt", "a/../../escape.txt", "/abs.txt", "C:/escape.txt", "..\\escape.txt", "a//b.txt"]
        for bad in malicious:
            m = json.loads(json.dumps(original))
            m["files"][bad] = "0" * 64
            manifest_path.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
            proc = run_cli(self.home, "rollback", "--slug", "sec", "--target", str(p), "--tag", "before", "--confirm", expect=2)
            self.assertIn("路径", proc.stderr, msg=f"bad={bad} stderr={proc.stderr}")
            self.assertFalse(outside.exists())
        # 清单 excluded_sensitive 也必须是安全相对路径
        for bad in ("../escape.txt", "C:/escape.txt", "a\\b"):
            m = json.loads(json.dumps(original))
            m["excluded_sensitive"].append(bad)
            manifest_path.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
            proc = run_cli(self.home, "rollback", "--slug", "sec", "--target", str(p), "--tag", "before", expect=2)
            self.assertIn("路径", proc.stderr)
        # 标签本身不得路径穿越
        manifest_path.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
        for bad_tag in ("../evil", "a/b", "..", ""):
            proc = run_cli(self.home, "rollback", "--slug", "sec", "--target", str(p), "--tag", bad_tag, expect=2)
            self.assertIn("标签", proc.stderr)
        # 正常清单仍可演练
        dry = run_json(self.home, "rollback", "--slug", "sec", "--target", str(p), "--tag", "before")
        self.assertTrue(dry["dry_run"])


class CEvidenceAuthenticityTests(unittest.TestCase):
    def test_review_evidence_must_cover_both_conclusions(self):
        sc = valid_scoring()
        res = auditkit.compute_scores(sc, RUBRIC, evidence={"E-1": good_evidence()})
        self.assertEqual(res["scores"]["C"]["value"], 100.0)
        self.assertEqual(res["scores"]["C"]["status"], "evaluated")
        # 只有一个方向的支持标签 → review 不完整，C 未评估，S 不生成
        res2 = auditkit.compute_scores(sc, RUBRIC, evidence={"E-1": good_evidence(supports=["overengineering"])})
        self.assertEqual(res2["scores"]["C"]["status"], "not_evaluated")
        self.assertIsNone(res2["scores"]["C"]["value"])
        self.assertIsNone(res2["scores"]["S"]["value"])
        missing = res2["scores"]["C"]["missing_review"]
        self.assertTrue(any("underengineering" in m for m in missing), msg=missing)

    def test_review_evidence_must_be_confirmed_non_doc(self):
        sc = valid_scoring()
        for bad in (
            good_evidence(supports=None),
            good_evidence(status="implemented_unverified"),
            good_evidence(confidence="low"),
            good_evidence(kind="doc", tier=0),
            good_evidence(tier=0),
            good_evidence(excerpt=""),
        ):
            res = auditkit.compute_scores(sc, RUBRIC, evidence={"E-1": bad})
            self.assertEqual(res["scores"]["C"]["status"], "not_evaluated", msg=str(bad))
        # 引用了不存在的证据
        res = auditkit.compute_scores(sc, RUBRIC, evidence={})
        self.assertEqual(res["scores"]["C"]["status"], "not_evaluated")
        self.assertTrue(any("不存在" in m for m in res["scores"]["C"]["missing_review"]))

    def test_counted_deduction_requires_supporting_evidence(self):
        fq = ["真实问题", "有调用证据", "移除会坏", "无更简单替代", "维护成本高"]
        ref = {"attempts": ["复核调用路径后仍确认无必要"], "conclusion": "maintain"}
        sc = valid_scoring()
        sc["proportionality"]["oe"] = [{"id": "OE-1", "severity": "medium", "deduction": 6,
                                        "confidence": "high", "evidence": ["E-1"],
                                        "five_questions": fq, "refutation": ref}]
        # 证据只声明支持 underengineering，不能支撑 OE 扣分
        with self.assertRaises(auditkit.AuditError):
            auditkit.compute_scores(sc, RUBRIC, evidence={"E-1": good_evidence(supports=["underengineering"])})
        # 证据未确认 / 等级不足也不能支撑
        with self.assertRaises(auditkit.AuditError):
            auditkit.compute_scores(sc, RUBRIC, evidence={"E-1": good_evidence(status="implemented_unverified")})
        with self.assertRaises(auditkit.AuditError):
            auditkit.compute_scores(sc, RUBRIC, evidence={"E-1": good_evidence(supports=["overengineering"], tier=0)})
        # 合格证据才计入；review 需要两个方向，用两条证据分别支持
        sc["proportionality"]["review"]["evidence"] = ["E-1", "E-2"]
        res = auditkit.compute_scores(sc, RUBRIC, evidence={
            "E-1": good_evidence(supports=["overengineering"]),
            "E-2": good_evidence(id="E-2", supports=["underengineering"]),
        })
        self.assertEqual(res["scores"]["C"]["value"], 94.0)
        self.assertTrue(res["proportionality"]["oe"]["items"][0]["evidence_verified"])
        self.assertEqual(res["scores"]["C"]["review_evidence_verified"], True)


class BenchmarkCalibrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def test_calibration_template_and_no_fabricated_metrics(self):
        tpl = self.tmp / "calibration-template.json"
        out = run_json(self.home, "bench", "--calibration-template", str(tpl))
        self.assertEqual(out["cases"], 12)
        self.assertEqual(out["decisions"], 26)
        doc = json.loads(tpl.read_text(encoding="utf-8"))
        self.assertEqual(len(doc["decisions"]), 26)
        self.assertTrue(all(d["adjudication"] == "pending" for d in doc["decisions"]))
        self.assertEqual(doc["reviewer"], "")

        work = self.tmp / "benchwork"
        rep = run_json(self.home, "bench", "--run", str(work))
        j = rep["assertions"]["judgment"]
        self.assertEqual(j["total"], 26)
        self.assertEqual(j["pending"], 26)
        self.assertEqual(j["calibrated"], 0)
        self.assertEqual(j["uncalibrated"], 26)
        self.assertIsNone(j["pass_rate"])
        self.assertIsNone(j["calibrated_pass_rate"])
        self.assertEqual(j["calibration"]["status"], "not_provided")
        self.assertFalse(j["calibration_complete"])
        # require-calibrated 在未完成真实评测/独立复核校准时必须失败
        run_cli(self.home, "bench", "--run", str(work), "--require-calibrated", expect=1)

    def test_calibration_rejects_pending_artifact_and_accepts_independent_review(self):
        work = self.tmp / "benchwork"
        run_json(self.home, "bench", "--run", str(work))
        cal_pending = self.tmp / "cal-pending.json"
        cal_pending.write_text(json.dumps({
            "reviewer": "Jin", "reviewed_at": "2026-12-18T11:00:00+08:00",
            "decisions": [{"case": "doc-rich-impl-missing", "assertion": "rel-external",
                           "adjudication": "pass", "note": "看起来通过"}]}, ensure_ascii=False), encoding="utf-8")
        proc = run_cli(self.home, "bench", "--run", str(work), "--only", "doc-rich-impl-missing",
                       "--calibration", str(cal_pending), expect=2)
        self.assertIn("尚无真实审计产物", proc.stderr)

        # 提供真实产物后（该夹具由宿主 Agent 审计产出；测试仅模拟已存在报告），独立复核才生效
        state_audit = work / ".bench-home" / "audits" / "bench-fake-term"
        state_audit.mkdir(parents=True, exist_ok=True)
        (state_audit / "report.md").write_text(
            "# 报告\n\nCross-Agent Continuation Protocol 属于项目自定义术语，非行业标准。\n", encoding="utf-8")
        cal_ok = self.tmp / "cal-ok.json"
        cal_ok.write_text(json.dumps({
            "reviewer": "Jin", "reviewed_at": "2026-12-18T11:10:00+08:00",
            "method": "人工核对报告原文",
            "decisions": [{"case": "fake-authoritative-term", "assertion": "j1",
                           "adjudication": "pass", "note": "报告明确标注项目自定义、非行业标准"}]},
            ensure_ascii=False), encoding="utf-8")
        rep = run_json(self.home, "bench", "--run", str(work), "--only", "fake-authoritative-term",
                       "--calibration", str(cal_ok), "--require-calibrated")
        j = rep["assertions"]["judgment"]
        self.assertEqual(j["total"], 1)
        self.assertEqual(j["evaluated"], 1)
        self.assertEqual(j["pending"], 0)
        self.assertEqual(j["calibrated"], 1)
        self.assertEqual(j["pass_rate"], 1.0)
        self.assertEqual(j["calibrated_pass_rate"], 1.0)
        self.assertEqual(j["calibration_agreement"], 1.0)
        self.assertTrue(j["calibration_complete"])
        self.assertEqual(j["calibration"]["reviewer"], "Jin")
        self.assertEqual(j["calibration"]["decisions_total"], 1)

        # 复核裁定可与观测结果不一致，如实记录一致率
        cal_disagree = self.tmp / "cal-disagree.json"
        cal_disagree.write_text(json.dumps({
            "reviewer": "Jin", "reviewed_at": "2026-12-18T11:20:00+08:00",
            "decisions": [{"case": "fake-authoritative-term", "assertion": "j1",
                           "adjudication": "fail", "note": "独立复核认为报告仍把该术语称为标准"}]},
            ensure_ascii=False), encoding="utf-8")
        rep2 = json.loads(run_cli(self.home, "bench", "--run", str(work), "--only", "fake-authoritative-term",
                                  "--calibration", str(cal_disagree)).stdout)
        j2 = rep2["assertions"]["judgment"]
        self.assertEqual(j2["calibrated"], 1)
        self.assertEqual(j2["calibrated_pass_rate"], 0.0)
        self.assertEqual(j2["calibration_agreement"], 0.0)


class RollbackAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)
        self.p = self.tmp / "proj"
        write(self.p / "src" / "scoring.py", "VALUE = 1\n")
        write(self.p / "config.json", json.dumps({"mode": "safe"}))
        write(self.p / "notes" / "keep.txt", "keep this note\n")
        self.orig_scoring = (self.p / "src" / "scoring.py").read_text(encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _backup(self):
        run_json(self.home, "backup", "--slug", "scope", "--target", str(self.p), "--tag", "before")

    def _authorize(self, allowed_paths, **extra):
        entry = {"scope": "仅修改指定文件", "allowed_paths": allowed_paths,
                 "acceptance": ["仅授权范围内文件可被恢复"], "authorized_by": "Jin", **extra}
        auth = self.tmp / "auth.json"
        auth.write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
        return run_json(self.home, "authorize", "--slug", "scope", "--entry", str(auth))

    def test_modified_out_of_scope_file_is_not_restored_and_is_reported(self):
        self._backup()
        write(self.p / "src" / "scoring.py", "VALUE = 2  # AI 授权修改\n")
        user_config = json.dumps({"mode": "user-change"})
        write(self.p / "config.json", user_config)
        self._authorize(["src/scoring.py"])

        dry = run_json(self.home, "rollback", "--slug", "scope", "--target", str(self.p), "--tag", "before")
        self.assertEqual(dry["authorization_mode"], "scope")
        self.assertEqual(dry["restored"], ["src/scoring.py"])
        self.assertEqual(dry["restore_blocked_out_of_scope"], ["config.json"])
        self.assertEqual(dry["out_of_scope"]["restore"][0]["operation"], "restore_modified")
        self.assertEqual(dry["out_of_scope"]["restore"][0]["reason"], "not_in_allowed_paths")
        self.assertEqual(dry["out_of_scope"]["blocked_total"], 1)
        self.assertFalse(dry["out_of_scope"]["within_scope"])
        # dry-run 不改动任何文件
        self.assertEqual((self.p / "config.json").read_text(encoding="utf-8"), user_config)
        self.assertIn("AI 授权修改", (self.p / "src" / "scoring.py").read_text(encoding="utf-8"))

        res = run_json(self.home, "rollback", "--slug", "scope", "--target", str(self.p), "--tag", "before", "--confirm")
        self.assertEqual(res["restored"], ["src/scoring.py"])
        self.assertEqual(res["deleted"], [])
        self.assertEqual(res["restore_blocked_out_of_scope"], ["config.json"])
        self.assertEqual(res["restored_count"], 1)
        # 授权内文件被恢复；范围外 config.json 绝不被覆盖
        self.assertEqual((self.p / "src" / "scoring.py").read_text(encoding="utf-8"), self.orig_scoring)
        self.assertEqual((self.p / "config.json").read_text(encoding="utf-8"), user_config)
        self.assertNotIn("config.json", res["restored"])
        self.assertFalse(res["out_of_scope"]["within_scope"])
        self.assertFalse(res["digest_matches"])  # 范围外修改保留，快照摘要自然不一致

        report_path = self.home / "audits" / "scope" / "rollback-scope-report.json"
        # Windows runner 的 TEMP 可能是 8.3 短路径；与命令内部 resolve 后的路径等价比较。
        self.assertEqual(Path(res["scope_report"]).resolve(), report_path.resolve())
        self.assertTrue(report_path.exists())
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertFalse(report["within_scope"])
        self.assertEqual(report["restore_out_of_scope"][0]["path"], "config.json")
        self.assertEqual(report["restore_out_of_scope"][0]["operation"], "restore_modified")
        self.assertEqual(report["executed"]["restored"], ["src/scoring.py"])
        self.assertNotIn("config.json", report["executed"]["restored"])

    def test_deleted_out_of_scope_file_is_not_recreated(self):
        self._backup()
        write(self.p / "src" / "scoring.py", "VALUE = 2  # AI 授权修改\n")
        (self.p / "notes" / "keep.txt").unlink()  # 范围外删除
        self._authorize(["src/scoring.py"])

        res = run_json(self.home, "rollback", "--slug", "scope", "--target", str(self.p), "--tag", "before", "--confirm")
        self.assertEqual(res["restored"], ["src/scoring.py"])
        self.assertEqual(res["restore_blocked_out_of_scope"], ["notes/keep.txt"])
        self.assertEqual(res["out_of_scope"]["restore"][0]["operation"], "restore_deleted")
        self.assertEqual((self.p / "src" / "scoring.py").read_text(encoding="utf-8"), self.orig_scoring)
        # 范围外被删除的文件不得被恢复/重建
        self.assertFalse((self.p / "notes" / "keep.txt").exists())
        self.assertNotIn("notes/keep.txt", res["restored"])
        report = json.loads((self.home / "audits" / "scope" / "rollback-scope-report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["restore_out_of_scope"][0]["path"], "notes/keep.txt")
        self.assertEqual(report["restore_out_of_scope"][0]["operation"], "restore_deleted")
        self.assertNotIn("notes/keep.txt", report["executed"]["restored"])

    def test_no_or_invalid_authorization_blocks_destructive_rollback(self):
        self._backup()
        write(self.p / "src" / "scoring.py", "VALUE = 2  # user change\n")
        changed = (self.p / "src" / "scoring.py").read_text(encoding="utf-8")

        # 无授权：演练显示全部阻塞；确认直接拒绝，不改文件
        dry = run_json(self.home, "rollback", "--slug", "scope", "--target", str(self.p), "--tag", "before")
        self.assertEqual(dry["authorization_mode"], "missing")
        self.assertEqual(dry["restored"], [])
        self.assertEqual(dry["restore_blocked_out_of_scope"], ["src/scoring.py"])
        self.assertEqual(dry["out_of_scope"]["restore"][0]["reason"], "no_authorization")
        proc = run_cli(self.home, "rollback", "--slug", "scope", "--target", str(self.p), "--tag", "before", "--confirm", expect=2)
        self.assertIn("没有有效授权", proc.stderr)
        self.assertEqual((self.p / "src" / "scoring.py").read_text(encoding="utf-8"), changed)

        # 过期授权同样无效
        self._authorize(["src/scoring.py"], expires_at="2020-01-01T00:00:00+00:00")
        proc = run_cli(self.home, "rollback", "--slug", "scope", "--target", str(self.p), "--tag", "before", "--confirm", expect=2)
        self.assertIn("授权已过期", proc.stderr)
        self.assertEqual((self.p / "src" / "scoring.py").read_text(encoding="utf-8"), changed)

        # 显式整快照恢复授权必须带确认人
        run_cli(self.home, "rollback", "--slug", "scope", "--target", str(self.p), "--tag", "before",
                "--confirm", "--authorize-full-restore", expect=2)
        run_cli(self.home, "rollback", "--slug", "scope", "--target", str(self.p), "--tag", "before",
                "--confirm", "--authorized-by", "Jin", expect=2)
        # 显式整快照授权才允许全量恢复
        res = run_json(self.home, "rollback", "--slug", "scope", "--target", str(self.p), "--tag", "before",
                       "--confirm", "--authorize-full-restore", "--authorized-by", "Jin")
        self.assertEqual(res["authorization_mode"], "full_snapshot")
        self.assertEqual(res["full_restore_authorized_by"], "Jin")
        self.assertEqual(res["restored"], ["src/scoring.py"])
        self.assertEqual((self.p / "src" / "scoring.py").read_text(encoding="utf-8"), self.orig_scoring)


class PackagingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_dist_zip_excludes_pycache_and_pyc(self):
        out = self.tmp / "ai-audit-dist.zip"
        proc = subprocess.run([sys.executable, "-B", str(HOME / "tools" / "make_dist.py"), "--out", str(out)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        summary = json.loads(proc.stdout)
        self.assertTrue(out.exists())
        self.assertGreater(summary["files"], 10)
        with zipfile.ZipFile(out, "r") as zf:
            names = zf.namelist()
        self.assertTrue(names)
        self.assertTrue(all(n.startswith("ai-audit/") for n in names))
        self.assertFalse(any("__pycache__" in n.split("/") for n in names))
        self.assertFalse(any(n.lower().endswith((".pyc", ".pyo")) for n in names))
        self.assertTrue(any(n.endswith("tools/auditkit.py") for n in names))
        self.assertTrue(any(n.endswith("tools/auditlib/verification.py") for n in names))
        self.assertFalse(any("/audits/" in n for n in names))


class ModuleLayoutTests(unittest.TestCase):
    def test_modular_layout_and_backward_compatible_exports(self):
        mods = ["core", "audit", "scoring", "evaluation", "verification", "teaching", "benchmark", "cli"]
        for m in mods:
            self.assertTrue((HOME / "tools" / "auditlib" / f"{m}.py").exists(), msg=m)
        wrapper = (TOOL).read_text(encoding="utf-8")
        self.assertLess(len(wrapper.splitlines()), 90)
        self.assertIn("from auditlib.core import", wrapper)
        self.assertEqual(auditkit.TOOL_HOME, HOME)
        self.assertTrue(callable(auditkit.compute_scores))
        self.assertTrue(callable(auditkit.normalize_weights))
        self.assertTrue(callable(auditkit._iteration_decision))
        self.assertFalse((HOME / "tools" / "auditlib" / "core.py").read_text(encoding="utf-8").count("def cmd_verify"))


if __name__ == "__main__":
    unittest.main()
