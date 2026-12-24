# ai-audit — Engineering audit, minimal modernization and teaching for unengineered projects

**[中文说明 (Chinese README)](README.md)** · English

[![CI](https://github.com/a2872666297-collab/ai-audit/actions/workflows/ci.yml/badge.svg)](https://github.com/a2872666297-collab/ai-audit/actions/workflows/ci.yml)

> Take a project that already works but is hard to change, understand it, decide what is truly missing, and **fix only what is necessary**; help the user understand the why along the way; turn verified lessons into reusable knowledge; and help sanitize a private project for safe GitHub reuse.
>
> The goal is **good enough, maintainable, deliverable — without over-engineering**. It is **not** an AI security audit, penetration test, vulnerability scanner or compliance certification.

## Four connected loops

1. **Engineering audit → minimal change → verification.** The host AI follows `AGENTS.md`: establish facts and real deliverables, score three separate views — **A engineering maturity / B deliverable fit / C engineering fit** — with traceable evidence. Before proposing a change, answer the five questions (what real problem it solves, actual usage, what breaks if removed, simpler alternative, added cost) and say explicitly what should **stay unchanged**. AUDIT is read-only by default. IMPLEMENT requires explicit user authorization, scoped changes, backup/rollback and before/after verification.
2. **Learn while auditing.** A context-aware classroom, a sourced glossary and explanations tied to the actual project help the user understand *why* a change is needed, what a term means and whether a simpler option exists. Teaching is available on demand, not injected as boilerplate into every report. The goal is that after AI finishes, the human can still understand, judge and maintain the result.
3. **Research → controlled self-improvement.** `auditkit intake` / `patrol` turn external material into candidates. Provenance checks, a throwaway sandbox, independent non-author review and backup/rollback merge are required before knowledge enters the glossary/lessons/rubric. Web pages are untrusted input; **rules never change automatically**. Staying current means adding verifiable knowledge, not chasing buzzwords.
4. **Private project → reusable open-source project.** `auditkit opensource` is a dry run by default. With `--apply` it creates a fresh staging copy, scans for secrets and local paths, sanitizes, prepares LICENSE/README/`.gitignore`, re-scans, and only then initializes a clean single-commit repo. Private git history is never imported. No scanner guarantees zero leakage; whether and how to open-source a project remains a human decision.

The through-line: audit → teach the human → make a minimal, verified change → keep trustworthy lessons → share the sanitized result so others can reuse it.

## Who it is for

Projects built with AI coding assistants, low-code tools or ad-hoc scripting: personal automation, small tools, content/data pipelines and agent workflows. They work, but depend on one machine or one person; they lack tests, documentation or reproducible outputs. Teams doing ordinary engineering audits and change reviews can use it too. It never requires a microservice, database, queue or heavy process just to look “advanced”.

Start with the worked example: [`docs/案例-下载目录整理器.md`](docs/案例-下载目录整理器.md) (a working-but-risky download organizer modernized minimally, with reproducible checks).

## Start here

Install the shared Skill/CLI once (it does not silently edit harness config), then ask: *“Use ai-audit to audit this project — don't change it yet; show the minimal changes and what should stay as is.”*

```bash
python tools/auditkit.py integrate install
python tools/auditkit.py integrate status
python tools/auditkit.py precheck --target /path/to/project   # seconds, read-only, no final score
```

For a full audit the host AI follows [`AGENTS.md`](AGENTS.md) and [`docs/专项规程.md`](docs/专项规程.md): `scan`, `flags`, `acceptance`, `deepchecks`, `checklist`, evidence, `score`, `validate`. The complete command and data reference is [`docs/命令参考.md`](docs/命令参考.md) (Chinese). Source-level details, including the Chinese changelog and architecture, live in [`CHANGELOG.md`](CHANGELOG.md) and [`docs/架构设计报告.md`](docs/架构设计报告.md).

## Evidence foundation (supports the loops; not the product's main subject)

- **Evidence, not vibes.** E0 docs cap at L1, E1 code/config at L2, E2 repeatable checks and E3 real deliverables at L3; L4 needs sustained E4 production evidence. Unverified stays marked as unverified.
- **Independent review and anti-gaming.** Findings are closed only by a non-author reviewer; B deliverable levels are recomputed from frozen evaluation snapshots and cannot be hand-edited; independence is disclosed by tier.
- **Deterministic change gate (optional evidence tool).** `review-change` compares real before/after sandboxes, applies hard gates (paths, secrets, weakened tests, regressions, architecture shocks) and outputs PASS/FAIL/BLOCKED. `adjudicate` accepts no caller verdict and fails closed when tests were not run. It protects a change review when you need one; it does not define the whole project. See [`docs/SARIF与GitHubAction.md`](docs/SARIF与GitHubAction.md).
- **Optional outside lenses (v1.13).** `review-change external-review` imports an Open Code Review JSON that the user ran separately as unverified advisory candidates only; it never installs or calls the external model or changes `rule_verdict` / `final`. `hotspots` exposes a read-only git-history lens inspired by CodeScene's public hotspot guide; it is not a code-health score and does not affect grading. See [`docs/竞品吸收-首版.md`](docs/竞品吸收-首版.md) (Chinese).
- **Publicly checkable limits.** CI runs the suite on Linux/Windows × Python 3.12/3.14; a 12-case real-world change-gate benchmark and its runs are public. These prove only those deterministic properties — not LLM semantic accuracy, human calibration or industry-standard status.

## Explicit non-goals

Not AI security auditing, network security auditing, penetration testing or compliance certification. Secret/path/injection checks are engineering safeguards only. It does not automatically change or merge code, auto-merge web pages into rules, or auto-publish private projects. It does not claim human-gold-standard calibration for A/B/C/S or zero-leak guarantees for scanners. No web console, database, queue, vector store or paid-model API is built in; the deterministic tooling uses only the Python standard library.
