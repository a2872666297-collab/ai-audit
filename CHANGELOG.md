# CHANGELOG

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
