# 实验二（本地 Qwen4-35B-A3B 原生模式）：中止存档（ABORTED）

**状态：`aborted`（未完成实验，不参与效果结论）。请勿把本目录的 `comments/*.json` 当成有效对比结果。**

## 为什么保留这个目录

用户要求把当天做过的实验文件一并提交存档。本目录保留了 2026-12-24 上午在本地模型上尝试
“OCR 原生模式 vs 普通一次性审查”的原始部分产物，用来如实记录**做过但失败中止了**这件事，而不是掩盖失败或伪装成“0 评论”。

## 实际做到哪一步（按磁盘文件如实陈述）

- 目标模型：`unsloth/Qwen4-35B-A3B (UD-IQ4_XS)`，本地 llama.cpp OpenAI 兼容端点 `http://127.0.0.1:8080/v1`。
- **普通臂（`baseline-runs.json`）**：12 个案例中只记录了 2 条运行（`p01`/`p02`），状态均为 **`error`**——都跑满了 `max_tokens=4096`（`completion_tokens=4096`），各耗时约 **91.5 秒**，因返回内容无法解析为 JSON 抛 `JSONDecodeError`；`p03`–`p12` 没有运行记录。
- **`comments/` 目录与 `baseline-runs.json` 存在不一致（重要）**：
  - `comments/baseline-p01.json` 里的失败说明是 `baseline 调用失败：HTTPError: HTTP Error 500: Internal Server Error`（来自更早一次尝试的残留文件），而 `baseline-runs.json` 里 `p01` 记录的是 `JSONDecodeError` 且 `completion_tokens=4096`；
  - 这正好说明本目录混有不同时间、不同尝试的未清理中间文件，**不具备单次配对实验的自洽性**，因此绝不给它出汇总报告或评分。
- **OCR 原生臂**：只有 `native/p01.ocr.json`（`status=complete`、`0` 条评论、OCR 自报 `total_tokens=25487`、耗时约 1 分钟）和对应的 `comments/ocr-p01.json`，**连 `native-runs.json` 汇总文件都没有**（原生运行中途停止，未写出完整运行清单）。
- **没有裁决文件、没有 `report.json` / `report.md`**，也不应补造一份。

## 后续替代实验

本地小模型尝试中止后，改用同一云端端点同模型（MiniMax M Plan / DeepSeek-Flash）完成了完整的 12 案例原生模式盲测，见 [`../2026-12-24-mplan-native/`](../2026-12-24-mplan-native/report.md)（该实验已完成落盘、盲裁与计分，也有独立局限性说明）。
