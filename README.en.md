# ai-audit — Evidence-Backed Audit & Change Review for AI-Generated Code

**[中文说明 (Chinese README)](README.md)** · English

[![CI](https://github.com/a2872666297-collab/ai-audit/actions/workflows/ci.yml/badge.svg)](https://github.com/a2872666297-collab/ai-audit/actions/workflows/ci.yml)
![Runtime](https://img.shields.io/badge/runtime-Python%20stdlib%20only-brightgreen)
![License](https://img.shields.io/badge/license-MIT-blue)

> **Don't let an AI grade its own homework.** When an AI says *"I fixed it, safe to merge"*, ai-audit checks it in an isolated sandbox: real tests before vs. after, deterministic hard gates, and independent review (`reviewer != author`).

![ai-audit review-change demo: disguised bug rejected after sandbox tests, real upstream fix approved](docs/assets/review-change-demo.gif)

*Demo above uses real recorded runs on `tomli` (`e1fdb94`): a disguised regression (reverted source fix, dressed up as a "readability refactor") is caught by sandbox tests and rejected; the real upstream bug fix is approved.*

## What it does (in two sentences)

1. **Reviews a code change before you merge it (`review-change`)** — builds clean `before` and `after` copies in a temp directory (`after = before + patch`), runs your test command in both, compares JUnit XML and multi-language test output (Python, Go, JS/Node, etc.) for *new* failures without blaming pre-existing baseline failures, checks hard blockers (secret leaks, path traversal, out-of-scope files, architecture shocks, test deletion/weakening), and outputs `approve` / `revise` / `reject` with a clear Markdown report.
2. **Audits a whole project's engineering quality (`audit`)** — 46 engineering checklist items across 10 dimensions plus 6 deliverable acceptance criteria, scored on an evidence scale (`E0` docs → max L1; `E1` code → max L2; `E2` repeatable tests → max L3; `E4` sustained production metrics required for L4). An author cannot close their own findings: non-author review (`review`) is enforced in code.

It also checks **both directions of fit**: over-engineering (needless complexity) *and* under-engineering (missing tech the scenario actually needs). It never rewards adding buzzword components just to look "advanced".

## Why not just use Semgrep / PR-Agent / promptfoo?

| Tool | What it's great at | Where ai-audit is different |
|---|---|---|
| `semgrep` | Rule-based static pattern matching for known vuln/bug patterns | ai-audit **runs real tests in before/after sandboxes**, scores engineering maturity, and can orchestrate scanners (uses `gitleaks` / `pip-audit` style evidence) rather than replacing them |
| `pr-agent` / PR bots | LLM-generated PR review comments on Git hosting platforms | ai-audit gates merges with **deterministic test evidence and hard blockers**, works on **any local directory (git or non-git)** from any terminal/AI harness, not just PR pages |
| `promptfoo` / `deepeval` | Evaluating LLM / prompt / RAG outputs | ai-audit evaluates **software engineering processes, deliverables, and code changes** |

## 30-second quickstart (review a change)

Requirements: **Python ≥ 3.12** (runtime uses the standard library only; `pytest` only needed to run its own test suite). Zero paid API calls from the tool itself.

```bash
git clone https://github.com/a2872666297-collab/ai-audit.git
cd ai-audit

# Inside any target repository with an uncommitted diff (working tree):
python <path-to-ai-audit>/tools/ai_bridge.py precheck --target /path/to/project

# Review a change from a unified diff file:
python tools/auditkit.py review-change collect --target /path/to/project --diff change.patch --goal "Fix null check in parser"
# Preview the exact sandbox plan and commands (read-only, does not run tests):
python tools/auditkit.py review-change verify --cr-id <cr_id> --command "python -m pytest -q" --print-commands
# After you consent to run the tests, execute in the sandbox:
python tools/auditkit.py review-change verify --cr-id <cr_id> --command "python -m pytest -q" --approve <your-name>
# Finalize with a verdict (approve / revise / reject / insufficient_evidence):
python tools/auditkit.py review-change finalize --cr-id <cr_id> --verdict approve --assessment judge.json --reviewer <reviewer-name>
```

Notes for first run:
- On git projects `before` is exported read-only via `git archive`; for non-git folders pass `--baseline-dir <pre-change-dir>` (or let external `--diff` auto-detect clean/changed state). `after` is always `before + patch`.
- `verify` exits `0` only when `verify_passed=true`. Exit code `1` means verification did not pass (could be **real regressions caught**, patch failure, or command timeout) — inspect `patch_error`, `command_status`, and `regression_free` in the JSON output. The Markdown report shows all of these explicitly.
- For a diff review, `finalize --verdict approve` requires real sandbox evidence with `regression_free=true`: either a fully green after-suite (`verify_passed=true`), or a dirty baseline where the before-suite already had parsed failures and the after-suite has no new failures (`verify_passed=false` but `regression_free=true`). An unverified diff or a command that ran no tests (e.g. pytest exit 5) can only receive `revise` / `reject` / `insufficient_evidence`; `diff_static_only` is not an approval path. Pure-rule `adjudicate` stays `BLOCKED` on a dirty baseline; the semantic reviewer must explain the baseline context. Re-running `verify` invalidates the previous `rule_verdict` and semantic `final`, rewrites the Markdown report to the latest evidence, and requires a fresh adjudication/finalize.
- `--command` is executed **without a shell** and inherits parent env vars. Set `PYTHONPATH` in your parent shell first (`export PYTHONPATH=src` or `$env:PYTHONPATH="src"`) instead of writing `PYTHONPATH=src pytest ...` inside `--command`.

## Use it from ANY AI tool (Skill + CLI + MCP)

One-time install writes the shared Skill (`~/.agents/skills/ai-audit/SKILL.md`) and a terminal shortcut (`~/.local/bin/ai-audit` / `.cmd`). **It never edits any harness's MCP config behind your back.**

```bash
python tools/auditkit.py integrate install
python tools/auditkit.py integrate status
python tools/auditkit.py integrate print-mcp-config --client workbuddy   # also: claude / codex / kimi
```

- **Skill**: harnesses sharing `~/.agents/skills/` can simply be asked: *"Use ai-audit to review whether the last change is safe to merge."*
- **MCP server** (`tools/mcp_server.py`): stdio server with 7 tools — `precheck`, `review_change_collect`, `get_review_summary`, `review_change_adjudicate` (v1.12 pure-rule verdict PASS/FAIL/BLOCKED), `review_change_finalize` (v1.12 formal semantic finalize), `start_change_verify` (async background job to avoid host timeouts), `poll_job`. Merge `print-mcp-config` output into your client's MCP config; in WorkBuddy, open Connector Management and click **Trust** on `ai-audit`.

## Full project audit (AUDIT)

```bash
python tools/auditkit.py scan --target /path/to/project --slug my-project
python tools/auditkit.py flags --slug my-project
python tools/auditkit.py acceptance --slug my-project
python tools/auditkit.py deepchecks --slug my-project --target /path/to/project
python tools/auditkit.py checklist --slug my-project
python tools/auditkit.py score --slug my-project
python tools/auditkit.py validate --slug my-project
```

The host AI reads `AGENTS.md` to fill `evidence.jsonl`, `scoring.json`, and `report.md` under `audits/<slug>/` (never writing into the target project).

## Design boundaries (honest)

- **Read-only by default**: AUDIT writes only to `audits/<slug>/`. Changing target code (IMPLEMENT) requires recorded authorization, backup, plan scope checks, verification, and scoped rollback.
- **Anti-gaming**: frozen acceptance hashes, evidence tier caps, evidence-reuse dilution gate, non-author review gate (`reviewer != author`), and `review` records closing findings in `reviews.jsonl`.
- **What the independence gate does and does NOT prove**: `review` enforces distinct `reviewer != author` identity strings and persisted review records. It is a **process and record gate** — code cannot cryptographically prove that two strings belong to two different agents. Real independence must be provided by the caller (separate subagents, separate sessions, or different models). Likewise, `score`/`validate` verify *computational and structural correctness of scoring*, not that an AI's semantic judgments are inherently true.
- **Test-tampering hard gate (v1.11)**: patches that delete test files or net-remove test cases/assertions to hide source regressions are blocked from `approve` by default. Legitimate removal of obsolete tests requires an explicit `test_changes_justification` from the reviewer, recorded and printed in the report. Package-level Go failures (`FAIL\tpkg` / `[build failed]`) are tracked separately in `package_regressions` without inflating test counts or misattributing pre-existing baseline failures.
- **Public reproducible real-world gate benchmark**: [`bench/real-world/`](bench/real-world/README.md) pins **12 real OSS cases (6 good / 6 bad)** across **Python, Go, and JavaScript**, covering upstream fixes vs disguised reversals, dirty baselines that already contain real failing tests (old vs new failure separation), and test-tampering regressions. Ground truth runs independently outside ai-audit using a fixed deterministic finalize rule (no LLM judge). It proves **deterministic gate reproducibility** — not LLM semantic accuracy or human-calibrated scoring. A recorded reference snapshot is included for comparison.
- **Verifiable public CI runs (not just badges)**: v1.10.0 ([`2ab6d11` run #51323495082](https://github.com/a2872666297-collab/ai-audit/actions/runs/51323495082)), [`20c1df9` run #51337166833](https://github.com/a2872666297-collab/ai-audit/actions/runs/51337166833), [`882cf8a` run #51341325679](https://github.com/a2872666297-collab/ai-audit/actions/runs/51341325679), plus live history on the [Actions page](https://github.com/a2872666297-collab/ai-audit/actions). Two external third-party reviews (6.8/10 → 7.5/10) and our independent point-by-point responses (including items we deliberately chose *not* to build) are published in [`docs/外部评审与回应.md`](docs/外部评审与回应.md).
- **v1.12 real PR gate + branch protection**: `.github/workflows/change-gate.yml` runs the repo's own composite Action on every PR. [PR #1](https://github.com/a2872666297-collab/ai-audit/pull/1) passed all four CI matrix jobs and `change-gate` (`PASS`, exit 0; [run 51424197725](https://github.com/a2872666297-collab/ai-audit/actions/runs/51424197725)). The deliberately regressing [PR #2](https://github.com/a2872666297-collab/ai-audit/pull/2) was ruled `FAIL` (`verify_passed=false`, exit 1; [run 51424828763](https://github.com/a2872666297-collab/ai-audit/actions/runs/51424828763)), had `mergeStateStatus=BLOCKED`, and was closed without merging. Branch protection on `main` now requires a PR and these strict checks (`change-gate` plus the four CI matrix jobs), applies to admins (`enforce_admins=true`), forbids force-push/deletion, and requires linear history.
- **Zero bloat**: no web dashboard, no database, no message queue, no vector store, no paid LLM API calls inside the kernel.
- **Evidence vs. vibes**: internal self-audit and benchmark methodology are documented in [`docs/实现记录.md`](docs/实现记录.md) and [`docs/架构设计报告.md`](docs/架构设计报告.md). Long-term external production adoption metrics are **not** claimed.

## Documentation (Chinese originals)

- Execution rules: [`AGENTS.md`](AGENTS.md), [`docs/专项规程.md`](docs/专项规程.md)
- Full CLI reference: [`docs/命令参考.md`](docs/命令参考.md)
- Architecture & design rationale: [`docs/架构设计报告.md`](docs/架构设计报告.md)

## Development & tests

```bash
python -m pytest -q
```

MIT License.
