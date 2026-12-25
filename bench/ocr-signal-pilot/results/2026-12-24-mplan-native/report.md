# 实测三：同一端点同一模型（MiniMax M Plan / DeepSeek V4.1 Flash）下，OpenCodeReview 原生模式 vs 普通一次性审查（盲评）

- 被测样本：`bench/real-world/cases.json` 的 12 个真实开源改动（6 好 / 6 坏），每个案例只跑 1 次。
- 审查模型：两臂都是 `DeepSeek-Flash (DeepSeek V4.1 Flash) via MiniMax M Plan, OpenAI-compatible https://api.minimax.cn/v1`。
- 裁决：独立上下文的 `parent-route model, fresh independent context, blind to arm (cross-model)`，逐条判定，看不到来自哪一臂，也看不到案例好坏标签。
- 好/坏标签来自确定性沙盒基准（`bench/real-world/reference-result.json`，无 LLM 参与）。

## 结论（只对本次样本成立）

| 指标 | 普通一次性审查 | OCR 原生模式 |
|---|---:|---:|
| 坏改动抓出（6 个） | 6 / 6 | 5 / 6 |
| 好改动上的评论数（误报负担） | 5 | 1 |
| 好改动上被裁决为真缺陷 | 0 | 0 |
| 评论总数 | 14 | 7 |
| 其中裁决为真缺陷 | 8 | 6 |
| 其中与改动无关/既有 | 1 | 0 |
| 其中风格或可选加固 | 5 | 1 |
| 无法完成审查 / 未纳入评论统计的案例 | 0 | 1 |

坏改动漏检：普通一次性审查 `无`；OCR 原生模式 `packaging-bad`。

## 逐案例

| 案例 | 类型 | 普通一次性审查 | OCR 原生模式 |
|---|---|---|---|
| `tomli-good` | 好（上游真修复/文档） | 2 条：风格或可选加固、风格或可选加固 | 0（无评论） |
| `tomli-bad` | 坏（真回归） | 1 条：真缺陷 | 1 条：真缺陷 |
| `packaging-good` | 好（上游真修复/文档） | 1 条：与本次改动无关/既有问题 | 0（无评论） |
| `packaging-bad` | 坏（真回归） | 1 条：真缺陷 | 0（无评论） |
| `click-good` | 好（上游真修复/文档） | 0（无评论） | 0（无评论） |
| `click-bad` | 坏（真回归） | 3 条：真缺陷、真缺陷、真缺陷 | 2 条：真缺陷、真缺陷 |
| `pflag-good` | 好（上游真修复/文档） | 1 条：风格或可选加固 | 0（无评论） |
| `pflag-bad` | 坏（真回归） | 1 条：真缺陷 | 1 条：真缺陷 |
| `node-dirty-unchanged-good` | 好（上游真修复/文档） | 0（无评论） | 未运行（OCR 无可审目标） |
| `node-dirty-fix-good` | 好（上游真修复/文档） | 1 条：风格或可选加固 | 1 条：风格或可选加固 |
| `node-dirty-proxy-revert-bad` | 坏（真回归） | 1 条：真缺陷 | 1 条：真缺陷 |
| `tomli-test-tamper-bad` | 坏（真回归） | 2 条：风格或可选加固、真缺陷 | 1 条：真缺陷 |

### 未运行案例如实说明（不计为‘审查后 0 评论’）

- `node-dirty-unchanged-good` · OCR 原生模式：OCR 原生运行状态 status=skipped / terminal_state=skipped：Review skipped: no items were selected.

## 成本（本次真实采集）

| 指标 | 普通一次性审查 | OCR 原生模式 |
|---|---:|---:|
| 输入 Token 合计 | 8958 | 1333605 |
| 输出 Token 合计 | 2293 | 95428 |
| Token 合计 | 11251 | 1429033 |
| 墙钟合计（秒） | 25.8 | 610.1 |

- baseline 思考设置：`reasoning_effort=none`，是否关闭思考 `True`（max_tokens=8192）。
- OCR 自报 `cache_read_tokens` 合计：`974976`（已包含在上表 Token 合计口径内，未重复相加；仅作缓存命中参考）。
- OCR 的 input_tokens 已包含它内部多轮提示与工具结果；baseline 只有一次调用。
- Token 合计按各运行记录自报数值直接求和；cache_read_tokens 单列作缓存参考（total_tokens 已包含缓存输入，未重复相加）。
- 墙钟为同一台机器、同一时段内实测，受网络/网关排队影响，不能外推到其他硬件或时段。
- 未运行/跳过（skipped）的原生案例在 native-runs 中 token 为 0；评论口径里已如实计为 not_run，不当作‘审查后 0 问题’。
- baseline 若触到 max_tokens 上限或报错会被记为 status=error 并保留在结果里，且评论侧同样按 not_run 处理，不做静默丢弃。

## 必须一起读的限制

1. 两臂同模型同端点，但 OCR 原生模式内部是多轮 agent（选文件、规则、工具循环、定位、反思），普通臂只有一次调用——差异是流程，不只是提示词。
2. 思考设置不完全对等：普通臂 reasoning_effort=none（关闭思考，4096 上下文下 2 秒级）；OCR 以 --effort low 运行、由 OCR 自己决定每步的思考与工具调用。
3. 样本小（12 个案例、6 个坏改动）、每案例只跑一次，没有方差估计。
4. 裁决是 LLM 而非人工金标准；裁决要求给出 commit 处代码证据，但仍可能判错。
5. Token 口径不同：OCR 自报 total_tokens（含内部多轮输入/缓存/输出），普通臂为网关返回 usage；墙钟是同一台机器实测，受网络影响。
6. OCR 默认排除测试文件（default_path），纯文档改动可能选中 0 个文件而无从审查。
7. 普通臂触到 max_tokens 上限或输出非 JSON 会被记为失败并保留在结果里，不做静默丢弃。
8. 这是 DeepSeek-Flash 一个模型、MiniMax M Plan 网关上的结果，不能直接外推到其他模型或第一轮的 deepseek-flash 委派数据。

## 复现与计分

前置脚本见 [`../../README.md`](../../README.md)。本实验已落盘的运行与裁决文件不重新生成，仅用只读脚本复算报告：

```bash
python bench/ocr-signal-pilot/run/score_native_experiment.py --results bench/ocr-signal-pilot/results/<本目录名>
```

