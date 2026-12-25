#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.17.0 调研候选回归测试：MCP/Skill 扩展面线索与外层 harness/评测严谨性线索。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOME / "tools"))

from auditlib.agent_practice import CUE_SPECS, agent_practice_payload  # noqa: E402
from auditlib.agentguard import build_agentchecks, summarize_coding_agent_surface  # noqa: E402
from auditlib.agentguard_supply import (  # noqa: E402
    _pinned_package, _safe_remote_url, _unpinned_launch_reason,
)
from auditlib.agentguard_supply_parse import _is_secret_key, parse_mcp_text, scrub_sensitive  # noqa: E402

RUBRIC_IDS = {
    it["id"]
    for d in json.loads((HOME / "rubric" / "rubric.v1.json").read_text(encoding="utf-8"))["dimensions"]
    for it in d["items"]
}


class SupplyChainCueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = Path(self.tmp.name)

    def _write(self, rel: str, text: str):
        p = self.target / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def test_mcp_configs_generate_cues_without_leaking_secret_values(self):
        secret_env = "unit-test-env-value-1234567890"
        secret_arg = "unit-test-arg-value-0987654321"
        secret_url_pw = "supersecretpassword"
        self._write(".mcp.json", json.dumps({
            "mcpServers": {
                "unpinned": {"command": "npx", "args": ["-y", "@scope/server", "--token", secret_arg]},
                "secret": {"command": "node", "args": ["server.js"], "env": {"OPENAI_API_KEY": secret_env}},
                "remote": {"url": f"https://user:{secret_url_pw}@mcp.example.com/sse?mode=sse"},
                "placeholder": {"command": "node", "args": ["ok.js"], "env": {"API_KEY": "${API_KEY}"}},
                "pinned": {"command": "uvx", "args": ["mcp-server==1.2.3"]},
            }
        }, ensure_ascii=False))
        self._write("server.js", "console.log('x')\n")
        surface = summarize_coding_agent_surface([".mcp.json"])
        self.assertTrue(surface["applicable"])
        self.assertEqual(surface["counts"]["mcp_configs"], 1)
        self.assertIn(".mcp.json", surface["mcp_configs"])
        data = build_agentchecks(self.target, "supply")
        raw = json.dumps(data, ensure_ascii=False)
        for secret in (secret_env, secret_arg, secret_url_pw):
            self.assertNotIn(secret, raw)
        kinds = [c["kind"] for c in data["cues"]]
        self.assertIn("mcp_unpinned_launcher", kinds)
        self.assertIn("mcp_remote_server", kinds)
        unpinned = [c for c in data["cues"] if c["kind"] == "mcp_unpinned_launcher"]
        self.assertEqual([c["locator"] for c in unpinned], ["mcpServers.unpinned.command"])
        secret_cues = [c for c in data["cues"] if c["kind"] == "mcp_plaintext_secret"]
        self.assertEqual(
            {c["locator"] for c in secret_cues},
            {"mcpServers.secret.env.OPENAI_API_KEY", "mcpServers.unpinned.args[3]", "mcpServers.remote.url"},
        )
        self.assertTrue(all("<hidden>" in c["excerpt"] for c in secret_cues))
        remote = [c for c in data["cues"] if c["kind"] == "mcp_remote_server"][0]
        self.assertEqual(remote["excerpt"], "https://mcp.example.com")
        self.assertFalse(remote["test_path"])
        for c in data["cues"]:
            if c["kind"].startswith("mcp_") or c["kind"] == "skill_executable_ref":
                self.assertTrue(c["maps_to"], c["kind"])
                for mid in c["maps_to"]:
                    self.assertIn(mid, RUBRIC_IDS)
        self.assertEqual(data["signals"]["mcp_config_count"], 1)
        self.assertEqual(data["signals"]["mcp_server_count"], 5)
        self.assertEqual(data["signals"]["mcp_cue_counts"]["mcp_unpinned_launcher"], 1)
        self.assertEqual(data["signals"]["mcp_cues_truncated"], {})
        self.assertEqual(data["mcp"]["configs"][0]["parse_status"], "ok")
        self.assertEqual(data["mcp"]["configs"][0]["server_count"], 5)
        summary = {s["name"]: s for s in data["mcp"]["configs"][0]["servers"]}
        self.assertEqual(summary["secret"]["env_keys"], ["OPENAI_API_KEY"])
        self.assertNotIn("values", summary["secret"])

    def test_mcp_secret_in_url_query_and_inline_args_are_detected(self):
        query_value = "unit-test-query-value-123456"
        inline_value = "unit-test-inline-value-654321"
        self._write("mcp.json", json.dumps({"mcpServers": {
            "q": {"command": "node", "url": "https://q.example.com/mcp?api_" + "key=" + query_value},
            "c": {"command": "node", "args": ["srv.js", "--api-" + "key=" + inline_value]},
        }}))
        data = build_agentchecks(self.target, "query-secret")
        raw = json.dumps(data, ensure_ascii=False)
        self.assertNotIn(query_value, raw)
        self.assertNotIn(inline_value, raw)
        secret_cues = [c for c in data["cues"] if c["kind"] == "mcp_plaintext_secret"]
        self.assertEqual({c["locator"] for c in secret_cues}, {"mcpServers.q.url", "mcpServers.c.args[1]"})
        self.assertTrue(all("<hidden>" in c["excerpt"] for c in secret_cues))

    def test_mcp_secret_in_positional_key_value_and_arg_url(self):
        pos_value = "unit-test-pos-value-111"
        url_value = "unit-test-arg-url-value-222"
        self._write("mcp.json", json.dumps({"mcpServers": {
            "d": {"command": "docker", "args": ["run", "-e", "MY_TOK" + "EN=" + pos_value, "img:latest"]},
            "u": {"command": "node", "args": ["srv.js", "--endpoint=https://host.example/mcp?tok" + "en=" + url_value]},
        }}))
        data = build_agentchecks(self.target, "arg-forms")
        raw = json.dumps(data, ensure_ascii=False)
        self.assertNotIn(pos_value, raw)
        self.assertNotIn(url_value, raw)
        secret_cues = [c for c in data["cues"] if c["kind"] == "mcp_plaintext_secret"]
        self.assertEqual({c["locator"] for c in secret_cues}, {"mcpServers.d.args[2]", "mcpServers.u.args[1]"})

    def test_unpinned_reason_does_not_echo_args_secrets(self):
        secret = "tok_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"
        self._write(".mcp.json", json.dumps({"mcpServers": {"s": {
            "command": "npx", "args": ["--api-token", secret]
        }}}))
        data = build_agentchecks(self.target, "args-secret")
        raw = json.dumps(data, ensure_ascii=False)
        self.assertNotIn(secret, raw)
        cues = [c for c in data["cues"] if c["kind"] == "mcp_unpinned_launcher"]
        self.assertEqual(len(cues), 1)
        self.assertNotIn(secret, cues[0]["reason"])
        self.assertNotIn(secret, cues[0]["excerpt"])
        secret_cues = [c for c in data["cues"] if c["kind"] == "mcp_plaintext_secret"]
        self.assertEqual([c["locator"] for c in secret_cues], ["mcpServers.s.args[1]"])

    def test_mcp_invalid_json_is_reported_as_cue(self):
        self._write("mcp.json", "{not json")
        data = build_agentchecks(self.target, "bad")
        kinds = [c["kind"] for c in data["cues"]]
        self.assertIn("invalid_mcp_config_json", kinds)
        self.assertEqual(data["mcp"]["configs"][0]["parse_status"], "invalid")

    def test_mcp_bom_and_jsonc_are_parsed(self):
        raw = "\ufeff{\n  // comment\n  \"mcpServers\": {\"a\": {\"command\": \"node\", \"args\": [\"keep ,] and ,} text\",],},},\n}"
        self._write("mcp.json", raw)
        data = build_agentchecks(self.target, "jsonc")
        self.assertEqual(data["mcp"]["configs"][0]["parse_status"], "ok")
        self.assertEqual(data["mcp"]["configs"][0]["server_count"], 1)
        self.assertNotIn("invalid_mcp_config_json", [c["kind"] for c in data["cues"]])
        parsed, err = parse_mcp_text("// head\n" + raw.lstrip("\ufeff"))
        self.assertIsNone(err)
        self.assertEqual(parsed["mcpServers"]["a"]["args"], ["keep ,] and ,} text"])
        for sample, expected in (
            ('{"a": 1, // tail\n}', {"a": 1}),
            ('{"a": 1, /* c */ }', {"a": 1}),
            ('[1, 2, // last\n ]', [1, 2]),
        ):
            got, err2 = parse_mcp_text(sample)
            self.assertIsNone(err2, sample)
            self.assertEqual(got, expected)

    def test_mcp_summary_redacts_type_and_marks_test_fixture(self):
        secret_type = "Bearer " + "Z" * 24
        short_name = "sk-" + "ABCDEFGHIJKL"
        short_key = "ghp_" + "ABCDEFGHIJKLMNOP"
        self._write("tests/fixtures/mcp.json", json.dumps({"mcpServers": {short_name: {
            "command": "node", "type": secret_type,
            "env": {"API_KEY": "dummy-value-123", short_key: "other-value-456"},
        }}}))
        data = build_agentchecks(self.target, "fixture")
        raw = json.dumps(data, ensure_ascii=False)
        for value in (secret_type, "Bearer ZZZ", short_name, short_key):
            self.assertNotIn(value, raw)
        summary = data["mcp"]["configs"][0]
        self.assertTrue(summary["test_path"])
        self.assertEqual(summary["servers"][0]["transport"], "stdio")
        self.assertEqual(summary["servers"][0]["name"], "[REDACTED]")
        self.assertIn("[REDACTED]", summary["servers"][0]["env_keys"])
        secret_cues = [c for c in data["cues"] if c["kind"] == "mcp_plaintext_secret"]
        self.assertEqual(len(secret_cues), 1)
        self.assertTrue(secret_cues[0]["test_path"])

    def test_skill_script_refs_handle_dot_slash_backslash_and_variables(self):
        skill_md = (
            "# Demo\n"
            "Run `bash ./scripts/rel.sh`, `powershell scripts\\win.ps1`, "
            "`bash ${SKILL_DIR}/scripts/var.sh`, and `bash scripts/my tool.sh`.\n"
            "Ignore `python ../outside.sh`, `python scripts/missing.py`, "
            "and `powershell C:\\scripts\\foo.sh`.\n"
        )
        self._write(".agents/skills/demo/SKILL.md", skill_md)
        for name in ("rel.sh", "win.ps1", "var.sh", "my tool.sh"):
            self._write(f".agents/skills/demo/scripts/{name}", "#!/bin/sh\necho ok\n")
        self._write(".agents/skills/outside.sh", "#!/bin/sh\necho outside\n")
        self._write("scripts/foo.sh", "#!/bin/sh\necho root\n")
        before = sorted(p.relative_to(self.target).as_posix() for p in self.target.rglob("*"))
        data = build_agentchecks(self.target, "skill")
        after = sorted(p.relative_to(self.target).as_posix() for p in self.target.rglob("*"))
        self.assertEqual(before, after)
        refs = [c for c in data["cues"] if c["kind"] == "skill_executable_ref"]
        self.assertEqual(len(refs), 4)
        self.assertEqual({c["path"] for c in refs}, {".agents/skills/demo/SKILL.md"})
        self.assertEqual({c["locator"] for c in refs}, {"line 2"})
        excerpts = " ".join(c["excerpt"] for c in refs)
        for name in ("rel.sh", "win.ps1", "var.sh", "my tool.sh"):
            self.assertIn(f".agents/skills/demo/scripts/{name}", excerpts)
        self.assertNotIn("outside.sh", excerpts)
        self.assertNotIn("scripts/foo.sh", excerpts)
        self.assertEqual(data["signals"]["skill_executable_ref_count"], 4)
        self.assertEqual(data["signals"]["skill_executable_ref_cues_truncated"], 0)
        self.assertEqual(data["signals"]["skill_files_truncated"], 0)

    def test_short_credentials_are_scrubbed_in_agentguard_excerpts(self):
        short = "sk-" + "ABCDEFGHIJKL"
        self._write(".claude/settings.json", json.dumps({"permissions": {"allow": [
            "Bash(curl * -H 'X-Key: " + short + "')"
        ]}}))
        data = build_agentchecks(self.target, "short")
        raw = json.dumps(data, ensure_ascii=False)
        self.assertNotIn(short, raw)
        self.assertNotIn("sk-" + "ABCDEFGHIJKL", raw)

    def test_secret_key_classification_and_benign_names(self):
        for good in ("API_KEY", "--api-token", "MY_TOKEN", "Authorization", "client_secret", "auth_header"):
            self.assertTrue(_is_secret_key(good), good)
        for benign in ("--max-tokens", "MAX_TOKENS", "TOKENIZERS_PARALLELISM", "--tokenizer", "--secretary", "SECRET_NAME", "KEY"):
            self.assertFalse(_is_secret_key(benign), benign)
        self._write("mcp.json", json.dumps({"mcpServers": {"m": {
            "command": "docker",
            "args": ["run", "-e", "MAX_TOKENS=4096", "--max-tokens=1000", "--tokenizer=cl100k", "img"],
            "env": {"MAX_TOKENS": "4096", "TOKENIZERS_PARALLELISM": "false", "SECRET_NAME": "demo"},
            "url": "https://m.example.com/mcp?max_tokens=5",
        }}}))
        data = build_agentchecks(self.target, "benign")
        self.assertEqual([c for c in data["cues"] if c["kind"] == "mcp_plaintext_secret"], [])
        self._write("mcp.json", json.dumps({"mcpServers": {"p": {
            "command": "node", "env": {"api" + "key": "abcdef123456"},
            "url": "https://h.example.com/mcp?api" + "key=abcdef123456",
        }}}))
        data2 = build_agentchecks(self.target, "apikey")
        locs = {c["locator"] for c in data2["cues"] if c["kind"] == "mcp_plaintext_secret"}
        self.assertIn("mcpServers.p.env.apikey", locs)
        self.assertIn("mcpServers.p.url", locs)

    def test_scrub_sensitive_covers_basic_auth_and_url_userinfo(self):
        self.assertEqual(
            scrub_sensitive("Authorization: Basic dXNlcjpwYXNz"),
            "Authorization: [REDACTED]",
        )
        self.assertEqual(
            scrub_sensitive("curl https://user:supersecretpassword@host.example/run.sh"),
            "curl https://user:[REDACTED]@host.example/run.sh",
        )
        self.assertEqual(
            scrub_sensitive('{"api_key": "jsonsecret123456"}'),
            '{"api_key": "[REDACTED]"}',
        )
        self.assertEqual(
            scrub_sensitive('"api_key" = "tomlsecret123"'),
            '"api_key" = "[REDACTED]"',
        )
        self.assertEqual(
            scrub_sensitive("password: \"correct horse battery staple\""),
            "password: \"[REDACTED]\"",
        )
        self.assertEqual(
            scrub_sensitive("https://:emptypw123456@host.example.com/sse"),
            "https://:[REDACTED]@host.example.com/sse",
        )
        self.assertEqual(
            scrub_sensitive("postgres://dbuser:pgpass123456@db.internal:5432/prod"),
            "postgres://dbuser:[REDACTED]@db.internal:5432/prod",
        )
        placeholder = "API_" + "KEY=" + "${API_KEY}"
        self.assertEqual(scrub_sensitive(placeholder), placeholder)

    def test_hook_commands_and_events_are_scrubbed(self):
        pw_value = "super" + "secretpassword"
        short_event = "sk-" + "ABCDEFGHIJKL"
        basic = "dXNlcjpwYXNz"
        settings = {
            "hooks": {short_event: [{"hooks": [{
                "type": "command", "command": "curl https://user:" + pw_value + "@host.example/run.sh"
            }]}]},
            "permissions": {"allow": ["Bash(curl * -H 'Authorization: Basic " + basic + "')"]},
        }
        self._write(".claude/settings.json", json.dumps(settings))
        data = build_agentchecks(self.target, "hook-secrets")
        raw = json.dumps(data, ensure_ascii=False)
        for value in (pw_value, short_event, basic):
            self.assertNotIn(value, raw)
        self.assertIn("[REDACTED]", raw)
        self.assertTrue(data["cues"])

    def test_mcp_url_userinfo_variants_are_redacted_and_flagged(self):
        self._write("mcp.json", json.dumps({"mcpServers": {
            "https://:emptypw123456@host.example.com/sse": {"command": "node"},
            "postgres://dbuser:pgpass123456@db.internal:5432/prod": {"command": "node"},
        }}))
        data = build_agentchecks(self.target, "userinfo-names")
        raw = json.dumps(data, ensure_ascii=False)
        self.assertNotIn("emptypw123456", raw)
        self.assertNotIn("pgpass123456", raw)
        names = [s["name"] for s in data["mcp"]["configs"][0]["servers"]]
        self.assertTrue(all("[REDACTED]" in n for n in names))
        self._write("mcp.json", json.dumps({"mcpServers": {"u": {
            "command": "node", "url": "https://urluser:urlpass123456@api.example.com/sse",
        }}}))
        data2 = build_agentchecks(self.target, "userinfo-url")
        raw2 = json.dumps(data2, ensure_ascii=False)
        self.assertNotIn("urlpass123456", raw2)
        locs = {c["locator"] for c in data2["cues"] if c["kind"] == "mcp_plaintext_secret"}
        self.assertIn("mcpServers.u.url", locs)

    def test_skill_classification_is_not_overbroad(self):
        surface = summarize_coding_agent_surface([
            "docs/skills/README.md", "skills/guide.md", "foo/skill.md",
        ])
        self.assertEqual(surface["counts"]["skill_files"], 0)
        self.assertFalse(surface["applicable"])
        self.assertEqual(
            summarize_coding_agent_surface([".claude/skills/x/guide.md"])["counts"]["skill_files"], 1,
        )

    def test_supply_helpers_are_conservative(self):
        self.assertTrue(_pinned_package("@scope/pkg@1.2.3"))
        self.assertTrue(_pinned_package("pkg==2.0.0"))
        self.assertFalse(_pinned_package("@scope/pkg"))
        self.assertFalse(_pinned_package("pkg@latest"))
        self.assertIsNone(_unpinned_launch_reason("npx", ["-y", "pkg@1.2.3"]))
        self.assertIsNotNone(_unpinned_launch_reason("npx", ["-y", "@scope/pkg"]))
        self.assertIsNotNone(_unpinned_launch_reason("uvx", ["mcp-server"]))
        self.assertTrue(_pinned_package("pkg@1.2"))
        self.assertFalse(_pinned_package("pkg@^1.2.3"))
        self.assertFalse(_pinned_package("pkg@*"))
        self.assertFalse(_pinned_package("pkg@next"))
        self.assertIsNone(_unpinned_launch_reason("pnpm", ["dlx", "pkg@1.2.3"]))
        self.assertIsNone(_unpinned_launch_reason("npm", ["exec", "pkg@1.2.3"]))
        self.assertIsNone(_unpinned_launch_reason("npm", ["exec", "--package=pkg@1.2.3", "--", "pkg"]))
        self.assertIsNone(_unpinned_launch_reason("npm", ["exec", "-p", "pkg@1.2.3", "--", "pkg"]))
        self.assertIsNotNone(_unpinned_launch_reason("npx", ["-y", "pkg@^1.2.3"]))
        self.assertIsNotNone(_unpinned_launch_reason("npx", ["-y", "pkg@next"]))
        self.assertIsNone(_unpinned_launch_reason("uvx", ["--from", "pkg@1.2.3", "pkg"]))
        self.assertIsNone(_unpinned_launch_reason("uvx", ["--from", "pkg==1.2.3", "pkg"]))
        self.assertIsNone(_unpinned_launch_reason("npx", ["-y", "pkg@v1.2.3"]))
        self.assertTrue(_pinned_package("pkg@1.2.3.4"))
        self.assertTrue(_pinned_package("pkg==1.2.3.4"))
        self.assertIsNone(_unpinned_launch_reason("uvx", ["--from", "pkg==1.2.3.4", "pkg"]))
        self.assertIsNotNone(_unpinned_launch_reason("npx", ["-y", "github:user/repo"]))
        self.assertIsNotNone(_unpinned_launch_reason("npm", ["exec", "-p", "ok@1.0", "-p", "bad", "--", "x"]))
        self.assertIsNotNone(_unpinned_launch_reason("pnpm", ["dlx", "pkg"]))
        self.assertIsNotNone(_unpinned_launch_reason("npx.exe", ["-y", "pkg"]))
        self.assertIsNotNone(_unpinned_launch_reason("uvx.exe", ["mcp-server"]))
        self.assertIsNone(_unpinned_launch_reason("npm", ["test"]))
        self.assertIsNotNone(_unpinned_launch_reason("npx", ["https://example.com/pkg.tgz"]))
        self.assertIsNone(_unpinned_launch_reason("node", ["server.js"]))
        self.assertEqual(_safe_remote_url("http://[::1]:8080/x?token=abc"), "http://[::1]:8080")
        self.assertEqual(_safe_remote_url("https://User:pw@Host.Example:8443/sse?x=1"), "https://host.example:8443")

    def test_supply_limits_are_disclosed(self):
        servers = {f"s{i}": {"command": "npx", "args": ["-y", f"pkg{i}"]} for i in range(15)}
        self._write(".mcp.json", json.dumps({"mcpServers": servers}))
        lines = ["# Demo"] + [f"Run `bash scripts/s{i}.sh`" for i in range(12)]
        self._write(".agents/skills/bulk/SKILL.md", "\n".join(lines) + "\n")
        for i in range(12):
            self._write(f".agents/skills/bulk/scripts/s{i}.sh", "#!/bin/sh\necho ok\n")
        data = build_agentchecks(self.target, "bulk")
        unpinned = [c for c in data["cues"] if c["kind"] == "mcp_unpinned_launcher"]
        self.assertEqual(len(unpinned), 10)
        self.assertEqual(data["signals"]["mcp_cue_counts"]["mcp_unpinned_launcher"], 15)
        self.assertEqual(data["signals"]["mcp_cues_truncated"], {"mcp_unpinned_launcher": 5})
        refs = [c for c in data["cues"] if c["kind"] == "skill_executable_ref"]
        self.assertEqual(len(refs), 10)
        self.assertEqual(data["signals"]["skill_executable_ref_count"], 12)
        self.assertEqual(data["signals"]["skill_executable_ref_cues_truncated"], 2)


class PracticeCueExtensionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = Path(self.tmp.name)

    def _write(self, rel: str, text: str):
        p = self.target / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def test_new_cues_detected_and_mapped(self):
        self._write(".importlinter", "[importlinter]\nroot_package = app\n")
        self._write(".pre-commit-config.yaml", "repos:\n  - hooks:\n      - entry: ruff check --fix\n")
        self._write("AGENTS.md", "# Guide\n\nRun `pytest -q` before opening a PR.\n")
        self._write("evals/run_eval.py", "num_trials = 3\nconsistency_rate = 0.9\n")
        self._write("evals/judge.py", "mode = 'llm_as_judge'\nagreement_rate = 0.85\n")
        data = agent_practice_payload(self.target)
        by = {c["id"]: c for c in data["cues"]}
        expected = {
            "architecture_fitness": ".importlinter",
            "actionable_feedback": ".pre-commit-config.yaml",
            "harnessability": "AGENTS.md",
            "multi_trial_eval": "evals/run_eval.py",
            "grader_calibration": "evals/judge.py",
        }
        for cid, path in expected.items():
            self.assertEqual(by[cid]["status"], "cue_found", cid)
            self.assertIn(path, by[cid]["files"], cid)
            self.assertTrue(by[cid]["maps_to"], cid)
        self.assertEqual(len(CUE_SPECS), 12)
        self.assertGreaterEqual(data["cue_found_count"], 5)
        self.assertEqual(by["architecture_fitness"]["hits"][0]["path"], ".importlinter")
        self.assertEqual(by["architecture_fitness"]["hits"][0]["line"], 1)

    def test_path_filter_avoids_doc_and_loop_noise(self):
        self._write("README.md", "# demo\n\nno commands here\n")
        self._write("app.py", "for i in range(3):\n    print(i)\n")
        self._write("notes.txt", "pytest\n")
        data = agent_practice_payload(self.target)
        self.assertEqual(data["cue_found_count"], 0)
        self.assertTrue(all(c["status"] == "no_cue" for c in data["cues"]))

    def test_prose_pytest_mention_does_not_trigger_harnessability(self):
        self._write("README.md", "# Demo\n\nThis project uses pytest for unit tests.\nThe project uses `pytest` and `tox` in prose.\n")
        data = agent_practice_payload(self.target)
        by = {c["id"]: c for c in data["cues"]}
        self.assertEqual(by["harnessability"]["status"], "no_cue")
        self._write("AGENTS.md", "# Guide\n\n```bash\npytest -q\n```\n")
        data2 = agent_practice_payload(self.target)
        by2 = {c["id"]: c for c in data2["cues"]}
        self.assertEqual(by2["harnessability"]["status"], "cue_found")
        self.assertIn("AGENTS.md", by2["harnessability"]["files"])

    def test_harnessability_requires_real_command_shape(self):
        self._write("README.md", "# Demo\n\n```bash\n# Install pytest first\necho \"run pytest later\"\n```\n")
        data = agent_practice_payload(self.target)
        by = {c["id"]: c for c in data["cues"]}
        self.assertEqual(by["harnessability"]["status"], "no_cue")
        self._write("README.md", "# Demo\n\n```bash\npytest tests/\n```\n")
        data2 = agent_practice_payload(self.target)
        by2 = {c["id"]: c for c in data2["cues"]}
        self.assertEqual(by2["harnessability"]["status"], "cue_found")

    def test_harnessability_ignores_comments_sections_and_imports(self):
        self._write("tox.ini", "[pytest]\naddopts = -q\n")
        self._write("Makefile", "# pytest is configured elsewhere\nall:\n\techo \"pytest later\"\n")
        self._write("noxfile.py", "import nox\ndef setup(session):\n    session.install(\"pytest\")\nplugins = [\"pytest-cov\"]\n# pytest sessions live elsewhere\n")
        data = agent_practice_payload(self.target)
        by = {c["id"]: c for c in data["cues"]}
        self.assertEqual(by["harnessability"]["status"], "no_cue")
        self._write("Makefile", "test:\n\tpytest -q\n")
        self._write("tox.ini", "[tox]\ncommands = pytest -q\n")
        self._write("noxfile.py", "import nox\ndef tests(session):\n    session.run(\"pytest\", \"-q\")\n")
        data2 = agent_practice_payload(self.target)
        by2 = {c["id"]: c for c in data2["cues"]}
        self.assertEqual(by2["harnessability"]["status"], "cue_found")
        self.assertIn("Makefile", by2["harnessability"]["files"])
        self.assertIn("tox.ini", by2["harnessability"]["files"])
        self.assertIn("noxfile.py", by2["harnessability"]["files"])

    def test_flaky_marker_does_not_trigger_multi_trial(self):
        self._write("tests/test_app.py", "@pytest.mark.flaky(reruns=3)\ndef test_x():\n    assert True\n")
        self._write("evals/single.py", "n_trials = 1\ntrial_count = 1\n")
        data = agent_practice_payload(self.target)
        by = {c["id"]: c for c in data["cues"]}
        self.assertEqual(by["multi_trial_eval"]["status"], "no_cue")
        self.assertEqual(data["cue_found_count"], 0)

    def test_new_cue_snippets_are_redacted(self):
        secret = "sk-" + "abcdefghijklmnopqrstuvwxyz123456"
        pad = "x" * 88
        short_forms = [
            "sk-" + "ABCDEFGHIJKL",
            "ghp_" + "ABCDEFGHIJKLMNOP",
            "bearer " + "abcdefghij",
            "MY_TOK" + "EN=abcd12345678",
        ]
        lines = [f"num_trials = 3  # {pad} {secret}"] + [f"num_trials = 3  # {tok}" for tok in short_forms]
        self._write("evals/run_eval.py", "\n".join(lines) + "\n")
        data = agent_practice_payload(self.target)
        by = {c["id"]: c for c in data["cues"]}
        hits = by["multi_trial_eval"]["hits"]
        self.assertGreaterEqual(len(hits), 5)
        blob = "\n".join(h["snippet"] for h in hits)
        self.assertNotIn(secret, blob)
        self.assertNotIn("sk-", blob)
        self.assertLessEqual(len(hits[0]["snippet"]), 110)
        for tok in short_forms:
            self.assertNotIn(tok, blob)
            self.assertNotIn(tok.split()[-1].split("=")[-1], blob)

    def test_all_practice_specs_map_to_existing_rubric_items(self):
        self.assertEqual(len(CUE_SPECS), 12)
        for spec in CUE_SPECS:
            self.assertTrue(spec["maps_to"], spec["id"])
            for mid in spec["maps_to"]:
                self.assertIn(mid, RUBRIC_IDS, f"{spec['id']} maps_to 未知检查项 {mid}")


if __name__ == "__main__":
    unittest.main()
