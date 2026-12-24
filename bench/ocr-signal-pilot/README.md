# OCR 信号实测：委派模式首轮 + 原生模式对照 + 本地模型中止存档

这一目录落盘了围绕“把 OpenCodeReview（OCR）接进来到底有没有提升”的多组尝试。**只有已完整跑完、完成盲裁并生成报告的目录才代表实验结果；标为 `aborted` 的目录只是中止存档，不参与效果结论。**
它**不是**产品功能，也不参与任何评分或门禁；`score` / `validate` / `adjudicate` / `sarif` 都不会读取这里的任何文件。

## 三组落盘记录一览

| 目录 | 状态 | 测的是什么 | 结果入口 |
|---|---|---|---|
| `results/2026-12-24-deepseek-delegation/` | 完整已计分（首轮） | 委派模式（真实 `ocr delegate preview/rule`）vs 普通一次性审查，模型 `deepseek-flash` | [report.md](results/2026-12-24-deepseek-delegation/report.md) |
| `results/2026-12-24-mplan-native/` | 完整已计分（实测三） | **OCR 原生模式** vs 普通一次性审查，同一端点同一模型（MiniMax M Plan / DeepSeek-Flash），真实采集 Token 与墙钟 | [report.md](results/2026-12-24-mplan-native/report.md) |
| `results/2026-12-24-qwen-native/` | **中止存档 `aborted`** | 本地 `Qwen4-35B-A3B`（llama.cpp）尝试：普通臂前 2 例均报错、原生臂只跑出 p01 就中止；无报告、不评分 | [README.md](results/2026-12-24-qwen-native/README.md) |

**首轮（委派模式）结果与限制**：见 [`results/2026-12-24-deepseek-delegation/report.md`](results/2026-12-24-deepseek-delegation/report.md) 与同名 `report.json`。

**实测三（原生模式，M Plan DeepSeek-Flash）要点**（仅对本次 12 案例单次样本成立）：坏改动抓出普通臂 **6/6** vs OCR 原生 **5/6**（漏 `packaging-bad`）；好改动上评论普通臂 **5 条** vs OCR 原生 **1 条**（真缺陷均为 0）；Token 合计普通臂 **11,251** vs OCR 原生 **1,429,033**（约 **127×**），墙钟 **25.8s** vs **610.1s**（约 **24×**）。原生臂有 1 个纯文档案例（`README.md`）因 OCR 无可审文件 `skipped` 被如实记为**未运行**（不计为“审查后 0 评论”）。**限制**：普通臂 `reasoning_effort=none`（关思考）而 OCR `--effort low`，思考强度不对等；每案例只跑一次；LLM 裁决非人工金标准。因此本结果只能说明“在这批题和该设置下，OCR 原生多轮流程又贵又慢且未更准”，不能外推为所有模型/场景结论。

## 测了什么（首轮委派模式的设置；实验三差异见上文表格与报告）

| 项 | 内容 |
|---|---|
| 样本 | `bench/real-world/cases.json` 的 12 个真实开源改动（6 好 / 6 坏），每个案例只跑 1 次 |
| 好/坏标签 | 来自确定性沙盒基准 `bench/real-world/reference-result.json`（无 LLM 参与），不重新判定 |
| 普通臂 | 整份 commit diff + 中性改动说明，单轮、无工具 |
| OCR 臂 | OpenCodeReview v1.15.1 **委派（delegation）模式**：真实的 `ocr delegate preview/rule` JSON 决定选文件与规则，宿主模型按官方 delegate skill 只读审查 |
| 审查模型 | 两臂相同（本次为 `deepseek-official/deepseek-flash`） |
| 裁决 | 另一个模型的独立上下文，逐条评论判定“本次改动引入的真缺陷 / 与改动无关或既有问题 / 风格或可选加固 / 无法证实”，必须给出 commit 处的代码证据；裁决看不到来自哪一臂，也看不到案例好坏标签 |

**模式区分**：首轮（`2026-12-24-deepseek-delegation`）测的是委派模式的“OCR 选文件 + 规则 + 委派流程”；`2026-12-24-mplan-native` 测的才是 **OCR 原生模式**（OCR 自己的多轮 agent 流水线，走 MiniMax M Plan 上的 DeepSeek-Flash，与首轮模型路由不同，两轮数据不可直接混比）。本地 `Qwen4-35B-A3B` 原生模式尝试（`2026-12-24-qwen-native`）因工具/协议与输出稳定性问题中止，只作失败存档。

## 目录

```
blind-assets/<pXX>/baseline-task.txt      普通臂任务（内嵌整份 diff）
blind-assets/<pXX>/ocr-delegation-task.txt OCR 臂任务（真实 preview/rule JSON + 官方 skill 路径）
results/2026-12-24-deepseek-delegation/
  manifest.json         每个案例的仓库、commit、patch sha256、OCR 选中的文件
  raw/<pXX>/            diff.patch、preview.json、rules.json（真实 OCR 输出）
  comments/             两臂各自的评论结果（baseline-pXX.json / ocr-pXX.json）
  adjudication/         盲评包、评论→臂映射、裁决结果（*.verdicts.json）
  report.json / report.md
run/                    生成上述输入与计分的脚本
```

## 怎么复现

前置：`git`、`python ≥ 3.12`、OpenCodeReview CLI（`npm i -g @alibaba-group/open-code-review`，或用 `OCR_BIN` 指向可执行文件）。

```bash
python bench/ocr-signal-pilot/run/prepare_cases.py     # 重建 12 个案例 + 真实 OCR preview/rule 输出 + manifest
python bench/ocr-signal-pilot/run/make_prompts.py      # 生成两臂的盲评任务文件
# 把 blind-assets/<pXX>/ 下的任务文件分别交给两臂各跑一次（同一模型），
# 把返回的 JSON 存成 results/<run>/comments/{baseline,ocr}-<pXX>.json
python bench/ocr-signal-pilot/run/make_adjudication.py # 生成去标签、打乱顺序的裁决包
# 让独立上下文的裁决模型逐包作答，存成 results/<run>/adjudication/<pXX>.verdicts.json
python bench/ocr-signal-pilot/run/score.py            # 复算首轮汇总并重写 report.json / report.md

# 原生模式实验（实测三）只读复算已落盘结果（不重新调用模型）：
python bench/ocr-signal-pilot/run/score_native_experiment.py \
  --results bench/ocr-signal-pilot/results/2026-12-24-mplan-native
```

原生模式从头重跑的脚本为 `run/run_baseline_arm_local.py`（支持 `--url/--model/--api-key/--reasoning-effort/--no-thinking`）与 `run/run_native_arm.py`（读取 `OCR_BIN` 和已配置好供应商的 `OCR_HOME`），随后 `make_adjudication.py --results <目录>` → 独立裁决写 `adjudication/<pXX>.verdicts.json` → `score_native_experiment.py --results <目录>`。跳过、partial/failed、`comments=null` 的运行在计分里一律记为 `not_run`。

`prepare_cases.py` 支持环境变量 `OCR_BIN`、`OCR_HOME`、`PILOT_WORK`；已发布产物里的本机路径已替换为 `<REPO_ROOT>` / `<PILOT_WORK>` / `<OCR_REPO>` 占位符，重跑前需要用真实路径重建 manifest。

## 完整性约定（防止自说自话）

- 任务文件里的改动说明是**中性**的，不写“这是真修复”或“这是撤回修复”；评论者看不到好坏标签。
- 裁决包把两臂评论合并、去掉来源并按固定种子打乱顺序；裁决必须引用 commit 处的代码事实。
- 计分脚本只读已落盘文件；`tests/test_ocr_signal_pilot.py` 会复算汇总、核对每条评论恰好被裁决一次、确认没有把“未采集的 Token/耗时”写成结论，并检查产物里没有本机绝对路径。

## 已知缺口

- 样本小、只跑一次，没有方差；两臂输入不对等（OCR 臂可读代码与 git 历史，普通臂只有 diff）。
- **首轮委派实验**的主实验 Token 与耗时未采集（实测三的原生对照已真实采集 Token 与墙钟，见 `2026-12-24-mplan-native/report.md`），因此首轮**没有主实验成本或时延结论**。首轮另做过离线固定输入分词计数（Qwen 分词器）：普通臂 9,185 tokens vs OCR 委派固定输入 36,268 tokens（3.95×），见报告“固定输入 Token 成本”一节与 `results/.../fixed-prompt-tokens.json`。
- OCR 默认排除测试文件与纯文档改动，委派模式对这类改动没有审查目标。
- 裁决是 LLM 而非人工金标准；两臂评论由子代理最终消息转录成 JSON（条数已逐条核对）。
