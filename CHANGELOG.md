# 更新日志

本项目遵循语义化版本；台账 schema 版本见 `plugin.json` 的 `schema_version`。

## [未发布]

- 修复测试在 Python 3.9 下使用 `Path.write_text(..., newline=...)` 导致的 `TypeError`，改用兼容 3.9+ 的文件写入方式。
- 修复 Windows 非 UTF-8 代码页下测试用 `text=True` 解码 CLI 输出触发的 `UnicodeDecodeError`（子进程输出与输入统一显式按 UTF-8 处理），并规范化 Windows 8.3 短路径下的测试路径比较。
- 修复 Windows 8.3 短路径下 `backup` 的“目标位于台账内”校验因短/长路径不一致被绕过的问题，备份目标改为解析后的规范路径再比较。
- CI：Ubuntu 26.04 runner 不提供 Python 3.9，将 Python 3.9 任务固定到 `ubuntu-24.04`，并保留 `ubuntu-latest` 的 Python 3.12 覆盖；补充 `workflow_dispatch` 手动触发。
- CI：升级到 `actions/checkout@v5` 与 `actions/setup-python@v6`，消除 Node.js 20 弃用告警。
- 已在本地 Python 3.9.13 与 3.12.10 于 UTF-8 模式开启和关闭两种环境下跑通 120 项测试。
- CI：Windows 任务保持 runner 默认代码页与 8.3 短路径环境，用于持续覆盖上述兼容性修复。

## [1.3.4] - 2026-12-22

- 跨平台兼容：配置文件支持 UTF-16 LE/BE 与 UTF-8 BOM；`log_home`、`openclaw_home`、`OPENCLAW_CHANGELOG_HOME`、`OPENCLAW_HOME` 及 `--location` / `--settings` / `--dest` 支持 `~`、`$VAR`、`${VAR}`、`%VAR%` 与相对路径（配置内相对路径相对配置文件目录）。
- hook 路径展开统一支持 `~`、`$VAR`、`${VAR}` 与 `%VAR%`（非 Windows 下 `%TEMP%` 回退系统临时目录）。
- `bin/oc-log.ps1` 自动探测 `python` / `python3` / `py`，可用 `OC_LOG_PYTHON` 指定解释器。
- CI 扩展为 Ubuntu / Windows / macOS × Python 3.9 / 3.12 矩阵；新增跨平台配置/路径回归测试。

## [1.3.3] - 2026-12-22

- 开源整理：通用化安装说明与配置模板，移除本机固定路径与个人操作人。
- 新增 MIT 许可证、贡献指南、安全策略、CI 与 Issue / PR 模板。
- CLI、MCP、hook、台账 schema 与测试行为与 1.3.3 安装版一致。

## 历史版本（摘要）

- 1.3.x：幂等 `amend`、`repair` 末尾残行、`stats` 统计、固定位置 hook、UTF-8 输出、BOM 容忍、部分提交恢复与严格校验。
- 1.2.x：MCP STDIO 服务端、schema 2、生成物自愈渲染、未闭环区块。
- 1.0.x：独立台账 `harness-changelog`、两阶段 `begin` / `commit` / `abort`、追加式哈希链与 `verify`。
