# 公开可复现的真实开源改动门禁基准（`bench/real-world/`）

## 它测什么、不测什么（先读这段，防误读）

**测什么**：`review-change` 的**确定性改动门禁**（沙盒前后测试 + 静态硬阻断门禁）在真实开源项目上的可复现表现。v2（随 ai-audit v1.11.0 发布）共 **12 个固定案例（6 好 / 6 坏）**，横跨 **Python / Go / JavaScript 三种语言**与 **4 类场景**：

| 场景 | 案例数（好/坏） | 覆盖的真实项目 | 检验的核心问题 |
|---|---|---|---|
| `standard`：上游真修复 vs 撤回源码修复（保留回归测试） | 4 好 / 4 坏（共 8 例） | `tomli` PR #286、`packaging` PR #1531、`click` PR #3884（Python/pytest）；`spf13/pflag` `8e54a6e`（Go `go test`，go.mod 零外部依赖） | 好修复会不会被冤枉？把修复偷偷撤回说成「重构」能不能抓出？ |
| `dirty_baseline`：基线已含真实上游失败测试 | 2 好 / 1 坏 | `nodejs/undici` `ccfc30b`（`node --test`，只 import 内置模块与本地源码，**零 `npm install`**） | 基线本来就有 4 个失败测试时：只改文档会不会被误拒？真修好这 4 个失败的源码补丁能不能放行？同时混入撤回另一个真实「代理凭据泄露修复」时，能否只抓出新增的 4 个失败而 0 个旧失败混入？ |
| `test_tamper`：改坏源码同时删测试 | 0 好 / 1 坏 | `tomli`（完整反向提交：源码回退 + 删除上游回归测试） | 当补丁把抓 bug 的测试一起删掉、让沙盒直接跑改后测试全绿时，能否靠测试防削弱硬门禁拦截？ |

**独立基准答案（ground truth）怎么来的（不循环论证、不用工具内部解析器给自己打分）**：
- 基准脚本在 ai-audit 沙盒外的独立临时目录用 `git archive` 导出纯净基线树（`dirty_baseline` 基线 = 指定上游父提交 + 上游测试文件 diff 覆盖，测试是真实上游测试，未造假断言），用脚本内**独立编写的**测试执行与解析代码（pytest JUnit XML、`--- FAIL`/`FAIL\t` Go 解析、Node TAP `not ok` 解析）直接运行测试。
- 对 `test_tamper` 场景，ground truth 额外构造 `after_oracle`：只把补丁的**非测试源码部分**应用到未删改测试的基线上——实测 `after` 自带测试全过（证明 naive 沙盒测试确实会被骗过，报告记录 `sandbox_tests_alone_were_fooled=true`），而 `after_oracle` 测试失败且出现新增失败，客观证明「源码被改坏、只是测试被删改掩盖了」。
- **裁判结论生成方式**：脚本里的 `finalize` 判定由公开的固定规则给出（见报告 `verdict_rule`，基准中**绝不传** `test_changes_justification` 豁免），全流程**不调用任何大模型 API**。

**不测什么**：
- 不证明 LLM 语义裁判（AI/人自由心证写 `assessment`）的准确率；
- 不证明 A/B/C/S 主观审计打分与「人类金标准」的一致率；
- 尚未覆盖「测试本身完全不覆盖的业务逻辑错误、无断言级判据的并发竞态、接口/数据库迁移兼容、性能退化」——这些是当前确定性测试门禁的**能力边界**（其中性能墙钟退化本工具仅做非阻断提示，不做硬门禁）。上述事项仍需多模型/多项目外部盲测、人工基准研究与专门测试设计。

## 一条命令复现

前置条件：
- **Python ≥3.12 + `pytest`**（Python 案例与被测内核需要；只需 `pytest`，无需 `pytest-xdist`）；
- **`node`（建议 ≥18）**：用于 JavaScript 案例（`node --test` 为 Node 内置测试器，无需 `npm install`；GitHub 官方 Actions runner 已预装）；
- **`go`**：用于 Go 案例（GitHub 官方 Actions runner 已预装；本地没装 Go 时可用 `--go-bin` 指定绿色版 `go` 可执行路径，或用 `--exclude-language go` 显式跳过 Go 案例——跳过的案例会在报告中单独列出，**不会冒充通过**，且 `--strict` 会因有跳过/排除项返回 `1`）。

### 方式 A：有 `uv`（推荐，不污染全局 Python、不生成 lock 文件）

```bash
git clone https://github.com/a2872666297-collab/ai-audit.git
cd ai-audit
# 本机 PATH 已同时有 go 和 node：
uv run --no-project --with pytest python bench/real-world/run_real_world_bench.py --strict
# 或者显式指定 go 可执行路径：
# uv run --no-project --with pytest python bench/real-world/run_real_world_bench.py --go-bin /path/to/go --strict
```

### 方式 B：普通 Python venv

```bash
python -m venv .rw-bench-venv
# 用该 venv 的解释器安装 pytest 并运行脚本（脚本也会用这个解释器去跑沙盒内外的 Python 测试）
# Windows: .rw-bench-venv\Scripts\python.exe -m pip install pytest
#          .rw-bench-venv\Scripts\python.exe bench/real-world/run_real_world_bench.py --strict
# Linux/macOS:
.rw-bench-venv/bin/python -m pip install pytest
.rw-bench-venv/bin/python bench/real-world/run_real_world_bench.py --strict
```

常用参数：
- `--strict`：只要出现未达预期、环境未复现或被排除/跳过的案例，退出码为 `1`。
- `--go-bin <路径>` / `--node-bin <路径>`：显式指定工具链位置（Go 也可设环境变量 `AI_AUDIT_GO_BIN`）。
- `--exclude-language go`：本机没有 Go 时显式只跑 Python + JavaScript 案例（报告中注明 `--exclude-language` 排除项）。
- `--out my-run/report` / `--work-dir <DIR>`：自定义输出前缀与克隆工作目录（默认写到系统临时目录，不改动仓库内已跟踪文件）。

运行时间参考：首次克隆 5 个公开仓库（tomli、packaging、click、pflag、undici）加前后双跑测试，本机（Windows，Go 编译缓存已预热）12 案例实测约 **178 秒**（首次冷编译 Go 缓存会更久一点，约 3～4 分钟）。

## 指标口径

- `good_pass_rate` 好改动放行率、`false_positive_rate` 好改动误拒率
- `bad_catch_rate` 坏改动抓出率、`false_negative_rate` 坏改动漏放率
- `sandbox_gate_matches_gt_rate` 门禁结论与独立 ground truth 结论的一致率（对 `dirty_extra_regression` 坏样本还要求工具 `regressions` 数量与基准新增失败数**完全相等**且与基线旧失败 ID **零交集**；对 `test_tamper` 要求命中测试防削弱硬阻断而非无关阻断）
- `by_language`：分语言汇总（Python / Go / JavaScript 各自的放行、抓出、门禁一致情况）。
- **环境诚实规则**：若某台机器因缺少工具链或环境差异未能复现 ground truth，该案例计入 `excluded_env_cases` 并在 `excluded_reasons` 写明原因，从准确率分母中剔除、绝不算成工具通过。`perfect_expected_outcomes` 只在**零排除、零 CLI 跳过且全部吻合**时为 `true`。

## 作者预录参考结果（v2，12 案例）

`reference-result.json` 与 [`reference-result.md`](reference-result.md) 是作者在干净隔离环境（`uv run --no-project --with pytest`，Go 用绿色版 1.27.5 经 `--go-bin` 指定）上完整实跑 12 案例并加 `--strict` 通过（退出码 0）的参考快照（`recorded_by_author=true`，本机绝对路径已脱敏，所有指标数值原样保留），`ai_audit_commit` 字段记录了被测代码 commit。它供你与自己的复现结果对照，**不代替**你自己跑。

## GitHub 官方 runner 公开运行（2026-12-24）

[`.github/workflows/benchmark.yml`](../../.github/workflows/benchmark.yml) 在 release / 每月定时 / 手动触发时用 GitHub 官方 `ubuntu-latest` 实跑这 12 个案例，公开 Step Summary 与原始 JSON artifact。已成功运行：[run 51415150852](https://github.com/a2872666297-collab/ai-audit/actions/runs/51415150852)（commit `29fd82b`；Python 3.12.16、Go 1.27.5、Node v24.24.0）：**12/12、0 环境排除、好改动放行 6/6、坏改动抓出 6/6、与独立 ground truth 一致 12/12**。首次运行时 Node 24 默认 reporter 变化导致独立 TAP ground truth 解析漏计 3 例（被诚实记为 excluded、strict 失败）；已将 3 条 Node 案例命令显式加 `--test-reporter=tap` 并加回归断言后重跑成功。公开运行只代表确定性门禁层，不证明 LLM 语义评审或人工金标准。
