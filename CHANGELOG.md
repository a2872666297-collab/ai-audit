# CHANGELOG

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
