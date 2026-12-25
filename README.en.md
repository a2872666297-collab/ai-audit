<div align="center">
  <img src="docs/assets/banner.svg" alt="ai-audit — Evidence-driven engineering audit for AI-built projects" width="100%">
</div>

<p align="center">
  <b>English</b> · <a href="README.md">简体中文</a>
</p>

<p align="center">
  <a href="https://github.com/a2872666297-collab/ai-audit/actions/workflows/ci.yml"><img src="https://github.com/a2872666297-collab/ai-audit/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/a2872666297-collab/ai-audit/releases/latest"><img src="https://img.shields.io/github/v/release/a2872666297-collab/ai-audit?label=release" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/a2872666297-collab/ai-audit" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/interface-Skill%20%C2%B7%20CLI%20%C2%B7%20MCP-6366f1" alt="Skill · CLI · MCP">
</p>

<h1 align="center">ai-audit</h1>

<p align="center"><b>Turn “it works, but nobody dares to change it” into a project you can verify, maintain and deliver.</b><br>
Engineering audit, minimal change, sandboxed verification and controlled self-improvement for the AI-coding era.</p>

> **Who is it for?** Small tools, automations, content/data pipelines and agent workflows built with AI coding assistants, low-code tools or ad-hoc scripts. They already work, but depend on one machine or one person, lack tests or documentation, and their output cannot be reproduced. It also fits ordinary teams doing engineering audits and change reviews.
>
> **What it is not:** an AI security audit, penetration test, vulnerability scanner or compliance certification. It will never force a microservice, database, queue or heavy process onto a small project.

## At a glance

| | |
|---|---|
| **What** | Evidence-driven engineering audit and minimal-change system; read-only by default, code changes require explicit user authorization |
| **Interfaces** | Agent Skill · CLI (`auditkit`) · pure-stdlib MCP stdio server · GitHub Action |
| **Three scores** | **A** engineering maturity / **B** deliverable fit / **C** engineering fit (over-engineering + under-engineering); always shown side by side, composite score is only a reference |
| **Evidence** | E0 documentation → E1 code/config → E2 repeatable checks → E3 real deliverables → E4 sustained production outcomes; “unknown” is written as unknown |
| **Loops** | audit → minimal change → verify; on-demand teaching; research → controlled self-improvement; private project → safe open-source |
| **Runtime** | Python 3.12+; the deterministic core uses only the standard library |
| **Version** | `v1.18.0` · [CHANGELOG](CHANGELOG.md) · [Release](https://github.com/a2872666297-collab/ai-audit/releases/latest) |
| **CI** | Ubuntu / Windows × Python 3.12 / 3.14 full test matrix + read-only open-source self-check |

## Why not another AI code review?

| Typical AI review | ai-audit |
|---|---|
| Suggestions based on vibes, hard to audit | Every claim is bound to an evidence tier and file/line location in `evidence.jsonl` |
| One-shot comments | Acceptance criteria and fixed samples (B score) are frozen first and recomputed by `evaluate --apply` |
| “Trust me, the fix is safe” | `review-change` runs before/after tests on the real baseline in a temporary sandbox; regressions, scope violations, secrets and test weakening are hard gates |
| Anyone can close a finding | Findings need a non-author independent review (`closed_by_review`); self-check does not count |
| Chase buzzwords, add frameworks | Read-only by default; five-question refutation; explicitly lists what should stay unchanged; no over-engineering |
| Make the project heavier | Fix only what is necessary; zero third-party runtime dependencies in the core flow |

## Four connected loops

```mermaid
flowchart LR
    A["1. Audit → minimal change → verify"] --> B["2. On-demand teaching<br/>understand, judge, take over"]
    B --> C["3. Research → controlled update<br/>candidate / sandbox / review / merge"]
    C --> D["4. Private project → safe open-source<br/>sanitize / rescan / human approval"]
    A -.-> E["Evidence foundation<br/>E0–E4 · L0–L4 · independent review · review-change"]
    B -.-> E
    C -.-> E
    D -.-> E
```

1. **Engineering audit → minimal change → verification.** The host AI follows [`AGENTS.md`](AGENTS.md), establishes facts and real deliverables, and scores A/B/C separately. Before proposing a change it answers the five questions (real problem, actual usage, what breaks if removed, simpler alternative, added cost) and states what should **stay unchanged**. AUDIT is read-only by default. IMPLEMENT requires explicit authorization, scope guards, backup/rollback and before/after verification with the same acceptance criteria.
2. **Learn while auditing.** On-demand lessons, a sourced glossary and examples tied to the current project explain *why* a change is needed, what a term means and whether a simpler option exists. Teaching is not injected into every report.
3. **Research → controlled self-improvement.** `auditkit intake` / `patrol` turn external material into candidates. Provenance checks, a throwaway sandbox, independent non-author review and backup/rollback merge are required before knowledge enters the glossary, lessons or rubric. Web pages are untrusted input; **rules never change automatically**.
4. **Private project → safe open-source.** `auditkit opensource` is a dry run by default. With `--apply` it creates a fresh staging copy, scans for secrets and local paths, sanitizes, prepares LICENSE/README/`.gitignore`, rescans, and refuses to publish dirty output. Private git history is never imported. No scanner guarantees zero leakage; whether to open-source remains a human decision.

Replayable commands, real outputs and boundaries for each loop: [`docs/四条主闭环复验.md`](docs/四条主闭环复验.md) (Chinese).

## Cases and data

Public summaries of two real audits (project names and business identifiers anonymized; raw audit archives under `audits/<slug>/` are not published):

| Case | Scale | A / B / C / S | Coverage and evidence | Outcome |
|---|---|---|---|---|
| An e-commerce product-selection automation workflow (anonymized; 8 rounds of audit + authorized fixes + independent review) | ~690 production modules, 2,770 offline tests, 12-step gate | 69.5 / 68.5 / 95.0 / 72.9 (high-risk preset 45/40/15) | A 69/69 items; B 10/10 criteria, 4/4 samples; 100 evidence entries (E0 2 / E1 18 / E2 56 / E3 24) | 21 findings all closed or fixed, 0 open P0/P1/P2; 84 oversized files split to 0; untested targets 67→0; B 58.3→68.5 |
| ai-audit self-audit (dogfooding) | 46 checks, 6 acceptance criteria | 75.0 / 75.0 / 100.0 / 78.8 (lightweight preset 35/50/15) | A 46/46 items; B 6/6 criteria, 5 fresh samples | 18 findings; 0 open P0/P1/P2; 4-matrix CI green (380 passed / 1 skipped at self-audit time); first pass 73.6 → 78.8 |

Full process, scoring rules, independent review and limits: [`docs/案例-真实项目审计.md`](docs/案例-真实项目审计.md) (Chinese). Minimal-change walkthrough: [`docs/案例-下载目录整理器.md`](docs/案例-下载目录整理器.md).

## Quick start (60 seconds)

```bash
git clone https://github.com/a2872666297-collab/ai-audit.git
cd ai-audit

python tools/auditkit.py integrate install    # install the shared Skill/CLI; does not silently edit harness configs
python tools/auditkit.py integrate status
python tools/auditkit.py precheck --target /path/to/your-project   # seconds, read-only, no final score
```

Then send this to your coding agent (Claude Code, Codex, Cursor, Gemini CLI, Kimi, MiniMax Code, WorkBuddy, ZCode, etc.):

> Use ai-audit to audit this project — don't change it yet. Give me an engineering health check, the minimal necessary changes, and what should stay as is.

Or use the CLI directly:

```bash
python tools/auditkit.py scan       --target /path/to/project --slug my-project
python tools/auditkit.py flags      --slug my-project
python tools/auditkit.py acceptance --slug my-project
python tools/auditkit.py deepchecks --slug my-project --target /path/to/project
python tools/auditkit.py checklist  --slug my-project
# The host AI gathers evidence and writes evidence/scoring/report; bind real deliverables with evaluate
python tools/auditkit.py score      --slug my-project
python tools/auditkit.py validate   --slug my-project
python tools/auditkit.py round      --slug my-project --save --note "round 1"
```

> All artifacts stay in ai-audit's own `audits/<slug>/`; the audited project directory is always read-only.

## Core capabilities

| Module | What you get | Entry points |
|---|---|---|
| **Engineering audit** | Project profile, applicability flags, itemized checklist, evidence tiers (E0–E4 → L0–L4), A/B/C/S scoring, 18-section report | `scan` · `flags` · `checklist` · `score` · `validate` |
| **Deep checks** | God files / oversized modules / function complexity, duplicate code / mechanical split / dead-code clues, delivery index, sibling deliverable consistency, documented commands executed for real | `deepchecks` |
| **Agent engineering practice clues** | 12 read-only cue families: tool_contract, bounded_loop, trajectory_eval, eval_isolation, memory_governance, human_approval, deterministic_gate, plus architecture_fitness, actionable_feedback, harnessability, multi_trial_eval, grader_calibration | `deepchecks` → `agent_practice` |
| **Coding-agent guardrails** | Instruction file size, `.claude/settings*.json` allow/deny, hook script refs, CI PR triggers, CODEOWNERS; since v1.17 also MCP config and Skill script reference clues | `agentchecks` |
| **Deliverable acceptance (B score)** | Frozen criteria and boundary samples, fixed evaluation sets, `evaluate --apply` write-back; manual edits or downgrades are rejected by recomputation | `acceptance` · `evalset` · `evaluate` |
| **Change review** | Hard gates for paths/secrets/test weakening/scope; before/after tests on the real baseline in a temporary sandbox; rule verdict + semantic report; SARIF output | `review-change` · `ai_bridge.py` · MCP |
| **Controlled knowledge update** | Candidate → provenance/dedupe → sandbox → non-author review → merge/rollback; `patrol` only produces candidates | `intake` |
| **Safe open-source** | Dry run → staging sanitize/rescan; never imports private history, never publishes automatically | `opensource` |
| **On-demand teaching** | Glossary and lesson templates; triggered only when the user names a term or asks for a deep explanation | `teaching` · `glossary` |
| **Cross-harness access** | Skill + CLI + pure-stdlib MCP stdio server; every harness calls the same deterministic core | `integrate` |

![review-change sandbox review demo](docs/assets/review-change-demo.gif)

*`review-change`: collect a change → run before/after tests in a temporary sandbox → rule verdict → semantic report. It is not “look at the diff and approve by feeling”.*

## How it works

```mermaid
flowchart TB
    U["Your project / change"] --> P["precheck / scan / deepchecks<br/>read-only deterministic clues"]
    P --> H["Host AI gathers evidence per AGENTS.md"]
    H --> F["acceptance: freeze criteria<br/>evalset: fix samples"]
    F --> E["evidence.jsonl + scoring.json"]
    E --> S["auditkit score / validate<br/>A maturity · B deliverable fit · C engineering fit"]
    S --> R["report.md + findings.json"]
    R -->|explicit user authorization| I["IMPLEMENT<br/>authorize · baseline · plan"]
    I --> V["review-change verify<br/>before / after tests in a sandbox"]
    V --> C["Non-author review closes findings<br/>closed_by_review"]
    R --> T["On-demand teaching / intake / opensource"]
```

- **A** engineering maturity (requirements, architecture, data, reliability, tests, security, observability, ops, docs, resource efficiency);
- **B** deliverable fit (freeze criteria and samples first; judge real deliverables as `pass / partial / fail / unknown`; “the program runs” is not “the deliverable is good”);
- **C** engineering fit (100 − over-engineering deduction − under-engineering deduction; every deduction answers five questions, cites evidence and survives refutation);
- **S** composite reference score (default 0.40A + 0.45B + 0.15C; lightweight tools preset 35/50/15). A/B/C are always shown together, with warnings when any score <60 or the gap is ≥30.

## Evidence and quality

- **Evidence, not vibes.** E0 docs cap at L1, E1 code/config at L2, E2 repeatable checks and E3 real deliverables at L3, E4 sustained production outcomes at L4. Missing evidence is reported as unknown; low coverage is not passed off as a complete audit.
- **Independent review and tamper resistance.** Findings require a non-author review to close; B-score levels and evidence are recomputed and bound from `evaluate` output, so manual edits are rejected; independence levels are disclosed.
- **Deterministic change gates.** `review-change` runs tests on the real baseline in a temporary before/after copy and returns PASS / FAIL / BLOCKED on scope, secrets, test weakening, regressions and architecture impact. `adjudicate` never accepts a caller verdict; missing verification fails closed.
- **Publicly checkable.** CI runs the full suite on Ubuntu/Windows × Python 3.12/3.14 (main: 381 passed, 1 skipped; 382 collected; same at v1.18.0); 12 real-world open-source change benchmarks, run records and unfinished items live in [`CHANGELOG.md`](CHANGELOG.md), [`bench/real-world/README.md`](bench/real-world/README.md) and [`docs/外部评审与回应.md`](docs/外部评审与回应.md).
- **Optional external aids.** `review-change external-review` imports a user-run OpenCodeReview JSON only as advisory candidates; `hotspots` adds read-only review-order clues; `sonar` summarizes user-run SonarQube results as a read-only health light. None changes scoring or gates; boundaries are in [`docs/竞品吸收-首版.md`](docs/竞品吸收-首版.md).

## Explicit non-goals

- Not an AI security audit, network security audit, penetration test or compliance certification; secret/path/injection clues are only an engineering baseline.
- Not an agent runtime or general-purpose agent harness: it does not run, orchestrate or host agents, nor collect agent trajectories. It is invoked by a host harness as a Skill / CLI / MCP / GitHub Action, while `agent_practice` / `agentchecks` provide read-only clues only.
- Never decides to change code, merge, rewrite rules from web pages, or open-source a private project on its own.
- Does not claim A/B/C/S scores are certified against a human gold standard, nor that any scanner guarantees zero leakage.
- No web console, database, message queue, vector store or paid-model calls; the deterministic core uses only the Python standard library.

## Documentation map

| Topic | Where |
|---|---|
| Execution rules and hard constraints | [`AGENTS.md`](AGENTS.md) |
| All commands, parameters and data formats | [`docs/命令参考.md`](docs/命令参考.md) |
| Specialized workflows (coding-agent guardrails, acceptance, authorized implementation, teaching/incremental, intake, cross-environment) | [`docs/专项规程.md`](docs/专项规程.md) |
| Architecture and trade-offs | [`docs/架构设计报告.md`](docs/架构设计报告.md) · [`PROJECT.md`](PROJECT.md) |
| Worked case studies | [`docs/案例-下载目录整理器.md`](docs/案例-下载目录整理器.md) · [`docs/案例-真实项目审计.md`](docs/案例-真实项目审计.md) |
| Agent / Harness read-only self-check checklist | [`docs/Agent-Harness自检清单.md`](docs/Agent-Harness自检清单.md) |
| Change review, SARIF and GitHub Action | [`docs/SARIF与GitHubAction.md`](docs/SARIF与GitHubAction.md) |
| Replay of the four loops | [`docs/四条主闭环复验.md`](docs/四条主闭环复验.md) |
| External reviews, responses and adoption boundaries | [`docs/外部评审与回应.md`](docs/外部评审与回应.md) · [`docs/竞品吸收-首版.md`](docs/竞品吸收-首版.md) |
| Research sources and patrol list (v1.17) | [`docs/知识源与巡检清单.md`](docs/知识源与巡检清单.md) |
| Releases and changelog | [`CHANGELOG.md`](CHANGELOG.md) |

Most deep documentation is currently Chinese-first; issues and PRs in English are welcome.

## Development and checks

```bash
python -m pip install pytest pytest-xdist   # same test runner as CI
python -m pytest -q                        # full test suite
python tools/auditkit.py opensource         # read-only open-source dry run; must have no blocking findings
```

- Contributing guide and PR conventions: [`CONTRIBUTING.md`](CONTRIBUTING.md)
- Report security issues privately: [`SECURITY.md`](SECURITY.md)
- License: [`MIT`](LICENSE)

<p align="center"><sub>Give a project engineering discipline — not extra weight. If ai-audit helps, Star, open an Issue or send a PR.</sub></p>
