# 更新日志

本项目遵循语义化版本；台账 schema 版本见 `plugin.json` 的 `schema_version`。

## [1.3.3] - 2026-12-22

- 开源整理：通用化安装说明与配置模板，移除本机固定路径与个人操作人。
- 新增 MIT 许可证、贡献指南、安全策略、CI 与 Issue / PR 模板。
- CLI、MCP、hook、台账 schema 与测试行为与 1.3.3 安装版一致。

## 历史版本（摘要）

- 1.3.x：幂等 `amend`、`repair` 末尾残行、`stats` 统计、固定位置 hook、UTF-8 输出、BOM 容忍、部分提交恢复与严格校验。
- 1.2.x：MCP STDIO 服务端、schema 2、生成物自愈渲染、未闭环区块。
- 1.0.x：独立台账 `harness-changelog`、两阶段 `begin` / `commit` / `abort`、追加式哈希链与 `verify`。