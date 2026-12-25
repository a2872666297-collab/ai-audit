<div align="center">
  <img src="docs/assets/banner.svg" alt="ai-audit — Evidence-driven engineering audit for AI-built projects" width="100%">
</div>

<p align="center">
  <a href="README.en.md">English</a> · <b>简体中文</b>
</p>

<p align="center">
  <a href="https://github.com/a2872666297-collab/ai-audit/actions/workflows/ci.yml"><img src="https://github.com/a2872666297-collab/ai-audit/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/a2872666297-collab/ai-audit/releases/latest"><img src="https://img.shields.io/github/v/release/a2872666297-collab/ai-audit?label=release" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/a2872666297-collab/ai-audit" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/interface-Skill%20%C2%B7%20CLI%20%C2%B7%20MCP-6366f1" alt="Skill · CLI · MCP">
</p>

<h1 align="center">ai-audit</h1>

<p align="center"><b>把“能用但没人敢改”的项目，变成可验证、可接手、可交付的工程资产。</b><br>
面向 AI 编程时代的工程审计、最小必要改造、沙盒验证与受控知识更新。</p>

> **它是给谁用的？** 用 AI 编程助手、低代码或脚本快速做出来、确实在跑，但缺测试、缺说明、依赖某台机器、产出不可复验的项目。也适合正常团队做工程审计与改动评审。
>
> **它不是什么？** 不是 AI 安全审计、渗透测试、漏洞扫描或合规认证；也不会要求你把小工具改造成微服务、数据库、队列或大系统。

## 一眼看懂

| | |
|---|---|
| **定位** | 证据驱动的工程审计与最小改造系统；默认只读，改代码必须用户明确授权 |
| **入口** | Agent Skill · CLI（`auditkit`）· 纯标准库 MCP stdio server · GitHub Action |
| **三分数** | **A** 工程成熟度 / **B** 产出符合度 / **C** 工程适配度（含 OE 过度工程化 / UG 欠工程化）；三分数并列呈现，综合分仅作参考 |
| **证据** | E0 文档声明 → E1 代码/配置 → E2 可重复测试/静态检查 → E3 真实产出 → E4 持续业务效果；没证据写未验证 |
| **主闭环** | 审计 → 最小改造 → 验证；按需教学；调研 → 受控自我迭代；私有项目 → 安全开源 |
| **运行环境** | Python 3.12+；核心确定性工具仅用标准库 |
| **当前版本** | `v1.18.0` · [CHANGELOG](CHANGELOG.md) · [Release](https://github.com/a2872666297-collab/ai-audit/releases/latest) |
| **CI** | Ubuntu / Windows × Python 3.12 / 3.14 四矩阵全量测试 + 开源发布只读自检 |

## 为什么不是“又一个 AI code review”？

| 常见 AI 评审 | ai-audit |
|---|---|
| 给建议、靠感觉、难以复核 | 每条结论绑定证据分级与文件/行号位置，写进 `evidence.jsonl` |
| 评完就完 | 先冻结验收标准与固定样本（B 类），再用 `evaluate --apply` 绑定复算 |
| 改代码靠自信 | `review-change` 在临时副本用真基线跑 before/after 测试；回归、越界、密钥、测试削弱硬门禁 |
| 谁都能关单 | findings 关单必须非作者独立复核（`closed_by_review`），作者自查不算 |
| 追热词、堆框架 | 默认只读；五问反证；明确“可以保持不变”的部分；不过度工程化 |
| 把项目越改越重 | 只补最必要的那几处；核心流程零第三方运行时依赖 |

## 四条主闭环

```mermaid
flowchart LR
    A["① 审计 → 最小改造 → 验证"] --> B["② 按需教学<br/>让人看懂、判断、接手"]
    B --> C["③ 调研 → 受控自我迭代<br/>候选 / 沙盒 / 独立复核 / 合并"]
    C --> D["④ 私有项目 → 安全开源<br/>清洗 / 复扫 / 人工确认"]
    A -.-> E["证据底座<br/>E0–E4 · L0–L4 · 独立复核 · review-change"]
    B -.-> E
    C -.-> E
    D -.-> E
```

1. **工程化审计 → 最小必要改造 → 验证**：按 [`AGENTS.md`](AGENTS.md) 先看清事实和真实产出，再分 A/B/C 评估；改造前逐项回答五问（解决什么真实问题、实际怎么用、删了会坏什么、有无更简单替代、新增多少成本），写清哪些**可以保持不变**。默认 AUDIT 只读；只有用户明确授权才进入 IMPLEMENT，实施前有范围守卫/备份，实施后用同一验收标准验证，可回滚。
2. **边审边学**：按需课堂、术语库和贴着当前项目的实例，解释“为什么改、这个术语是什么、有没有更简单办法”；不把报告强行变教材，也不在普通审计末尾自动开课。
3. **联网调研 → 受控自我迭代**：`auditkit intake` / `patrol` 把外部资料变成候选，经出处/查重核验、临时沙盒、非作者独立复核、备份合并后才进入知识库；网页一律是不可信输入，**不自动改规则**。
4. **私有项目 → 安全开源**：`auditkit opensource` 默认只读演练，`--apply` 才在全新 staging 目录做敏感信息/本地路径扫描、脱敏、LICENSE/README/`.gitignore` 整理与复扫；不导入私有 git 历史，复扫不通过就清掉输出。扫描器不保证“零泄漏”，是否开源由人判断。

每条主路径的可复验命令、实际输出与边界：[`docs/四条主闭环复验.md`](docs/四条主闭环复验.md)。

## 案例与数据

两轮真实审计的公开摘要（项目名与业务标识已隐去，原始档案 `audits/<slug>/` 不随仓库发布）：

| 案例 | 规模 | A / B / C / S | 覆盖与证据 | 主要结果 |
|---|---|---|---|---|
| 某电商选品自动化工作流（匿名；8 轮审计 + 授权修复 + 独立复核） | 约 690 个生产模块、2,770 条离线测试、12 步门禁 | 69.5 / 68.5 / 95.0 / 72.9（高风险预设 45/40/15） | A 69/69 项；B 10/10 准则、4/4 样本；100 条证据（E0 2 / E1 18 / E2 56 / E3 24） | 21 条发现全部关闭或修复，开放 P0/P1/P2 = 0；84 个超大文件拆到 0；无关联测试目标 67→0；B 58.3→68.5 |
| ai-audit 自审（dogfooding） | 46 项检查、6 条验收准则 | 75.0 / 75.0 / 100.0 / 78.8（轻量工具预设 35/50/15） | A 46/46 项；B 6/6 准则、5 个新鲜样本 | 18 条发现；开放 P0/P1/P2 = 0；CI 四矩阵通过（2026-12-23 自审时 380 通过 / 1 跳过）；首轮 73.6 → 78.8 |

完整过程、评分口径、独立复核与「未验证 / 未做到」的边界：[`docs/案例-真实项目审计.md`](docs/案例-真实项目审计.md)。最小改造样板（32 行脚本 → 74 行 + 4 条测试、零第三方依赖）见 [`docs/案例-下载目录整理器.md`](docs/案例-下载目录整理器.md)。

## 60 秒上手

```bash
git clone https://github.com/a2872666297-collab/ai-audit.git
cd ai-audit

python tools/auditkit.py integrate install    # 安装共享 Skill/CLI（不擅自改 harness 配置）
python tools/auditkit.py integrate status
python tools/auditkit.py precheck --target /path/to/your-project   # 秒级只读预检，不给最终分数
```

然后把这句话交给你的编码 Agent（Claude Code、Codex、Cursor、Gemini CLI、Kimi、MiniMax Code、WorkBuddy、ZCode 等均可）：

> 用 ai-audit 审一下这个项目，先别改：做工程化体检，指出最小必要改造，并列明哪些应保持不动。

也可以直接把本仓库当 CLI 用：

```bash
python tools/auditkit.py scan       --target /path/to/project --slug my-project
python tools/auditkit.py flags      --slug my-project
python tools/auditkit.py acceptance --slug my-project
python tools/auditkit.py deepchecks --slug my-project --target /path/to/project
python tools/auditkit.py checklist  --slug my-project
# 宿主 AI 按 AGENTS.md 取证并写 evidence/scoring/report；真实产出用 evaluate 绑定验收结果
python tools/auditkit.py score      --slug my-project
python tools/auditkit.py validate   --slug my-project
python tools/auditkit.py round      --slug my-project --save --note "首轮审计"
```

> 所有档案只写在 ai-audit 自己的 `audits/<slug>/`；被审项目目录永远只读，不需要把报告写进别人仓库。

## 核心能力

| 模块 | 你得到什么 | 入口 |
|---|---|---|
| **工程审计** | 画像、适用范围 flags、逐项检查表、证据分级（E0–E4 → L0–L4）、A/B/C/S 评分、18 项报告 | `scan` · `flags` · `checklist` · `score` · `validate` |
| **深水区线索** | 上帝文件/超大模块/函数复杂度、重复代码/机械拆分/死代码线索、交付索引、兄弟交付物一致性、文档声明命令实测 | `deepchecks` |
| **Agent 工程实践线索** | 12 类只读线索：tool_contract、bounded_loop、trajectory_eval、eval_isolation、memory_governance、human_approval、deterministic_gate，以及 architecture_fitness、actionable_feedback、harnessability、multi_trial_eval、grader_calibration | `deepchecks` → `agent_practice` |
| **编码 Agent 护栏** | 指令文件体积、`.claude/settings*.json` allow/deny、hooks 脚本引用、CI PR 触发、CODEOWNERS；v1.17 起含 MCP 配置与 Skill 脚本引用只读线索 | `agentchecks` |
| **产出验收（B 类）** | 冻结验收标准与边界样本、固定样本集、`evaluate --apply` 回写；手改与降级会被复算拒绝 | `acceptance` · `evalset` · `evaluate` |
| **改动评审** | 路径/密钥/测试削弱/越界硬门禁；临时副本真基线 before/after 测试；规则裁决与语义定稿；SARIF 输出 | `review-change` · `ai_bridge.py` · MCP |
| **受控知识更新** | 外部资料候选 → 出处/查重 → 沙盒 → 非作者复核 → 合并/回滚；`patrol` 只产候选 | `intake` |
| **安全开源** | 只读演练 → staging 清洗/脱敏/复扫；不导入私有历史、不自动发布 | `opensource` |
| **按需教学** | 术语库与课堂模板；仅用户点名或要求讲透时触发 | `teaching` · `glossary` |
| **跨环境接入** | Skill + CLI + 纯标准库 MCP stdio server；任何 harness 都调用同一确定性内核 | `integrate` |

![review-change 沙盒评审演示](docs/assets/review-change-demo.gif)

*`review-change`：采集改动 → 临时副本真基线测试 → 规则裁决 → 语义报告；不是“看完 diff 凭感觉 approve”。*

## 工作方式

```mermaid
flowchart TB
    U["你的项目 / 改动"] --> P["precheck / scan / deepchecks<br/>只读确定性线索"]
    P --> H["宿主 AI 按 AGENTS.md 取证"]
    H --> F["acceptance 冻结标准<br/>evalset 固定样本"]
    F --> E["evidence.jsonl + scoring.json"]
    E --> S["auditkit score / validate<br/>A 工程成熟度 · B 产出符合度 · C 工程适配度"]
    S --> R["report.md + findings.json"]
    R -->|用户明确授权| I["IMPLEMENT<br/>authorize · baseline · plan"]
    I --> V["review-change verify<br/>临时副本 before / after 测试"]
    V --> C["findings 非作者独立复核<br/>closed_by_review"]
    R --> T["按需教学 / intake 受控更新 / opensource 安全开源"]
```

- **A** 工程成熟度（需求、架构、数据、可靠性、测试、安全、可观测、运维、文档、资源效率）；
- **B** 产出符合度（先冻结准则与样本，再按真实产物判 `pass / partial / fail / unknown`，不把“程序跑通”当“产出合格”）；
- **C** 工程适配度（100 − OE 过度工程化扣分 − UG 欠工程化扣分；每笔都过五问、要证据并被反驳检查）；
- **S** 综合参考分（默认 0.40A + 0.45B + 0.15C；轻量工具预设 35/50/15），A/B/C 任何时候必须并列，任一 <60 或极差 ≥30 自动警示。

## 证据底座与质量

- **证据不伪造**：E0 文档声明最高只到 L1，E1 代码/配置最高 L2，E2 可重复测试/静态检查与 E3 真实产物最高 L3，E4 持续业务效果才可到 L4；没证据写未验证，覆盖不足不冒充完整审计。
- **独立复核与反手改**：findings 关单必须非作者复核；B 类产出等级/证据由 `evaluate` 原始结果复算并绑定，手改会被拒绝；独立性分档如实披露。
- **确定性改动门禁**：`review-change` 在临时 before/after 副本里用真基线跑测试，按路径/密钥/测试削弱/回归/架构冲击给出 PASS / FAIL / BLOCKED；`adjudicate` 不接收调用方 verdict，未验证或命令没跑出测试时 fail-closed。
- **公开可核验**：CI 在 Ubuntu/Windows × Python 3.12/3.14 四矩阵运行全量测试（当前 main：381 项通过、1 项跳过；共收集 382 项；v1.18.0 同）；12 个真实开源改动基准、公开运行记录与未完成项见 [`CHANGELOG.md`](CHANGELOG.md)、[`bench/real-world/README.md`](bench/real-world/README.md)、[`docs/外部评审与回应.md`](docs/外部评审与回应.md)。
- **可选外部补强**：`review-change external-review` 只导入用户自己跑的 OpenCodeReview JSON 当候选线索；`hotspots` 借公开热点方法给只读排查顺序；`sonar` 把用户自己跑的 SonarQube 结果汇总成只读体检灯。三者都不改评分/门禁，边界见 [`docs/竞品吸收-首版.md`](docs/竞品吸收-首版.md)。

## 明确不做什么

- 不是 AI 安全审计 / 网络安全审计 / 渗透测试 / 合规认证；密钥、路径、注入线索检查只是工程安全底线。
- 不是 Agent runtime 或通用 Agent Harness：不运行、编排或托管 Agent，也不采集 Agent 轨迹；自身作为 Skill / CLI / MCP / GitHub Action 被宿主 harness 调用，`agent_practice` / `agentchecks` 只提供只读线索。
- 不替用户自动决定改代码或自动合并；不自动抓网页改规则；不自动把私有项目公开。
- 不宣称 A/B/C/S 主观评分已被人工金标准认证；不宣称任何扫描器能保证开源零泄漏。
- 不建 Web 控制台、数据库、消息队列、向量库、付费模型调用；核心确定性工具只用 Python 标准库。

## 文档地图

| 想了解 | 看这里 |
|---|---|
| 执行规程与硬约束 | [`AGENTS.md`](AGENTS.md) |
| 全部命令、参数与数据格式 | [`docs/命令参考.md`](docs/命令参考.md) |
| 专项流程（编码 Agent 护栏、验收、授权实施、教学/增量、intake、跨环境） | [`docs/专项规程.md`](docs/专项规程.md) |
| 架构设计与取舍 | [`docs/架构设计报告.md`](docs/架构设计报告.md) · [`PROJECT.md`](PROJECT.md) |
| 真实案例 | [`docs/案例-下载目录整理器.md`](docs/案例-下载目录整理器.md) · [`docs/案例-真实项目审计.md`](docs/案例-真实项目审计.md) |
| Agent / Harness 只读自检清单 | [`docs/Agent-Harness自检清单.md`](docs/Agent-Harness自检清单.md) |
| 改动评审与 SARIF / GitHub Action | [`docs/SARIF与GitHubAction.md`](docs/SARIF与GitHubAction.md) |
| 四条主闭环复验记录 | [`docs/四条主闭环复验.md`](docs/四条主闭环复验.md) |
| 外部评审、回应与吸收边界 | [`docs/外部评审与回应.md`](docs/外部评审与回应.md) · [`docs/竞品吸收-首版.md`](docs/竞品吸收-首版.md) |
| 调研源与巡检清单（v1.17） | [`docs/知识源与巡检清单.md`](docs/知识源与巡检清单.md) |
| 版本与变更记录 | [`CHANGELOG.md`](CHANGELOG.md) |

## 开发与验证

```bash
python -m pip install pytest pytest-xdist   # 与 CI 相同的测试运行器
python -m pytest -q                        # 全量测试
python tools/auditkit.py opensource         # 开源发布只读演练，不应有 blocking
```

- 贡献流程与 PR 约定：[`CONTRIBUTING.md`](CONTRIBUTING.md)
- 安全问题私下报告：[`SECURITY.md`](SECURITY.md)
- 许可证：[`MIT`](LICENSE)

<p align="center"><sub>给项目补工程化，不是给项目加负担。如果 ai-audit 对你有帮助，欢迎 Star、Issue 或 PR。</sub></p>
