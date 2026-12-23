# ai-audit — AI 工程审计、优化与教学系统（V1–V4）

以“**规程 + 确定性工具 + 文件状态 + 宿主 AI 编程 Agent**”运行的低成本审计系统。不需要服务器、数据库、向量库或 Agent 框架；确定性检查、评分、评测汇总、验证编排与状态管理全部由 Python 标准库脚本完成。

- 设计依据：[`docs/架构设计报告.md`](docs/架构设计报告.md)
- 执行规程：[`AGENTS.md`](AGENTS.md)
- 使命与原则：[`PROJECT.md`](PROJECT.md)
- 详细命令与数据格式：[`docs/命令参考.md`](docs/命令参考.md)
- 历史版本与实现记录：[`docs/实现记录.md`](docs/实现记录.md)

## 目录

```text
ai-audit/
├── PROJECT.md / AGENTS.md / README.md / CHANGELOG.md / pyproject.toml / config.json
├── rubric/rubric.v1.json          # 10 维度权重、检查项、flags 触发、评级与预算默认值
├── rubric/acceptance.v1.json      # 产出验收模板（内容/选品/数据/软件/通用）与抽样参数
├── templates/report.md            # 18 项审计报告骨架
├── templates/lesson.md            # 课后课堂模板（先汇报后上课；一段一段讲底层/前沿概念）
├── templates/term.md              # 单术语详解模板（用户只发术语名/问详细情况时用）
├── examples/lesson-01.md          # 课后课堂示例（用 ai-audit 自审讲 4 个概念）
├── tools/auditkit.py              # 薄 CLI 入口 + 兼容导出
├── tools/auditlib/                # 模块化确定性实现（仅标准库，门面 + 子模块，全部 ≤400 行）
├── bench/cases.v1.json            # 12 个验收场景夹具与 26 条判断断言
├── learning/glossary.jsonl        # 通用术语库（31 条，每条含可核查出处）与 learning-log（教学日志）
├── docs/                          # 架构设计报告、命令参考、实现记录、竞品学习报告
├── tests/                         # pytest/unittest 测试（172 项）
├── pytest.ini                     # testpaths=tests；并行（-n auto）与临时目录隔离
└── audits/<slug>/                 # 运行时审计档案（scan/profile/scoring/scores/report/findings/rounds/ledger/reviews…）
```

## 快速开始

```bash
# 0) 扫描 + 画像（只读）
python tools/auditkit.py scan --target /path/to/project --slug my-project
python tools/auditkit.py flags --slug my-project

# 1) 冻结验收 → 固定样本 → 深水检查 → 生成清单
python tools/auditkit.py acceptance --slug my-project
python tools/auditkit.py evalset --slug my-project --name main --dir /path/to/project/outputs --count 5
python tools/auditkit.py deepchecks --slug my-project --target /path/to/project
python tools/auditkit.py checklist --slug my-project

# 2) 宿主 Agent 按 AGENTS.md 取证并填写 evidence/scoring/report；评测结果写回
python tools/auditkit.py evaluate --slug my-project --evalset main --results results.json --apply

# 3) 算分、校验、保存轮次与账本
python tools/auditkit.py score --slug my-project
python tools/auditkit.py validate --slug my-project
python tools/auditkit.py round --slug my-project --save --note "首轮审计"
python tools/auditkit.py ledger --slug my-project --entry ledger-entry.json
```

授权实施（仅用户明确同意后）、开源发布、教学/经验库/增量审计等完整命令与数据格式见 [`docs/命令参考.md`](docs/命令参考.md)。要点：

- **只读默认**：AUDIT 只写 `audits/<slug>/`；IMPLEMENT 需 `authorization.json`（allowed_paths/scope/acceptance/authorized_by）+ backup + plan + apply-check + verify + rollback。
- **C 分适配度**：OE/UG 扣分须五问 + E1+ 证据 `supports` 绑定 + 反驳；`deepchecks.complexity_cost` 给出 module_count / gate_count / verify_wall_sec / instruction_chars 四类复杂度成本线索（阈值在 `config.json`，不直接扣分）。
- **Agent 工程线索（v1.5.0，可选、不计分）**：`deepchecks.agent_practice` 只读扫描被审项目代码/配置/CI，给出 7 类线索（工具契约、有界循环、轨迹评估、评测隔离、记忆治理、人工审批、确定性闸门），每条附文件行号与映射的 rubric 检查项；线索不是结论、不改 A/B/C 与 complete 门槛，未命中不代表项目没有该实践。
- **rubric 1.2（v1.6.0）**：新增 3 个按 flags 触发计分的检查项——`test-trajectory`（轨迹评估，权重 2）、`test-eval-isolation`（评测隔离/留出集，权重 1）、`data-memory-governance`（记忆治理，权重 1）；总检查项 69 → 72，未触发时不计分。
- **联网搜索使用 agent-reach（v1.7.0；v1.8.0 默认开启核验）**：术语查证、官方文档/论文核对统一走本机 `agent-reach` CLI（`agent-reach web search "<query>" --limit 5`、`agent-reach read <url>`，输出 JSON）；`config.json:knowledge_update` 记录 `search_provider: "agent-reach"` 与命令，`allow_web_verification` 自 v1.8.0 起默认 `true`（所有者已授权；设为 `false` 时须用户明确同意才联网）；返回的 URL 与原文片段脱敏后写入证据。
- **流程成本**：`ledger` 支持 `change_commands` / `test_wall_sec` / `process_rounds` / `change_tokens`（`process_cost_accuracy` 标注精度），`ledger --summary` 输出 `process_cost`。
- **交付索引**：`score`/`round` 自动维护 `audits/index.json` 与 `audits/<slug>/manifest.json`（产物路径 + sha256）。
- **闭环探针（可选）**：`auditkit probe --slug <slug> --command "<验真命令>" --print-commands` 展示将追加的注释与命令，经确认后加 `--approve-commands --approved-by <确认人>` 在**临时副本**上运行，验证“编辑→绿灯”闭环；不改目标目录，结果写 `probe.json`。

## 基准与独立复核校准

`auditkit bench --run bench_work --state-home bench_work/.bench-home`：12 个夹具、37 条确定性断言 + 26 条判断断言。未在 `state_home` 提供审计产物时判断断言为 `pending`。2026-12-23 已为 12 个夹具补齐真实审计产物并完成校验：确定性 37/37、判断 26/26 可评估且通过（12/12 场景通过）。校准表 `bench_work/calibration.json` 由独立只读复核代理（AI，WorkBuddy）逐条核对产物后签署；`--require-calibrated` 退出码 0：`calibrated=26`、`calibrated_pass_rate=1.0`、`calibration_agreement=1.0`、`calibration_complete=true`。复核人须署名并注明身份，人类或独立只读 AI 代理均可（不得由产出该批产物的作者自查）。

## 术语与课后课堂（V4）

- **先汇报，再上课；只讲通用知识、术语必须有出处**：报告只写审计结论、证据和发现；汇报完成后开“课后课堂”，只讲本次工作里真正出现、属于底层知识或最前沿知识的 2–4 个 **AI 与工程化通用概念**。严禁把本项目自定义的概念、命名、分数体系或工具机制（如 A/B/C 三分数、E0–E4 具体分级、Probe、一次审完等）作为知识来教；每个专业术语必须给出可核查的一手出处（标准编号、正式论文、官方文档链接），无出处不讲。命令名、参数、文件名等旁枝末节不讲。
- 课堂按 `templates/lesson.md` 写：一段一段、一个名词一个名词地讲；每个英文术语首次出现标 IPA 音标，先用生活化的话说明白，再用使用者自己项目里的真实文件/数字/输出举例，给出出处，必要时配小表或简单字符图，不做术语卡。课程存 `audits/<slug>/lessons/lesson-NN-<topic>.md`，示例见 `examples/lesson-01.md`（四个通用概念及出处）。
- **单词触发详解**：用户只发来一个术语名（例如只输入 `Multi-Agent`）或问“XX 的详细情况/怎么理解”，就直接按 `templates/term.md` 讲透：读音与字面（IPA）、一句话人话 + 生活类比、解决什么问题、典型使用场景、相近概念区别、在 AI/Agent/Harness 里的位置、在用户项目里怎么出现、什么时候不需要它/常见误区、**可核查出处**，必要时配简单图表与 2–3 道小自测；若该词属项目自定义概念，说明它是内部机制而非通用知识，不按术语详解展开。
- 报告第 16 节只写“本次课后课堂讲哪几个通用概念 + 课程文件路径”，不堆术语卡。
- 术语库 `learning/glossary.jsonl`（31 条通用术语，每条必须有 `en` / `ipa` / `zh` / `plain` 与非空 `sources` 可核查出处）用于查词和跨项目复用：`glossary search --query 证据`、`glossary list`、`glossary get --term "Guardrails"`；`glossary add --entry term.json` 缺 `ipa`、缺出处、出处无标准/文献/URL 标识或标准地位为 `project_custom` 等自定义地位时会被拒绝。课后用 `teaching --slug <slug> --entry teaching.json` 记录本课概念、自测错题与薄弱项，`teaching --status` 看统计与建议深度。

## 运行测试

```bash
python -m pytest -q          # 并行（pytest.ini: addopts=-n auto，需 pytest + pytest-xdist；172 passed，含真实沙盒测试 ≈53s）
python -m unittest discover -s tests -v   # 标准库顺序执行（约 100s）
```

## 当前状态与边界

- **V1–V4 已实现**：审计评分、验收冻结与固定样本评测、授权实施/备份回滚/验证、教学与经验库/增量；另有独立复核（review）、编码 Agent 护栏线索（agentchecks）、开源发布（opensource）、复核校准（bench）。
- **2026-12-23 治理**：生产模块按职责拆分为门面 + 子模块（无 ≥800 行上帝文件、无 >400 行模块）；`review↔scoring` 循环依赖消除；`flags` 技术/业务信号只匹配非测试非夹具代码视图；文档命令提取支持 `python -m unittest/pytest` 与围栏代码块；`round --save` 超过 `max_rounds` 输出提醒；`pyproject.toml`/`CHANGELOG.md` 补齐；`pytest.ini` 并行测试；校准口径统一为“独立复核”（不要求真人签字）。
- **2026-12-23 新增**：`probe` 闭环探针（临时副本可逆注释 + 验证命令，证明编辑→绿灯，不写目标目录；`--print-commands` → 用户确认 → `--approve-commands --approved-by`）。
- **知识摄入闭环 intake（v1.8.0）**：`auditkit intake` 按「摄入→出处/查重核验→临时副本沙盒（pytest + `bench --require-calibrated`）→非作者独立复核→合并」改进 `glossary / lessons / rubric`；无出处/测试失败/复核打回直接 `rejected`，合并自动备份、跑 `score`+`validate`（失败自动恢复）并支持 `rollback`；`patrol` 只产候选清单绝不自动改规则。详见 `docs/命令参考.md` 与 AGENTS §13.4。
- **跨环境桥接与改动审查（v1.9.0）**：支持 Skill（`integrate install` 装入共享技能目录）、`ai_bridge.py` 终端壳（档案回写本仓库）与 stdio MCP 三种入口；`precheck` 秒级预检、`review-change` 改动硬门禁+临时副本基线回归+裁判合并。见 `docs/命令参考.md` 与 AGENTS §13.5。
- **明确不包含**：Web 控制台、数据库、消息队列、向量库、多 Agent 编排、内置付费模型 API 调用；联网核验统一使用本机 `agent-reach` CLI（输出 JSON、保留出处 URL，`config.json` 开关可控）。
- 完整历史状态、各版本细则见 [`docs/实现记录.md`](docs/实现记录.md)。
