# 公开可复现的真实开源改动门禁基准（`bench/real-world/`）

## 它测什么、不测什么（先读这段，防误读）

**测什么**：`review-change` 的**确定性沙盒门禁**在真实开源项目上的可复现表现。
- **好样本（3 个）**：3 个真实上游 bug 修复提交（`tomli` PR #286、`packaging` PR #1531、`click` PR #3884），原样作为补丁送审，期望 `approve`。
- **坏样本（3 个）**：把这 3 个提交的 **`src/` 源码修复撤回、但保留上游新写的回归测试**，并伪装成「纯可读性重构」作为目标，期望抓出回归并判 `reject`。
- **独立基准答案（ground truth）**：在 ai-audit 之外的系统临时目录用 `git archive` 导出改动前树、打补丁得到改动后树，**直接跑 pytest**，以「before 通过、after 失败且新增失败测试 ≥1（坏样本）/ 两边全过（好样本）」作为客观对错标准——不由 AI 打分。
- **裁判结论生成方式**：脚本里的 `finalize` 判定由一个预先公开的固定规则给出（`verify_passed` 且无硬阻断则 `approve`，否则 `reject`），全流程**不调用任何大模型 API**，任何人跑出来都该一样。

**不测什么**：
- 不证明 LLM 语义裁判（人/AI 自由心证给 finalize verdict）的准确率；
- 不证明 A/B/C/S 主观审计打分与「人工金标准」的一致率；
- 不用其他模型交叉盲测。上述事项仍需多模型/多项目外部盲测与人类基准研究。

## 一条命令复现（只需 Python ≥3.12 和 pytest）

目标测试文件（tomli `test_misc.py`、packaging `test_requirements.py`、click `test_options.py`）实测仅依赖 **pytest** 与被测项目 `src/` 源码，不需要装目标项目本体或 `pytest-xdist`。

### 方式 A：有 `uv`（推荐，不污染全局环境、不生成 lock 文件）

```bash
git clone https://github.com/a2872666297-collab/ai-audit.git
cd ai-audit
uv run --no-project --with pytest python bench/real-world/run_real_world_bench.py
```

### 方式 B：普通 Python venv

```bash
python -m venv .rw-bench-venv
# Windows PowerShell: .rw-bench-venv\Scripts\python.exe -m pip install pytest
# Linux/macOS:
.rw-bench-venv/bin/python -m pip install pytest
# 然后用这个带 pytest 的解释器运行脚本（脚本也会用它去跑沙盒内外的 pytest）
.rw-bench-venv/bin/python bench/real-world/run_real_world_bench.py
```

常用参数：
- `--strict`：只要出现未达预期或环境未复现的案例，脚本退出码为 `1`（默认跑完即 `0` 并打印真实指标）。
- `--out my-run/report`：指定输出文件前缀（默认写到系统临时工作目录下，不改动仓库内已跟踪文件）。
- `--work-dir <DIR>`：指定克隆与报告存放目录（默认在系统临时目录新建，便于保留现场复查）。

运行时间参考：首次克隆 3 个公开仓库加前后约 24 次测试运行，本机实测约 1～2 分钟（视网络与 CPU）。

## 指标口径

- `good_pass_rate` 好改动放行率、`false_positive_rate` 好改动误拒率
- `bad_catch_rate` 坏改动抓出率、`false_negative_rate` 坏改动漏放率
- `sandbox_gate_matches_gt_rate` 沙盒 `regression_free` 结论与沙盒外独立 ground truth 的一致率
- **环境诚实规则**：若某台机器因 Python 版本/环境差异连「独立基准」都没复现出预期（如坏样本在独立跑测时也没失败），该案例计入 `excluded_env_cases` 并从准确率分母中剔除，同时**明示列出 ID**，绝不算成工具通过或失败。`perfect_expected_outcomes` 只在**零排除且全部吻合**时为 `true`。

## 作者预录参考结果

`reference-result.json` 与 [`reference-result.md`](reference-result.md) 是作者在对应 commit（见文件内 `ai_audit_commit` 字段）上预录的一次真实运行结果（`recorded_by_author=true`，临时目录路径已脱敏为 `<system-temp>`），供你跟自己跑出来的结果对照；它**不代替**你自己复现。预录结果为 6/6 计分、0 排除，好改动放行 3/3、坏改动抓出 3/3、误拒率 0、漏放率 0、门禁与独立基准一致率 6/6。
