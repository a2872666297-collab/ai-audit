#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SonarQube 体检灯回归：只读线索、不计分不进门禁、退出码恒 0、失败关闭、Token/密钥不落盘。"""

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME / "tools"))
sys.path.insert(0, str(HOME / "tests"))

from _cli_runner import run_cli_fast  # noqa: E402
from auditlib.core import AuditError, walk_and_hash  # noqa: E402
from auditlib.sarif import build_sarif  # noqa: E402
from auditlib.change_review_core import collect_change_review, load_review  # noqa: E402
from auditlib.change_adjudicate import adjudicate_change_review  # noqa: E402
from auditlib.sonar import (  # noqa: E402
    fetch_sonar_issues, summarize_sonar_payload,
)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def issue(key: str, comp: str, itype: str, sev: str = "MAJOR", rule: str = "python:S1000",
          message: str = "sample message", status: str = "OPEN", **extra) -> dict:
    d = {
        "key": key, "component": comp, "type": itype, "severity": sev,
        "rule": rule, "message": message, "status": status, "line": 12,
    }
    d.update(extra)
    return d


def payload(issues, project="demo", total=None) -> dict:
    comps = {}
    for it in issues:
        c = it.get("component", "")
        if ":" in c:
            key, rel = c.split(":", 1)
            if not rel.startswith(".."):
                comps[c] = {"key": c, "qualifier": "FIL", "path": rel}
    return {
        "total": len(issues) if total is None else total,
        "paging": {"pageIndex": 1, "pageSize": 500, "total": len(issues) if total is None else total},
        "issues": issues,
        "components": list(comps.values()),
    }


class SonarLightLogicTests(unittest.TestCase):
    def _sum(self, data, **kw):
        return summarize_sonar_payload(data, slug="demo", source_kind="test", source_label="unit", **kw)

    def test_vulnerability_on_source_is_red_and_test_bugs_excluded_from_basis(self):
        data = payload([
            issue("k1", "demo:src/web.py", "VULNERABILITY", "CRITICAL", "python:S5131"),
            issue("k2", "demo:src/web.py", "CODE_SMELL", "BLOCKER", "python:S3516"),
            issue("k3", "demo:tests/test_a.py", "BUG", "MAJOR", "python:S3923"),
            issue("k4", "demo:tests/test_b.py", "BUG", "MAJOR", "python:S1244"),
        ])
        out = self._sum(data)
        self.assertEqual(out["light"]["level"], "red")
        self.assertEqual(out["light"]["exit_code"], 0)
        self.assertTrue(out["light"]["not_a_gate"])
        self.assertEqual(out["source_issues"]["by_type"]["VULNERABILITY"], 1)
        self.assertEqual(out["source_issues"]["by_type"]["CODE_SMELL"], 1)
        self.assertEqual(out["source_issues"]["by_type"]["BUG"], 0)
        self.assertEqual(out["test_file_issues"]["by_type"]["BUG"], 2)
        self.assertTrue(out["other_accounting"]["invariant_check"])

    def test_reproduces_real_scan_13_blocker_smells_and_test_bugs_stay_green(self):
        issues = [
            issue(f"s{i}", f"demo:tools/cmd_{i % 5}.py", "CODE_SMELL", "BLOCKER", "python:S3516",
                  "Methods should not return the same value")
            for i in range(13)
        ] + [
            issue(f"c{i}", f"demo:tools/auditlib/m{i % 4}.py", "CODE_SMELL", "CRITICAL", "python:S3776",
                  "Refactor this function to reduce its Cognitive Complexity")
            for i in range(129)
        ] + [
            issue("b1", "demo:tests/test_auditkit.py", "BUG", "MAJOR", "python:S1244"),
            issue("b2", "demo:tests/test_review_gate.py", "BUG", "MAJOR", "python:S3923"),
        ]
        out = self._sum(payload(issues))
        self.assertEqual(out["light"]["level"], "green")
        self.assertEqual(out["source_issues"]["by_type"]["BUG"], 0)
        self.assertEqual(out["source_issues"]["by_type"]["VULNERABILITY"], 0)
        self.assertEqual(out["test_file_issues"]["by_type"]["BUG"], 2)
        self.assertEqual(out["noise_cues"]["s3516_same_return_value"]["loaded_source_count"], 13)
        self.assertEqual(out["noise_cues"]["s3776_cognitive_complexity"]["loaded_source_count"], 129)
        self.assertEqual(len(out["noise_cues"]["s3516_same_return_value"]["sample_locations"]), 3)

    def test_yellow_on_source_bug_and_ranking_prefers_bug_over_many_smells(self):
        issues = [issue("b1", "demo:src/b.py", "BUG", "MINOR", "python:S1244")]
        issues += [issue(f"s{i}", "demo:src/a.py", "CODE_SMELL", "BLOCKER", "python:S3776") for i in range(50)]
        out = self._sum(payload(issues))
        self.assertEqual(out["light"]["level"], "yellow")
        self.assertEqual(out["top_source_files"][0]["path"], "src/b.py")
        self.assertEqual(out["top_source_files"][0]["bug"], 1)
        self.assertEqual(out["top_source_files"][1]["path"], "src/a.py")
        self.assertEqual(out["top_source_files"][1]["code_smell"], 50)

    def test_partial_input_gives_gray_never_green_but_keeps_known_red(self):
        one_smell = payload([issue("s1", "demo:src/a.py", "CODE_SMELL")], total=800)
        out = self._sum(one_smell)
        self.assertFalse(out["source"]["details_complete"])
        self.assertEqual(out["light"]["level"], "gray")

        one_vuln = payload([issue("v1", "demo:src/a.py", "VULNERABILITY")], total=800)
        out2 = self._sum(one_vuln)
        self.assertFalse(out2["source"]["details_complete"])
        self.assertEqual(out2["light"]["level"], "red")

    def test_resolved_closed_dedup_and_unsafe_paths_and_secret_redaction(self):
        secret = "sk-" + "A" * 32
        issues = [
            issue("a", "demo:src/ok.py", "BUG", message=f"leak password = \"{secret}\""),
            issue("a", "demo:src/ok.py", "BUG"),  # 同 key 重复页重叠，应去重
            issue("c1", "demo:src/closed.py", "BUG", status="CLOSED"),
            issue("c2", "demo:src/closed.py", "BUG", resolved=True),
            issue("c3", "demo:src/closed.py", "BUG", resolution="FALSE_POSITIVE"),
            issue("bad1", "demo:../../outside.py", "VULNERABILITY"),
            issue("bad2", "demo:C:/Windows/win.ini", "VULNERABILITY"),
        ]
        out = self._sum(payload(issues))
        self.assertEqual(out["source"]["duplicate_keys_skipped"], 1)
        self.assertEqual(out["other_accounting"]["resolved_excluded"], 3)
        self.assertEqual(out["other_accounting"]["unmapped_path_active"], 2)
        self.assertTrue(out["other_accounting"]["invariant_check"])
        self.assertEqual(out["source_issues"]["by_type"]["BUG"], 1)
        self.assertEqual(out["light"]["level"], "red")  # 未映射 VULNERABILITY 也不能漏给绿灯/黄灯
        self.assertEqual(out["other_accounting"]["unmapped_by_type"]["VULNERABILITY"], 2)
        self.assertNotIn(secret, json.dumps(out, ensure_ascii=False))
        self.assertIn("[REDACTED]", out["top_rules"][0]["sample_message"])
        for f in out["top_source_files"]:
            self.assertNotIn("..", f["path"])
            self.assertNotIn(":", f["path"])

    def test_hotspot_overlap_and_target_existence(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            home = base / "home"
            target = base / "target"
            write(home / "audits" / "demo" / "hotspots.json", json.dumps({
                "available": True,
                "hotspots": [{"path": "src/a.py", "hotspot_rank_index": 42.0, "commit_count": 9, "current_loc": 300}],
            }))
            write(target / "src" / "a.py", "x = 1\n")
            data = payload([
                issue("b1", "demo:src/a.py", "BUG"),
                issue("b2", "demo:src/missing.py", "BUG"),
            ])
            out = self._sum(data, target=target.resolve(), home=home.resolve())
            self.assertTrue(out["hotspot_overlap"]["available"])
            self.assertEqual(out["hotspot_overlap"]["files"][0]["path"], "src/a.py")
            exists = {f["path"]: f["exists_in_target"] for f in out["top_source_files"]}
            self.assertEqual(exists, {"src/a.py": True, "src/missing.py": False})


class _FakeResp:
    def __init__(self, obj: dict):
        self._raw = json.dumps(obj).encode("utf-8")

    def read(self, n=-1):
        return self._raw if n is None or n < 0 else self._raw[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        return None


class SonarFetchAndCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.target = self.tmp / "target"
        self.home.mkdir()
        self.target.mkdir()
        write(self.target / "README.md", "# demo\n")
        write(self.target / "src" / "a.py", "x = 1\n")
        import subprocess
        for cmd in (["git", "init", "-q"], ["git", "config", "user.email", "t@t"],
                    ["git", "config", "user.name", "t"], ["git", "add", "-A"], ["git", "commit", "-qm", "init"]):
            subprocess.run(cmd, cwd=str(self.target), check=True, capture_output=True)
        write(self.target / "src" / "a.py", "x = 2\n")

    def tearDown(self):
        self._tmp.cleanup()

    def _write_input(self, data, name="issues.json") -> Path:
        p = self.tmp / name
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return p

    def test_cli_red_exit_zero_target_unchanged_and_gate_sarif_untouched(self):
        rec = collect_change_review(self.home, target_arg=str(self.target), goal="demo change")
        cr_id = rec["cr_id"]
        slug = rec["slug"]
        before_adj = adjudicate_change_review(self.home, slug, cr_id)
        before_rec = load_review(self.home, slug, cr_id)
        before_sarif = build_sarif(before_rec)
        before_hash = walk_and_hash(self.target)[1]

        f = self._write_input(payload([
            issue("v1", f"{slug}:src/a.py", "VULNERABILITY", "CRITICAL"),
        ]))
        p = run_cli_fast(self.home, "sonar", "--slug", slug, "--input", str(f), "--target", str(self.target))
        view = json.loads(p.stdout)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(view["light"]["level"], "red")
        self.assertTrue(view["advisory_only"])
        self.assertFalse(view["affects_scores"])
        self.assertFalse(view["affects_gate"])
        self.assertFalse(view["affects_sarif"])
        self.assertFalse(view["affects_adjudicate"])
        self.assertTrue((self.home / "audits" / slug / "sonar.json").is_file())

        self.assertEqual(walk_and_hash(self.target)[1], before_hash, "被扫项目必须保持只读")
        self.assertEqual(load_review(self.home, slug, cr_id), before_rec, "不得改动评审档案文件")
        after_adj = adjudicate_change_review(self.home, slug, cr_id)
        self.assertEqual(after_adj["status"], before_adj["status"])
        self.assertEqual(after_adj["basis"], before_adj["basis"])
        self.assertEqual(build_sarif(load_review(self.home, slug, cr_id)), before_sarif)

    def test_cli_fail_closed_on_missing_bad_or_partial_json_and_bad_args(self):
        good = self._write_input(payload([issue("s1", "demo:src/a.py", "CODE_SMELL")]), "good.json")
        p = run_cli_fast(self.home, "sonar", "--slug", "demo", "--input", str(good))
        self.assertEqual(json.loads(p.stdout)["light"]["level"], "green")
        out_file = self.home / "audits" / "demo" / "sonar.json"
        before_text = out_file.read_text(encoding="utf-8")

        run_cli_fast(self.home, "sonar", "--slug", "demo", "--input", str(self.tmp / "nope.json"), expect=2)
        bad_json = self.tmp / "bad.json"
        write(bad_json, "{broken")
        run_cli_fast(self.home, "sonar", "--slug", "demo", "--input", str(bad_json), expect=2)
        missing_issues = self._write_input({"total": 0}, "missing.json")
        run_cli_fast(self.home, "sonar", "--slug", "demo", "--input", str(missing_issues), expect=2)
        self.assertEqual(out_file.read_text(encoding="utf-8"), before_text, "失败时不得覆盖上一份有效结果")

        run_cli_fast(self.home, "sonar", "--slug", "demo", expect=2)
        run_cli_fast(self.home, "sonar", "--slug", "demo", "--input", str(good),
                     "--url", "http://localhost:9000", expect=2)
        run_cli_fast(self.home, "sonar", "--slug", "demo", "--url", "http://localhost:9000", expect=2)
        run_cli_fast(self.home, "sonar", "--slug", "demo", "--input", str(good), "--limit", "0", expect=2)
        run_cli_fast(self.home, "sonar", "--slug", "demo", "--input", str(good), "--limit", "101", expect=2)

    def test_url_validation_rejects_credentials_and_non_http_without_network(self):
        calls = []

        def spy(req, timeout=15):
            calls.append(req)
            raise AssertionError("invalid URL must fail before any network call")

        for bad in ("http://admin:pw@localhost:9000", "file:///tmp/x", "ftp://localhost:9000", "not-a-url"):
            with self.assertRaises(AuditError):
                fetch_sonar_issues(bad, "proj", opener=spy)
        with self.assertRaises(AuditError):
            fetch_sonar_issues("http://localhost:9000", "bad key with spaces", opener=spy)
        with self.assertRaises(AuditError):
            fetch_sonar_issues("http://localhost:9000", "proj", token_env="NOT VALID; DROP", opener=spy)
        self.assertEqual(calls, [])

    def test_live_fetch_paginates_reads_type_totals_and_never_records_token(self):
        token = "squ_" + "B" * 40
        seen_urls = []
        seen_auth = []

        # 全库 1200 条未解决：前 600 条全是 src 下的 CODE_SMELL，其余在后页未拉取
        all_items = [
            issue(f"key-{i:04d}", "proj:src/a.py" if i < 600 else "proj:src/late.py",
                  "VULNERABILITY" if i == 1000 else "CODE_SMELL", rule="python:S3776")
            for i in range(1200)
        ]

        def opener(req, timeout=15):
            from urllib.parse import parse_qs, urlsplit
            seen_urls.append(req.full_url)
            seen_auth.append(req.headers.get("Authorization"))
            qs = parse_qs(urlsplit(req.full_url).query)
            self_test = self
            self_test.assertEqual(qs.get("resolved"), ["false"])
            self_test.assertEqual(qs.get("componentKeys"), ["proj"])
            ps = int(qs.get("ps", ["500"])[0])
            p = int(qs.get("p", ["1"])[0])
            types = qs.get("types", [None])[0]
            if ps == 1 and types:
                t_total = 1 if types == "VULNERABILITY" else (1199 if types == "CODE_SMELL" else 0)
                return _FakeResp({"total": t_total, "issues": [all_items[1000]] if types == "VULNERABILITY" else []})
            start = (p - 1) * ps
            chunk = all_items[start:start + ps]
            return _FakeResp({"total": 1200, "issues": chunk, "components": []})

        with self._patch_env("SONAR_TOKEN", token):
            p_out, s_totals, meta = fetch_sonar_issues(
                "http://localhost:9000/sonar/", "proj", max_issues=600, opener=opener,
            )
        self.assertEqual(len(p_out["issues"]), 600)
        self.assertEqual(s_totals, {"BUG": 0, "VULNERABILITY": 1, "CODE_SMELL": 1199})
        self.assertEqual(sum(1 for u in seen_urls if "ps=500" in u), 2)
        expected_auth = "Basic " + base64.b64encode(f"{token}:".encode()).decode()
        self.assertTrue(all(h == expected_auth for h in seen_auth))
        self.assertFalse(meta["token_recorded"])
        self.assertNotIn(token, json.dumps(meta))

        out = summarize_sonar_payload(
            p_out, slug="demo", source_kind="live_api", source_label=meta["base_url"],
            server_type_totals=s_totals, fetch_meta=meta,
        )
        # 第 1000 条漏洞在未加载页：已加载源码无 VULN/BUG 且明细未看全 → 灰灯，绝不误给绿灯
        self.assertFalse(out["source"]["details_complete"])
        self.assertEqual(out["light"]["level"], "gray")
        self.assertEqual(out["source"]["server_type_totals_unresolved_all_files"]["VULNERABILITY"], 1)
        self.assertNotIn(token, json.dumps(out))

    def test_cli_live_http_error_is_clean_exit_2_and_token_safe(self):
        def opener(req, timeout=15):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", hdrs=None, fp=io.BytesIO(b"denied"))

        import auditlib.sonar as sonar_mod
        orig = sonar_mod.fetch_sonar_issues
        secret = "squ_" + "C" * 40
        try:
            def wrapped(*a, **kw):
                kw["opener"] = opener
                return orig(*a, **kw)
            sonar_mod.fetch_sonar_issues = wrapped
            proc = run_cli_fast(self.home, "sonar", "--slug", "demo", "--url", "http://127.0.0.1:9000",
                                "--project-key", "proj", expect=2, extra_env={"SONAR_TOKEN": secret})
            self.assertIn("401", proc.stderr)
            self.assertNotIn(secret, proc.stderr + proc.stdout)
        finally:
            sonar_mod.fetch_sonar_issues = orig

    def _patch_env(self, key: str, value: str):
        import contextlib
        import os

        @contextlib.contextmanager
        def cm():
            old = os.environ.get(key)
            os.environ[key] = value
            try:
                yield
            finally:
                if old is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old
        return cm()


class SonarDocsAndIsolationTests(unittest.TestCase):
    def test_scoring_validate_sarif_do_not_read_sonar_json(self):
        for rel in ("scoring.py", "scoring_engine.py", "scoring_validate.py",
                    "scoring_validate_cmd.py", "sarif.py", "change_adjudicate.py"):
            text = (HOME / "tools" / "auditlib" / rel).read_text(encoding="utf-8")
            self.assertNotIn("sonar.json", text, f"{rel} 不得读取体检灯文件")
            self.assertNotIn("auditlib.sonar", text, f"{rel} 不得依赖体检灯模块")

    def test_docs_and_skill_mention_health_light_boundaries(self):
        doc = (HOME / "docs" / "竞品吸收-首版.md").read_text(encoding="utf-8")
        for phrase in ("auditkit sonar", "体检灯", "advisory_only: true", "SONAR_TOKEN", "Docker", "不等于安全"):
            self.assertIn(phrase, doc)
        ref = (HOME / "docs" / "命令参考.md").read_text(encoding="utf-8")
        self.assertIn("`sonar`", ref)
        skill = (HOME / "skills" / "ai-audit" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("auditkit sonar", skill)


class SonarHardeningTests(unittest.TestCase):
    """独立只读复核（independent-reviewer-sonar-01）发现项的回归测试。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def _sum(self, data, **kw):
        return summarize_sonar_payload(data, slug="demo", source_kind="test", source_label="unit", **kw)

    def _write_input(self, data, name="h.json") -> Path:
        p = self.tmp / name
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return p

    def test_unmapped_vuln_red_unmapped_bug_yellow_unmapped_smell_green(self):
        v = self._sum(payload([issue("u1", "p:/abs/src/a.py", "VULNERABILITY")]))
        self.assertEqual(v["light"]["level"], "red")
        self.assertEqual(v["other_accounting"]["unmapped_by_type"]["VULNERABILITY"], 1)
        self.assertIn("路径未能映射", v["light"]["reason"])

        b = self._sum(payload([issue("u2", "p:../src/a.py", "BUG")]))
        self.assertEqual(b["light"]["level"], "yellow")

        sm = self._sum(payload([issue("u3", "p:../src/a.py", "CODE_SMELL")]))
        self.assertEqual(sm["light"]["level"], "green")
        self.assertEqual(sm["other_accounting"]["unmapped_path_active"], 1)
        self.assertTrue(sm["other_accounting"]["invariant_check"])

    def test_colon_project_key_and_page2_components_never_misroute_vuln(self):
        from urllib.parse import parse_qs, urlsplit

        page1_items = [issue(f"p1-{i}", f"a:b:src/m{i}.py", "CODE_SMELL") for i in range(500)]
        page2_items = [issue("p2-vuln", "a:b:src/vuln.py", "VULNERABILITY", project="a:b")]

        def run_case(include_page2_components: bool):
            def opener(req, timeout=15):
                qs = parse_qs(urlsplit(req.full_url).query)
                ps, p = int(qs["ps"][0]), int(qs["p"][0])
                if ps == 1:
                    t = qs.get("types", [""])[0]
                    return _FakeResp({"total": 1 if t == "VULNERABILITY" else (500 if t == "CODE_SMELL" else 0), "issues": []})
                if p == 1:
                    comps = [{"key": it["component"], "qualifier": "FIL", "path": it["component"].split(":", 1)[1]}
                             for it in page1_items] if include_page2_components else []
                    # 第 1 页即使不给 components，也必须能靠 project_key='a:b' 精确还原
                    return _FakeResp({"total": 501, "issues": page1_items, "components": comps})
                comps2 = [{"key": "a:b:src/vuln.py", "qualifier": "FIL", "path": "src/vuln.py"}] if include_page2_components else []
                return _FakeResp({"total": 501, "issues": page2_items, "components": comps2})

            pl, totals, meta = fetch_sonar_issues("http://localhost:9000", "a:b", opener=opener)
            self.assertEqual(len(pl["issues"]), 501, "缺 key 的去重不得误杀不同 key 的同结构项")
            out = self._sum(pl, project_key="a:b", server_type_totals=totals, fetch_meta=meta)
            self.assertEqual(out["other_accounting"]["unmapped_path_active"], 0)
            self.assertEqual(out["source_issues"]["by_type"]["VULNERABILITY"], 1)
            self.assertEqual(out["top_source_files"][0]["path"], "src/vuln.py")
            self.assertEqual(out["light"]["level"], "red")
            self.assertTrue(out["source"]["details_complete"])

        run_case(include_page2_components=True)
        run_case(include_page2_components=False)

    def test_accepted_with_resolved_false_is_unresolved_and_resolved_flag_wins(self):
        a = self._sum(payload([issue("k1", "demo:src/a.py", "VULNERABILITY", status="ACCEPTED", resolved=False)]))
        self.assertEqual(a["light"]["level"], "red")
        self.assertEqual(a["other_accounting"]["resolved_excluded"], 0)

        b = self._sum(payload([issue("k1", "demo:src/a.py", "VULNERABILITY", status="ACCEPTED", resolved=True)]))
        self.assertEqual(b["light"]["level"], "green")
        self.assertEqual(b["other_accounting"]["resolved_excluded"], 1)

        c = self._sum(payload([issue("k1", "demo:src/a.py", "CODE_SMELL", status="OPEN")]))  # 无 resolved 字段回退 status
        self.assertEqual(c["source_issues"]["by_type"]["CODE_SMELL"], 1)

    def test_cli_bad_ipv6_port_non_ascii_and_permission_all_exit_2_no_overwrite(self):
        good = self._write_input(payload([issue("s1", "demo:src/a.py", "CODE_SMELL")]), "ok.json")
        run_cli_fast(self.home, "sonar", "--slug", "demo", "--input", str(good))
        out_file = self.home / "audits" / "demo" / "sonar.json"
        before = out_file.read_text(encoding="utf-8")

        for bad_url in ("http://[::1", "http://localhost:99999", "http://localhost:9000/中文", "http://localhost:9000/a b"):
            run_cli_fast(self.home, "sonar", "--slug", "demo", "--url", bad_url, "--project-key", "demo", expect=2)

        import auditlib.sonar as sonar_mod
        orig_read = Path.read_text

        def denied(self_path, *a, **kw):
            if str(self_path).endswith("ok.json"):
                raise PermissionError("mock access denied")
            return orig_read(self_path, *a, **kw)

        Path.read_text = denied
        try:
            run_cli_fast(self.home, "sonar", "--slug", "demo", "--input", str(good), expect=2)
        finally:
            Path.read_text = orig_read
        self.assertEqual(out_file.read_text(encoding="utf-8"), before)

    def test_incomplete_read_bad_server_json_and_http_errors_exit_2(self):
        import http.client
        import auditlib.sonar as sonar_mod

        class BadReadResp:
            def read(self, n=-1):
                raise http.client.IncompleteRead(b"abc", 10)

            def close(self):
                pass

        def opener_incomplete(req, timeout=15):
            return BadReadResp()

        with self.assertRaises(AuditError):
            sonar_mod._http_get_issues("http://localhost:9000", {}, None, 5, opener=opener_incomplete)

        class StubOpener:
            def __init__(self, fn):
                self._fn = fn

            def open(self, req, timeout=15):
                return self._fn(req, timeout)

        orig_def = sonar_mod._default_opener
        try:
            sonar_mod._default_opener = lambda: StubOpener(opener_incomplete)
            run_cli_fast(self.home, "sonar", "--slug", "demo", "--url", "http://127.0.0.1:9000",
                         "--project-key", "demo", expect=2)
            sonar_mod._default_opener = lambda: StubOpener(lambda req, timeout=15: _FakeResp({"total": 1}))  # 缺 issues
            run_cli_fast(self.home, "sonar", "--slug", "demo", "--url", "http://127.0.0.1:9000",
                         "--project-key", "demo", expect=2)
        finally:
            sonar_mod._default_opener = orig_def

    def test_real_loopback_redirect_cross_origin_blocks_token_same_origin_works(self):
        import os
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        token = "squ_" + "D" * 36
        hits_b = []
        same_auth_headers = []

        class HandlerB(BaseHTTPRequestHandler):
            def do_GET(self):
                hits_b.append((self.path, self.headers.get("Authorization")))
                body = json.dumps({"total": 0, "issues": []}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv_b = HTTPServer(("127.0.0.1", 0), HandlerB)
        port_b = srv_b.server_address[1]
        threading.Thread(target=srv_b.serve_forever, daemon=True).start()

        class HandlerCross(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{port_b}/stolen")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        srv_cross = HTTPServer(("127.0.0.1", 0), HandlerCross)
        threading.Thread(target=srv_cross.serve_forever, daemon=True).start()

        class HandlerSame(BaseHTTPRequestHandler):
            def do_GET(self):
                same_auth_headers.append(self.headers.get("Authorization"))
                if "_redir=1" not in self.path:
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{srv_same.server_address[1]}/real?_redir=1")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = json.dumps({"total": 0, "issues": []}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv_same = HTTPServer(("127.0.0.1", 0), HandlerSame)
        threading.Thread(target=srv_same.serve_forever, daemon=True).start()

        import auditlib.sonar as sm
        old_tok = os.environ.get("SONAR_TOKEN")
        os.environ["SONAR_TOKEN"] = token
        try:
            # 1) 跨源（不同端口）302：拒绝跟随，目标服务器 B 收不到任何请求
            with self.assertRaises(AuditError) as ctx:
                sm.fetch_sonar_issues(f"http://127.0.0.1:{srv_cross.server_address[1]}", "proj")
            self.assertIn("重定向", str(ctx.exception))
            self.assertEqual(hits_b, [], "跨源重定向目标服务器绝不应收到任何带 token 的请求")

            # 2) 同源 302：跟随跳转并保留 Authorization，正常取回数据与三类精确总数
            same_data, totals, _ = sm.fetch_sonar_issues(f"http://127.0.0.1:{srv_same.server_address[1]}", "proj")
            self.assertEqual(same_data["total"], 0)
            self.assertEqual(totals, {"BUG": 0, "VULNERABILITY": 0, "CODE_SMELL": 0})
            self.assertTrue(same_auth_headers and all(h is not None for h in same_auth_headers))

            # 3) https -> http 降级拒绝（直接测 handler，不真发 HTTPS）
            https_req = urllib.request.Request("https://localhost:9000/api/issues/search?x=1")
            with self.assertRaises(AuditError):
                sm._SameOriginRedirectHandler().redirect_request(
                    https_req, None, 302, "Found", {}, "http://localhost:9000/api/issues/search?x=1",
                )
        finally:
            if old_tok is None:
                os.environ.pop("SONAR_TOKEN", None)
            else:
                os.environ["SONAR_TOKEN"] = old_tok
            for s in (srv_same, srv_cross, srv_b):
                s.shutdown()
                s.server_close()

    def test_missing_key_dedup_and_total_zero_green(self):
        items = [{"component": "demo:src/a.py", "type": "CODE_SMELL", "status": "OPEN", "message": "m"}]
        data = {"total": 3, "issues": items * 3}
        out = self._sum(data)
        self.assertEqual(out["source"]["issues_loaded_unique"], 1)
        self.assertEqual(out["source"]["duplicate_keys_skipped"], 2)
        self.assertFalse(out["source"]["details_complete"])
        self.assertEqual(out["light"]["level"], "gray")

        zero = self._sum({"total": 0, "issues": []})
        self.assertTrue(zero["source"]["details_complete"])
        self.assertEqual(zero["light"]["level"], "green")

        # --input 带 --project-key 提示也能正确剥含冒号前缀
        f = self._write_input({"total": 1, "issues": [issue("k", "a:b:src/v.py", "VULNERABILITY")]}, "no-comps.json")
        p = run_cli_fast(self.home, "sonar", "--slug", "demo", "--input", str(f), "--project-key", "a:b")
        self.assertEqual(json.loads(p.stdout)["light"]["level"], "red")

    def test_deeply_nested_json_raises_auditerror_exit_2(self):
        import unittest.mock as mock
        from auditlib.sonar import _http_get_issues, read_sonar_input_file

        f = self.tmp / "deep.json"
        f.write_text('{"issues": []}', encoding="utf-8")

        # A) 确定性测 RecursionError 分支：mock json.loads 抛 RecursionError（不赌各平台 C 栈深度阈值）
        with mock.patch("json.loads", side_effect=RecursionError("maximum recursion depth exceeded")):
            with self.assertRaises(AuditError):
                read_sonar_input_file(str(f))

            class DeepResp:
                def read(self, n=-1):
                    return b'{"issues": []}'

                def close(self):
                    pass

            with self.assertRaises(AuditError):
                _http_get_issues("http://localhost:9000", {}, None, 5, opener=lambda req, timeout=15: DeepResp())
            run_cli_fast(self.home, "sonar", "--slug", "demo", "--input", str(f), expect=2)

        # B) 真实可解析的嵌套 JSON（500 层，任何平台 C 栈都能正常解析），issues 元素不是 dict → CLI 退出码 2 且不覆盖旧结果
        good = self.tmp / "valid.json"
        good.write_text(json.dumps(payload([issue("s1", "demo:src/a.py", "CODE_SMELL")])), encoding="utf-8")
        run_cli_fast(self.home, "sonar", "--slug", "demo", "--input", str(good))
        out_file = self.home / "audits" / "demo" / "sonar.json"
        before = out_file.read_text(encoding="utf-8")

        valid_deep = '{"total": 1, "issues": ' + '[' * 500 + ']' * 500 + '}'
        json.loads(valid_deep)  # 验证它确实是合法 JSON，不依赖解析器爆栈

        f.write_text(valid_deep, encoding="utf-8")
        run_cli_fast(self.home, "sonar", "--slug", "demo", "--input", str(f), expect=2)
        self.assertEqual(out_file.read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
