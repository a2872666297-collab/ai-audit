# ai-audit — 非工程化项目的工程化审计、优化与教学

**中文说明** · [English README](README.en.md)

[![CI](https://github.com/a2872666297-collab/ai-audit/actions/workflows/ci.yml/badge.svg)](https://github.com/a2872666297-collab/ai-audit/actions/workflows/ci.yml)

> 把一个“已经能用，却没人敢改、换人接不住”的项目先读懂、再判断哪里真缺、**只补最必要的那几处**；在做的过程中让使用者真正学懂；把可信经验沉淀回来，把能复用的项目脱敏后安全开源。
>
> 目标是**够用、可维护、可交付、不过度**，不是把每个项目都变成大系统。**它不是 AI 安全审计、渗透测试、漏洞扫描或合规认证工具。**

## 四条主闭环

1. **工程化审计 → 最小必要改造 → 验证**：按《AGENTS.md》的规程，先看清项目事实和真实产出，再分 **A 工程化成熟度 / B 产出符合度 / C 工程适配度** 评估，三分数并列、证据可回查。改造前逐项回答五问（解决什么真实问题、实际怎么用、删了会坏什么、有无更简单替代、新增多少成本），明确哪些**可以保持不变**。默认 AUDIT 只读；只有用户明确授权才进入 IMPLEMENT，实施前有范围守卫/备份，实施后用同一验收标准验证，可回滚。
2. **边审边学**：按需课堂、术语库和贴着当前项目的实例解释，让使用者明白“为什么改、这个术语是什么、有没有更简单办法”。不强行把报告变教材；用户点名术语或要求讲透时进入完整讲解。目标是让 AI 做完之后，人也能看懂、判断和接手。
3. **联网调研 → 受控自我迭代**：`auditkit intake` / `patrol` 把外部资料变成候选，经出处与查重核验、临时沙盒、非作者独立复核、备份合并后才进入知识库；外部网页一律是不可信输入，**不自动改规则**。保持先进靠可核查的新知识，不靠追热词。
4. **私有项目 → 可复用的开源项目**：`auditkit opensource` 默认只读演练，`--apply` 才在全新 staging 目录做敏感信息/本地路径扫描、脱敏、LICENSE / README / `.gitignore` 整理与复扫；不导入私有 git 历史，复扫不通过就清掉输出。工具不保证“绝对无泄漏”，是否适合开源、如何提炼共性由人判断。

四条是一条线：审计发现问题 → 教学让用户看懂 → 最小改造并验证 → 可信经验沉淀回知识库 → 项目经清洗后开放给其他人复用。

每条主路径的可复验命令、实际输出与边界：[`docs/四条主闭环复验.md`](docs/四条主闭环复验.md)。

## 适合什么项目

- 用 AI 编程助手、低代码或手工快速做出来，确实有用的小工具、个人自动化、内容/数据流水线、Agent 工作流。
- 能跑，但依赖某台机器/某个人；缺测试、缺说明、错误处理靠运气、结果不可复验。
- 也适合正常团队做工程审计与改动评审；但**不会**要求每个项目都上微服务、数据库、队列或重流程。

可以先看：[`docs/案例-下载目录整理器.md`](docs/案例-下载目录整理器.md)（从一份“能跑但危险”的下载目录整理脚本，到最小工程化与可复验结果）。

## 从这里开始

最省事的方式：把本仓库作为 Skill/CLI 接入（不改任何 harness 配置），然后说一句“用 ai-audit 审一下这个项目，先别改：做工程化体检，指出最小必要改造，并列明哪些应保持不动”。

```bash
python tools/auditkit.py integrate install
python tools/auditkit.py integrate status
# 秒级只读预检（不给最终分数）
python tools/auditkit.py precheck --target /path/to/project
```

完整审计由宿主 AI 按 [`AGENTS.md`](AGENTS.md) 与 [`docs/专项规程.md`](docs/专项规程.md) 取证和写报告，核心入口：

```bash
python tools/auditkit.py scan --target /path/to/project --slug my-project
python tools/auditkit.py flags --slug my-project
python tools/auditkit.py acceptance --slug my-project
python tools/auditkit.py deepchecks --slug my-project --target /path/to/project
python tools/auditkit.py checklist --slug my-project
# 宿主取证后填 evidence/scoring/report；真实产出用 evaluate 绑定验收结果
python tools/auditkit.py score --slug my-project
python tools/auditkit.py validate --slug my-project
python tools/auditkit.py round --slug my-project --save --note "首轮审计"
```

- 证据分级、五问、可保持不变清单、AUDIT/PLAN/IMPLEMENT/VERIFY 与完整硬约束：[`AGENTS.md`](AGENTS.md)
- 命令、数据格式、MCP 与 GitHub 接入：[`docs/命令参考.md`](docs/命令参考.md)
- 开源清洗：`python tools/auditkit.py opensource --help`；知识摄入：`python tools/auditkit.py intake --help`；课堂/术语：`python tools/auditkit.py teaching --help`

## 证据底座（支撑四条主线，不是产品主语）

- **证据不伪造**：E0 文档声明最高只到 L1，E1 代码/配置最高 L2，E2 可重复测试/静态检查与 E3 真实产物最高 L3，E4 持续业务效果才可到 L4；没证据写未验证，覆盖不足不冒充完整审计。
- **独立复核与反手改**：findings 关单必须非作者复核；B 类产出等级/证据由 evaluate 原始结果复算并绑定，手改 B 等级、篡改结果快照会被拒绝；独立性分档如实披露。
- **确定性改动门禁**：`review-change` 在临时 before/after 副本里用真基线跑测试，按路径/密钥/测试削弱/回归/架构冲击给出 PASS / FAIL / BLOCKED。`adjudicate` 不接收调用方 verdict；未验证或命令没跑出测试时 fail-closed；重验会清掉旧裁决与过期报告。它是**当有具体改动要评审时的证据工具**，不是整个项目的定义。详见 [`docs/SARIF与GitHubAction.md`](docs/SARIF与GitHubAction.md)。
- **可选外部补强（v1.13）**：`review-change external-review` 只导入用户自己跑的 OpenCodeReview JSON 当候选线索（不安装/不调用、不覆盖裁决）；`hotspots` 借公开热点方法给只读排查顺序线索（不计分）；v1.14 的 `sonar` 把用户自己跑的 SonarQube 结果汇总成只读体检灯（只看源码 BUG/漏洞定灯色，不计分、不进门禁、成功生成退出码恒 0）。边界、用法与未验证项：[`docs/竞品吸收-首版.md`](docs/竞品吸收-首版.md)。
- **公开可核验**：CI 在 Ubuntu/Windows × Python 3.12/3.14 四矩阵运行全量测试；12 个真实开源改动基准、公开运行记录与未完成事项见 [`CHANGELOG.md`](CHANGELOG.md)、[`bench/real-world/README.md`](bench/real-world/README.md)、[`docs/外部评审与回应.md`](docs/外部评审与回应.md)。这些证据只证明对应的确定性能力，不冒充 LLM 语义准确率或行业标准。

## 明确不做什么

- 不是 AI 安全审计 / 网络安全审计 / 渗透测试 / 合规认证；插件、密钥、路径/注入线索检查只是工程安全底线。
- 不替用户自动决定改代码或自动合并；不自动抓网页改规则；不自动把私有项目公开。
- 不宣称 A/B/C/S 主观评分已被人工金标准认证；不宣称任何扫描器能保证开源零泄漏。
- 不建 Web 控制台、数据库、消息队列、向量库、付费模型调用；核心确定性工具只用 Python 标准库。

## 开发、证据与版本

完整设计背景：[`docs/架构设计报告.md`](docs/架构设计报告.md)、[`PROJECT.md`](PROJECT.md)；版本与变更：[`CHANGELOG.md`](CHANGELOG.md)、[`docs/实现记录.md`](docs/实现记录.md)。

```bash
python tools/auditkit.py opensource   # 开源发布只读演练，不得有 blocking
python -m pytest -q                   # CI 会安装 pytest-xdist 并跑四矩阵
```
