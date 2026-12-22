# 贡献指南

欢迎提交 Issue 与 Pull Request。

## 开发环境

- Python 3.9+，零第三方运行时依赖
- 推荐 PowerShell 7 或 bash

## 本地检查

```powershell
python tests\test_plugin.py
python scripts\oc_log.py --help
```

提交前请确保测试全部通过。

## 约束

- 保持零第三方依赖；仅使用 Python 标准库。
- 不得破坏只追加哈希链、schema 2 兼容、`list/show/stats/doctor/verify` 的只读语义，以及 `repair` 仅处理末尾残行的边界。
- 新增 CLI / MCP 参数时同步更新 `SKILL.md`、`plugin.json`（如涉及元数据）与测试。
- 任何写入说明、测试数据或示例时，不得包含真实操作人、私人路径、台账、密钥或 Cookie。
- Windows 下要求 UTF-8 输出；不要依赖控制台代码页。
- 提交 PR 时说明动机、行为变化、测试结果与是否影响现有台账兼容性。

## 提交信息

使用简洁的祈使句说明改动，例如 `fix: reject BOM-prefixed partial tail` 或 `feat: add stats --json`。