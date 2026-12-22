# ai-audit — AI 工程审计、优化与教学系统（V1–V4）

以“**规程 + 确定性工具 + 文件状态 + 宿主 AI 编程 Agent**”运行的低成本审计系统。不需要服务器、数据库、向量库或 Agent 框架；确定性检查、评分、评测汇总、验证编排与状态管理全部由 Python 标准库脚本完成。

- 设计依据：[`docs/架构设计报告.md`](docs/架构设计报告.md)
- 执行规程：[`AGENTS.md`](AGENTS.md)
- 使命与原则：[`PROJECT.md`](PROJECT.md)

## 目录

```text
ai-audit/
├── PROJECT.md / AGENTS.md / README.md / config.json
├── docs/架构设计报告.md
├── rubric/rubric.v1.json          # 10 维度权重、检查项、flags 触发、评级与预算默认值
├── rubric/acceptance.v1.json      # B 产出验收模板（内容/选品/数据/软件/通用）与抽样参数
├── templates/report.md            # 18 项审计报告骨架
├── tools/auditkit.py              # 薄 CLI 入口 + 兼容导出（命令行为不变）
├── tools/make_dist.py             # 干净分发打包（排除 __pycache__/*.pyc 等）
├── tools/make_open_source.py      # 开源发布独立入口（等价于 auditkit opensource）
├── .opensource.json               # 项目级预设：金科 / MIT / out / allow_hits（一条命令复现）
├── .github/workflows/ci.yml       # CI：pytest + opensource 只读演练自检（Python 3.12/3.14）
├── tools/auditlib/                # 模块化确定性实现（仅标准库，38 个子命令）
│   ├── core.py                    #   IO/哈希/路径安全/脱敏/敏感内容扫描
│   ├── audit.py                   #   扫描/画像/清单/依赖图/检查/抽样/基线/账本/增量
│   ├── agentguard.py              #   编码 Agent 护栏专项：只读线索（不计入 A/B/C）
│   ├── opensource.py              #   开源发布命令编排 + .opensource.json 预设 + 报告
│   ├── opensource_scan.py         #   开源发布只读扫描层：规则匹配/敏感命中/build_plan
│   ├── opensource_apply.py        #   开源发布落盘层：LICENSE/复制脱敏/git init/zip
│   ├── scoring.py                 #   算分/校验/自审/发现项/轮次/迭代/分层视图
│   ├── evaluation.py              #   冻结验收标准与固定样本评测
│   ├── verification.py            #   授权/计划/备份/安全回滚/范围检查/验证执行
│   ├── review.py                  #   v0.5 独立复核：review 记录、复核发现回流 findings、validate 关单门槛
│   ├── teaching.py                #   术语库/教学日志/经验库
│   ├── benchmark.py               #   质量基准/判断断言/人工校准
│   └── cli.py                     #   参数解析与子命令装配
├── learning/glossary.jsonl        # 术语种子库
├── learning/learning-log.md / lessons.jsonl   # 运行时生成：教学日志与跨项目经验库
├── bench/cases.v1.json           # I-1 审计质量基准：12 个验收场景夹具与 26 条判断断言
├── docs/竞品架构学习报告.md       # 九仓库对标与吸收路线（I-1～I-12）
├── tests/test_auditkit.py         # V1 单元/集成测试（34 项）
├── tests/test_v2_v4.py            # V2–V4 功能测试（12 项）
├── tests/test_improvements.py     # I-1～I-12 改进项测试（16 项）
├── tests/test_residual_fixes.py   # 残余问题/回滚授权/模块化/分发测试（12 项）
├── tests/test_agentchecks.py      # 编码 Agent 护栏专项测试
├── tests/test_opensource.py       # 开源发布测试（只读/脱敏/预设/junction/清理/截断，20 项）
└── audits/<slug>/                 # 运行时生成，按项目隔离（见下）
```

每个审计项目的状态目录 `audits/<slug>/`：

| 文件 | 阶段 | 说明 |
|---|---|---|
| `scan.json` / `profile.json` | V1 | 扫描结果、项目画像（类型、flags、风险、目标） |
| `graph.json` / `impact.json` / `baseline.json` / `diff.json` | V1/V4 | 依赖图、影响传播、哈希基线与变化 |
| `acceptance.json` | V2 | 冻结的验收标准表（模板 + 派生准则 + 自定义准则、修订历史与哈希） |
| `evalsets/<name>.json` / `evaluation.json` | V2 | 固定样本评测集、评测汇总与样本过期检测 |
| `checklist → scoring.json` / `evidence.jsonl` | V1 | 适用检查项、等级、扣分记录；证据条目 |
| `scores.json` / `report.md` | V1 | 计算得分与 18 项报告 |
| `rounds.jsonl` / `rounds/round-N.json` / `round-compare.json` | V2/V4 | 多轮评分快照、口径对比与长期趋势 |
| `authorization.json` / `plan.json` / `change-report.json` | V3 | 授权记录、任务计划、授权范围变更检查 |
| `backups/<tag>/` / `rollback-report.json` | V3 | 实施前备份与回滚报告 |
| `verification/` / `verification-report.json` | V3 | 验证步骤执行记录与修改前后对比 |
| `incremental-plan.json` | V4 | 增量审计：变更、下游影响、证据失效与复用计划 |
| `ledger.jsonl` | V1/V4 | 资源账本与汇总 |
| `reviews.jsonl` / `reviews/R-xxx.json` | v0.5 | 独立复核记录：评审人≠作者、复核发现回流 findings、pass 复核确认关单（`closed_by_review`） |
| `agentchecks.json` | v0.6 | 可选：编码 Agent 护栏专项的只读确定性线索（指令、allow/deny、hooks、CI）；不计入 A/B/C |

## 快速开始（PowerShell）

```powershell
cd <ai-audit 项目目录>

# 1. 扫描 + 规则识别画像（只读）
python tools/auditkit.py scan --target D:\path\to\project --slug my-project
python tools/auditkit.py flags --slug my-project

# 2. V2：冻结验收标准 → 固定样本评测集 → 生成检查清单
python tools/auditkit.py acceptance --slug my-project
python tools/auditkit.py evalset --slug my-project --name main --dir D:\path\to\project\outputs --count 5
python tools/auditkit.py deepchecks --slug my-project --target D:\\path\\to\\project   # v1.1：模块内聚/耦合、子项目、交付索引、兄弟交付物、文档命令
python tools/auditkit.py agentchecks --slug my-project --target D:\\path\\to\\project # v0.6 可选：仅当 scan.json.coding_agent_surface.applicable 为 true 时
python tools/auditkit.py checklist --slug my-project

# 3. 由宿主 AI Agent 按 AGENTS.md 取证并填写 evidence.jsonl / scoring.json / report.md
#    产出核验结果写好后汇总并写回评分准则：
python tools/auditkit.py evaluate --slug my-project --evalset main --results results.json --apply

# 4. 算分、校验、保存轮次与账本、更新基线
python tools/auditkit.py score --slug my-project
python tools/auditkit.py validate --slug my-project
python tools/auditkit.py round --slug my-project --save --note "首轮审计"
python tools/auditkit.py ledger --slug my-project --entry ledger-entry.json
python tools/auditkit.py baseline --slug my-project --target D:\path\to\project

# 5. V4：下次增量审计（只重验受影响项，可选将过期证据标为未检查）
python tools/auditkit.py incremental --slug my-project
python tools/auditkit.py incremental --slug my-project --invalidate
python tools/auditkit.py score --slug my-project
```

**V3 授权实施流程（仅在用户明确授权后）：**

```powershell
python tools/auditkit.py backup --slug my-project --tag before-implement
python tools/auditkit.py authorize --slug my-project --entry authorization.json
python tools/auditkit.py plan --slug my-project --entry plan.json
# ... 按计划修改被审计项目 ...
python tools/auditkit.py apply-check --slug my-project        # 变更必须全部在授权范围内
python tools/auditkit.py verify --slug my-project --steps steps.json --print-commands
# 用户明确确认展示的确切命令后，再加 --approve-commands --approved-by：
python tools/auditkit.py verify --slug my-project --steps steps.json --label before --approve-commands --approved-by "你的名字"
# ... 实施修复 ...
python tools/auditkit.py verify --slug my-project --steps steps.json --label after --approve-commands --approved-by "你的名字"
# 失败/越界时先演练；有有效 authorization.json 时只回滚其 allowed_paths 范围内文件
python tools/auditkit.py rollback --slug my-project --tag before-implement
python tools/auditkit.py rollback --slug my-project --tag before-implement --confirm
# 无有效授权默认拒绝破坏性回滚；确需恢复整个快照必须显式授权：
python tools/auditkit.py rollback --slug my-project --tag before-implement --confirm --authorize-full-restore --authorized-by "你的名字"
```

**V4 教学、经验复用与成本趋势：**

```powershell
python tools/auditkit.py teaching --slug my-project --entry teaching-entry.json
python tools/auditkit.py teaching --slug my-project --status
python tools/auditkit.py library --add --entry lesson.json
python tools/auditkit.py library --match --slug my-project
python tools/auditkit.py round --slug my-project --compare 1 2
python tools/auditkit.py round --slug my-project --trend
python tools/auditkit.py consistency --files run1.json run2.json run3.json
python tools/auditkit.py ledger --slug my-project --summary
```

## auditkit 子命令

**V1：审计基础**

| 命令 | 作用 |
|---|---|
| `scan --target DIR --slug SLUG` | 文件清单、哈希、依赖清单、入口/测试/文档/产出目录/疑似密钥文件名；写 `scan.json` |
| `hash --target DIR` | 只输出目录聚合摘要（验证 AUDIT 只读） |
| `flags --slug SLUG` | 规则识别主类型、flags、风险等级、建议 B 模板；写 `profile.json` |
| `checklist --slug SLUG [--force]` | 按 flags（及已冻结 acceptance.json）生成 `scoring.json` 骨架 |
| `graph --slug SLUG --target DIR` | 本地 import 依赖图 `graph.json` |
| `impact --slug SLUG --changed a.py,b.py` | 受影响文件与测试（上游变化 → 下游失效） |
| `checks --target DIR` | JSON 合法性、疑似密钥模式（脱敏输出）、测试文件计数；**I-11** 额外输出过度工程化确定性候选（未用依赖/超 400 行模块/重复函数体 AST），仅作五问检验线索、不直接扣分 |
| `deepchecks --slug SLUG [--target DIR]` | **v1.1 一次审完深水区检查**：写出 deepchecks.json——上帝文件/超大模块/高扇出/高扇入、子项目清单、交付索引与游离产出、同目录兄弟交付物（md/html）分组、文档里声明的验真/自检命令；`score` 缺它会判 incomplete |
| `agentchecks --slug SLUG [--target DIR]` | **v0.6 编码 Agent 护栏专项（可选，不计分）**：只读探测常见编码 Agent 指示/配置面，写 `agentchecks.json`：指令文件字符/行数（≥16000 字符只给启发式复核线索）、项目内 `.claude/settings*.json` 的 allow/deny 摘要与宽泛 `Bash(...)` allow 线索、hooks 引用的项目脚本是否存在、GitHub workflow 的 PR 触发文本线索、CODEOWNERS 清单。只输出 `cues`（待确认线索）与 `not_checked`，不修改项目、不执行代码/钩子、不联网；不改变 A/B/C、complete 或轮次口径 |
| `calc --expr "29.9 - 10 - 3.5"` | 安全算术复算 |
| `sample --dir DIR [--count 5] [--seed 42] [--ext .md]` | 固定规则抽样（最新 + 最早 + 种子随机） |
| `redact --text "..."` / `redact --file f [--in-place]` | 密钥模式脱敏为 [REDACTED] |
| `score --slug SLUG` | 计算 A/B/C/S、覆盖率、置信度、未检查数量、短板/背离警示、**完整度门禁（complete/incomplete）**、**原始/有效等级与开放 P0 封顶**；C 分审查与扣分证据须通过 `supports` 绑定 `overengineering`/`underengineering` 且为 E1+ 已确认非文档证据；同时生成 `self-review.json`；写 `scores.json` |
| `validate --slug SLUG` | 校验：必须存在冻结的 acceptance.json 与 self-review.json；scoring 与 rubric 的维度/检查项/权重/版本严格一致、与冻结验收的准则/权重/哈希严格一致；C 审查记录完整、证据真实绑定适配性结论、扣分有证据/五问/反驳；findings 的结构/反驳/规则来源；scores 的完整度/结论/等级复算一致；证据等级封顶与引用、报告 18 项、三分数并列、数值一致、无密钥泄漏 |
| `baseline --slug SLUG --target DIR` | 保存哈希基线 |
| `diff --slug SLUG --target DIR` | 对比基线列出 added/modified/removed |
| `ledger --slug SLUG --entry FILE` / `--summary` | 追加资源账本（measured/estimated/unknown）或查看汇总（Token/已确认问题、精度分布） |
| `glossary list|get --term X|search --query X|add --entry FILE` | 术语库查询与校验新增（标准地位必须有来源） |

**V2：业务成果验收与类型适配**

| 命令 | 作用 |
|---|---|
| `acceptance --slug SLUG [--template T-xxx] [--criteria FILE] [--force --note "原因"]` | 冻结验收标准表：模板准则 + flags 派生准则 + 明示自定义准则，权重归一为 100，记录修订历史与哈希；重复冻结必须说明原因 |
| `evalset --slug SLUG --name NAME --dir DIR [--count 5] [--seed 42] [--ext ...] [--force]` | 创建固定样本评测集（记录哈希），供后续多轮复用 |
| `evaluate --slug SLUG --evalset NAME --results FILE [--apply]` | 校验样本未被改动（哈希变化 → 过期并排除）；按 verdict（pass/partial/fail/unknown）汇总每准则等级：**全部冻结样本均为 pass 才给 L3**；否则均值 ≥0.5 → L2，均值 <0.5 → L0；未提供结论的新鲜样本记为 unknown；同一（样本，准则）重复结果报错；`--apply` 写回 scoring.json |
| `round --slug SLUG --save --note TEXT / --list / --compare N1 N2 / --trend` | 保存每轮评分快照（含 rubric_hash、acceptance_hash、plan_hash、结论/等级）；对比两轮并判断口径是否可比（rubric 版本/哈希、模板、预设、验收哈希）；输出长期趋势 |
| `consistency --files A.json B.json ... [--max-score-range 10] [--max-level-drift 1]` | 多份独立评分的一致性检查：分数极差与逐项等级漂移，超出阈值退出码 1 |

**V3：授权实施与自动验证**

| 命令 | 作用 |
|---|---|
| `authorize --slug SLUG --entry FILE` | 记录授权：scope、allowed_paths（项目内相对路径/目录/通配）、acceptance、authorized_by、可选 expires_at/rollback_point；旧授权归档 |
| `plan --slug SLUG --entry FILE` | 保存优化任务计划（P0–P3、files、verification、acceptance、rollback）；校验任务文件不超出授权范围 |
| `backup --slug SLUG --tag TAG [--force] [--include-sensitive]` | 实施前备份目标目录到 `audits/<slug>/backups/<tag>/` 并记录清单哈希；**默认按文件名排除 `.env`/私钥/凭据，且扫描文件内容中的密钥模式**：`config.json`、`settings.py` 等普通文件若含密钥，只保存脱敏副本并记入 `redacted_files`/`excluded_sensitive`，不保存原文；仅显式 `--include-sensitive` 才复制原始内容 |
| `apply-check --slug SLUG` | 要求存在未过期授权与 baseline；计算相对基线的全部增删改，越界列出 violations 并以退出码 1 失败 |
| `verify --slug SLUG --steps FILE [--label before|after|自定义] [--cwd DIR] [--timeout 120] [--compare FILE] [--print-commands] [--approve-commands --approved-by NAME] [--model-channel TEXT] [--accept-instrument-change]` | 执行声明式步骤（cmd 为参数数组，不经 shell）；**运行前必须先用 `--print-commands` 展示确切命令，经用户明确同意后加 `--approve-commands --approved-by` 才执行**；记录命令确认人、模型通道、仪器哈希（rubric_hash、acceptance_hash、**steps_hash 验证脚本哈希**、plan_hash）；对比前若 rubric/验收/验证脚本/计划任一哈希变化则拒绝，除非显式 `--accept-instrument-change` 并记录变化（替换验证命令后不会继续给出 verified=true）；`when_changed` 选择性回归；输出 regression / fixed / verified / exit_ok；**未通过或存在回归时退出码为 1** |
| `rollback --slug SLUG --tag TAG [--confirm] [--allow-target-mismatch] [--authorize-full-restore --authorized-by NAME]` | 默认演练；`--confirm` 才执行。**恢复被改/被删的旧文件与删除新增文件都逐路径校验有效 `authorization.json` 的 `allowed_paths`**（授权须含 scope/acceptance/authorized_by/allowed_paths 且未过期）；范围外恢复/删除不执行，写入独立 `rollback-scope-report.json` 并列在 `restore_blocked_out_of_scope` / `kept_outside_scope`。**没有有效授权时默认拒绝破坏性回滚**（退出码 2）；确需恢复整个快照必须显式加 `--authorize-full-restore --authorized-by NAME`。回滚前校验标签与清单全部相对路径（拒绝 `..`、绝对路径、盘符/冒号、反斜杠、空段、父子冲突、符号链接与解析后越界），严格核对原始目标路径（迁移恢复须 `--allow-target-mismatch`）；恢复前逐文件校验 sha256；被排除或含密钥文件不自动删除/覆盖，脱敏副本列入 `redacted_sensitive_files` |

**对标吸收改进命令（I-1～I-12，v0.3）**

| 命令 | 作用 |
|---|---|
| `findings --slug SLUG --entry FILE` | 校验并保存结构化发现：priority/status/evidence；P0/P1 必须提供 `rules`（检查项 ID，解析到 rubric 来源）与 `refutation` 反驳记录；anti_patterns 单列、不进入数值评分 |
| `iterate --slug SLUG [--target 90] [--max-rounds 5] [--stability 2] [--override --by NAME --reason TEXT]` | 有界迭代终止规则（读取 `rounds.jsonl` 与最近 `verification-report.json`）：**REGRESSION 最高优先级**——最近验证存在回归时即使分数达标且稳定也停止并建议回滚（回归优先于持续失败）；验证持续失败时不得判定 SUCCESS；其余依次为 SUCCESS（≥目标且无开放 P0、连续稳定且验证通过）、ROLLBACK（连续 2 轮下降）、STABILITY（连续 3 次变化 ≤ ±2）、MAX_ROUNDS（默认 5 轮）；用户 `--override --by NAME --reason TEXT` 才可继续并留痕 |
| `report-views --slug SLUG` | 由同一份数据生成 `views/executive-summary.md`（业务负责人一页纸）与 `views/tech-lead.md`（技术负责人视图） |
| `bench --list` / `bench --build DIR` / `bench --run DIR [--only ids] [--state-home DIR] [--report FILE] [--calibration FILE] [--require-calibrated]` / `bench --calibration-template FILE` | I-1 审计质量基准：12 个合成验收场景夹具；确定性断言自动评估；26 条判断类断言需对应 `audits/<slug>/` 产物，缺失记 pending。`--calibration-template` 生成人工校准表；`--calibration` 仅接受真实复核人（reviewer/reviewed_at/note）对已有产物断言的裁定，区分观测通过率、人工校准通过率与一致率；`--require-calibrated` 未全部评测并人工校准时退出码 1 |

**v0.5 独立复核**

| 命令 | 作用 |
|---|---|
| `review --slug SLUG --entry FILE` / `review --slug SLUG --list` | 记录独立复核（评审人≠作者、必须写明独立只读上下文 `reviewer_context`、`scope`、`evidence`、`notes`；`verdict` 只有 `pass`/`reject`，复评用 `stage=re-review` + `re_review_of` 指向被打回的初评）。**复核发现回流**：`findings_found` 里的新 finding 对象自动入库（编号可省），重开既有 fixed/closed 发现给 finding ID 字符串，自动写 `found_by_review`/`reopen_history`；`reject` 必须列复核发现。**关单**：`pass` 复核的 `verified_findings` 把 finding 置为 `fixed` 并写 `closed_by_review`/`verified_by`/`verified_at`。`validate` 强制检查关单记录与回流，缺独立复核的 fixed/closed 直接失败 |

**V4：持续教学与增量智能审计**

| 命令 | 作用 |
|---|---|
| `teaching --slug SLUG --entry FILE` / `teaching [--slug SLUG] --status` | 记录每次审计遇到的术语、解释深度与薄弱项，自动重建 `learning-log.md`；状态给出出现次数、薄弱标记与建议深度（薄弱或首次 → deep，反复遇到且非薄弱 → brief） |
| `library --add --entry FILE / --list / --get ID / --match --slug SLUG` | 跨项目经验库：按 flags/项目类型匹配积累的经验条目；含密钥或凭据的条目被拒绝写入 |
| `incremental --slug SLUG [--target DIR] [--invalidate]` | 基于基线、依赖图与证据定位符计算变更、下游受影响文件/测试、过期证据与复用项；`--invalidate` 将受影响检查项/准则安全回退为 not_checked（不是 0 分），重算后覆盖率如实下降 |

**v1.4 开源发布**

| 命令 | 作用 |
|---|---|
| `opensource --target DIR [--out DIR] [--apply]` | GitHub 可推送的开源副本：**默认只读演练**，`--apply` 才写全新的 staging 目录；排除缓存/敏感文件名、复用 `SECRET_RULES` 扫内容与本地路径、`--redact-secrets` / `--redact-local-paths` / `--allow-hit PATH::RULE` 处理命中、`--license {mit,bsd-3-clause}` 补 LICENSE、`--git-init` 新建单提交仓库、`--zip FILE` 另打 zip。详见下文「GitHub 开源发布」 |

通用参数 `--home <dir>` 可覆盖本仓库根目录。

## 关键数据格式

**scoring.json**：`project / dimensions / output / proportionality`。检查项与准则 `state` 为 `scored / not_checked / not_applicable`，`not_checked` 不计分并进入未验证清单。OE 扣分：light 1–4 / medium 5–9 / heavy 10–15（合计上限 60）；UG：light 1–3 / medium 4–6 / heavy 7–10（上限 30）；`confidence: low` 不计分。

**C 分审查记录（缺省不得分）**：

```json
"proportionality": {
  "review": {"overengineering_checked": true, "underengineering_checked": true,
             "five_questions_completed": true, "evidence": ["E-201"], "scope": "核心模块与依赖清单"},
  "oe": [{"id": "OE-1", "severity": "medium", "deduction": 6, "confidence": "high",
          "evidence": ["E-202"],
          "five_questions": {"problem": "…", "usage": "…", "impact_if_removed": "…", "simpler_alternative": "…", "cost": "…"}}],
  "ug": []
}
```

`review` 三个布尔必须均为 `true` 且有**能证明结论的证据**，否则 C 为“未评估 / 低置信度”、综合分不生成。C 引用证据必须：存在于 `evidence.jsonl`；`tier >= 1`；`status` 为 `confirmed_present` 或 `confirmed_absent`；`confidence` 不为 `low`；`kind` 不是 `doc/claim/opinion/self_report`；`claim/kind/locator/excerpt` 非空；并通过 `supports` 声明支持的适配性结论方向：`review.evidence` 必须同时覆盖 `overengineering` 与 `underengineering`，OE 扣分证据须含 `overengineering`，UG 扣分证据须含 `underengineering`。每条计入扣分的条目还必须带 `evidence`、`five_questions`（5 个固定键或 5 条非空回答）与 `refutation`（`attempts` 非空、`conclusion` 必须为 `maintain`），否则 `score` 直接报错；低可信度扣分不计入并降为 medium 置信度。

**结论完整度与等级封顶（v0.3）**：`completeness.status` 仅在 A/B/C 均已评估、无未检查项、A/B 覆盖率与 B 样本覆盖率 ≥95% 时为 `complete`，否则 `incomplete`（verdict 不得为 pass）。综合分按 90/75/60/40 映射等级 A/B/C/D/F；存在开放 P0 发现时有效等级封顶不超过 C，同时保留原始等级（`raw_grade` / `effective_grade` / `caps`）。

**findings.json 结构**：

```json
{
  "findings": [{"id": "F-001", "title": "…", "priority": "P0", "status": "open",
                "description": "…", "evidence": ["E-001"], "rules": ["arch-boundaries"],
                "business_impact": "…", "recommendation": "…",
                "refutation": {"attempts": ["重读调用链未发现保护逻辑"], "conclusion": "maintain", "note": "…"}}],
  "anti_patterns": [{"id": "AP-01", "code": "AP-01", "title": "…", "evidence": ["E-002"], "status": "open"}]
}
```

P0/P1 发现缺少 `refutation`、`rules` 或所引用检查项无来源时 `findings` 命令直接拒绝；反驳结论为 `downgrade` 时优先级必须降为 P2/P3，`withdraw` 时状态不能为 `open`。

**evidence.jsonl**：

```json
{"id":"E-001","claim":"存在测试并已执行且确认缓存未被调用","kind":"test_run","locator":"tests/test_app.py:1","excerpt":"Ran 3 tests ... OK","tier":2,"status":"confirmed_present","confidence":"high","supports":["overengineering","underengineering"],"collector":"tool:unittest","created_at":"2026-12-18T10:00:00+08:00"}
```

`tier`：0=文档声明，1=静态实现，2=可重复检查/测试结果，3=真实运行/产出验收，4=持续生产与业务效果。`supports` 仅 C 分审查/扣分引用证据必须填写（可含 `overengineering` / `underengineering`），用于把证据与适配性结论显式绑定；语义真伪仍由宿主 Agent 的取证、五问与反驳记录承担。

**评测结果 results.json**：

```json
{"results":[{"sample":"report1.txt","criterion":"functional_correctness","verdict":"pass","evidence":["E-301"],"note":""}]}
```

**验证步骤 steps.json**：

```json
{"steps":[{"name":"unit","kind":"test","cmd":["python","-m","unittest","discover","-s","tests"]},
          {"name":"replay","kind":"replay","cmd":["python","checks/replay.py"]},
          {"name":"regression","kind":"regression","cmd":["python","-m","pytest","-q","tests/test_key.py"],"when_changed":["src/rule.py"]}]}
```

**备份与回滚安全（v0.4）**：

- `backup` 默认不复制敏感文件名，并扫描普通文本/代码/配置内容中的密钥模式；`config.json`、`settings.py` 等含密钥文件只保存脱敏副本（`[REDACTED]`，清单 `redacted_files`），不进入可回滚的 `files`，也不参与自动回滚，避免占位符覆盖真实密钥。
- `rollback` 默认演练；校验标签与清单中的每条相对路径，拒绝路径穿越、绝对路径、盘符/冒号、反斜杠、空段、父子冲突、符号链接与解析后越界；校验失败退出码 2，不做任何写入。含密钥的新增文件同样会保留在 `kept_sensitive_excluded`，不会自动删除。
- **回滚授权范围（v0.4 安全补丁）**：恢复修改/删除的旧文件与删除新增文件都必须通过有效 `authorization.json` 的 `allowed_paths` 检查；授权缺失、格式不合法、缺少必要字段或已过期时，`--confirm` 直接拒绝破坏性回滚。授权范围内操作正常执行，范围外修改/删除原样保留并写入独立报告 `rollback-scope-report.json`（`restore_out_of_scope`、`delete_out_of_scope`、`within_scope`）。如确需恢复整个备份快照（包括范围外变更），必须显式加 `--authorize-full-restore --authorized-by "确认人"`，该确认会记录在回滚报告与范围报告中，不能隐式全量覆盖用户后续修改。

**基准人工校准（v0.4）**：

```powershell
python tools/auditkit.py bench --calibration-template calibration.json
# 宿主 Agent 完成真实审计并产出 audits/<slug>/ 后，由真实复核人填写 reviewer/reviewed_at 与每条断言 adjudication/note
python tools/auditkit.py bench --run bench_work --calibration calibration.json --report bench-report.json
python tools/auditkit.py bench --run bench_work --calibration calibration.json --require-calibrated
```

报告区分：`pass_rate`（已观测断言的通过率）、`calibrated_pass_rate`（人工裁定通过率）、`calibration_agreement`（人工与观测一致率）和 `calibration_complete`。缺失产物时断言只能保持 `pending`，工具拒绝为它填写人工 pass/fail；当前仓库没有真实人工校准数据，26 条判断断言仍为 `pending`，不得把确定性断言通过率冒充审计准确率。

**正式分发打包**：

```powershell
python tools/make_dist.py --out dist/ai-audit.zip
```

打包脚本只收集源码/文档/测试，自动排除 `__pycache__/`、`*.pyc`、`*.pyo`、`audits/`、`.bench-home/`、`dist/` 等缓存与运行态目录，并在压缩后再次校验包内不含缓存/字节码条目；根目录 `.gitignore` 同步忽略这些内容。

## GitHub 开源发布（opensource）

`auditkit opensource` 把一个本地项目清洗成一个可以推到 GitHub 的开源副本。**默认只读演练，不写任何文件**；确认后加 `--apply` 才在新的 staging 目录生成。源项目全程不改，源 `.git` 历史不导入。

**一条命令复现（项目预设 `.opensource.json`）**

仓库根目录放 `.opensource.json` 后，在项目根执行（`--target` 默认就是当前目录）：

```powershell
python tools/auditkit.py opensource             # 只读演练

python tools/auditkit.py opensource --apply     # 按预设：清洗 → staging → LICENSE → git 单提交 → zip → 报告 → 复扫
```

ai-audit 自己的预设已经包含 `license=mit`、`license_holder=金科`、`out`/`zip`/`report` 路径、`git_init=true`，以及为测试假密钥夹具显式放行的 7 条 `allow_hits`。命令行显式参数优先于预设；但预设的 `zip`/`report` 仍按原配置给出，若要换到 target 之外的 `--out`，请同时覆盖 `--zip`/`--report`，或加 `--no-preset` 全部用命令行。预设里的相对路径以 `--target` 目录为根。

通用参数写法（不带预设时）：

```powershell
# 1) 演练（只读）：看将发布/排除/疑似敏感命中，不写文件
python tools/auditkit.py opensource --target . --out dist/ai-audit-oss --license mit

# 2) 确认后写入 staging；--license 在缺少 LICENSE 时生成 MIT；--git-init 新建只有一个初始提交的 git 仓库
python tools/auditkit.py opensource --target . --out dist/ai-audit-oss --apply --license mit --license-holder "金科" --git-init

# 3) 推到你自己的仓库（不会自动 push；换成你的 URL）
git -C dist/ai-audit-oss remote add origin <your-repo-url>
git -C dist/ai-audit-oss push -u origin main

# 等价独立入口
python tools/make_open_source.py --target . --out dist/ai-audit-oss --apply
```

**分层**：`opensource_scan.py`（纯只读：规则/敏感扫描/`build_plan`）← `opensource_apply.py`（落盘：LICENSE 模板/复制脱敏/git init/zip）← `opensource.py`（命令编排、预设、报告）。三层都只依赖 `core` 与标准库，单向依赖、互不回调。`.opensource.json` 字段：`license`、`license_holder`、`license_year`、`out`、`zip`、`report`、`git_init`、`git_name`、`git_email`、`branch`、`commit_message`、`exclude`、`allow_hits`、`redact_secrets`、`redact_local_paths`、`max_file_mb`、`use_gitignore`。

它做什么：

- **排除**：`.git` 等 VCS 元数据、`__pycache__`/`node_modules`/`dist` 等缓存与构建目录、根目录 `.gitignore` 的规则（支持 `!` 取反）、`--exclude` 追加的规则。**符号链接与 Windows 目录联接（junction）直接排除**，不跟随到 target 之外。
- **敏感文件名**：`.env*`、私钥、凭据文件等**只看文件名直接排除，不读内容**（排除原因 `sensitive_name`）。
- **内容扫描**：其余文本复用 `core.SECRET_RULES`（私钥块、AWS/OpenAI/GitHub/Slack/Google key、Bearer、password 赋值等），报告预览已打码；还扫 `C:\Users\<name>`、`/Users/<name>`、`/home/<name>` 一类本地绝对路径。单文件命中超过 2000 条会追加不可放行的 `scan_limit_exceeded`（必须排除或处理该文件，不能靠截断蒙混）。
- **阻断**：有 `blocking` 命中时 `--apply` 不生成 staging、退出码 1。处理方式三选一：`--redact-secrets`（副本中替换为 `[REDACTED]`）、`--redact-local-paths`（替换为 `<USER_HOME>`）、或确认是测试假密钥后 `--allow-hit 精确相对路径::规则名` 显式放行（必须带 `::RULE`，不支持裸路径或通配符；报告标 `allowed`）。
- **开源底座**：缺少 LICENSE 时按 `--license mit|bsd-3-clause` 生成；缺少 `.gitignore` 时写通用模板；`--git-init` 用全新仓库做一个初始提交（**从不导入源历史**）；`--zip FILE` 另打 zip（不含 `.git`）；`--report FILE` 把完整 JSON 报告写盘（**仅 `--apply` 时写**；只读演练不写任何文件，连 `--report` 也不写）。
- **写入安全**：`--report`/`--zip` 不能覆盖已存在文件，也不能写进源目录（除非与 `--out` 同处其上级输出目录，如 `dist/`）；`.opensource.json` 中的路径必须相对且不能越出 target，字段类型/枚举先校验再写。**先写 staging → 复扫 → 只有 `post_scan.summary.blocking == 0` 才 git init/commit 与 zip；失败则清掉 staging/zip，不留提交。**

限制：密钥/个人信息检测是正则启发式，不能保证覆盖所有形式（编码后的密钥、自定义格式、图片里的信息等）；不会读取 `.env`/私钥文件内容；也不会清理源 `.git` 历史（直接新建历史）。**推送前仍要人工复核 JSON 报告里的 `findings` 与 `excluded`。**

## 运行测试

```powershell
python -m unittest discover -s tests -v
```

当前：**`python -m pytest -q` 全部通过**（含 V1/V2–V4、改进项、残余修复、独立复核与编码 Agent 护栏专项回归）。

## 当前状态与边界

- **V1**：审计与评分（扫描、画像、证据、评分、校验、基线、术语、账本）——已实现。
- **V2**：动态验收标准冻结、固定样本评测与样本过期检测、多轮对比与口径提示、评分一致性检查——已实现。
- **V3**：授权记录、计划校验、备份/回滚、授权范围变更守卫、声明式验证编排与修改前后对比——已实现。
- **V4**：教学日志与薄弱项、个性化解释深度建议、跨项目经验库、证据失效与增量复用计划、趋势与资源汇总——已实现。
- 需要宿主 AI Agent 执行的部分：理解业务目标、语义归类确认、读取片段做定性评价、撰写报告与术语解释、在授权后实施最小修改。它们由根目录 `AGENTS.md` 约束。
- **可信度与安全加固（v0.2，已实现并有回归测试）**：① C 分增加独立审查覆盖门槛，未完成审查为“未评估/低置信度”；② B 的 L3 要求完整覆盖全部冻结样本，未查/unknown/过期样本最高 L2；③ validate 强制比对 rubric 与冻结验收的检查项、准则、权重、版本与哈希，并校验 C 审查记录及扣分证据/五问；④ verify 未通过或存在回归时退出码为 1 并输出 `exit_ok=false`；⑤ 备份默认排除敏感文件，回滚严格核对原始目标路径并校验备份文件哈希、不误删敏感文件。
- **残余问题修复与模块化（v0.4，已实现并有回归测试）**：① 回滚校验标签与清单全部相对路径，拒绝穿越/绝对路径/盘符/反斜杠/空段/父子冲突/符号链接/解析越界；② 备份增加内容密钥扫描，`config.json`/`settings.py` 内含密钥时默认只保存脱敏副本并排除回滚；③ C 分证据强制 E1+、已确认、非低可信、非文档声明，并通过 `supports` 覆盖 `overengineering`/`underengineering` 结论；④ `bench` 新增人工校准模板、校准汇总、一致率与 `--require-calibrated`，拒绝为无产物断言编造校准；⑤ 实现按职责拆分为 `tools/auditlib/` 八个模块，`tools/auditkit.py` 保留兼容薄入口；⑥ 回滚恢复旧文件与删除新增文件统一受有效授权 `allowed_paths` 约束，无有效授权默认拒绝破坏性回滚，越权操作只生成独立报告不执行，整快照恢复需显式 `--authorize-full-restore --authorized-by`；⑦ 提供 `tools/make_dist.py` 与 `.gitignore`，正式分发自动排除 `__pycache__`/`*.pyc` 与运行态目录。**未完成事实**：26 条判断类基准尚无真实审计产物与具名人工校准，准确率仍未证明，继续如实记为 pending。
- **对标吸收改进（v0.3，I-1～I-12 全部实现）**：① 12 场景审计质量基准夹具库与 `bench` 评估；② 完整度门禁（complete/incomplete）；③ 开放 P0 封顶有效等级 C + 结构化 `findings`；④ P0/P1 发现与 OE/UG 扣分强制反驳记录；⑤ 有界迭代终止规则 `iterate`（读取 verify 回归/失败结果，回归优先于持续失败）；⑥ 仪器哈希防篡改链（rubric/验收/验证脚本 steps_hash/计划/基线/评分写入 scores/round/verify，verify 对比前校验，替换命令或改计划须 `--accept-instrument-change`）；⑦ 规则来源字段与 P0/P1 来源引用、置信度附未检查数量；⑧ 自动生成的轻量自审表 `self-review.json`；⑨ Agent 专项新增上下文预算/工具失败恢复/崩溃恢复检查项、反模式单列、支持 transcript 轨迹作为证据 kind；⑩ 业务负责人/技术负责人分层视图；⑪ `checks` 过度工程化确定性候选；⑫ `verify` 命令确认（--print-commands → --approve-commands --approved-by）与报告模型通道/数据外发边界字段。
- **编码 Agent 护栏专项（v0.6，可选，不计入 A/B/C）**：`scan.json.coding_agent_surface` 只报常见 `.claude`/CLAUDE.md/AGENTS.md/技能/钩子文件是否存在；存在时宿主审计员按 `AGENTS.md` §3.7 运行 `agentchecks`，把 `cues` 当线索逐条确认（不直接作为 finding 或扣分）。只吸收“硬约束落到确定性执行点、验证能阻断、门禁受保护、独立复核换上下文”的通用原则；厂商产品专属设置与具体阈值不当行业标准。主 `rubric.v1.json` 未改，既有审计的 A/B/C、仪器哈希与轮次口径不受影响。
- **开源发布（v1.4，已实现并有回归测试）**：`auditkit opensource` / `tools/make_open_source.py` 把本地项目清洗成可推 GitHub 的干净副本：只读演练 → `--apply` 写全新 staging；排除缓存与敏感文件名（不读其内容）、内容级密钥/本地路径扫描（打码预览）、`--redact-secrets` / `--redact-local-paths` / `--allow-hit`、LICENSE 生成、`.gitignore` 补齐、`--git-init` 新仓库单提交（不导入源历史）与 `--zip`。正则扫描是启发式，不是安全审计的替代品。
- 明确不包含：Web 控制台、数据库、消息队列、向量库、多 Agent 编排、付费 API 调用、联网核验（默认关闭）。
