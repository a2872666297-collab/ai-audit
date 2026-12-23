#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SARIF 2.1.0 导出测试：规则 ID、error/note 级别、仓库相对 URI、退出码。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME / "tools"))
from auditlib.core import AuditError  # noqa: E402
from auditlib.sarif import build_sarif, sarif_counts  # noqa: E402


def _rec(**overrides):
    rec = {
        "cr_id": "cr-20261224-000000-abcd", "slug": "app", "mode": "diff",
        "status": "collected", "created_at": "2026-12-24T00:00:00+08:00",
        "hard_checks": {"path_violations": [], "scope_violations": [], "secret_leaks": [],
                        "secret_leak_count": 0, "test_tampering": {"count": 0}},
        "verify": {"ran_after": True, "verify_passed": True, "regression_free": True,
                   "regressions": [], "package_regressions": [], "arch_hard_issues": [],
                   "verify_warnings": [], "arch_new_issues": [], "patch_error": None,
                   "target_unchanged": True, "sandbox_deleted": True},
        "rule_verdict": {"status": "PASS", "verdict": "approve", "basis": "deterministic_rules_v1",
                         "verified_by_tests": True, "reasons": []},
    }
    rec.update(overrides)
    return rec


class SarifTests(unittest.TestCase):
    def test_schema_rules_and_repo_relative_uri(self):
        rec = _rec()
        rec["files"] = [{"path": "src/changed.py"}, {"path": "../outside.py"}]
        rec["hard_checks"] = {
            "path_violations": ["../outside.py: 非法路径"],
            "scope_violations": ["scripts\\outside.py"],
            "secret_leaks": [{"file": "src/secret.py", "line": 12, "rule": "openai_style_key", "preview": "sk-...abc"}],
            "secret_leak_count": 1,
            "test_tampering": {"count": 2, "deleted_test_files": ["tests/test_a.py"],
                               "weakened_test_files": [{"path": "tests/test_b.py", "kind": "fewer_assertions"}]},
        }
        rec["verify"] = {**rec["verify"], "verify_passed": False, "regression_free": False,
                         "regressions": ["tests/test_a.py::test_old"], "package_regressions": ["pkg/broken"],
                         "patch_error": None, "arch_hard_issues": ["本次改动新增 import 循环依赖: a.py → b.py"],
                         "verify_warnings": ["耗时提示（非阻断）"], "arch_new_issues": ["新增 >400 行超大模块（线索）: big.py"]}
        rec["rule_verdict"] = {"status": "FAIL", "verdict": "reject", "reasons": ["沙盒新增失败测试"]}
        doc = build_sarif(rec)
        self.assertEqual(doc["version"], "2.1.0")
        self.assertIn("sarif-2.1.0", doc["$schema"])
        run = doc["runs"][0]
        self.assertEqual(run["tool"]["driver"]["name"], "ai-audit")
        self.assertEqual(run["properties"]["ruleStatus"], "FAIL")
        self.assertFalse(run["properties"]["semanticOpinionIncluded"])
        ids = {r["ruleId"] for r in run["results"]}
        for rid in ("AIAUD001", "AIAUD002", "AIAUD003", "AIAUD004", "AIAUD005", "AIAUD006", "AIAUD008", "AIAUD011", "AIAUD012"):
            self.assertIn(rid, ids)
        by_id = {}
        for r in run["results"]:
            by_id.setdefault(r["ruleId"], []).append(r)
        # error 级别由确定性层发出；verify_warning 只作 note，不阻断
        self.assertTrue(all(r["level"] == "error" for k, rows in by_id.items() for r in rows
                            if k not in {"AIAUD011", "AIAUD012"}))
        self.assertEqual(by_id["AIAUD011"][0]["level"], "note")
        self.assertEqual(by_id["AIAUD012"][0]["level"], "note")
        # 仓库相对、正斜杠的 URI；每条 result 都必须有 GitHub Code Scanning 要求的 physicalLocation
        for r in run["results"]:
            phys = [loc["physicalLocation"] for loc in r.get("locations") or [] if loc.get("physicalLocation")]
            self.assertTrue(phys, f"GitHub 要求每条 result 至少一个 physicalLocation: {r}")
            for loc in r.get("locations") or []:
                uri = (loc.get("physicalLocation") or {}).get("artifactLocation", {}).get("uri")
                if uri is not None:
                    self.assertNotIn("\\", uri)
                    self.assertFalse(uri.startswith("/") or ":" in uri)
        leak = by_id["AIAUD003"][0]["locations"][0]["physicalLocation"]
        self.assertEqual(leak["artifactLocation"]["uri"], "src/secret.py")
        self.assertEqual(leak["region"]["startLine"], 12)
        scope = by_id["AIAUD002"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        self.assertEqual(scope, "scripts/outside.py")
        # 非法路径本身不伪造定位：AIAUD001 用的是本次改动首个合法文件的评审级锚点，并明确标注
        anchor = by_id["AIAUD001"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        self.assertEqual(anchor, "src/changed.py")
        self.assertEqual(by_id["AIAUD001"][0]["properties"]["locationAnchor"], "review-level")
        self.assertIn("仅用于上传", by_id["AIAUD001"][0]["message"]["text"])
        all_uris = [loc["physicalLocation"]["artifactLocation"]["uri"]
                    for r in run["results"] for loc in r.get("locations") or [] if loc.get("physicalLocation")]
        self.assertNotIn("../outside.py", all_uris, "非法输入路径不能被当作定位 URI")
        self.assertEqual(by_id["AIAUD005"][0]["properties"]["locationAnchor"], "review-level")
        self.assertTrue(any("logicalLocations" in loc for loc in by_id["AIAUD005"][0]["locations"]))
        self.assertEqual(run["properties"]["locationAnchorUri"], "src/changed.py")
        self.assertEqual(run["tool"]["driver"]["rules"][0]["helpUri"].startswith("https://"), True)

    def test_pass_has_no_error_and_counts_zero(self):
        doc = build_sarif(_rec())
        self.assertEqual(doc["runs"][0]["results"], [])
        self.assertEqual(sarif_counts(doc)["error"], 0)
        self.assertEqual(doc["runs"][0]["properties"]["ruleStatus"], "PASS")

    def test_blocked_is_error_so_ci_fails_closed(self):
        rec = _rec(rule_verdict={"status": "BLOCKED", "verdict": "insufficient_evidence",
                                  "reasons": ["尚未完成沙盒回归验证（verify.ran_after != true）"]})
        rec["verify"] = {"ran_after": False, "verify_passed": False, "regression_free": None}
        doc = build_sarif(rec)
        rows = doc["runs"][0]["results"]
        self.assertTrue(any(r["ruleId"] == "AIAUD009" and r["level"] == "error" for r in rows), rows)
        blocked = [r for r in rows if r["ruleId"] == "AIAUD009"][0]
        # 无改动文件时的兜底物理锚点；真实上传可用 --anchor-uri 覆盖
        self.assertEqual(blocked["locations"][0]["physicalLocation"]["artifactLocation"]["uri"], "README.md")
        custom = build_sarif(rec, anchor_uri="docs/report.md")
        self.assertEqual(custom["runs"][0]["results"][0]["locations"][0]["physicalLocation"]
                         ["artifactLocation"]["uri"], "docs/report.md")
        with self.assertRaises(AuditError):
            build_sarif(rec, anchor_uri="../outside.md")

    def test_cli_writes_sarif_and_returns_gate_exit_code(self):
        from _cli_runner import run_cli_fast
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            home = tmp / "home"
            cdir = home / "audits" / "app" / "change-reviews"
            cdir.mkdir(parents=True)
            cr_id = "cr-20261224-000000-abcd"
            rec = _rec()
            rec["rule_verdict"] = {"status": "BLOCKED", "verdict": "insufficient_evidence",
                                    "reasons": ["尚未完成沙盒回归验证（verify.ran_after != true）"],
                                    "basis": "deterministic_rules_v1", "verified_by_tests": False}
            (cdir / f"{cr_id}.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            out = tmp / "out.sarif"
            proc = run_cli_fast(home, "sarif", "--slug", "app", "--cr-id", cr_id, "--out", str(out), expect=1)
            summary = json.loads(proc.stdout)
            self.assertTrue(summary["failed"])
            self.assertEqual(summary["counts"]["error"], 1)
            doc = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(doc["version"], "2.1.0")
            self.assertEqual(doc["runs"][0]["results"][0]["ruleId"], "AIAUD009")
            # --fail-on none 只导出不阻断
            proc2 = run_cli_fast(home, "sarif", "--slug", "app", "--cr-id", cr_id, "--out", str(out), "--fail-on", "none", expect=0)
            self.assertFalse(json.loads(proc2.stdout)["failed"])


if __name__ == "__main__":
    unittest.main()
