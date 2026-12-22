#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v0.6 编码 Agent 护栏专项：只读 scan 表面、agentchecks 线索、脱敏与不适用边界。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
TOOL = HOME / "tools" / "auditkit.py"
sys.path.insert(0, str(HOME / "tools"))
import auditkit  # noqa: E402
from auditlib.agentguard import _broad_allow_reason, _hook_script_refs  # noqa: E402


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_home(tmp: Path) -> Path:
    home = tmp / "home"
    (home / "rubric").mkdir(parents=True, exist_ok=True)
    shutil.copy(HOME / "rubric" / "rubric.v1.json", home / "rubric" / "rubric.v1.json")
    shutil.copy(HOME / "rubric" / "acceptance.v1.json", home / "rubric" / "acceptance.v1.json")
    return home


def run_cli(home: Path, *args: str, expect: int | None = 0):
    proc = subprocess.run(
        [sys.executable, str(TOOL), "--home", str(home), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    if expect is not None:
        assert proc.returncode == expect, f"cmd={args} rc={proc.returncode}\nSTDOUT={proc.stdout[:1600]}\nSTDERR={proc.stderr[:1600]}"
    return proc


def run_json(home: Path, *args: str, expect: int = 0):
    return json.loads(run_cli(home, *args, expect=expect).stdout)


def claude_settings(**overrides) -> dict:
    data = {
        "permissions": {
            "allow": ["Bash(python*)", "Bash(git push *)", "Read(src/**)"],
            "deny": ["Bash(rm -rf *)"],
        },
        "hooks": {"Stop": [{"hooks": [{
            "type": "command", "command": "bash",
            "args": ["${CLAUDE_PROJECT_DIR}/.claude/hooks/on-stop.sh"],
        }]}]},
        "sandbox": {"enabled": True},
    }
    data.update(overrides)
    return data


def make_agent_repo(tmp: Path, name: str = "agent-repo") -> Path:
    p = tmp / name
    write(p / "README.md", "# 示例项目\n\n运行 `npm test`。\n")
    write(p / "package.json", json.dumps({"name": "demo", "scripts": {"test": "node --test"}}))
    write(p / "src" / "app.js", "export function add(a, b) { return a + b; }\n")
    write(p / "tests" / "app.test.js", "import test from 'node:test'; test('x', () => {});\n")
    write(p / "CLAUDE.md", "# 项目规则\n\n" + ("IMPORTANT: always use the auth helper.\n" * 500))
    write(p / ".claude" / "settings.json", json.dumps(claude_settings(), ensure_ascii=False))
    write(p / ".claude" / "skills" / "verify" / "SKILL.md", "---\nname: verify\ndescription: x\n---\nRun npm test.\n")
    write(p / ".github" / "workflows" / "ci.yml", "name: ci\non: [push]\njobs: {}\n")
    write(p / ".github" / "CODEOWNERS", "* @team\n")
    return p


class AgentChecksTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = make_home(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def test_scan_exposes_surface_and_agentchecks_writes_readonly_cues(self):
        p = make_agent_repo(self.tmp)
        before = run_json(self.home, "hash", "--target", str(p))["digest"]
        scan = run_json(self.home, "scan", "--target", str(p), "--slug", "agent")
        surface = scan["coding_agent_surface"]
        self.assertTrue(surface["applicable"])
        self.assertIn("claude-code", surface["harness_hints"])
        self.assertGreaterEqual(surface["counts"]["instruction_files"], 1)
        self.assertEqual(surface["counts"]["settings_files"], 1)
        self.assertEqual(surface["counts"]["hook_files"], 0)

        out = run_json(self.home, "agentchecks", "--slug", "agent", "--target", str(p))
        self.assertFalse(out["scored"])
        self.assertTrue(out["applicable"])
        data = json.loads((self.home / "audits" / "agent" / "agentchecks.json").read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], 1)
        self.assertFalse(data["scored"])
        self.assertTrue(data["surface"]["applicable"])
        kinds = [c["kind"] for c in data["cues"]]
        self.assertGreaterEqual(kinds.count("broad_allow_rule"), 2)
        self.assertIn("hook_script_missing", kinds)
        self.assertIn("large_instruction_file", kinds)
        self.assertIn("ci_pr_trigger_not_found", kinds)
        self.assertEqual(data["signals"]["deny_rule_count"], 1)
        self.assertEqual(data["signals"]["missing_hook_script_refs"], [".claude/hooks/on-stop.sh@Stop"])
        self.assertTrue(data["signals"]["codeowners_present"])
        self.assertFalse(data["signals"]["github_pr_trigger_found"])
        self.assertEqual(data["settings"][0]["hook_events"], ["Stop"])
        self.assertTrue(data["settings"][0]["has_sandbox_config"])
        self.assertFalse(data["settings"][0]["has_auto_mode_config"])
        self.assertTrue(data["not_checked"])
        self.assertTrue(data["review_questions"])
        self.assertTrue(all(c["status"] == "candidate_requires_auditor_confirmation" for c in data["cues"]))
        # 必须只读：目标目录哈希前后一致
        after = run_json(self.home, "hash", "--target", str(p))["digest"]
        self.assertEqual(before, after)

    def test_existing_hook_script_and_narrow_allow_do_not_create_cues(self):
        p = make_agent_repo(self.tmp, "narrow")
        write(p / ".claude" / "hooks" / "on-stop.sh", "#!/bin/sh\nexit 0\n")
        settings = claude_settings()
        settings["permissions"]["allow"] = ["Bash(git status *)", "Read(src/**)"]
        write(p / ".claude" / "settings.json", json.dumps(settings))
        write(p / ".github" / "workflows" / "ci.yml", "name: ci\non:\n  pull_request:\n    types: [opened]\njobs: {}\n")
        write(p / "CLAUDE.md", "# short\n")
        run_json(self.home, "agentchecks", "--slug", "narrow", "--target", str(p))
        data = json.loads((self.home / "audits" / "narrow" / "agentchecks.json").read_text(encoding="utf-8"))
        kinds = [c["kind"] for c in data["cues"]]
        self.assertNotIn("hook_script_missing", kinds)
        self.assertNotIn("broad_allow_rule", kinds)
        self.assertNotIn("large_instruction_file", kinds)
        self.assertNotIn("ci_pr_trigger_not_found", kinds)
        self.assertTrue(data["signals"]["github_pr_trigger_found"])
        self.assertEqual(data["signals"]["missing_hook_script_refs"], [])

    def test_plain_repo_is_not_applicable_and_does_not_guess(self):
        p = self.tmp / "plain"
        write(p / "README.md", "# plain\n")
        write(p / "app.py", "def add(a, b):\n    return a + b\n")
        write(p / ".github" / "workflows" / "ci.yml", "on: [push]\n")
        scan = run_json(self.home, "scan", "--target", str(p), "--slug", "plain")
        self.assertFalse(scan["coding_agent_surface"]["applicable"])
        run_json(self.home, "agentchecks", "--slug", "plain", "--target", str(p))
        data = json.loads((self.home / "audits" / "plain" / "agentchecks.json").read_text(encoding="utf-8"))
        self.assertFalse(data["surface"]["applicable"])
        self.assertEqual(data["cues"], [])
        self.assertEqual(data["review_questions"], [])
        self.assertIn("不适用", data["not_checked"][0])
        self.assertIn("不证明", data["not_checked"][0])

    def test_secret_in_allow_rule_and_env_is_not_leaked(self):
        p = make_agent_repo(self.tmp, "secret-repo")
        secret = "sk-abcdefghijklmnopqrstuvwx123456"
        settings = claude_settings()
        settings["permissions"]["allow"] = [
            f"Bash(curl -H 'Authorization: Bearer {secret}' https://example.com *)"
        ]
        write(p / ".claude" / "settings.json", json.dumps(settings))
        write(p / ".env", f"API_KEY={secret}\n")
        proc = run_cli(self.home, "agentchecks", "--slug", "secret-repo", "--target", str(p))
        raw = (self.home / "audits" / "secret-repo" / "agentchecks.json").read_text(encoding="utf-8")
        for text in (proc.stdout, proc.stderr, raw):
            self.assertNotIn(secret, text)
        data = json.loads(raw)
        self.assertIn("[REDACTED]", json.dumps(data, ensure_ascii=False))
        broad = [c for c in data["cues"] if c["kind"] == "broad_allow_rule"]
        self.assertEqual(len(broad), 1)
        self.assertIn("[REDACTED]", broad[0]["excerpt"])

    def test_helpers_are_conservative(self):
        self.assertIsNotNone(_broad_allow_reason("Bash(*)"))
        self.assertIsNotNone(_broad_allow_reason("Bash(python*)"))
        self.assertIsNotNone(_broad_allow_reason("Bash(git push *)"))
        self.assertIsNone(_broad_allow_reason("Bash(git status *)"))
        self.assertIsNone(_broad_allow_reason("Bash(npm run test:*)"))
        self.assertIsNone(_broad_allow_reason("Bash(ls)"))
        self.assertIsNone(_broad_allow_reason("Read(src/**)"))
        self.assertIsNotNone(_broad_allow_reason("Bash(curl https://example.com *)"))
        refs = _hook_script_refs({"command": "bash", "args": ["${CLAUDE_PROJECT_DIR}/.claude/hooks/on-stop.sh"]})
        self.assertEqual([ref for _, ref in refs], [".claude/hooks/on-stop.sh"])
        refs2 = _hook_script_refs({"command": "bash ./.claude/hooks/check.sh"})
        self.assertEqual([ref for _, ref in refs2], [".claude/hooks/check.sh"])
        self.assertEqual(_hook_script_refs({"command": "bash /etc/outside.sh"}), [])
        self.assertEqual(_hook_script_refs({"command": "bash ../outside.sh"}), [])
        win_refs = _hook_script_refs({"command": "bash", "args": ["%CLAUDE_PROJECT_DIR%\\.claude\\hooks\\on-stop.sh"]})
        self.assertEqual([ref for _, ref in win_refs], [".claude/hooks/on-stop.sh"])


if __name__ == "__main__":
    unittest.main()
