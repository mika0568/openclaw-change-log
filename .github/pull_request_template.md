## 改动说明

请说明改了什么、为什么改，以及是否影响现有台账兼容性。

## 自检

- [ ] 保持零第三方依赖（仅 Python 标准库）
- [ ] 未修改 `ledger.jsonl` 历史事件，未破坏哈希链与 schema 2 兼容
- [ ] 已运行 `python -m py_compile scripts/oc_log.py scripts/mcp_server.py`
- [ ] 已运行 `python tests/test_plugin.py`
- [ ] 已同步更新 `SKILL.md` / `README.md` / `plugin.json`（如涉及命令或元数据）
- [ ] 未包含真实台账、私人路径、操作人或密钥

## 备注

测试输出摘要或其他说明。