# 参与贡献 / Contributing

感谢你愿意改进 ai-audit。开始前请先读 [`AGENTS.md`](AGENTS.md) 的角色、硬边界与门禁约定；本仓库本身也按这套规程维护。

## 开发环境

```bash
git clone https://github.com/a2872666297-collab/ai-audit.git
cd ai-audit
python -m pip install pytest pytest-xdist
python -m pytest -q
python tools/auditkit.py opensource        # 只读演练；blocking 必须为 0
```

## 改动原则

- **最小必要**：只改与问题直接相关的文件，不做无关重构、格式化或风格统一。
- **核心零第三方依赖**：`tools/auditlib/` 的确定性能力只用 Python 标准库；测试可用 `pytest`。
- **不削弱测试**：新增行为补回归测试；不要把已有断言删掉或放宽来换取通过。
- **规则变更走受控流程**：`rubric/`、`learning/glossary.jsonl`、`learning/lessons.jsonl` 不直接手改；按 [`docs/专项规程.md`](docs/专项规程.md) 的 `intake` 候选 → 核验 → 沙盒 → 非作者复核 → 合并流程处理。
- **不提交敏感信息**：不要提交密钥、真实用户数据、私有路径或 `.env`；测试里的假密钥用明显占位符或运行时拼接。
- **诚实报告**：未运行的测试、未验证的范围、拿不到的数字如实写 `unknown` / 未验证，不编造结果。

## 本地自审

非平凡改动建议先用本仓库自己的 `review-change` 走一遍：

```bash
python tools/ai_bridge.py review-change collect --target . --goal "..." --author "<你>" --allowed-paths <改动的确切文件...>
python tools/ai_bridge.py review-change verify --cr-id <cr_id> --command "python -m pytest -q -m 'not e2e'" --approve "<确认人>"
python tools/ai_bridge.py review-change adjudicate --cr-id <cr_id>
```

改动评审的完整说明见 [`docs/SARIF与GitHubAction.md`](docs/SARIF与GitHubAction.md) 与 `ai-audit` 技能（`/ai-audit`）。

## Pull Request 约定

- 一个 PR 聚焦一个主题，说明动机、行为变化与验证方式；关联相关 Issue。
- 在 PR 描述里写清已运行哪些命令、结果如何、哪些没验证。
- 涉及外部知识时附一手来源；不要把二手观点直接写进规则。
- 等待 CI（Ubuntu/Windows × Python 3.12/3.14）与维护者复核；合并由维护者决定。

## 安全问题

不要用公开 Issue 报告未修复的漏洞或贴出密钥；请按 [`SECURITY.md`](SECURITY.md) 私下报告。

## 许可证

提交贡献即表示你同意以本仓库的 [`MIT License`](LICENSE) 发布你的贡献。
