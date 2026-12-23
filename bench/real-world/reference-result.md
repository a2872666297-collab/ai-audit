# ai-audit 真实开源改动门禁公开基准报告

- 生成时间：2026-12-23T21:32:49.610209+08:00 ｜ 类型：作者预录参考快照
- ai-audit commit：`2292b288ffb0e9fa3eef603dca8d703aea2f0745
` ｜ Python `3.12.9` / `win32` ｜ 总耗时 87.37s
- 判定方式：沙盒双跑测试（无 LLM 裁判打分）；finalize 用固定规则 `verify_passed 且无硬阻断才 approve，否则 reject`
- 说明：本基准测量确定性沙盒门禁与声明规则的可复现性，不证明 LLM 语义裁判或主观评分的准确率，也未使用人工金标准盲测。

## 汇总指标

| 指标 | 数值 |
|---|---:|
| 有效计分案例 / 因环境未复现被排除 | 6 / 0 [] |
| 好改动放行率 | 1.0 (3/3) |
| 好改动误拒率（假阳性） | 0.0 |
| 坏改动抓出率 | 1.0 (3/3) |
| 坏改动漏放率（假阴性） | 0.0 |
| 沙盒门禁结论与独立 ground truth 一致率 | 1.0 (6/6) |
| 全部预期结果完全吻合 | True |

## 逐案例明细

| case_id | 类型 | 判定 | before/after 退出码 | 捕获回归数 / 基准新增失败数 | ground truth 复现 | 门禁与基准一致 | 端到端耗时 |
|---|---|---|---|---|---|---|---:|
| tomli-good | good | approve | 0/0 | 0 / 0 | True | True | 4.913s |
| tomli-bad | bad | reject | 0/1 | 1 / 1 | True | True | 4.894s |
| packaging-good | good | approve | 0/0 | 0 / 0 | True | True | 8.78s |
| packaging-bad | bad | reject | 0/1 | 4 / 4 | True | True | 9.986s |
| click-good | good | approve | 0/0 | 0 / 0 | True | True | 4.313s |
| click-bad | bad | reject | 0/1 | 9 / 9 | True | True | 4.2s |
