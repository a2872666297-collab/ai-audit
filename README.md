# ai-audit — AI 工程审计、优化与教学系统

**中文说明** · [English README](README.en.md)

[![CI](https://github.com/a2872666297-collab/ai-audit/actions/workflows/ci.yml/badge.svg)](https://github.com/a2872666297-collab/ai-audit/actions/workflows/ci.yml)

![ai-audit 改动评审实测演示：伪装重构的真实回退缺陷被沙盒测试抓出判 reject，真实上游修复判 approve](docs/assets/review-change-demo.gif)

> **不让 AI 自己批自己的卷子**：AI 说“代码改好了、可以合”，先在临时副本里真跑改动前/后测试、拿证据说话，再由独立角色（非作者）复核。上面动图取自 `tomli` 真实提交（`e1fdb94`）的实测记录：伪装成重构的 bug 回退被测试抓出判 `reject`，真实修复判 `approve`。

以「**规程 + 确定性工具 + 文件状态 + 宿主 AI 编程 Agent**」运行的低成本审计与改动评审系统。不需要服务器、数据库、向量库或 Agent 框架；确定性检查、评分、评测汇总、沙盒回归与状态管理全部由 Python 标准库脚本完成（运行零第三方依赖）。

- 执行规程：[`AGENTS.md`](AGENTS.md)（核心硬约束）+ [`docs/专项规程.md`](docs/专项规程.md)（V2–V4 / intake / 跨环境详细规程）
- 详细命令与数据格式：[`docs/命令参考.md`](docs/命令参考.md)
- 设计依据与使命：[`docs/架构设计报告.md`](docs/架构设计报告.md)、[`PROJECT.md`](PROJECT.md)
- 版本与实现记录：[`CHANGELOG.md`](CHANGELOG.md)、[`docs/实现记录.md`](docs/实现记录.md)

## 目录

```text
ai-audit/
├── AGENTS.md / docs/专项规程.md    # 核心执行规程 + 专项细则
├── rubric/rubric.v1.json          # 10 维度权重、72 检查项、flags 触发、评级与预算默认值
├── rubric/history/                # 历史版本 rubric 快照（配合 canonical hash 校验历史审计档案）
├── skills/ai-audit/SKILL.md       # 跨 harness Skill 模板（integrate install 渲染安装）
├── tools/auditkit.py              # 薄 CLI 入口 + 兼容导出
├── tools/ai_bridge.py             # 跨工作区 CLI 包装入口（固定 --home 到本仓库）
├── tools/mcp_server.py            # 纯标准库 stdio MCP 服务器入口
├── tools/auditlib/                # 模块化确定性实现（全部 ≤400 行）
├── bench/cases.v1.json            # 12 个验收场景夹具与 26 条判断断言
├── learning/glossary.jsonl        # 通用术语库（31 条，每条含可核查一手出处）
├── tests/                         # pytest/unittest 测试
├── .github/workflows/             # 跨平台 CI（Ubuntu/Windows × Python 3.12/3.14）
└── audits/<slug>/                 # 本地运行时审计档案（gitignore，不进公开包）
```

## 快速开始（审计一个项目）

```bash
# 1) 扫描 + 画像 + 冻结验收 + 样本 + 深水检查 + 清单（只读目标目录）
python tools/auditkit.py scan --target /path/to/project --slug my-project
python tools/auditkit.py flags --slug my-project
python tools/auditkit.py acceptance --slug my-project
python tools/auditkit.py evalset --slug my-project --name main --dir /path/to/project/outputs --count 5
python tools/auditkit.py deepchecks --slug my-project --target /path/to/project
python tools/auditkit.py checklist --slug my-project

# 2) 宿主 Agent 按 AGENTS.md 取证并填写 evidence/scoring/report，再算分与校验
python tools/auditkit.py evaluate --slug my-project --evalset main --results results.json --apply
python tools/auditkit.py score --slug my-project
python tools/auditkit.py validate --slug my-project
python tools/auditkit.py round --slug my-project --save --note "首轮审计"
```

## 在任意 AI 环境/终端里调用（跨工作区与改动审查）

安装一次（写入共享 Skill 目录与 `~/.local/bin` 终端命令；**不改**任何 harness 的 MCP 配置）：

```bash
python tools/auditkit.py integrate install
python tools/auditkit.py integrate status
python tools/auditkit.py integrate print-mcp-config --client workbuddy   # 也可选 claude / codex / kimi
```

- **Skill**：装入 `~/.agents/skills/ai-audit/SKILL.md` 后，共享该目录的各 harness 直接说「调 ai-audit 审一下这个项目 / 刚才这个改动合不合理」即可。
- **CLI / 终端快捷命令**：在目标项目目录执行 `ai-audit precheck`（秒级静态预检，不给 A/B/C/S 分）或 `ai-audit review-change collect --goal "改动目的"`。也可用 `"<python>" "<ai-audit>/tools/ai_bridge.py" ...`。所有档案只写回 ai-audit 自身 `audits/`，目标目录只读。
- **沙盒回归与改动判定**：
  - 基线：git 项目用 `git archive` 取真基线；非 git 项目用 `--baseline-dir <改动前目录>` 或外部 `--diff` 自动识别改前/改后；统一 `before` 与 `after = before + 补丁` 在临时副本对比，禁止拿改后工作区冒充基线。
  - 多语言测试解析：支持 JUnit XML 报告前后对比及 pytest/unittest/Jest/Vitest/Node `node --test`/Go test/Maven/Gradle/Rust 文本格式，识别具体新增失败用例。
  - 审批一步完成：用户未同意跑命令时用 `--print-commands` 预览；用户已同意时直接加 `--approve <确认人>` 一步执行（同样适用于 `verify`、`probe`、`intake sandbox`）。
  - 合并判定：`finalize` 在存在路径越界/密钥硬阻断、沙盒回归、架构硬问题或 P0/P1 finding 时**拒绝 `approve`**；diff 模式还必须先有真实沙盒回归且 `regression_free=true`：after 全绿（`verify_passed=true`），或基线本来就有已解析失败而 after 未新增失败（dirty baseline，`verify_passed=false` 但 `regression_free=true`）才可 `approve`。未验证或命令没跑出测试（如 pytest exit 5）仍不能 `approve`；方案评审标 `proposal_only` 且 `verified_by_tests=false`。规则层 `adjudicate` 对 dirty baseline 仍是 `BLOCKED`，语义裁判需说明背景。同一记录重验后旧 `rule_verdict` 与旧 `final` 一起失效，Markdown 报告同步重写，须按最新证据重新裁决/定稿。
- **MCP**：`tools/mcp_server.py` 提供 `precheck`、`review_change_collect`、`get_review_summary`、`review_change_adjudicate`（v1.12 纯规则裁决）、`review_change_finalize`（v1.12 正式落盘语义结论）、`start_change_verify`（后台异步 job，防宿主超时）、`poll_job`。WorkBuddy 在 `~/.workbuddy/mcp.json` 合并配置后须到**连接器管理页右上角自定义连接器入口点「信任」**。

## 其他核心能力

- **只读与证据纪律**：AUDIT 只写 `audits/<slug>/`；IMPLEMENT 需 `authorization.json` + `backup` + `plan` + `apply-check` + `verify` + 受范围约束的 `rollback`；findings 关单必须非作者独立复核（`review`）。
- **独立复核的真实边界（不夸大）**：`review` 强制 `reviewer != author`（身份字段不同）、`reviewer_context` 与关单记录落盘，属于**流程与记录门禁**；代码不能密码学证明两个身份背后真的是不同实体（拦不住人故意填两个假名）。真正独立性需调用方在宿主层用独立子代理、独立会话或不同模型执行复核。
- **v1.12 防手改 + CI 阻断**：① **B 类产出符合度绑定**——`evaluate --apply` 写原始结果快照，`score`/`validate` 用同一纯函数复算并逐项锁定 B 准则 state/level/证据集合/覆盖率；只手改 `scoring.json` 把全 fail 样本抬成 L3、单侧追加更强证据、篡改 `evaluation.json`/结果快照、冻结样本 sha256 过期都会报错拒绝。保留有证据支撑的显式 `level_override`：全部样本 pass 时可凭 E4 真实使用/效果证据升 L4，建议 L0/未检查时可凭理由与证据记 L1（仅草稿）；无理由/等级证据不符仍拒绝。② **`review-change adjudicate`** 纯规则裁决 PASS/FAIL/BLOCKED（退出码 0/1/2，未验证 fail-closed）；语义 `finalize approve` 在 diff 模式同样必须有已执行的沙盒回归且 `regression_free=true`：after 全绿，或基线本来就有已解析失败而 after 未新增失败（dirty baseline）才可 approve，静态审阅或命令没跑出测试（exit 5）仍不能 approve。MCP 亦有正式裁决与 finalize 工具；同一条记录重新 verify 后旧 `rule_verdict` 与旧 `final`（含 `.md` 报告）一起失效并须重算/重新定稿。③ **SARIF 2.1.0 + GitHub Action**：`auditkit sarif` 导出 12 条规则（error/note 分级、仓库相对 URI），根 `action.yml` 串起 collect→verify→adjudicate→sarif→可选 upload-sarif→按退出码阻断；语义意见不进入退出码。真跑 `upload-sarif: true` 暴露 GitHub Code Scanning 要求每条结果有 `physicalLocation`，已为评审级发现加诚实锚点并通过公开上传分析验证（见 [`docs/SARIF与GitHubAction.md`](docs/SARIF与GitHubAction.md) 与 [`examples/github-action-pr-gate.yml`](examples/github-action-pr-gate.yml)）。④ **独立性分档披露**：新复核记录必填 `independence_level`（档位见命令参考），自审表如实标"同上下文自审"；同上下文自审不能关 finding。⑤ **注入线索扫描只告警不阻断**：`scan`/`injection-scan` 确定性发现覆盖指令/索要满分/零宽字符/隐藏注释等线索写入 `injection-scan.json`，但绝不中止审计（拒绝"命中即阻断"的 DoS 药方）。⑥ **公开基准工作流**：`.github/workflows/benchmark.yml` 在 GitHub 官方 runner 自动跑 12 个 real-world 案例，写公开 Step Summary 与原始 JSON artifact。
- **改动审查防削弱硬门禁（v1.11）**：除路径/密钥/越界/沙盒回归外，补丁若删除测试文件或净减少测试断言/用例，默认硬拦截 `approve`（防“改坏源码同时删测试骗过沙盒”）；合理删减测试须裁判在 `test_changes_justification` 写明理由并在报告中公开留痕。支持 Python / Go（含包级与编译失败）/ JavaScript / Rust / Java 等多语言测试解析。
- **可公开复现的真实改动门禁基准**：`bench/real-world/` 提供 12 个固定真实开源案例（6 好 6 坏，横跨 Python / Go / JavaScript，覆盖上游修复/回退、基线已有真实失败时的新旧区分、测试篡改掩盖 bug），只跑确定性沙盒与固定规则、不调 LLM，直接对账沙盒外独立测试 ground truth 的放行率/抓出率/误拒率/漏放率（详见 [`bench/real-world/README.md`](bench/real-world/README.md)，含预录参考结果）。该基准不冒充 LLM 语义判断准确率或人工金标准证明。
- **公开 CI 与外部评审回应**：除上方 CI 徽章外，以下公开运行可直接点验：v1.10.0（[`2ab6d11` CI #51323495082`](https://github.com/a2872666297-collab/ai-audit/actions/runs/51323495082)）、[`20c1df9` CI #51337166833](https://github.com/a2872666297-collab/ai-audit/actions/runs/51337166833)、[`882cf8a` CI #51341325679](https://github.com/a2872666297-collab/ai-audit/actions/runs/51341325679)，最新提交实时 CI 见 [Actions 页面](https://github.com/a2872666297-collab/ai-audit/actions)。2026-12-23 两轮外部第三方独立评估（6.8/10 → 7.5/10）的认账、独立取舍与纠偏记录见 [`docs/外部评审与回应.md`](docs/外部评审与回应.md)。
- **v1.12 真实 PR 门禁与分支保护实测**：`.github/workflows/change-gate.yml` 已在每个 PR 运行；[PR #1](https://github.com/a2872666297-collab/ai-audit/pull/1) 四矩阵 CI + `change-gate` 全绿（[run 51424197725](https://github.com/a2872666297-collab/ai-audit/actions/runs/51424197725) 裁决 `PASS` 退出 0；[CI run 51424197806](https://github.com/a2872666297-collab/ai-audit/actions/runs/51424197806) 通过）。故意制造 SARIF 回归的 [PR #2](https://github.com/a2872666297-collab/ai-audit/pull/2) 被 `change-gate` 判 `FAIL`（`verify_passed=false`，退出 1，[run 51424828763](https://github.com/a2872666297-collab/ai-audit/actions/runs/51424828763)），`mergeStateStatus=BLOCKED`，随后关闭且未合并。`main` 分支保护已启用：必须走 PR、strict required checks = `change-gate` + 四个 CI 矩阵 check、`enforce_admins=true`、禁止 force push/删除、要求 linear history。
- **知识摄入闭环（v1.8）**：`auditkit intake` 把外部资料按「出处/查重核验 → 临时副本沙盒 → 独立复核 → 备份合并（validate 不过自动恢复）」受控合并进术语库/经验/rubric；`patrol` 只产候选清单，绝不自动改规则。联网检索统一走本机 `agent-reach`（`allow_web_verification` 默认 true，外发仅限公开检索词与公开 URL）。
- **基准与校准**：`bench --run ... --require-calibrated` 含 12 个场景、37 条确定性断言与 26 条判断断言；无审计产物时判断断言如实为 `pending`，校准须由非产出作者的独立复核人签署。
- **教学与术语库（v1.12 默认旁路）**：默认只审计不主动开课；用户只输入术语名或明确要求讲解时才开课（规则详见 `AGENTS.md` §8），报告第 16 节未触发时写「本次未触发教学」并保留标题兼容。
- **明确不包含**：Web 控制台、数据库、消息队列、向量库、多 Agent 编排、内置付费模型 API 调用。

## 开发与测试、发布

`pytest.ini` 固定 `-n 8 --dist loadgroup`（避免 `-n auto` 在 32 核机器上进程踩踏）：

```bash
python -m pytest -q
```

- **Git 原生开发**：本仓库本地工作副本直接关联 GitHub 远端 `origin/main`（本地私有档案 `audits/`、`bench_work/`、`learning/intake/`、`.workbuddy/` 均已 gitignore），日常回滚/历史追溯用 git，**不再靠 `dist/backup-日期-N` 文件夹堆备份**。
- **版本一致性**：`pyproject.toml` 的 `project.version` 必须与 `tools/auditlib/core_base.py` 的 `VERSION` 保持一致（有自动化测试强制校验，防元数据漂移）。
- **发布纪律**：全量 `pytest` 通过 + `python tools/auditkit.py opensource` 只读演练 `blocking=0` + 自审 `validate` 通过后，直接 `git commit` 与 `git push origin main`（并打对应版本 tag），不再「克隆远端→覆盖推送」；CI 会在 Linux/Windows 双平台跑全量测试与开源发布自检。
