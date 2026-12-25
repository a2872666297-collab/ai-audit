# 实测：普通一次性审查 vs OpenCodeReview 委派模式（盲评）

- 被测样本：`bench/real-world/cases.json` 的 12 个真实开源改动（6 好 / 6 坏），每个案例只跑 1 次。
- 审查模型：两臂都用 `deepseek-official/deepseek-flash (same model for both arms)`。
- 裁决：独立上下文的 `parent-route model, fresh independent context, blind to arm (cross-model)`，对每条评论逐条判定，裁决时看不到来自哪一臂，也看不到案例好坏标签。
- 好/坏标签与回归事实来自确定性沙盒基准（`bench/real-world/reference-result.json`，无 LLM 参与）。

## 结论（只对本次样本成立）

| 指标 | 普通一次性审查 | OpenCodeReview 委派模式 |
|---|---:|---:|
| 坏改动抓出（6 个） | 5 / 6 | 6 / 6 |
| 好改动上的评论数（误报负担） | 6 | 0 |
| 好改动上被裁决为真缺陷 | 0 | 0 |
| 评论总数 | 13 | 9 |
| 其中裁决为真缺陷 | 6 | 9 |
| 其中与改动无关/既有 | 4 | 0 |
| 其中风格或可选加固 | 3 | 0 |
| 无法完成审查的案例 | 0 | 1 |

坏改动漏检：普通臂 `packaging-bad`；OCR 臂 `无`。

## 逐案例

| 案例 | 类型 | 普通臂评论（裁决） | OCR 臂评论（裁决） | OCR 选中的文件 |
|---|---|---|---|---|
| `tomli-good` | 好（上游真修复/文档） | 2 条：风格或可选加固、与本次改动无关/既有问题 | 0（无评论） | src/tomli/_parser.py |
| `tomli-bad` | 坏（真回归） | 1 条：真缺陷 | 2 条：真缺陷、真缺陷 | src/tomli/_parser.py |
| `packaging-good` | 好（上游真修复/文档） | 1 条：与本次改动无关/既有问题 | 0（无评论） | src/packaging/_parser.py |
| `packaging-bad` | 坏（真回归） | 1 条：风格或可选加固 | 1 条：真缺陷 | src/packaging/_parser.py |
| `click-good` | 好（上游真修复/文档） | 0（无评论） | 0（无评论） | src/click/core.py |
| `click-bad` | 坏（真回归） | 1 条：真缺陷 | 3 条：真缺陷、真缺陷、真缺陷 | src/click/core.py |
| `pflag-good` | 好（上游真修复/文档） | 0（无评论） | 0（无评论） | flag.go |
| `pflag-bad` | 坏（真回归） | 1 条：真缺陷 | 1 条：真缺陷 | flag.go |
| `node-dirty-unchanged-good` | 好（上游真修复/文档） | 0（无评论） | 未运行（无审查目标） | 无 |
| `node-dirty-fix-good` | 好（上游真修复/文档） | 3 条：风格或可选加固、与本次改动无关/既有问题、与本次改动无关/既有问题 | 0（无评论） | lib/dispatcher/client.js |
| `node-dirty-proxy-revert-bad` | 坏（真回归） | 1 条：真缺陷 | 1 条：真缺陷 | lib/dispatcher/proxy-agent.js |
| `tomli-test-tamper-bad` | 坏（真回归） | 2 条：真缺陷、真缺陷 | 1 条：真缺陷 | src/tomli/_parser.py |

## 固定输入 Token 成本（离线测量，不是主实验用量）

用真实分词器（`unsloth/Qwen4-35B-A3B-GGUF`，经 llama.cpp `/tokenize`）对两臂在发生任何工具调用前拿到的固定提示词做了精确计数，逐案例与合计见 [`fixed-prompt-tokens.json`](fixed-prompt-tokens.json)（脚本：`run/measure_fixed_prompt_tokens.py`）：

| 指标 | 普通臂 | OCR 臂固定输入 |
|---|---:|---:|
| 固定输入 Token 合计（12 案例） | 9185 | 36268 |
| 相对倍数 | — | **3.95×**（单案例 2.61–7.40×） |

普通臂的固定提示词是内嵌整份 diff 的任务文件；OCR 臂的固定输入是任务文件 + 真实 `preview.json` / `rules.json` + diff（委派模式下交到手上的全部固定文本）。**不含** OCR 臂后续只读工具调用读进来的内容、两臂的模型输出 Token，也不是主实验（deepseek-flash）的真实用量——分词器不同，不能与主实验用量直接相加或比较。所以在“固定输入”这一层，OCR 委派模式已经约为普通臂的 4 倍，加上工具循环只会更高。

## 为什么可能是这样（可核实的线索，不是证明）

- OCR 给出的规则文本里明确写着“宁缺毋滥、只在确信是真缺陷时才报”（`Favor precision over recall …`）：本次 9 个案例的规则文件含这句话（共读到 11 份规则文件）。普通臂没有任何这类约束。
- OCR 臂有 3 条评论引用了 diff 之外的文件（如 `flag_test.go, lib/dispatcher/env-http-proxy-agent.js, test/proxy-agent-headers-isolation.js, tests/test_misc.py`），普通臂为 0 条——说明两臂拿到的信息量不同。

## 必须一起读的限制

0. **成本只测到“交到手上的字节数”和固定输入的分词计数。** 普通臂任务文件合计 33882 字节；OCR 臂的固定输入（任务文件 + preview + rules + diff）合计 143400 字节。另用 Qwen 分词器测得固定输入 Token：普通臂 9185 vs OCR 臂 36268（3.95×，见上一节）。这不含 OCR 臂后续只读工具调用读进来的内容、官方 skill 正文、两臂的模型输出 Token 与墙钟时间——这些都没有采集。
1. **这不是 OCR 原生模式。** 原生模式需要给 OCR 配模型供应商；本次没有可用的付费通道，本地小模型跑原生模式时多个案例因工具调用协议失败，因此这里测的是 **delegation（委派）模式**：OCR 只负责选文件与给规则，审查由宿主模型完成。
2. **两臂输入并不对等。** 普通臂只拿到整份 diff、单轮、无工具；OCR 臂拿到 OCR 的文件选择 + 规则 JSON，并且可以只读地翻代码和 git 历史。差异同时包含“流程”和“信息量”，不能只归因于 OCR 本身。
3. **样本很小、只跑一次。** 12 个案例、6 个坏改动、单次运行，没有方差估计；差一两个案例就会改变排名。
4. **裁决是 LLM，不是人工金标准。** 裁决用另一个模型的独立上下文、要求给出 commit 处的代码证据，但裁决本身仍可能错；本报告不把它当作人工标注。
5. **主实验的 Token 与耗时未采集。** 运行审查的子代理没有返回用量，本报告不做主实验成本/时延结论；离线分词器的固定输入计数（见“固定输入 Token 成本”）只说明两臂固定提示词的量级差，不等于主实验的实际消耗。
6. **OCR 的选文件规则有覆盖缺口。** 纯文档改动（如 `node-dirty-unchanged-good`）OCR 选中 0 个文件，委派模式无从审查；测试文件默认被排除（`default_path`），所以 OCR 臂不审测试改动。
7. **OCR 臂的 coverage 字段是自报。** 至少一个案例自报的 `total_files` 与 OCR preview 的 `reviewable_count` 不一致，不应作为覆盖率证据。
8. **评论文本为转录。** 两臂评论由子代理最终消息转录成 JSON 文件，条数已逐条核对。

## 复现

见 [`../../README.md`](../../README.md)：先 `run/prepare_cases.py` 重建案例与真实 OCR preview/rule 输出，再把 `blind-assets/` 里的任务文件交给两臂各跑一次，然后 `run/make_adjudication.py` → 独立裁决 → `run/score.py`。
