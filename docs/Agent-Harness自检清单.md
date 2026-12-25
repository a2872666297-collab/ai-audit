# Agent / Harness 只读自检清单

> 定位：ai-audit **不是 Agent runtime，也不是通用 Agent Harness**——它不运行、编排或托管 Agent，不采集 Agent 的 trace/span 轨迹。它是可被任意宿主 harness 通过 Skill / CLI / MCP / GitHub Action 调用的**审计与验证内核**；本清单里的两类检查全部是**只读静态线索**，不计分、不改变 `complete` 门槛、不进入 `required_deep_checks`。

## 怎么跑

```bash
python tools/auditkit.py deepchecks  --slug my-project --target /path/to/project   # audits/my-project/deepchecks.json
python tools/auditkit.py agentchecks --slug my-project --target /path/to/project   # audits/my-project/agentchecks.json
```

- `deepchecks.json` 的 `agent_practice`：12 类 Agent 工程实践线索（实现见 [`tools/auditlib/agent_practice.py`](../tools/auditlib/agent_practice.py)）。
- `agentchecks.json`：编码 Agent 护栏线索（实现见 [`tools/auditlib/agentguard_build.py`](../tools/auditlib/agentguard_build.py)）。
- **线索不是结论**：未命中不代表项目没有该实践（可能写在文档、外部系统或用了别的命名）；命中也不等于已正确实现。按 [`AGENTS.md`](../AGENTS.md) §3.7 / §7 取证并过五问后才写进结论。

## 一、Agent 工程实践 12 类线索（`agent_practice`）

| 线索 `id` | 自查问题（线索命中后要人工确认什么） |
|---|---|
| `tool_contract` | 工具是否有入参 schema、结构化结果与错误类型、超时、读写分离/权限边界？ |
| `bounded_loop` | 循环是否有写死的轮次/时长/token/成本上限、成功条件、失败停机与人工升级通道？ |
| `trajectory_eval` | 评测是否除最终结果外还检查工具选择、参数、顺序与交接（trajectory / tool_calls / span_id）？ |
| `eval_isolation` | 是否有未参与调优的留出集（held-out / golden set），并与固定回归基线分离？ |
| `memory_governance` | 记忆是否有过期/删除/修正与来源、置信度字段？ |
| `human_approval` | 不可逆或高消耗动作前是否有人工确认/审批卡口（dry-run / --approve / approved_by）？ |
| `deterministic_gate` | CI/脚本是否先跑廉价客观检查（lint / 类型 / 单测 / 密钥 / 依赖 / 评测）并能在失败时阻断？ |
| `architecture_fitness` | 架构与依赖边界是否做成可执行检查（import-linter / dependency-cruiser / ArchUnit 等）？ |
| `actionable_feedback` | 反馈是否给出修复建议或自动修复（pre-commit / lint-staged / --fix），让 Agent 能自纠？ |
| `harnessability` | 文档是否给出单条可复现的验证命令（pytest / npm test / make test / auditkit verify 等）？ |
| `multi_trial_eval` | 对非确定性输出是否重复多次 trial 并统计通过率/一致性？ |
| `grader_calibration` | grader 是否确定性优先；使用 LLM judge 时是否有人工标注校准或一致性证据？ |

每条线索的静态匹配模式与对应 rubric 检查项（`maps_to`）以 `agent_practice.py` 为准。

## 二、编码 Agent 护栏线索（`agentchecks`）

| 检查面 | 看什么（只读线索） |
|---|---|
| 指令文件 | `AGENTS.md` / `CLAUDE.md` / README 等指令文件体积（达到启发式复核阈值时提示检查重复/过期内容；体积本身不证明应当删除） |
| `.claude/settings*.json` | `permissions.allow` / `deny` 是否过宽（待确认）、JSON 是否合法 |
| hooks | 配置了哪些 hook 事件、引用的脚本是否存在（只做存在性检查，不执行） |
| CI 触发 | 是否有 PR 触发的 CI 工作流、是否有 CODEOWNERS |
| MCP 配置 | 启动器是否未固定版本（npx / uvx / pnpm dlx / URL / git）、是否疑似明文密钥（只留 `<hidden>`）、是否远程 server、JSON/JSONC 是否合法 |
| Skill 脚本引用 | `SKILL.md` / `skills/*.md` 引用的项目内脚本是否存在（静态引用检查，不执行，拒绝 `..` 越界） |

## 三、和宿主 harness 怎么配合

- **Skill**：宿主 Agent 按 [`AGENTS.md`](../AGENTS.md) 读规程、取证、写 `evidence.jsonl` / `scoring.json` / `report.md`；本仓库不替宿主做决策。
- **CI 门禁**：`change-gate` + `review-change` 在临时副本用真基线跑 before/after；`sarif` 可上传 GitHub Code Scanning（示例见 [`SARIF与GitHubAction.md`](SARIF与GitHubAction.md)）。
- **MCP**：`review_change_adjudicate` / `review_change_finalize` 等确定性工具；`review-change external-review` 只把外部结果当候选线索。
- **标准输出**：报告 / SARIF / JSON / JSONL 都可被上层 harness 消费。

## 边界（不做什么）

- 不运行、不编排、不托管 Agent，也不采集 trace/span；`trajectory_eval`、`span_id` 等只是**静态线索**，真正的轨迹断言要靠宿主 harness 或评测平台自己的运行数据。
- 这些线索不计分、不改 A/B/C、不改 `complete` 门槛；不能拿「未命中」当「项目没有该实践」的证据。
- 参考来源与边界记录在 [`知识源与巡检清单.md`](知识源与巡检清单.md)；厂商文章只作检索线索，不当标准。
