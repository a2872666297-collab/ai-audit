# SARIF 2.1.0 与 GitHub Action：把确定性改动门禁接进 CI

## 边界先说清

`review-change` 有两层结论，永远不混在一起：

- **确定性层**：越界路径、超出 `allowed_paths`、新增行密钥、删改测试、沙盒回归、
  包/构建回归、补丁失败、架构硬冲击（新增上帝文件 / 循环依赖）。这一层只由脚本按规则算，
  导出为 **SARIF `level: error`**，并决定退出码。
- **语义层**：宿主 AI 对需求合理性、更简替代方案的评审意见（`review-change finalize`）。
  它永远不进入这里的阻断退出码，只作人工/PR 评论参考。SARIF 里也不包含语义层意见。

## 一条命令：纯规则裁决

```bash
# 1) 采集改动（示例：与某 git 基线比较）
python tools/auditkit.py review-change collect --target . --slug my-pr --base origin/main --goal "修复导出"
#   记下返回的 cr_id

# 2) 在隔离 before/after 副本跑测试（需要用户对确切命令的确认；CI 中 workflow 文件即授权）
python tools/auditkit.py review-change verify --cr-id cr-... --command "python -m pytest -q" --approve <确认人>

# 3) 纯规则裁决：不接收调用方 verdict
python tools/auditkit.py review-change adjudicate --cr-id cr-...
# 退出码：0=PASS（可合） 1=FAIL（硬门禁失败） 2=BLOCKED（未验证/套件未全绿等，fail-closed）

# 4) 导出 SARIF 2.1.0（默认出现 error 时退出码 1）
python tools/auditkit.py sarif --slug my-pr --cr-id cr-... --out ai-audit.sarif
```

`adjudicate` 的三种状态：

| 状态 | 条件 | 含义 |
|---|---|---|
| `PASS` | 无任何硬门禁问题，`verify.verify_passed=true` 且 `regression_free=true` | 确定性层证明"无回归且套件全绿"；不判断业务需求是否合理 |
| `FAIL` | 越界/密钥/测试削弱/回归/包失败/补丁失败/架构硬冲击等任何硬阻断 | 不得合并（规则层拒绝） |
| `BLOCKED` | 未跑沙盒回归（含 `proposal` 方案评审）；或基线本就有失败、改动无新增回归但套件并非全绿 | 规则层无法证明可合，**不默认放行**；需要语义裁判说明或补测试 |

`review-change finalize` 仍是宿主 AI 的语义裁判通道（仍受硬门禁拦截 P0/P1 与硬阻断；
diff 模式还必须有已执行的沙盒证据且 `regression_free=true`：after 全绿（`verify_passed=true`），
或基线本来就有已解析失败而 after 未新增失败（dirty baseline，`verify_passed=false`）。未验证或
命令没跑出测试（如 pytest exit 5）只能 `revise`/`reject`/`insufficient_evidence`，不能再以静态
审阅直接 `approve`。此时 `adjudicate` 对 dirty baseline 仍判 `BLOCKED`，语义裁判须在 notes 中
说明为何认可基线背景。同一记录重验后旧 `final` 和旧规则裁决一起失效，旧报告同步重写。
`adjudicate` 是与之并行的、可由 CI 单独依赖的确定性通道。
MCP 也已提供 `review_change_adjudicate` 与 `review_change_finalize` 两个工具。

## SARIF 规则表

| 规则 ID | 名称 | 级别 |
|---|---|---|
| `AIAUD001` | 非法/越界 diff 路径 | error |
| `AIAUD002` | 超出 `allowed_paths` | error |
| `AIAUD003` | 新增行疑似密钥 | error |
| `AIAUD004` | 删除测试/净减少测试断言 | error |
| `AIAUD005` | 沙盒新增失败测试 | error |
| `AIAUD006` | 沙盒新增失败包/构建失败 | error |
| `AIAUD007` | 补丁无法在干净基线副本应用 | error |
| `AIAUD008` | 新增上帝文件/import 循环依赖等架构硬冲击 | error |
| `AIAUD009` | 未验证 / BLOCKED（fail-closed） | error |
| `AIAUD010` | 规则层 FAIL 兜底 | error |
| `AIAUD011` | 沙盒验证非阻断提示 | note |
| `AIAUD012` | 新增超大模块线索 | note |

定位使用仓库相对的 POSIX URI（正斜杠、无盘符/绝对路径）。对于非法/穿越路径，不伪造
一个看似合法的 `artifactLocation`，路径原文只保留在消息里。`sarif --fail-on none` 仅导出；
默认 `--fail-on error` 有 error 即退出码 1。

## GitHub Code Scanning 的定位硬约束（真上传实测发现）

SARIF 2.1.0 规范允许整次评审级的 result 没有 `locations`，但 GitHub Code Scanning 会因此
**整份拒绝**上传（`locationFromSarifResult: expected at least one location`）。v1.12 的
`upload-sarif: true` 自测曾实际触发该错误，随后为每条 result 补齐了 `physicalLocation`：

- 有具体文件和行号的发现（如新增行密钥、越界路径、删测试文件）保留各自精确定位；
- 沙盒回归、架构冲击、`BLOCKED`/`FAIL` 等无单一源码位置的发现，使用**本次改动首个合法
  文件第 1 行**作评审级定位锚点，并同时写 `properties.locationAnchor = "review-level"`，
  在消息里明确说明“锚点仅用于上传承载告警，不是缺陷精确位置”；原有 `logicalLocations` 保留；
- 连合法改动路径都没有时退回仓库的 `README.md`；如果消费方仓库没有该文件，可用
  `auditkit sarif ... --anchor-uri <仓库内真实存在的相对路径>` 指定；
- 非法输入路径本身绝不当作 `artifactLocation`（只在消息里保留），避免把攻击者字符串当定位。

因此 GitHub 上显示的锚点只表示“该评审级发现属于这次改动”，不声称问题就在第 1 行。
本次公开自测（[run 51423682455](https://github.com/a2872666297-collab/ai-audit/actions/runs/51423682455)）
的 `upload-sarif: true` 已接受分析：analysis `results_count=1` / `rules_count=1`、`error=""`，
对应一条公开的 [Code Scanning alert #1](https://github.com/a2872666297-collab/ai-audit/security/code-scanning/1)
（由“故意不跑测试”的自测 diff 产生的 `AIAUD009`；用于证明上传链路，不是当前代码真有该漏洞）。

## GitHub Action 用法

仓库根目录 [`action.yml`](../action.yml) 是 composite Action：

1. `review-change collect`（按 `base` / `diff-file` / `staged` 取 diff）
2. 若给了 `command`：`review-change verify --approve github-actions-workflow`（workflow 文件本身就是对该确切命令的授权；隔离临时副本）
3. `review-change adjudicate`（纯规则 PASS / FAIL / BLOCKED）
4. `sarif --fail-on none` 生成 SARIF，可选 `upload-sarif`
5. 最后一步按规则裁决退出码失败（`upload-sarif: true` 需 `security-events: write`）

调用方需要自己 checkout，并 fetch PR 基线。示例工作流放在
[`examples/github-action-pr-gate.yml`](../examples/github-action-pr-gate.yml)：

```yaml
permissions:
  contents: read
  security-events: write
...
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- uses: actions/setup-python@v5
  with:
    python-version: "3.12"
- name: Fetch PR base
  run: git fetch origin "${{ github.base_ref }}" --depth=1
- uses: a2872666297-collab/ai-audit@main   # 建议固定到发布 tag 或 commit SHA
  with:
    base: origin/${{ github.base_ref }}
    slug: ai-audit-pr-${{ github.event.pull_request.number }}
    goal: "PR #${{ github.event.pull_request.number }}"
    command: "python -m pytest -q"
    upload-sarif: "true"
```

要点：

- `command` 是本 Action 在隔离临时副本里跑的确切测试命令。**它是 workflow 作者写下的授权**；
  不要把不可信输入（PR 标题、issue 正文）拼进 `command`。
- 没给 `command` 时 diff 评审一定是 `BLOCKED` → 退出码非 0（fail-closed），不会默认放行。
- Action 会以 `--approve github-actions-workflow` 记录命令确认人。这是流程留痕，不是密码学身份。
- `upload-sarif` 默认 `false`；要上传到 GitHub Code Scanning 需显式打开并在 workflow 授予
  `security-events: write`（fork PR 的只读 token 通常无法上传，但 job 仍会按规则裁决退出码失败）。
- 建议将 Action 固定到发布 tag 或 commit SHA。语义层意见可在普通 PR 评论里由宿主 AI 另行附注，
  但不要让它改变这里的阻断退出码。

## 本仓库对真实 PR 的正反自测与 `main` 分支保护

本仓库的 [`.github/workflows/change-gate.yml`](../.github/workflows/change-gate.yml) 在每个
`pull_request` 上通过 `uses: ./` 调用自己的 composite Action，沙盒里跑固定核心测试
（`tests/test_sarif.py tests/test_b_evaluation_binding.py tests/test_bridge_change_mcp.py`）。它自动
设置 `-o addopts=""`，因为本仓库 `pytest.ini` 默认带 `-n 8`，而该工作流只安装 `pytest`。第一次 PR
运行没带这个覆盖，测试命令两端 `exit 4`；由于 after 没全绿，`adjudicate` 如实判 `BLOCKED` 而不是
放行，修正后才 `PASS`——这也是对 fail-closed 行为的一次实际验证。

- **绿灯真实 PR**：[PR #1](https://github.com/a2872666297-collab/ai-audit/pull/1) 的四矩阵 CI
  [run 51424197806](https://github.com/a2872666297-collab/ai-audit/actions/runs/51424197806) 全部成功；
  `change-gate` [run 51424197725](https://github.com/a2872666297-collab/ai-audit/actions/runs/51424197725)
  日志显示 `verify_passed: true`、`status: PASS`、`AI-AUDIT deterministic verdict: PASS (exit 0)`，
  且是在全绿后通过 squash merge 合入。
- **故意回归的真实 PR**：[PR #2](https://github.com/a2872666297-collab/ai-audit/pull/2) 仅把
  `AIAUD011` 的级别从 `note` 改成 `warning`，`change-gate`
  [run 51424828763](https://github.com/a2872666297-collab/ai-audit/actions/runs/51424828763) 给出
  `verify_passed: false`、`status: FAIL`、`verdict: reject`、退出码 1；GitHub 的
  `mergeStateStatus` 为 `BLOCKED`。该 PR 随后带说明关闭、分支删除，未合并。
- **`main` 分支保护（GitHub 实际配置）**：必须走 PR（`required_pull_request_reviews`，0 个强制
  approve 但禁止直推）；`strict=true` 且必需检查为 `change-gate`、`test (ubuntu-latest, 3.12)`、
  `test (ubuntu-latest, 3.14)`、`test (windows-latest, 3.12)`、`test (windows-latest, 3.14)`；
  `enforce_admins=true`；禁止 force push / 删除分支；要求 linear history。GET
  `repos/a2872666297-collab/ai-audit/branches/main/protection` 的响应可核对。

这保护的是**本仓库**主分支上的 CI 裁决；消费方仓库必须给自己的分支设同等保护才会得到同样
效果。GitHub 要求在 PR/分支上产生可定位的 Code Scanning 告警时，其 `physicalLocation` 也不可省。
