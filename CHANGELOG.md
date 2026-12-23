# CHANGELOG

## v1.9.0 — 2026-12-23
- **跨 harness / 终端 / MCP 调用 ai-audit 审外部项目与改动**（用户明确授权 IMPLEMENT，要求 Skill + CLI + MCP 三种入口全上）：
  - **`precheck` 秒级预检**：新增 `auditkit precheck [--target DIR] [--slug SLUG]`（0 模型 Token）——聚合 scan / flags / graph / checks / deepchecks 与 import 循环依赖示例；目标目录哈希前后校验只读；档案只写 `--home` 的 `audits/<slug>/precheck.json`；`slug` 默认 `目录名清洗-路径sha256前6位`，`audits/registry.json` 登记 `slug ↔ 目标绝对路径` 防同名串档。
  - **`review-change` 改动合理性审查**：新增 `auditkit review-change collect|verify|finalize|show|list`：
    - `collect` 支持默认工作区 `git diff HEAD`+未跟踪新文件、`--staged`、`--base REF`、`--diff FILE` 与 `--proposal FILE`（方案评审）；解析 unified diff（新增/删除/改名/二进制/hunk 行号），硬门禁查路径穿越（`safe_relative_path`）、`--allowed-paths` 越界、新增行密钥（落盘 patch 预览一律先脱敏），给依赖变更/无测试改动/大变更线索与反向依赖受影响测试列表。
    - `verify` 在系统临时目录构造真实改动前基线（git 来源用只读 `git archive <HEAD|base>` 解包普通文件并拒符号链接/穿越；外部 diff 对当前目录副本反向打补丁还原）与补丁后 after 副本，分别运行 `--command` 对比失败测试（`regressions`/`fixed`）并比对新增上帝文件/循环依赖；必须 `--print-commands` → `--approve-commands --approved-by`；collect 后 diff sha256 变化拒绝重测；核对目标哈希不变并删临时副本。
    - `finalize` 合并裁判 `judge.json`（`reviewer`/`notes`/`findings`），硬门禁拦截 `approve`（存在 `hard_blockers`、沙盒回归、架构硬问题或 P0/P1 findings 时报错退出 2），`revise/reject` 必须至少一条 finding，P0/P1 finding 须有 locator 与 evidence；输出 `change-reviews/<cr_id>.json` 与 `.md`，标注 `basis`（`proposal_only`/`diff_static_only`/`diff_plus_sandbox`）与 `verified_by_tests`。
  - **跨环境薄壳与安装**：
    - CLI 包装 `tools/ai_bridge.py`：固定 `--home` 到 ai-audit 仓库根目录（绝不把档案写进对方 cwd），透传所有子命令。
    - `auditkit integrate install|uninstall|status|print-mcp-config`：`install` 用占位符渲染 `skills/ai-audit/SKILL.md` 安装到 `~/.agents/skills/ai-audit/`（自动挑选能独立运行本仓库的解释器）并生成终端快捷脚本 `~/.local/bin/ai-audit`（POSIX bash）与 `ai-audit.cmd`（CRLF）；外来同名文件先备份、幂等，`uninstall` 只删带本工具标记的脚本与 SKILL.md；`print-mcp-config` 按 `--client generic|workbuddy|claude|codex|kimi` 输出 JSON 或 TOML 片段，**绝不自动改写任何 harness 配置文件**。
    - `SKILL.md` 模板含 MCP 优先/CLI 兜底双路由与全部场景手册；用户本机各 harness `skills` 目录经 Junction 指向 `~/.agents/skills`，一次安装多平台可见。
  - **纯标准库 MCP stdio Server**：入口 `tools/mcp_server.py`（核心 `tools/auditlib/mcp_server.py`），NDJSON JSON-RPC 2.0（initialize/ping/tools list/tools call，通知不回包，-32601/-32700 错误，工具执行时 `redirect_stdout` 隔离内部 print 保证 stdout 纯净协议流）。暴露 5 个工具：`precheck`、`review_change_collect`、`get_review_summary`（后两个读接口按 `readOnlyHint` 标注，查询接口标 true）、`start_change_verify`（后台工作进程 `tools/mcp_job_worker.py` 跑沙盒回归，强制非空 `approved_by`，立即返回 `job_id` 防 MCP 同步超时；任务文件原子写 `audits/.jobs/`，worker 的 `cwd` 放系统临时目录避免占用数据目录）与 `poll_job`（附截止时间兜底）。
- 代码组织：新增 `bridge_common / bridge_precheck / bridge_review_cmd / bridge_integrate / bridge_parser / change_diff / change_patch / change_review_core / change_finalize / change_verify / mcp_jobs / mcp_server` 与入口 `tools/ai_bridge.py`、`tools/mcp_server.py`、`tools/mcp_job_worker.py`；生产模块全部 ≤400 行，`cli.py` 352 行；`core_base.VERSION` 升至 `1.9.0`。
- 测试：新增 `tests/test_bridge_change_mcp.py`（18 项：补丁正反向字节级往返、防穿越、沙盒 git_archive 基线回归实证、裁判硬拦截、非 git 外部 diff、install/uninstall 外来文件保护、MCP 子进程握手/通知零回包/错误码/异步 job 端到端），全量 `python -m pytest -q` → **172 passed**（52.58s）。同步 `AGENTS.md` §13.5、`README.md`、`docs/命令参考.md`、`docs/实现记录.md`、`PROJECT.md`。

## v1.8.0 — 2026-12-23
- **D-1：打开 `allow_web_verification` 并实测联网核验链路**（经用户明确授权「开干 D-1/D-2」）：`config.json` `knowledge_update.allow_web_verification` 由 `false` 改为 `true`（若为 `false` 仍须用户明确同意才联网）；联网仍统一走 `agent-reach`，外发仅限公开检索词与公开 URL。实测 `agent-reach web search` 与 `agent-reach read https://arxiv.org/abs/2507.21046` 成功，原始返回脱敏落盘 `audits/ai-audit/web-verification/`（含 sha256 manifest，0 密钥命中），URL 与逐字原文片段写入 `audits/ai-audit/evidence.jsonl`（`E-068` E2、`E-069` E1），A/B/C/S（57.2/58.8/100.0/64.4）不变。AGENTS §9、README、`docs/命令参考.md` 同步默认开启口径。
- **D-2：新增 `auditkit intake` 知识摄入闭环（摄入→核验→沙盒→独立复核→合并/拒绝）**：
  - 子命令：`ingest --entry FILE [--id] [--author]`、`check --id`、`sandbox --id [--print-commands | --approve-commands --approved-by]`、`review --id --entry FILE`、`merge --id [--slug ai-audit]`、`rollback --id [--confirm --approved-by]`、`reject --id --reason`、`list [--status]`、`show --id`、`patrol [--url | --query | --from-file]`。
  - 记录落盘 `learning/intake/<id>.json`（`schema: "intake/v1"`），含 `source / quote / claimed_status / created_at / author`；生命周期 `candidate → rejected` 或 `candidate → merged → rolled_back`。退出码：`0` 动作完成，`1` 业务门禁未过（确定性核验拒绝/沙盒失败/合并门禁拦截或自动回滚），`2` 参数、授权或状态用法错误（`AuditError`）。
  - 确定性核验：top-level `source` 须有 http(s) URL/DOI/可核查 `citation`，`quote` 为原文片段（≥8 字符）；每条 item `sources` 过 `_validate_sources`；glossary `status` 限 `industry_standard/standard_spec/common_practice`（禁 `project_custom`）且字段与 `glossary add` 对齐；lesson 字段与 `library` 对齐；rubric 校验维度、`id`、权重、`trigger` flags 与 `sources_catalog` 来源；对现有库与待审/已合并记录查重（`rejected`/`rolled_back` 释放查重位）；含密钥候选拒绝落原文（只存脱敏副本）。
  - 沙盒：复制仓库并叠加目标 `--home` 的 learning/rubric 状态到系统临时目录，应用候选后依次运行 `pytest` 与 `bench --require-calibrated`（清理 bench 缓存的 glossary 使其使用候选版）；pytest 失败短路跳过 bench；结束后删除副本并校验真实文件 sha256 不变；支持 `--print-commands` → `--approve-commands --approved-by` 命令确认；环境变量 `AUDITKIT_INTAKE_SANDBOX=1` 防沙盒内嵌套递归。
  - 独立复核：复用 `review_common`（reviewer 归一化 ≠ author、独立只读 `reviewer_context`、`scope`/`notes`/`evidence` 非空）；`pass` 前强制 `checks.passed` + `sandbox.passed` 且 `candidate_hash` 三方一致；`reject` 必须有 `findings_found` 并直接把候选置为 `rejected`。
  - 合并与回滚：`merge` 复核全部门禁（含最近一次复核 pass、防调包 `candidate_hash`、合并前实时查重复检）；先备份受影响文件到 `learning/intake/backups/<id>/`（含 sha256 manifest）再写入（glossary 分配新 T 编号、lessons 强制 `status=candidate` 并附 `sources`、rubric 追加检查项与 `sources_catalog`）；有自审档案时自动更新 baseline、运行 `score` 与 `validate` 并记 `ledger`，`validate` 不通过自动从备份恢复原文件且保持 `candidate`；`rollback --confirm --approved-by` 逐字节恢复合并前快照并置 `rolled_back`。
  - 周期巡检 `patrol`：用 `agent-reach`（或 `--from-file` 离线回放）抓取公开 URL/检索词，与 `patrol-seen.json` 对比文本 sha256，只产出 `new/changed/unchanged` 候选清单（`auto_merge=false`、`rule_modified=false`），绝不自动改规则；`allow_web_verification=false` 时须 `--approve-web --approved-by`。
- 代码组织：新增 `intake_base / intake_validate / intake_sandbox / intake_review / intake_merge / intake_patrol / intake_cmd / intake_parser` 与门面 `intake.py`（全部 ≤275 行），`cli.py` 通过 `add_intake_parser` 挂载后保持 350 行；`tools/auditkit.py` 导出 `intake`；`core_base.VERSION` 升至 `1.8.0`。
- **首个真实候选走通完整闭环并合并**：`IN-SELFEVO-001`（通用术语 `Self-Evolving Agents`，出处 arXiv:2507.21046 摘要逐字 quote，沙盒 pytest+bench 全绿后保持 candidate）经用户指派的独立只读子代理复核（复核记录 `IR-001`：`reviewer=independent-reviewer-subagent-01` ≠ `author=workbuddy-main-agent`，`verdict=pass`）后由 `auditkit intake merge` 合并为术语 **`T035`**（术语库 30 → 31 条），自动完成备份、`score`、`validate`（0 errors/0 warnings）、`baseline` 与 `ledger`。
- **干净公开包自包含测试兼容**：沙盒在检测到本地无 gitignored 的 `bench_work` 校准基线（如干净公开克隆）时，`bench_mode` 标为 `deterministic_bench_only_no_local_calibration_artifacts` 并只运行确定性 bench（不伪造 `calibrated`）；有本地基线时为 `calibrated_baseline` 并强制 `--require-calibrated`（26 条校准）。`tests/test_intake.py` 在无 `audits/` 或 `learning/lessons.jsonl` 的环境下用真实 CLI 在临时目录搭建可过 `validate` 的自审档案。
- 测试与发布边界：新增 `tests/test_intake.py`（21 项，含 2 项真实沙盒子进程端到端与防递归跳过逻辑），全量 `python -m pytest -q` → **154 passed**（本地全量实测 54–58s）；`.gitignore` 增加 `learning/intake/`（不进公开包）；`AGENTS.md` 新增 §13.4，`README.md`、`docs/命令参考.md`、`docs/实现记录.md`（D-1/D-2 标记完成）、`PROJECT.md` 同步。

## v1.7.0 — 2026-12-23
- 联网搜索改为 **agent-reach**（用户本机已安装的 CLI，`--help` 自述 “internet access for AI agents，all output is JSON”）：`config.json:knowledge_update` 新增 `search_provider: "agent-reach"`、`search_command: agent-reach web search "<query>" --limit 5`、`read_command: agent-reach read <url>`、`note`；`allow_web_verification` 保持 `false`（默认关闭，开启须用户明确同意）。
- AGENTS.md §9 新增“联网核验统一走 agent-reach”：只用该 CLI，保留 URL 与原文片段写入 `evidence.jsonl`，不发送源码/密钥。
- README（要点与“明确不包含”）、docs/命令参考.md（新增“联网核验与知识更新（agent-reach）”章节）同步。
- 纯配置/规程变更，不改代码、rubric 与审计档案。

## v1.6.0 — 2026-12-23
- **rubric 升级 1.1 → 1.2**：`rubric/rubric.v1.json` 新增 3 个 Agent/LLM 专项检查项（按 flags 触发后才计分，总检查项 69 → 72）：
  - `test-trajectory`（testing_evals，权重 2，trigger `has_agent`/`has_llm`）：评估同时覆盖结果与轨迹（工具选择、关键参数、调用顺序与交接）。
  - `test-eval-isolation`（testing_evals，权重 1，trigger `has_llm`/`has_agent`）：评测集与调优隔离，保留留出集或固定回归基线，防过拟合。
  - `data-memory-governance`（data_state，权重 1，trigger `has_agent`/`has_rag`）：记忆治理——区分会话状态/结构化事实/语义记忆/工件，记录来源与置信度，支持过期、修正与删除。
- 自审档案同步：`audits/ai-audit/scoring.json` rubric_version → 1.2，`score` 重算（instrument.rubric_hash 更新）；本项目 flags 未触发新项，46 项适用集与 A/B/C/S（57.2/58.8/100.0/64.4）不变；报告标注 rubric 1.2 与口径升级说明；`round --save` 存第 6 轮（max_rounds 提醒已按规则忽略，不阻断）。
- 新增 `tests/test_rubric_v12.py`（3 项：版本与新项结构、source/trigger 合法性、按 flags 激活/不激活），总测试 130 → 133。
- 兼容说明：`audits/legacy-project` 等历史档案保留 rubric 1.1 原貌，不重验不追改；`bench` 12 夹具与独立校准复验通过。

## v1.5.0 — 2026-12-23
- 新增 Agent 工程实践线索（`deepchecks.agent_practice`，只读、可选、不计分）：`tools/auditlib/agent_practice.py` 扫描代码/配置/CI，输出 7 类线索——工具契约（schema/错误类型/读写分离）、有界循环（轮次/时长/token/成本上限与升级）、轨迹评估（工具调用与步骤断言）、评测隔离（留出集/回归基线）、记忆治理（TTL/来源/删除）、人工审批（不可逆动作确认）、确定性闸门（CI 前置客观检查）；每条附脱敏片段、文件行号、命中计数（区分测试/非测试）与 `maps_to` 现有 rubric 检查项；不修改 A/B/C、`required_deep_checks`、complete 门槛与历史档案。
- 同步 AGENTS.md §3.5、README.md、docs/命令参考.md。
- 经验库 `learning/lessons.jsonl` 新增 5 条通用实践条目（L001–L005，均标 candidate 并注明来源）：循环硬上限与重复失败停机、结果+轨迹双层评估、工具接口契约、评测留出集防过拟合、记忆来源/过期/删除。
- **不吸收（弃）**：来源为视频字幕综合的「Learn/Guard/Review/Score」自定义四层命名、Claude Skills 专属的「技能加载三阶段」、强制「四类记忆各配一种存储」的硬方案、以及 `Gemini Neon 4` 这一非官方模型词序；这些都未写入 rubric、术语库或默认流程。

## v1.4.4 — 2026-12-23
- 教学范围收紧为 AI 与工程化通用知识：AGENTS §8/§10/§12、`templates/lesson.md`、`templates/term.md`、`templates/report.md` §16、README、`docs/命令参考.md` 同步明确——严禁把本项目自定义概念、命名、分数体系或工具机制作为知识来教；每个专业术语必须给出可核查的一手出处。
- `learning/glossary.jsonl` 移除 5 条 `project_custom` 条目（Cross-Agent Continuation Protocol、Run Bundle Manifest、Complexity Cost、Process Cost、Probe），剩余 30 条通用术语逐条补齐 NIST/IEEE/ISTQB/OWASP/OpenTelemetry/Anthropic/AWS/Oxford CEBM/arXiv 等一手出处。
- `auditkit glossary add` 强制 `sources` 非空且含可核查标识，`status` 仅允许 `industry_standard`/`standard_spec`/`common_practice`；同步更新 `tests/test_auditkit.py` 术语规则测试。
- `examples/lesson-01.md` 重写为 4 个通用概念（Guardrails、Prompt Injection、Human-in-the-Loop、Regression Testing），每节附可核查出处；审计工具与评分机制未改动。

## v1.4.3 — 2026-12-23
- 课后课堂：新增 `templates/lesson.md`——先完成审计/优化汇报，再上课；只讲本次工作里真正出现、属于底层或最前沿的 2–4 个概念；一段一段、一个名词一个名词用平实的话讲，不做术语卡；英文术语首次出现标 IPA 音标，必要时配小表或简单字符图，可附 3–5 道自测题。
- AGENTS §8 重写为“先汇报，再上课”；报告第 16 节只保留 1–2 句课堂预告与课程文件路径；§10 两层输出改为“简练汇报（保留术语）→ 课后课堂”。
- 首课重写为 4 个重要概念（A/B/C 三个分数、证据分级、过度/欠工程化、闭环探针），含 4 道自测题与答案解析；本地存 `audits/ai-audit/lessons/lesson-01.md`，开源包附 `examples/lesson-01.md`。
- 新增 `templates/term.md` 单术语详解模板：用户只发一个术语名或问“XX 的详细情况/怎么理解”时，不反问、不贴 JSON/卡片，直接按“一句话人话+生活类比→读音与字面(IPA)→解决什么问题→典型场景→相近概念区别→在 AI/Agent/Harness 中的位置→在用户项目中怎么出现→何时不需要/常见误区→可选图表与 2–3 道小自测”一段一段讲；AGENTS §8、`templates/lesson.md`、README 同步。
- 术语库：35 条全部回填 IPA 音标并修正 6 条 `en/zh` 颠倒；`glossary add` 强制 `ipa` 必填，`glossary list` 显示 `ipa`；补记 Probe 教学日志。
- 同步更新 `templates/report.md`、README、`docs/命令参考.md`；125 条测试通过。

## v1.4.2 — 2026-12-23
- 新增 `auditkit probe` 闭环探针：把目标复制到系统临时目录，向一个源码文件末尾追加一行可撤销注释，运行指定验证命令后删除副本；**不写目标目录**（记录目标文件改动前后 sha256），复制时跳过 `.git`/依赖/缓存/符号链接。
- 强制审批：`--print-commands` 展示确切改动与命令，经用户确认后 `--approve-commands --approved-by` 才执行；结果写 `audits/<slug>/probe.json` 与 `probes/probe-<run_id>.json`；通过才 `probe_passed=true`/`loop_proven`，失败/超时/出错如实记 `loop_failed` 并退出 1。
- 借鉴 exadel-inc/agentic-readiness-assessment 的 probe 设计；仅标准库，不新增依赖，不改 rubric 与旧审计口径；新增 `tests/test_probe.py`（6 项，总测试 125 项）。
- 安全修复：`opensource` 默认排除 `.workbuddy` 等本地工具状态目录，避免内部日志/会话记录进入公开包；`tests/test_opensource.py` 增加对应断言。

## v1.4.1 — 2026-12-23
- 模块化治理：按职责拆分 audit / scoring / benchmark / verification / review / agentguard / opensource_scan，全部生产模块 ≤400 行（无上帝文件、无超大模块）。
- 复杂度成本口径：`deepchecks.complexity_cost` 四类线索 + C 分 OE `category`；流程成本写入 `ledger`（process_cost）。
- 修复：技术/业务信号只匹配非测试非夹具代码视图（问题出在依赖名清单/夹具/正则自身被误判）；文档命令提取支持 `python -m unittest/pytest` 与围栏代码块；`round --save` 超过 `max_rounds` 输出提醒；`review↔scoring` 循环依赖消除。
- 交付索引：`audits/index.json` 与 `audits/<slug>/manifest.json` 由 score/round 维护。
- 声明：`pyproject.toml`（requires-python ≥3.12、dev 依赖 pytest/pytest-xdist）；`pytest.ini` 并行运行测试（`-n auto`）。
- 校准口径：去掉“真人签字/人工复核”要求，统一为独立复核校准（人类或独立只读 AI 代理，须署名并注明身份、不得由作者自查）。

## v1.4.0 — 2026-12-18
- `auditkit opensource`：把本地项目清洗为可推 GitHub 的干净副本（只读演练 → staging → 脱敏/排除/许可/单提交/zip）。
- docs/竞品架构学习报告、独立复核（v0.5）、编码 Agent 护栏专项（v0.6）。

## v0.4 — 2026-12-18
- 复核校准模板/一致率；回滚授权范围守卫与路径安全；备份内容脱敏；bench 质量基准；模块化拆分为 auditlib。

## v0.3 — 2026-12-18
- 完整度门禁、P0 封顶、反驳记录、有界迭代、仪器哈希、分层视图、过度工程化候选、verify 命令确认。

## v1.0 — 2026-12-18
- V1–V4：扫描/画像/清单/算分/校验/验收冻结/固定样本评测/授权实施/备份回滚/验证/增量/教学/术语/经验库。
