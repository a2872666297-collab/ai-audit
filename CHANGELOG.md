# CHANGELOG

## 未发布

- **新增真实审计案例与数据**：新增 [`docs/案例-真实项目审计.md`](docs/案例-真实项目审计.md)，公开某电商选品自动化工作流（匿名）8 轮审计的 A/B/C/S 评分、覆盖与证据分级、改前/改后对比、独立复核与未验证边界，以及 ai-audit 自审数据；中英文 README 增加「案例与数据 / Cases and data」一节。
- **新增 Agent / Harness 只读自检清单与边界说明**：新增 [`docs/Agent-Harness自检清单.md`](docs/Agent-Harness自检清单.md)（`deepchecks.agent_practice` 12 类线索 + `agentchecks` 编码 Agent 护栏的用法与自查问题）；中英文 README 明确「不是 Agent runtime / 通用 Agent Harness」的边界并加入文档地图。
- **文档：校正测试数量表述**：README 中当前 main 的测试数更正为 381 项通过 / 1 项跳过（共收集 382 项；v1.18.0 同），自审数据行的 380 通过标注为 2026-12-23 自审当时；中英文 README 与案例文档同步。

## v1.18.0 — 2026-12-25

安全开源（opensource）流水线与仓库卫生修复：

- **修复 `--exclude` 误伤全部顶层路径**：`opensource_plan.py` 曾把整张排除模式列表传给单模式匹配函数 `_pattern_match`，任意 `--exclude` 都会把所有顶层目录/文件排除；改为逐模式匹配并补回归测试。
- **新增 `--include PATTERN`**（可重复，`.opensource.json` 支持 `include`）：找回被默认目录名（`coverage`/`build`/`dist`/`target` 等）、`.gitignore` 或 `--exclude` 误伤的源码路径；敏感文件名、敏感目录、符号链接与输出目录仍不可覆盖。修复源码目录名恰为 `coverage` 时被默认排除、测试缺失的问题。
- **UTF-16/UTF-32 文本不再被当二进制跳过**：内容扫描与脱敏按 BOM 识别 UTF-8/UTF-16/UTF-32（Windows PowerShell 5.1 `Out-File` 默认写 UTF-16LE），避免其中的密钥与本地路径静默漏扫。
- **新增非阻断复核线索 `review_cues`**：扫描内部过程用语/占位符（`开源版说明`、`开源工程版`、`内部仓库`、`内部审计`、`清洗后的工程版`、`未随开源版`、`已脱敏`、`B0SAMPLE`、`GPT-Image`、`ChatGPT`、`Midjourney`、`AI 生成`）与 `--commit-message`；列在报告 `review_cues` / `post_scan.review_cues` / `summary.review_cues`，不改变 `blocking`/`allowed`/`redacted` 与退出码，并在 `next_steps` 提醒人工复核。
- **默认提交信息改为中性的 `Initial commit`**（原 `Initial open-source import`）；`--commit-message` 帮助提示保持中性。
- **仓库卫生**：清理公开树中来自历史审计的私有项目名与本地用户名残留（`.gitleaksignore` 只保留公开仓库相关条目；删除依赖本地归档的测试；CHANGELOG / 实现记录 / 术语库示例泛化；测试夹具 `user-demo`/`boss-demo` 改为 `user-demo`/`boss-demo`）。
- 同步：`docs/命令参考.md` opensource 章节与 `tests/test_opensource.py`（新增 include / UTF-16 / review_cues / commit-message 回归测试）。

## v1.17.0 — 2026-12-25

基于 2026-12 最新 AI 工程实践调研（Harness Engineering、Agent Evals、Agent Skills/MCP 供应链安全）新增确定性线索；**全部只作待确认线索，不计分、不改 A/B/C、complete 门槛、rubric 权重或历史档案**（新增回归测试 tests/test_self_optimization_v117.py）：

- **P1 `agentchecks` 扩展面线索**：新增 `mcp_configs` 归类（`.mcp.json`/`mcp.json`/`mcp_servers.json`/`claude_desktop_config.json`），只读解析 `mcpServers`/`servers`/`mcp_servers`（支持 BOM/JSONC）并输出脱敏摘要（env/headers 只记键名，启动参数不落盘，URL 摘录只留 scheme+host（IPv6 加方括号））；新增 `mcp_unpinned_launcher`（npx/uvx/pnpm dlx/bunx 未固定版本或从 URL/git 拉取；已固定版本的 `pnpm dlx`/`npm exec` 不误报，`.exe`/`.cmd`/`.bat` 启动器同样识别）、`mcp_plaintext_secret`（疑似明文密钥，覆盖 env/headers、启动参数与 URL 查询串，值一律 `<hidden>`）、`mcp_remote_server`、`invalid_mcp_config_json` 线索；`skill_files` 归类扩至 `SKILL.md` 或 `skills/` 下 `.md`，静态扫描其中引用的项目内脚本（存在性检查、不执行，支持 `./`、Windows 反斜杠与 `${SKILL_DIR}` 等变量前缀、拒绝 `..` 越界）产出 `skill_executable_ref`；cue 新增 `maps_to` 与 `test_path`，摘要与 cue 对非标准字段统一脱敏；每类 cue 上限 10、Skill 文件上限 60，截断在 `signals` 披露。新文件 `tools/auditlib/agentguard_supply.py` 与 `tools/auditlib/agentguard_supply_parse.py`。
- **P2 `agent_practice` 外层 harness 线索**：新增 `architecture_fitness`（import-linter/dependency-cruiser/ArchUnit/边界测试等依赖与架构规则）、`actionable_feedback`（pre-commit/autofix/`--fix` 等可自纠反馈）、`harnessability`（README/AGENTS.md/CLAUDE.md 等指令文档中可复现的测试/验证命令；仅命令行/代码块/行内代码形态，散文提及不算）；支持按路径过滤与无后缀配置（`.importlinter`/`Makefile`/`justfile`）。
- **P3 评测严谨性线索与巡检源**：新增 `multi_trial_eval`（pass@k、num_trials、runs_per_case、consistency_rate 等多次 trial/一致性）与 `grader_calibration`（LLM-as-judge、人工标注校准、agreement、code/deterministic grader 等）；新增 `docs/知识源与巡检清单.md` 记录已核验的一手来源与 `intake patrol` 示例（只产候选、不自动改规则），并在命令参考中链接。
- **调研佐证（不新增评分项）**：arXiv:2609.00006 对 11 个生产 coding harness 的源码研究显示，没有 harness 依赖通用 Agent 框架或用向量嵌入检索代码，SKILL.md 采用率高于 MCP；与现有 C 分五问/不过度工程化立场一致，不因“多 Agent 蜂群/向量库”热词新增检查项。
- **同步**：`AGENTS.md` §3.7、`docs/专项规程.md` S0、`docs/命令参考.md`、`templates/report.md` 附录、`skills/ai-audit/SKILL.md`（1.17.0）与 `cli.py` 帮助同步；`pyproject.toml` 与 `tools/auditlib/core_base.py` 版本升至 1.17.0；`rubric.v1.json` 未改。

## v1.16.0 — 2026-12-25

针对多项目并行审计实战暴露的自身缺陷做一轮系统性修复（均由 tests/test_self_optimization_v116.py 回归覆盖）：

- **deepchecks 新增 `structure_health` 结构健康线索段**（启发式，不计分、不改 complete 门槛）：`mechanical_split` 识别同目录同 stem 的 `*.part-NN.*` 机械拆分组；`duplicate_code` 用规范化 12 行滑窗（去空白/注释/import；命中窗口向后延伸为最大重复块并按出现区间去重（与已接受块重叠过半的候选组跳过），候选上限 400/组上限 50，超出标 `truncated`）发现跨文件重复代码块；机械拆分同样跳过隐藏/工具目录；`dead_code_candidates` 用代码标识符计数（含测试与同文件引用）列出零引用顶层定义候选；`line_count_gate_clues` 标注代码里的行数上限常量/比较；重复/死代码扫描跳过隐藏/工具目录（如 `.workbuddy`、`.agents` 等以 `.` 开头的目录段）与 `data/tmp`、`.pytest*` 等测试临时副本目录，`groups` 仅列前 20 条并带 `truncated` 标记；非代码 part 文件按实际读文件行数计 `lines_total`；JS `export` 导出项、Python 装饰器入口与 `__all__` 公开项不当作零引用候选；重复/零引用/机械拆分/行数门禁扫描统一跳过 `solution-package`、`archive`、`backup`、`vendor` 等交付副本/归档目录；`cmd_deepchecks` 摘要与 `ai_bridge precheck` cues 同步输出，并明确“不得为过行数硬线机械拆文件”。
- **IMPLEMENT 范围校验降噪（显式声明，不靠 .gitignore）**：`authorize` 的 entry 支持可选 `runtime_excludes`（项目内相对路径通配，如 `logs/*`），`_compute_scope_report` 将其与 `--exclude` 一起作为显式豁免项并在 `runtime_excludes_applied`/`ignored_paths` 透明列出；报告新增 `suggested_excludes`（按越界目录给出 `dir/*` 候选模式）；`validate --kind implement` 越界错误附建议排除模式与补记授权提示，未关单低优先级告警按实际优先级显示（仅 P3 不再写 P2/P3）；`runtime_excludes` 拒绝无差别通配（`*`/`**`）及与 `allowed_paths` 重叠的模式，`validate` 会披露所应用的 `runtime_excludes`，若豁免源码类文件（`ignored_source_like`：按代码扩展名 + 无/冷门扩展名读前 4KB 内容嗅探识别，限流 120 个文件）则告警；建议排除不给含源码扩展名的目录；`authorize --suggest` 继承既有授权的 `runtime_excludes`。
- **`authorize --suggest` 只读授权草稿**：按 baseline 与当前工作区差异输出候选 `allowed_paths`（支持 `--target`/`--exclude`，绝不写授权文件），解决新一轮工作漏记授权后 validate 报越界的空转。
- **`findings` 重存保留复核关单关联**：增补 findings 时仅当同 ID finding 状态仍 fixed/closed 且复核相关字段（title/priority/description/evidence/rules/refutation/category）与旧记录一致时，才沿用旧 `closed_by_review`/`verified_by`/`verified_at`/`found_by_review`/`reopen_history`；内容被改写后不再继承旧关单，显式 `closed_by_review: ""` 视为清空，显式非空新值优先；输出 `preserved_review_links`。
- **precheck 同目标历史 slug 提示**：`ai_bridge precheck` 扫描 audits/ 下同目标的其他历史 slug 档案并写入 `other_slugs_for_target` 与 cues，提示沿用当前 slug、勿混用旧结论。
- **`auditkit housekeeping` 新子命令**：只读列出/可选归档 audits/ 下明显测试压测遗留目录（默认演练；`--apply` 移入 `audits/_trash/` 带 manifest；registry 登记 slug 无论目标是否存在一律保护，带任何真实审计阶段产物标记（report/scores/findings/reviews/authorization/baseline 或 scan/profile/precheck/checks/graph/deepchecks/injection-scan/agentchecks/manifest 等）的目录一律不列为候选（因此直接 `scan --slug` 创建、未走 precheck 的档案也受保护），registry 不可解析或 targets/slugs 字段类型非法时一律拒绝执行，时间戳精确到微秒防同秒覆盖 manifest；--apply 前建议先人工核对候选）。
- **文档/技能/流程**：`AGENTS.md` 补 structure_health 反证要求、runtime_excludes 与 authorize --suggest 用法、并行子会话派发前检查最新技能版本/Goal 是否真正启用/每会话独立 slug；`docs/命令参考.md` 与 `skills/ai-audit/SKILL.md`（1.16.0）同步。

## v1.15.3 — 2026-12-24

按外部评审意见经实测核实后修复三个本地代码缺陷（先按「修，不要给我写方案，你直接干」完成本地修复与两轮独立复核，再经用户「提交推送 公开版上传」指令同步版本号 `1.15.3` 并发布公开版）：

- **统一 `expires_at` 有效期校验入口（修 fail-open）**：新增 `verification_rollback._authorization_expiry_error`，`_authorization_state` 与 `_compute_scope_report`（`apply-check` 与 `validate --kind implement` 范围复算共用）共用同一解析逻辑。旧代码中非法 `expires_at`（如 `"2026/12/25"`）在 `_authorization_state` 报错，在 `apply-check` 里却 `ValueError → exp_dt=None` 当永不过期放行（实测退出码 0）；现在非法日期与过期一样抛 `AuditError` 以退出码 2 拒绝，`validate --kind implement` 同样判 `valid=false`。
- **移除 `.gitignore` 豁免导致的未跟踪源码漏报**：v1.15.2 的 `apply-check` 曾用 `git check-ignore` 把 gitignore 忽略的新文件移出 `violations`（实测 gitignore 内的 `foo.gen.py` 新建后 `within_scope=true` 退出码 0），现已删除 `_git_ignored_paths` 与 gitignore 豁免，恢复对 `walk_and_hash` 全量可见文件（含未跟踪源码，无论是否命中 `.gitignore`）的严格 `allowed_paths` 核对。范围豁免仅限**工具自身 `adir`** 与**操作者显式 `--exclude`**（fnmatchcase），`old`/`new` 同规则过滤，`ignored_paths`/`ignored_count` 只列真正豁免项并新增 `scope_coverage_note` 如实说明对比口径（与 `baseline`/`walk_and_hash` 一致，不含 `IGNORE_DIRS` 构建/依赖/缓存目录与符号链接）。
- **`validate --kind implement` 的 pass 复核排除同上下文自审**：`has_pass_review` 现通过 `_norm_independence` 排除 `self_same_context`（及中文别名 `同上下文自审`）记录，仅有自审 pass 时报错提示“不能替代非作者独立复核”；历史无 `independence_level` 字段记录按 `review_gate` 兼容策略处理。
- **测试与文档**：新增 `tests/test_auth_scope_consistency.py`（真实子进程 CLI 非法/过期日期、gitignore 源码新增、自审与中文别名拒绝回归）；更新 `tests/test_self_slimming.py` 中对应旧口径断言（测试定义与 `self.assert` 行数零净减少）；同步 `docs/命令参考.md` 与 `AGENTS.md` 说明。

## v1.15.2 — 2026-12-24

用户对本仓自评后指示「把防过度工程化自审做成报告，下次会话看到直接开始审计并自己修改代码」。本轮先按用户跨会话预授权完成本地改造与独立复核（R-001），再经用户「提交并且合并发版」指令同步版本号 `1.15.2` 并交付发布。对 `ai-audit` 自身做减法（不改 A/B/C/S 权重与公式、不削弱 `review_gate` 独立复核、不减 CI 与 `review-change verify` 默认测试覆盖、不动冻结哈希模块）：

- **`apply-check` 本地产物误报修复**：`cmd_apply_check` 抽出共享函数 `_compute_scope_report`（`verification_rollback.py`），自动用 `git check-ignore`（批量 `-z --stdin`）过滤 `.gitignore` 忽略的运行文件，并始终排除工具自身的 `adir` 档案目录（旧实现连工具刚写的 `baseline.json`、`change-report.json` 都误判为越界报退出码 1）。支持可重复参数 `--exclude`（fnmatch）；`old`/`new` 两侧同步过滤避免历史 gitignored 文件被误判为 `removed`；被忽略项完整写入 `ignored_paths`/`ignored_count` 透明可查，未忽略源码改动仍严格按 `allowed_paths` 核对。
- **`validate --kind implement` 专项档案强校验**：`validate` 新增可选参数 `--kind`（默认 `audit` 行为不变）。`implement` 面向无全量画像评分文件的 IMPLEMENT/VERIFY 档案，强校验必要文件、授权合法性（复用 `_authorization_state`）、证据与 findings 结构/规则来源、`review_gate` 与 `pass` 复核记录、无未关单 P0/P1（P2/P3 仅告警）、现场重算范围无越界与密钥扫描。
- **`AGENTS.md` 规则文本瘦身**：从 17,109 字符精简至约 12,439 字符（-27%），`instruction_chars`（含 README）从 21,297 降至约 16,627。删掉与 `docs/命令参考.md` 重复的 CLI 参数说明书段落（先核实细节已在命令参考完整覆盖），完整保留 §2 红线、A/B/C/S 评分与 B 绑定/C 证据契约、`review_gate` 独立复核（含四档 `independence_level`）、按需教学规则与报告必填关键词（`内聚`/`耦合`/`一次审完`）。同步补写 `apply-check` 与 `validate --kind implement` 现行行为说明。
- **测试分流便利（不减少默认覆盖）**：`pytest.ini` 注册 `e2e` marker 并标在 `IntakeRealSandboxEndToEndTests` 上（`addopts` 不变，CI 与 `review-change verify` 仍跑全量）；新增零子进程 AST 契约测试检查 `bridge_soak.py` 调用 `ai_bridge`/`auditkit` 均传 `--home`。
- **保持不变的五问评估（A5 / KEEP）**：`_test_tampering_cues` 仍为测试数/断言净减少的轻量启发式检查，经五问评估决定 **KEEP 不扩写复杂 AST 语义规则**（避免为低概率等价替换场景引入大量易误报代码，由 `review_gate` 独立复核兜底）。
- **测试**：新增 `tests/test_self_slimming.py`（真实子进程 CLI 篡改/越界拒绝与过滤测试、marker 收集测试、AST 契约测试），既有测试仅新增 1 行 `@pytest.mark.e2e` 装饰器（测试定义与断言行数零净减少）。

## v1.15.1 — 2026-12-24

本轮按用户连续明确指令，一次性落地独立复核（R-001/R-002 等）提出的**全部**非阻塞加固与备查建议，不改 A/B/C/S 评分权重、不改 `complete` 门禁公式与旧 `frozen_hash` 哈希公式：

- **冻结基准防篡改：`frozen_hash` 与 `samples_hash` 均从磁盘内容复算校验**（新增纯函数模块 `tools/auditlib/freeze_integrity.py`，接入 `evaluation.py`、`evaluation_binding.py`）：
  - `frozen_hash` 公式完全不变（未声明边界时 `frozen_core` 不含新键，旧哈希逐字节一致），但 `evaluate`（含预览与 `--apply`）、`score`、`validate` 现在都会从 `acceptance.json` 实际内容重算并与存储 `frozen_hash` 强比对——手改准则/权重/`boundary_requirements` 而保留原哈希一律拒绝。
  - 新建固定样本集写 `samples_hash_version: 2`，`samples_hash` 覆盖 `[rel, sha256, sorted(boundaries)]`；校验侧从 `evalsets/<name>.json` 的 `samples` 实际内容复算，而非只比两个存储字段——修复了「手改 `evalsets` 边界标签并同步改 `boundary_coverage`、不动 `samples_hash` 即可把 `incomplete` 刷成 `complete` 且过 `validate`」的绕过链。
  - **旧档案兼容与防降级**：无版本号的旧 v1 样本集仍按 v1 公式复算校验（仍防手改 `rel`/`sha256`）。未声明业务边界的旧档案正常兼容 `evaluate`/`score`/`validate`（仅给非阻断 warning）；**已声明 `boundary_requirements` 时，`evaluate`/`score`/`validate` 一律拒绝 v1 样本哈希**（堵死「把 v2 样本集改标签后降级成 v1 哈希以绕过绑定」的降级攻击），须用 `evalset --force` 重建 v2 样本集并重新 `evaluate --apply` 一次升级。该规则经独立复核 R-002/R-003 两轮打回发现并加固：`samples_hash_version` 严格白名单仅允许整数 `2`（`None`/缺省才走历史 v1），任何其它显式版本值（`1`/`0`/`99`/`True`/`"2"` 等）一律判不匹配拒绝，`count`/`boundary_labels` 与 `samples` 不一致也拒绝；并如实披露无密钥哈希链的安全边界（防部分/单侧篡改与版本混淆，离线伪造全套与官方逐字节等价产物等价于重跑官方命令本身，不虚称防全量重算）。
- **`scores.json` 回写与 `validate` 绑定**：`compute_scores` 在声明业务边界时于 `scores.json` 的 `output` 同步回写 `boundary_coverage`（未声明项目输出不变），`validate` 强比对 `scores.json` 的 `output.boundary_coverage` 与复算值一致，手改或删除均被拒绝。
- **补丁字节保真与路径解析修复**（`change_diff.py`、`change_patch.py`）：
  - `_untracked_diffs` 输出标准 git 短 `index` 行、git 原生空文件块（`index 0000000..e69de29`，真实 `git apply` 实测可创建 0 字节文件，旧格式会报 128）与 `\ No newline at end of file` 标记，特殊字符路径按 git C 风格转义。
  - `parse_unified_diff` 记录 `no_newline_at`；`change_patch` 新建/修改/反向回滚均按标记与原文换行状态精确还原尾换行，并用 `newline=""` 读取、`write_bytes` 写入——修复了 Windows 下把 LF 强转 `\r\n` 及无条件给新建文件补换行的问题。
  - `_clean_git_path` 仅在制表符后紧跟 `YYYY-MM-DD` 时剥离时间戳后缀，不再截断文件名中真实的 tab。
  - `collect_git_diff --base` 的 `seen` 去重集合改用 `git -c core.quotepath=false diff --name-only -z` 精确路径（失败时回退解析 diff 文件头路径），修复 `core.quotepath` 八进制转义中文路径在「`git rm --cached` 后再改内容」场景下同名 `deleted`+`is_new` 重复计数。
- **`function_complexity` 口径完善**（`func_complexity.py`、`audit_graph.py`、`audit_deepchecks.py`）：
  - `_NESTING_NODES` 补入 `ast.TryStar`（`except*` 块嵌套层数不再少算，`except*` 分支仍只由 `ast.ExceptHandler` 在 `cyclomatic` 中计一次）。
  - **lambda 单独逐个测量并输出**：每个 lambda 单独计算 `body_lines`/`max_nesting`/`cyclomatic`，在顶层 `lambda_functions`（按圈复杂度与行数排序最多列前 20 个）及 `lambdas_total`/`lambdas_listed`/`lambdas_flagged_count`/`lambda_policy` 中列出；不混入 `functions_total`，也不并入外层函数。
  - 去掉 `checks`/`deepchecks` 传给 `scan_function_complexity` 的 600KB 预过滤（超限 `.py` 正确计入 `python_files_listed` 与 `oversize_python_files_count`/`unreadable_or_oversize_count`，不静默漏掉）；`checks` 的 `function_complexity` 排除目录与 `deepchecks` 的 `excluded_tops` 对齐（模块依赖图/行数 `code_rels` 口径不变）。
- **测试隔离修复**：`tools/bridge_soak.py` 的 `do_precheck_subproc` 补上 `--home str(home)`，soak 压测不再把 `app-*` 预检夹具写进仓库默认 `audits/` 与 `registry.json`；对应冒烟测试按仓库既有约定在 `AUDITKIT_INTAKE_SANDBOX=1` 的 intake 内层沙盒中跳过（避免在 4 worker 内层沙盒里嵌套启动 soak 的多路 verify 沙盒/MCP 子进程导致超时竞争，与 `test_intake.py` 的沙盒内跳过规则一致），正常环境与 `review-change verify` 沙盒中仍照常执行。
- **文档与测试**：`docs/命令参考.md` 精确区分函数内 `meta["untracked_files"]` 与落盘 `source_meta.untracked_files` 并同步上述口径；`docs/架构设计报告.md` 第十章原 V1 观察条件加「历史观察条件」前缀。新增 `tests/test_review_hardening_v1151.py`、`tests/test_freeze_integrity.py` 与 `tests/test_samples_hash_version_whitelist.py`（含真实 `subprocess` 调用 `auditkit validate/score/evaluate` 的篡改与降级拒绝测试），未修改任何既有测试文件；版本号 `1.15.1` 三处同步。

## v1.15.0 — 2026-12-24

本轮按用户授权落地两项纯本地、零第三方依赖的内置增强：**Python 函数级臃肿/复杂度确定性线索**与**产出验收业务边界冻结样本及完整性门禁**。不装外部扫描器、不改 A/B/C/S 权重公式、向后兼容未声明边界的旧档案。

- **轻量 Python 函数复杂度/嵌套线索（`tools/auditlib/func_complexity.py`）**：纯标准库 `ast` 计算函数体跨度行数 `body_lines`、控制流最大嵌套深度 `max_nesting`（`if/for/async for/while/try`，`elif` 与上级 `if` 同级不虚增、不跨嵌套 `def/class/lambda` 边界）与圈复杂度代理 `cyclomatic`。默认启发式阈值 `body_lines>80`、`max_nesting>=4`、`cyclomatic>10`（明确标注**非行业标准**）。接入 `deepchecks.json` 的 `modules.function_complexity`（支撑必评项 `arch-cohesion`）与 `auditkit checks` 顶层 `function_complexity` 字段（**不放入** `overengineering_candidates`）。只作确定性线索，不直接扣分、不改门禁；测试文件排除，语法错误文件与未覆盖的非 Python 代码文件数单独记账，不冒充已检查。
- **产出验收业务边界冻结样本**（`evaluation.py`、新增纯辅助模块 `boundary_eval.py`、`scoring_gates.py`、`evaluation_binding.py`）：
  - `acceptance --boundaries L1 L2 ...` 将业务边界标签纳入 `frozen_hash` 冻结（防事后根据评测结果增删边界要求）；未传 `--boundaries` 时 `frozen_core` 不写该键，**旧调用冻结哈希与旧版逐字节一致**。
  - `evalset --boundary LABEL=PATH`（可重复，可与 `--files` 组合，同一文件自动合并 `boundaries` 标签）显式指定业务边界样本，输出 `missing_boundary_requirements` 提示。
  - `evaluate` 输出 `boundary_coverage`（`required/covered/missing/labels_present/status`）。冻结标准声明了边界要求而固定样本集漏配（`missing` 非空）时，`score` 判 **`completeness.status=incomplete`、`verdict.code=incomplete`**；边界样本在集内但评测非 `pass` 时沿用原规则，对应准则最高 L2（`fail` 占比高则 L0）。
  - **防手改绕过**：`evaluation_binding` 从磁盘 `acceptance.json` 与 `evalsets/<name>.json` 复算 `boundary_coverage`，与 `scoring.json` / `evaluation.json` 强比对；手改或删除 `scoring.output.boundary_coverage` 时 `score`/`validate` 拒绝。
  - **向后兼容**：未声明 `boundary_requirements` 时，`evaluate --apply` 不写 `scoring.output.boundary_coverage`，`score` 完整度与 B 等级行为完全不变。
- **修复 F-001（`auditkit backup` 自递归复制自身备份目录）**：`cmd_backup` 遍历 `iter_files(target)` 时先解析路径并跳过正在写入的备份目录子树（`broot`），默认 `--home` 位于被备份目标内时不再把 `backups/<tag>/files` 当源文件递归复制（此前实测可套娃写出 8 万余文件直至 Windows 路径超限）；外部 `--home` 备份行为与 manifest 字段不变。
- **修复 F-002（`review-change collect --base` 漏本地未跟踪新文件）**：`collect_git_diff` 在显式 `--base` 分支现在同样拼接 `_untracked_diffs`（排除已在 `git diff` 出现的路径防重复，写入 `meta.untracked_files`），本地提交前用 `--base HEAD` 预检也能覆盖新建源码与测试文件（此前 `test_files_changed_count=0`、`no_test_change=true` 误报）。
- **子 Agent 策略更新（AGENTS.md §9 + 架构设计报告第十章）**：按用户 2026-12-24 授权，删除「不启用子 Agent（除非用户明确要求）」禁令，改为允许按需自行派生独立子 Agent（独立只读复核、并行调研等），须保持只读/最小权限、不替代主 Agent 定级算分并如实披露上下文隔离与 `independence_level`；同步更新 `docs/架构设计报告.md` 第十章说明。
- **模块内聚控制与测试**：`evaluation.py` 保持在 400 行以内（398 行）、`cli.py` 393 行，未新增 >400 行超大模块或上帝文件。版本号 `1.15.0` 在 `core_base.VERSION`、`pyproject.toml`、`SKILL.md` 三处同步；新增 `tests/test_function_complexity.py`、`tests/test_boundary_evalset.py`、`tests/test_fixes_v115.py`。

## 未发布 — OCR 原生模式对照落盘与运行口径修正

- **新增实测三落盘数据（完整跑完 + 盲裁 + 真实 Token/墙钟采集）**：`bench/ocr-signal-pilot/results/2026-12-24-mplan-native/`——在 MiniMax M Plan `DeepSeek-Flash` 同端点同模型下比较“OCR 原生模式”与“普通一次性审查”。本次 12 案例单次样本结果：坏改动抓出普通臂 6/6 vs OCR 原生 5/6（漏 `packaging-bad`），好改动评论 5 条 vs 1 条（真缺陷均 0）；Token 合计 11,251 vs 1,429,033（约 127×），墙钟 25.8s vs 610.1s（约 24×）。报告如实写明限制：普通臂 `reasoning_effort=none` 而 OCR `--effort low` 思考强度不对等、样本小单次运行、LLM 裁决非人工金标准。
- **实验二（本地 Qwen4-35B-A3B）作为中止存档提交**：`results/2026-12-24-qwen-native/` 明确标记 `status: aborted`、附专用 `README.md` 说明未跑完且 `comments` 与 `baseline-runs.json` 混有多次尝试记录、不自洽；**不生成汇总报告、不参与效果结论**。
- **修正原生运行/计分脚本与路径卫生**：
  - `run_native_arm.py` 与 `run_baseline_arm_local.py` 对 `skipped` / `partial` / `failed` / `comments=null` / 运行错误显式写出 `status="not_run"` 或 `status="error"`，不再写成 `{"comments": []}` 假装“审查后 0 问题”；日志尾部自动脱去本机绝对路径。
  - `score_native_experiment.py` 以 `native-runs.json` / `baseline-runs.json` 的真实运行状态为准判定 `ok` vs `not_run`（修正纯文档案例 `node-dirty-unchanged-good` 被算成 OCR “0 评论”为现在的“未运行 1 例”），移除串味的委派固定输入字节与委派规则统计，改为原生口径说明与缓存 Token 参考；纯函数 `build_report` / `render_md` 支持离线精确复算。
  - `make_adjudication.py` 支持 `--results` 指定目录、跳过 `not_run`/`error` 评论文件，`index.json` 只写相对文件名（已发布 `mplan-native` 的 `packet.txt`/`mapping.json`/`verdicts.json`/原始评论文件内容保持哈希不变）。
- **测试与文档**：`tests/test_ocr_signal_pilot.py` 新增原生实验复算/未运行不充 0 评论/裁决一一对应/成本对账/相对路径/中止存档断言（原有全目录 `C://Users` 泄漏扫描覆盖全部新增文件）；同步 `bench/ocr-signal-pilot/README.md` 与 `docs/竞品吸收-首版.md` §2.6/§3（标明已完成与未完成的边界）。本段为数据与实验脚本补充，产品版本号保持 `1.14.0`。

## v1.14.0 — 2026-12-24

本轮把外部工具接成**可选线索 / 体检灯**，并用真实盲测实测了 OpenCodeReview（OCR）委派模式到底有没有帮助。延续 v1.13“只作线索、不进评分、不改门禁”的原则，不把外部规则严重度直接当裁判，也不把单次小样本实测夸大成产品结论。

- **新增 `auditkit sonar`（只读体检灯汇总器，`tools/auditlib/sonar.py`）**：读取用户自己跑出来的 SonarQube `api/issues/search` 结果（`--input FILE` 离线读导出文件，或 `--url URL --project-key KEY` 显式在线只读 API），写 `audits/<slug>/sonar.json` 的红/黄/绿/灰四档体检灯。固定带 `advisory_only=true`、`affects_scores=false`、`affects_gate=false`、`affects_sarif=false`、`affects_adjudicate=false`；**正常生成结果时退出码恒为 0（`red` 也是 0）**，不进入 A/B/C/S、`validate`、`adjudicate` 或 SARIF。命令自身不安装/不启动 SonarQube/Docker，也不运行 scanner。
- **灯色只认源码 VULNERABILITY / BUG 与数据完整度，不认 SonarQube BLOCKER/CRITICAL 标签**：非测试源码或路径未映射部分（未解决）有 `VULNERABILITY` → red；否则上述范围有 `BUG` → yellow；明细已完整读取且上述范围两者均为 0 → green；明细未看全且已读部分未见上述 VULN/BUG → **gray（没看全绝不给绿灯）**。起因是本仓自扫的 303 条问题中 13 条 BLOCKER 全是 `python:S3516` 把 CLI `return 0` 误判、171 条 CRITICAL 中 129 条是 `S3776` 认知复杂度、2 条 BUG 全在测试文件里。`test_file_issues`、`resolved_excluded`、`unmapped_path_active` 与源码计数分开记账且恒等式自洽；`top_source_files` 按 `(vulnerability, bug, code_smell)` 排序；`noise_cues` 专门提示 S3516/S3776 噪声口径；存在 `hotspots.json` 时自动给出 `hotspot_overlap` 交叉线索。
- **安全与失败关闭细节**：URL 拒绝内嵌账号密码、非 http(s)、query/fragment；`--token-env`（默认 `SONAR_TOKEN`）只从环境变量读 token 并以 Basic 头发送，token 绝不写入结果或标准输出/错误（URL/路径/消息字段经 `redact_text` 脱敏并限长）；路径经 `safe_relative_path` 防 `..`/盘符穿越；输入文件上限 50MB；坏 JSON / 缺 `issues` 数组 / 参数冲突 / HTTP 错误一律退出码 2 且**不覆盖已有有效 `sonar.json`**。在线拉取被 `--max-issues` 截断时额外用 3 个 `ps=1` 请求取服务端按类型精确未解决总数（标注含测试文件口径）。
- **本机 Docker 端到端实测**：在 Windows Docker Desktop 上用固定标签 `sonarqube:25.12.0.117093-community` 启动容器（命名卷持久化、`127.0.0.1:9000` 回环绑定、限制 ES/Web 堆内存），改掉默认 `admin` 密码并生成独立 token 后，scanner 实扫总墙钟约 14–17 秒成功（末轮 16.6s）（按新 analysisId 与空队列确认 Compute Engine SUCCESS，防旧任务竞态）；`--url` 与 `--input` 两种模式对同一服务跑出一致 `green` 灯（源码 BUG/VULN 均为 0、测试 BUG 2 条单列、源码坏味与测试坏味之和等于服务端精确坏味总数），与 `hotspots` 交叉出 4 个优先人工排查文件。
- **测试与文档**：新增 `tests/test_sonar_light.py`（灯色四档、部分数据不绿灯但保留已知红、测试/坏味不误报变灯、越界路径/密钥脱敏/去重/已解决排除、目标目录哈希只读不变、裁决与 SARIF 前后一致、坏输入不覆盖旧结果、URL 校验零网络拦截、分页/类型总数/Token 不落盘、HTTP 401 不泄 token、评分/裁决模块不引用 `sonar.json` 、独立复核后加固场景：含冒号 project_key 与后续页 components 路径还原、路径未映射 VULN/BUG 不误给绿、`resolved=False` 不被 ACCEPTED 状态误排、非法 IPv6/非 ASCII/权限/IncompleteRead 异常全部退出码 2 且不覆盖旧文件、真实回环双端口跨源 302 拒绝跟随 token 不外泄）；同步 `docs/命令参考.md`、`docs/竞品吸收-首版.md` §4、`README.md`、`AGENTS.md`、`skills/ai-audit/SKILL.md`；版本升至 `1.14.0`（`pyproject.toml` / `core_base.VERSION` / SKILL 同步）。

- **首轮配对盲测已落盘**：新增 [`bench/ocr-signal-pilot/`](bench/ocr-signal-pilot/README.md)，用 `bench/real-world` 的 12 个真实开源改动（6 好 / 6 坏）比较“普通一次性审查”与“OpenCodeReview v1.15.1 **委派模式**”（真实 `ocr delegate preview/rule` JSON + 官方 delegate skill + 宿主模型只读审查），两臂同一模型、每案例一次；评论由独立上下文的另一个模型盲评（必须给出 commit 处代码证据），好坏标签来自确定性沙盒基准。本次样本结果：坏改动抓出 6/6 对 5/6，好改动上的评论 0 条对 6 条（6 条全部被判为非本次改动引入的缺陷）。报告同时写明限制：**不是原生模式**、两臂信息量不对等、样本小且只跑一次、裁决是 LLM 非人工金标准、主实验的 **Token/耗时未采集**（因此没有主实验成本结论；另做了离线固定输入分词计数，见下条）、OCR 默认不审测试与纯文档改动。
- **固定输入 Token 成本（离线分词测量）**：新增 `bench/ocr-signal-pilot/run/measure_fixed_prompt_tokens.py` 与 `results/2026-12-24-deepseek-delegation/fixed-prompt-tokens.json`，用真实分词器（llama.cpp `/tokenize`，Qwen 分词器）精确计数两臂在任何工具调用前的固定提示词：12 案例合计普通臂 9,185 tokens、OCR 委派臂固定输入 36,268 tokens（3.95×，单案例 2.61–7.40×）。报告新增“固定输入 Token 成本”一节并保留原限制：不含 OCR 臂后续工具读入内容、两臂输出 Token 与主实验真实用量（分词器不同，不可相加）。`tests/test_ocr_signal_pilot.py` 会复算汇总、核对每条评论恰好裁决一次、确认未把未采集的成本写成结论，并检查产物不含本机绝对路径。
- **修复外部线索导入对 OCR v1.15 状态字段的误判**（实测中发现）：v1.15 成功时写 `status=complete` / `manifest.terminal_state=complete`，旧逻辑只认 `success`，导致“跑完且零评论”永远不会被识别为 `empty_success_comments`；失败的 OCR 运行输出 `comments: null`，旧逻辑报成含糊的“不是可识别 JSON”。现在 `run_completed` 同时看 `status`（`success`/`complete`）与 `terminal_state`（排除 `failed`/`partial`/`skipped`），`comments` 为 null 时明确报出运行状态并拒绝导入。回归测试见 `tests/test_competitor_adoption.py::ExternalReviewImportTests::test_v115_terminal_state_shapes_are_read_correctly`，并用真实 v1.15.1 输出文件核对过。
- 文档：`docs/竞品吸收-首版.md` 新增“首轮实测”一节（含“不能说什么”），`docs/命令参考.md` 补上运行状态判定规则。


## v1.13.0 — 2026-12-24

本轮开始吸收竞品强项，但只把经核实的部分接到**可选线索**层，不把它们变成主裁决、不增加评分项。

- **Open Code Review（阿里开源）只读导入适配**：新增 `auditkit review-change external-review --cr-id ... --input FILE`；调用方自己运行 `ocr review --format json --output FILE`，工具只读 JSON，不安装/调用 `ocr`、不配置供应商、不调用外部模型。只接收顶层对象含 `comments` 数组的输出（按上游 main 提交 `a5f10efa` 的 `output.go`/`review.go` 字段核对；Apache-2.0，本仓库未复制其代码）。注释最多 5000 条输入、保留 200 条候选；正文/建议代码脱敏与限长，非法路径/不在本次改动中的文件标为线索；核对当前 diff 仍等于 collect 时，变了即拒绝。写 `<cr_id>.external-<id>.json`，并在原评审记录 `external_reviews` 与 `history` 留索引。**不覆盖 `rule_verdict` / `final` / `verify`，不影响 SARIF/评分**；候选带 `advisory_only=true`、`gate_effect=none`、`verified=false`、`ocr_diff_alignment_verified=false`（工具无法证明 OCR 当时看的是同一 diff，需要调用方保证）。`status!=success` 且零 comments 不会被当成“没发现问题”；同文件重复导入幂等。规则/测试：`tests/test_competitor_adoption.py`。
- **CodeScene 公开热点方法的最小实现**：新增 `auditkit hotspots --slug ... [--target ...] --days 180 --limit 15`，只读窗口内 git 历史，以当前文本行数作复杂度代理、提交触达次数作投入代理，输出 `audits/<slug>/hotspots.json` 的 `hotspot_rank_index = commit_count × log2(1+current_loc)`。明确标成 CodeScene 公开指南启发的**本地透镜**，不是 CodeScene 产品/算法，不是 Code Health，不进入 A/B/C、`validate`、`adjudicate` 或 SARIF。测试/忽略目录/删除文件跳过；非 git/无提交写 `available=false`、不当作零风险；窗口/计数透明的字段均落在 JSON。
- **文档与定位**：新增 [`docs/竞品吸收-首版.md`](docs/竞品吸收-首版.md)，写清接了哪两种能力、没接什么、为什么不照搬 AGPL/商业实现和“代码健康分”、上游 schema 依据、限制与下一阶段对照标准；[`docs/命令参考.md`](docs/命令参考.md)、README、README.en、AGENTS、SKILL 同步可选边界。`hotspots`/OCR 导入不会自称准确率或 Token 收益——本轮没有真实 LLM 对比，不能把“接入成功”写成“实测更强”。

## v1.12.1 — 2026-12-24

- **修复 v1.12.0 语义 finalize 门禁误伤 dirty-baseline 合法放行**：v1.12.0 为了堵住“静态审阅直接 approve”而要求 diff 模式 `verify_passed=true`，但 release 触发的公开真实基准立刻在 `node-dirty-unchanged-good` 报错：基线本来就有 4 个真实失败、改动没有新增任何回归时应允许语义 `approve`，而 `verify_passed` 因基线非零退出必为 false。v1.12.1 把条件改为：必须有已执行的沙盒回归，且 `regression_free/target_unchanged/sandbox_deleted` 全为真，并且满足 `verify_passed=true`（after 全绿），或基线本来就有已解析失败且无新增回归（dirty baseline：`before_exit_code != 0` 且有 before 失败记录）；`patch_error` 必须为空。纯规则 `adjudicate` 对 dirty baseline 仍 fail-closed 判 `BLOCKED`；未验证、命令没跑出测试（pytest exit 5）仍不能 `approve`。回归测试更新 `tests/test_bridge_change_mcp.py::RuleAdjudicationTests::test_non_regressive_but_not_all_green_is_blocked_not_pass`。
- **恢复四条主闭环的对外定位**：README / README.en / PROJECT.md / AGENTS.md / SKILL.md 不再把“安全门禁”当产品主语，而是先讲清四条主线——证据化工程审计与**最小必要改造、不过度**；按需教学让人学懂；`intake/patrol` 受控知识更新保持先进；`opensource` 脱敏整理后安全开源。改动门禁/SARIF/防作弊明确定位为证据底座，并注明这不是 AI 安全审计/渗透测试/合规认证。新增可复验样板 [`docs/案例-下载目录整理器.md`](docs/案例-下载目录整理器.md) 与 `examples/minimal-engineering/downloads-organizer/`（改前 32 行、无测试且默认搬文件；改后仍为标准库单脚本，加入预览/`--apply`/冲突跳过/4 个 `unittest`/简短说明；没有加数据库、服务或第三方依赖）。本机实跑 `python -m unittest discover -s tests -v`：4 tests OK；两次 `precheck` 均 `read_only_target_unchanged=true`。README 压缩后 `README.md + AGENTS.md` 为 19,967 字符（旧预算上限 25,000），并修复 v1.12.1 CI 中因新增文字导致的 instruction_chars 超限。

## v1.12.0 — 2026-12-24

本轮回应第三份偏系统架构的外部评审：只采纳经源码与隔离实验核实后成立的方向，并明确拒绝会把审计器变成被恶意仓库一键拒绝服务的药方。只读审计阶段在系统临时目录复现的真实漏洞已修复并固化为回归测试。

- **B 类产出符合度防手改绑定（修复真实高危漏洞）**：旧版 `evaluate --apply` 只把 `suggested_level` 抄进 `scoring.json` 一次，`score`/`validate` 只复算加权公式，不核对 B 等级与原始样本 verdict 是否一致——宿主动手把全 fail 样本的 B 准则 level 改成 3 再 score 即可得到「样本全失败、总分 PASS 且 validate 全绿」。v1.12 起 `evaluate` 同时写 `evaluation-results.json` 原始结果快照，且 `evaluate --apply` 的 B 证据只写本次评测结果（不再合并旧证据）；`score`/`validate` 共用 `evaluation._aggregate_evaluation` 从冻结验收 + 固定样本集 + 原始结果重新聚合，逐项锁定 B 准则 state/level/证据集合、sample_coverage、results_hash 与逐样本 sha256 新鲜度；手改 B 等级、单侧追加更强证据、篡改 `evaluation.json`/结果快照、样本 evaluate 后变化均报错拒绝。**保留有证据支撑的 L4/L1**：B 默认只能取 evaluate 建议值，但允许带 `level_override={"level":4,"reason":"...","evidence":["E-..."]}` 在全部样本 pass 时凭 E4 真实使用/效果证据升到 L4，或 `level=1` 在建议 L0/未检查时凭理由与证据记“仅草稿”；validate 校验证据存在性、E4 门槛、理由与状态，其他手改仍拒绝。**旧档案兼容边界（不静默降级）**：若原始 results 文件仍在档案目录内（如 `audit-results.json`/`eval-results.json`），按 `results_hash` 自动定位并严格复算（已验证 `audits/ai-audit` 与历史归档）；若旧档案把 results 放在外部且没有快照，会明确报错要求重跑 `evaluate --apply` 并归档结果快照，或重新评测；保留 fail-closed。回归：`tests/test_b_evaluation_binding.py`（含原 PoC、证据追加、L4 override）。**独立复核后又修的三处边界**：① `evaluate` 不带 `--apply` 改为只写 `evaluation-preview*.json`，不再覆盖已绑定的 `evaluation.json`/原始结果快照（此前一次预览会把原本 valid 的审计破坏）；② 证据门槛防绕过不再只信可删除的 `results_file` 字段——B 等级所需证据等级/可信度必须由 evaluate 原始证据（或合法 override 证据）自身满足，即使删字段退回旧档案超集兼容，单侧追加 E3/E4 也无法替代原始证据过门槛；③ 旧档案无 `level_override` 的合法 B L4/L1 仍按旧口径兼容，但只认 **evaluate 原始结果集自身**的 E4/有效证据（L4 要原始集含 tier=4 非 low 证据且建议 L3；L1 限建议 L0/未检查且有原始有效证据的草稿；scoring 单侧追加证据不算），给 warning 提示补 override；第三轮复核发现该兼容分支若信任 scoring 追加 E4 可被“删 results_file + 改 L4”绕过，已收紧并有回归；`evaluate --apply` 清旧 override 时输出 `cleared_overrides` 不再静默，文档说明需重新审阅填写。
- **改动评审纯规则裁决 + MCP 补齐**：新增 `auditkit review-change adjudicate --cr-id ...`（退出码 0=PASS / 1=FAIL / 2=BLOCKED），不接收调用方 verdict，只按静态硬门禁 + `verify` 沙盒结果给出唯一结论；未跑沙盒、proposal 模式、或基线本有失败导致 after 未全绿均 `BLOCKED`（fail-closed），不再默认放行。MCP 新增 `review_change_adjudicate` 与 `review_change_finalize` 两项正式工具（此前 MCP 只有 collect/verify/summary，没有落盘 finalize 的接口）。测试：`tests/test_bridge_change_mcp.py::RuleAdjudicationTests` 与 MCP 端到端。
- **重验令旧规则裁决失效**：同一 `cr_id` 再次 `verify` 得到新结果时，旧 `rule_verdict` 立即清除并在 history 留痕；`adjudicate`/`sarif` 必须按最新 verify 重算，不能把上一次 PASS 沿用到新的 FAIL/BLOCKED（防“先全绿骗 PASS，后重验失败仍 sarif 退出 0”）。测试：`tests/test_bridge_change_mcp.py::RuleAdjudicationTests::test_reverify_invalidates_previous_pass`。
- **v1.12 发布前自查补洞：finalize 同样绑定最新沙盒证据**：① 对 `diff` 模式，语义 `finalize approve` 现在要求 `verify.ran_after/verify_passed/regression_free/target_unchanged/sandbox_deleted` 全为真；未跑沙盒或 after 未全绿只能 `revise` / `reject` / `insufficient_evidence`，不得再用 `diff_static_only` 给 `approve`（`proposal` 方案评审的 `proposal_only` 通道不变）。② 同一 `cr_id` 重验后，除旧 `rule_verdict` 外旧语义 `final` 也立即清除并在 history 留痕；`cr-*.md` 同步重写为“尚未 finalize”的最新证据视图，不让过期 approve 报告残留；`status` 如实变为 `verified` / `verification_failed`，需要按新证据重新 finalize。测试：`tests/test_bridge_change_mcp.py::ReviewChangeCollectFinalizeTests::test_unverified_diff_approve_rejected_fail_closed` 与 `RuleAdjudicationTests::test_reverify_invalidates_previous_pass`。
- **真跑 `upload-sarif: true` 发现并修复 GitHub Code Scanning 整份拒收**：公开自测第一次带上传成功执行到 GitHub API，却得到 `locationFromSarifResult: expected at least one location`、`results_count=0`——SARIF 2.1.0 允许无 location 的评审级结果，GitHub Code Scanning 更严格。现在所有 result 都有 `physicalLocation`：精确发现保留真实文件和行号；沙盒回归/BLOCKED/FAIL 等整次评审级发现锚定到本次改动首个合法文件第 1 行，标 `locationAnchor=review-level` 并在消息中明确说明只是上传锚点（不是缺陷位置），不再把非法路径原文当 URI；无合法改动路径时用 `README.md`，可 `--anchor-uri` 覆盖。修复后 [run 51810788223](https://github.com/a2872666297-collab/ai-audit/actions/runs/51810788223) 的 `upload-sarif: true` 成功，公开分析 `2486566464` 为 `results_count=1 / rules_count=1 / error=""`，并生成可点验的 [Code Scanning alert #1](https://github.com/a2872666297-collab/ai-audit/security/code-scanning/1)（自测故意不跑沙盒的 `AIAUD009`，不是当前代码漏洞）。同时新增 `.github/workflows/change-gate.yml` 让本仓库自己的 PR 也跑 composite Action；`.github/workflows/action-selftest.yml` 增加 `upload-selftest` job 持续验证上传权限、结果数和告警。
- **真实 PR 正反自测 + `main` 分支保护**：把 `.github/workflows/change-gate.yml` 接到每个 PR 后，第一次真实 PR 因漏覆盖仓库 `pytest.ini` 的 `-n 8` 导致沙盒命令 `exit 4`，被 `adjudicate` 如实判 `BLOCKED`（失败关闭而非假绿）；修正后原仓库 PR #1 的 change-gate 记录 `verify_passed: true`、`status: PASS`、退出码 0，四矩阵 CI 全绿后合并；故意把 `AIAUD011` 从 `note` 改成 `warning` 的原仓库 PR #2 被判 `verify_passed=false`、`status=FAIL`、退出 1，GitHub `mergeStateStatus=BLOCKED`，随后关闭未合并（旧 PR 记录不随公开库迁移）。当前公开库已为 `main` 配置并读取验证保护：必须 PR、`strict=true` 的必需检查为 `change-gate` + 四个 CI 矩阵 job、`enforce_admins=true`、禁 force push/删除、要求线性历史；main 的四矩阵 CI 见 [run 51807893182](https://github.com/a2872666297-collab/ai-audit/actions/runs/51807893182)。
- **SARIF 2.1.0 + 官方 composite GitHub Action**：新增 `auditkit sarif --slug ... [--cr-id ...] [--out FILE] [--fail-on error|warning|none]`，把确定性硬门禁/规则裁决导出为 12 条规则（`AIAUD001`–`AIAUD012`，error 用于硬拦截与 BLOCKED，note 仅作耗时/超大模块线索；仓库相对 POSIX URI、非法路径不伪造定位）；语义层意见不进入 SARIF、不影响退出码。仓库根 `action.yml` 串起 collect → verify（给了 command 时）→ adjudicate → sarif → 可选 upload-sarif → 按规则退出码拦截。示例与说明：`examples/github-action-pr-gate.yml`、`docs/SARIF与GitHubAction.md`；离线测试 `tests/test_sarif.py`。
- **公开基准自动运行**：新增 `.github/workflows/benchmark.yml`（release / 每月定时 / 手动触发）在 GitHub 官方 `ubuntu-latest` 实跑 `bench/real-world/` 12 个案例，报告写公开 Step Summary + 原始 JSON artifact；只声明确定性门禁层表现，不冒充 LLM 语义准确率或人工金标准。首次手动触发在 GitHub 官方 runner（Node v24.24.0 / Go 1.27.5 / Python 3.12.16）发现 Node 24 默认 reporter 变化导致独立 TAP ground truth 解析漏计（3 个 Node 案例被排除、strict 失败）；已给 3 条 Node 基准命令显式加 `--test-reporter=tap` 并加配置回归测试。修复后在当前公开库 main commit `3f9715f` 重新于 GitHub 官方 `ubuntu-latest` 实跑成功：[run 51810783532](https://github.com/a2872666297-collab/ai-audit/actions/runs/51810783532) —— 12/12、0 排除、好改动放行 6/6、坏改动抓出 6/6、与独立 ground truth 一致 12/12，公开 Step Summary 与原始 JSON artifact 可点验。`docs/外部评审与回应.md` 开头补注：前两轮评分均为项目方转述，未附第三方公开原对话链接，不能由公开社区交叉核验。
- **独立性分档披露**：`review` 新记录必填 `independence_level`（`self_same_context` 同上下文自审 / `same_model_independent_context` 同模型独立上下文 / `cross_model_external` 跨模型外部评审 / `human_external` 外部人类评审），`--list` 与校验输出可见；`self-review.json` 新增 `independence` 并如实标「同上下文自审、非独立复核」；历史记录缺字段只告警。本地档案 `R-004` 按事实补标 `same_model_independent_context`（同模型、独立子代理上下文，不是跨模型）。测试：`tests/test_independence_disclosure.py`。
- **提示注入确定性线索扫描（只告警不阻断）**：新增 `auditkit injection-scan --slug ... [--target DIR]`；`scan` 也自动写 `scan.json.injection_scan`。识别中英文覆盖指令、评分操纵、角色劫持、索取密钥、HTML 注释藏指令、零宽/双向控制字符，写 `injection-scan.json`（脱敏摘要、行号）；**绝不修改被审文本、绝不中止审计、不影响分数**——拒绝“命中高危就阻断审计”的 DoS 药方，硬拦截仍在动作层。测试：`tests/test_injection_scan.py`（含带注入文本项目继续 flags/acceptance/checklist 且目标只读）。
- **教学默认旁路**：`AGENTS.md` 改为默认只审计、不主动开课；只有用户只输入术语名或明确问术语/要求详讲才触发课后课堂。`templates/report.md` 第 16 节允许填「本次未触发教学（默认只审计；用户可点名术语再讲）」，保留 `## 16. 本次涉及的新术语及其解释` 标题兼容 `validate` 18 项检查；未触发不生成课程文件、不写 `teaching --entry`。测试：`tests/test_report_optional_teaching.py`。

## v1.11.0 — 2026-12-23

本轮吸收第二轮独立第三方评审（7.5/10）中经核实属实的问题，并按本项目自身判断补强改动门禁与公开真实基准（不盲目扩张功能、不引入易抖动的硬指标）：

- **Go 包级失败解析与格式串扰修复**：`FAIL\t<pkg>\t0.12s` 与 `FAIL\t<pkg> [build failed]` 归入独立的 `failed_packages`（区分普通包失败与编译/初始化失败，不污染测试用例 `failed_ids` 与用例 `fail_count`）；Jest/Vitest 的 `FAIL` 行只认空格分隔，不再把 Go 的包行误吞成 JS 测试文件 ID。沙盒把新增包级失败单独列入 `package_regressions` 字段与 `approve` 硬阻断并写入报告（不混入用例 `regressions` 虚增用例计数），同时落盘 `before/after_failed_packages`。
- **基线已有失败时的回归判定盲区修复**：① 旧逻辑只在「两边都没解析出失败 ID」时检查失败数上涨，现改为无条件检查 `after_fail_count > before_fail_count`；② `after` 沙盒命令超时或执行异常（`status` 非 `passed/failed`）时，`regression_free` 一律判 `False` 并给出 `<summary>` 原因，杜绝「基线本来就失败、改后跑崩了却报无回归」。
- **测试删改削弱硬门禁（防“改坏源码+删改测试”骗过沙盒）**：`collect` 静态识别「删除测试文件」与「净减少测试用例定义或断言」（等量改写断言、只新增测试不算削弱）；命中时默认硬拦截 `approve`。如确属合理移除过时测试，裁判须在 `finalize` 的 `assessment.test_changes_justification` 写明非空理由，理由会写入 JSON 与 Markdown 报告公开留痕。
- **非阻断性能提示与授权留痕**：`verify` 在 `after` 墙钟耗时超 `before` 2 倍且增量 >2s（基线 ≥1s）时给出 `verify_warnings` 提示——**仅作提示不作硬门禁**（避免共享 CI 负载抖动导致误拒）。沙盒 `command_approval` 与 MCP 后台任务均记录原始命令字符串的 `command_sha256`；后台 worker 启动前校验任务文件内 `command` 与入队摘要一致，不一致拒绝执行（`approved_by` 仍是声明式记录，不冒充密码学身份认证）。
- **公开真实基准扩展（`bench/real-world/`）**：在原有 3 个 Python 案例对基础上，新增非 Python 语言（纯 Go `spf13/pflag` 经 `go test`、零运行时依赖的 `nodejs/undici` 经 `node --test` 原生测试文件，无需 `npm install`）、「基线已含真实上游失败测试时区分新旧回归」好/坏样本对，以及「撤回源码修复并同时删改回归测试」的测试篡改坏样本（ground truth 在沙盒外通过还原被删测试到 `after` 树实跑失败来独立证明源码确实改坏）。

## v1.10.0 — 2026-12-23

本轮针对公开版自评暴露的两类问题做工程闭环优化：**自评短板**（本地无 Git 与备份堆叠、版本元数据/历史档案校验/自审分数滞后、规则文档贴近 30,000 上限、测试慢与两步审批繁琐）与**跨环境能力未充分验证**（非 Python 测试识别与非 git 基线局限、真实第三方 MCP 宿主挂载与长跑压测）。

- **Git 原生开发与版本一致性门禁**：本地工作副本完成 `git init` 并关联 GitHub `origin`，通过 `git reset --mixed origin/main` 无损对齐分支与索引（不覆盖任何工作区文件、保留全部远端提交历史），`.gitignore` 增补 `.workbuddy/`；发版改为本地全量测试 + `opensource` 只读演练 `blocking=0` + `validate` 通过后直接 `git commit` / `git push` / tag，不再「克隆远端→覆盖推送」与新增日期文件夹备份。修复 `pyproject.toml` 版本长期停留 `1.4.1` 的漂移问题，与 `core_base.VERSION` 统一升到 `1.10.0`（`SKILL.md` 同步），新增 `test_version_consistency_across_pyproject_runtime_and_skill` 防复发。
- **历史规则快照校验（历史档案不再因 rubric 升级误报）**：新增 `_archive_rubric`（`core_util.py`）与 `rubric/history/rubric-1.1.json`。当归档 `rubric_version` 与当前 rubric 跨版本不一致时，`score`/`validate` 只接受 `audits/<slug>/rubric.snapshot.json` 或 `rubric/history/rubric-<ver>.json` 中 **canonical hash 与 `scores.json` `instrument.rubric_hash` 完全一致**的规则快照来复算校验，原历史分数文件零改动；同一版本号永远用当前 rubric，篡改当前 rubric 或篡改快照照旧报错；`validate` 输出新增 `rubric_basis` 说明。历史归档（rubric 1.1）在本地实测 `valid=True`（0 errors）。
- **规则文档瘦身与结构外移**：将 `AGENTS.md` 原 §3.7 与 §13.1–§13.5 详细规程迁出到 `docs/专项规程.md`（S0–S5，原文逐行校验保留并同步 v1.10 口径），AGENTS 保留核心硬约束骨架与索引；精简 README 重复描述并更新 Git 原生发布说明。`instruction_chars` 从 **29,949 降到约 19,800**（medium 阈值 30,000），`complexity_cost.cues` 为空。
- **测试提速与隔离性根治**：定位到 32 核机器上 `pytest.ini` 的 `-n auto` 开 32 个 worker 并发冷启动 Python 子进程互相踩踏、叠加两处真实沙盒测试并发内跑全量 pytest 导致全量测试 55–88s 剧烈波动。改为 `-n 8 --dist loadgroup`；新增 `tests/_cli_runner.py`（进程内调用 `cli.main` 并完整快照恢复 `env`/`sys.path`/`sys.argv`/`cwd`），12 个测试文件共享该执行器（**测试与断言一项未减**，沙盒内仍跑全量 pytest + bench）；intake 沙盒 pytest 加 `-x`（首败即停）与 `--dist loadgroup`，真实沙盒 E2E 测试加 `xdist_group` 串行化。修复 `review_common` 位置参数 `maxsplit` 弃用警告。全量 `python -m pytest -q` 实测从 55–88s 降至 **约 44s（185 passed + 8 subtests，0 warning）**。同时修复 `test_intake.py` 测试夹具直接拷贝本仓实时自审档案导致单独抽取子集在审计中间态失败的脆弱性（统一使用构建时自校验 `validate` 的自包含合成档案）。
- **统一一步审批 `--approve <确认人>`**：新增 `_resolve_command_approval` 统一解析，`verify`、`probe`、`intake sandbox`、`review-change verify` 四个命令族全部支持 `--approve <确认人>`（等价于 `--approve-commands --approved-by`，未同意仍须先 `--print-commands`）。Skill 与文档改为：用户已明确同意跑测试时直接一步执行并在文字回复中展示命令与临时副本隔离说明，不再强制多一轮工具往返。
- **跨语言测试解析与稳健非 git 基线**：新增 `change_test_results.py`（JUnit XML 报告前后指纹对比 + pytest/unittest/Jest/Vitest/Node TAP/Go test/Maven Surefire/Gradle/Rust 文本失败用例解析）。沙盒基线统一 `before` 与 `after = before + 补丁`：git 用 `git archive`（或 `--baseline-ref`），非 git 支持 `--baseline-dir` 显式基线目录以及外部 `--diff` 自动识别当前目录处于改前还是改后（反向还原或正向识别，严禁拿改后工作区冒充基线）；外部 diff / `--baseline-dir` 开启受限 fuzz（仅上下文行最多 2 行偏差，删除行严格匹配，`fuzz_count` 与 `verify_warnings` 透明上报）。`_split_command` 保留 Windows 路径反斜杠，子进程命令经 `shutil.which` 解析 `.cmd`/`.exe`；MCP `start_change_verify` 同步支持 `baseline_dir`/`baseline_ref`。
- **并发安全加固（压测与审查中揪出的真实 bug）**：`write_json` 从截断覆盖改为「同目录临时文件 + `os.replace`」原子写；`registry.json` 更新加 `msvcrt`/`fcntl` 跨进程互斥锁并支持锁文件打开重试；同 slug 的 `precheck` / `collect` 共享产物加每 slug 锁（先释放 registry 锁再拿 slug 锁，不嵌套防死锁）。
- **真实第三方 MCP 宿主挂载与长跑压测**：经授权在 Claude Code（`claude mcp add -s user`）与 Codex（`codex mcp add`）官方配置中注册 `ai-audit`，**Claude Code 自带 MCP 客户端实测 `claude mcp get ai-audit` 返回 `Status: √ Connected`（User scope）**；Codex `mcp get --json` 验证 `enabled=true`（其 `get/list` 为配置查询不做握手，如实区分）；WorkBuddy `~/.workbuddy/mcp.json` 已合并（须用户在连接器页点「信任」，人工信任闸门未绕过）。新增可重复压测脚本 `tools/bridge_soak.py`：24 轮 4 类工作区间歇注入真 bug 长跑压测 **全部通过、0 错误**（96 precheck / 96 collect / 72 verify / 72 finalize / 36 并发 MCP stdio 会话 / 12 并发后台 job 全成功；46/46 干净改动正确通过、26/26 注入 bug 全部抓出、0 漏判 0 误判、残留沙盒 0）。
- **当前版本完整自审重评与独立复核**：基于上述新 E2/E3 证据（8 个测试簇实跑、Git 全历史 201 文本 blob 密钥扫描、ledger 复算对账、文档声明命令逐条执行、真实宿主与压测记录）逐项重评自审维度等级，并通过新冻结样本集 `evalset --files` + `evaluate --apply` 重做 B 类产出验收。新增本轮自查发现的 5 个缺陷/局限记录（并发竞态、版本/Git 漂移、多语言验证局限、测试夹具脆弱、依赖漏洞扫描未执行 P3 接受），前 4 个修复项由非作者独立子代理复核后通过 `auditkit review` 关单。重评后完整度 `complete`、`single_pass.passed=true`，真实算分与 `validate` 结果见本节下方更新与 `audits/ai-audit/scores.json`（历史归档原分数文件未改动）。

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
- 兼容说明：历史归档保留 rubric 1.1 原貌，不重验不追改；`bench` 12 夹具与独立校准复验通过。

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
