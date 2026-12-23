# ai-audit 真实开源改动门禁公开基准报告

- 生成时间：2026-12-23T22:09:02.106640+08:00 ｜ 类型：作者预录参考快照
- ai-audit commit：`05a9d24d181ab4bee5d17fa60b0740aaf868e939
` ｜ Python `3.12.9` / `win32` ｜ 总耗时 177.55s
- 运行环境工具链：go=`<SYSTEM_TEMP_ROOT>\ai-audit-go-toolchain\go\bin\go.exe`，node=`<SYSTEM_TEMP_ROOT>\.workbuddy\binaries\node\versions\22.23.4-6\node.exe`
- 判定方式：沙盒双跑测试 + 静态硬阻断门禁（无 LLM 裁判打分）；finalize 用固定确定性规则（不使用 test_changes_justification 豁免）
- 说明：本基准测量确定性改动门禁（沙盒测试 + 静态硬阻断）的可复现性，不证明 LLM 语义裁判或主观评分的准确率，也未使用人工金标准盲测。

## 汇总指标

| 指标 | 数值 |
|---|---:|
| 有效计分案例 / 因环境未复现或缺工具链被排除 | 12 / 0 [] |
| 好改动放行率 | 1.0 (6/6) |
| 好改动误拒率（假阳性） | 0.0 |
| 坏改动抓出率 | 1.0 (6/6) |
| 坏改动漏放率（假阴性） | 0.0 |
| 门禁结论与独立 ground truth 一致率 | 1.0 (12/12) |
| 全部预期结果完全吻合（且无排除项） | True |

## 分语言表现（仅含已计分案例）

| 语言 | 计分案例 | 好改动放行 | 坏改动抓出 | 门禁与独立基准一致 |
|---|---:|---:|---:|---:|
| go | 2 | 1/1 | 1/1 | 2/2 |
| javascript | 3 | 2/2 | 1/1 | 3/3 |
| python | 7 | 3/3 | 4/4 | 7/7 |

## 逐案例明细

| case_id | 语言 / 场景 | 预期 | 判定 | before/after 退出码 | 捕获回归数 / 基准新增失败数 | 独立基准复现 | 门禁与基准一致 | 端到端耗时 |
|---|---|---|---|---|---|---|---|---:|
| tomli-good | python/standard | 好（应放行） | approve | 0/0 | 0+0 包 / 0 | True | True | 7.449s |
| tomli-bad | python/standard | 坏（应拒绝） | reject | 0/1 | 1+0 包 / 1 | True | True | 4.915s |
| packaging-good | python/standard | 好（应放行） | approve | 0/0 | 0+0 包 / 0 | True | True | 9.196s |
| packaging-bad | python/standard | 坏（应拒绝） | reject | 0/1 | 4+0 包 / 4 | True | True | 8.801s |
| click-good | python/standard | 好（应放行） | approve | 0/0 | 0+0 包 / 0 | True | True | 4.742s |
| click-bad | python/standard | 坏（应拒绝） | reject | 0/1 | 9+0 包 / 9 | True | True | 4.294s |
| pflag-good | go/standard | 好（应放行） | approve | 0/0 | 0+0 包 / 0 | True | True | 3.886s |
| pflag-bad | go/standard | 坏（应拒绝） | reject | 0/1 | 1+1 包 / 1 | True | True | 3.837s |
| node-dirty-unchanged-good | javascript/dirty_baseline | 好（应放行） | approve | 1/1 | 0+0 包 / 0 | True | True | 17.092s |
| node-dirty-fix-good | javascript/dirty_baseline | 好（应放行） | approve | 1/0 | 0+0 包 / 0 | True | True | 10.993s |
| node-dirty-proxy-revert-bad | javascript/dirty_baseline | 坏（应拒绝） | reject | 1/1 | 4+0 包 / 4 | True | True | 11.281s |
| tomli-test-tamper-bad | python/test_tamper | 坏（应拒绝） | reject | 0/0 | 0+0 包 / 1 | True | True | 6.735s |
