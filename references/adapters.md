# 安装与适配

## 通用 CLI / 指令型 harness

运行 `python scripts/oc_log.py install --harness generic --print` 取得带绝对路径的指令块。支持写入 `AGENTS.md` 的 harness 可显式执行：

```text
python scripts/oc_log.py install --harness generic --apply --settings <AGENTS.md 路径>
```

安装器只更新插件标记块；已有内容先备份。没有命令执行能力的 harness 需按 `SKILL.md` 流程调用其可用工具，不能宣称物理阻断。

## Claude Code 类阻断 hook

```text
python scripts/oc_log.py install --harness claude-code --print
python scripts/oc_log.py install --harness claude-code --apply --settings <settings.json 路径>
```

生成的适配器处理 `PreToolUse`、`PostToolUse`、`PostToolUseFailure`。前置登记失败返回退出码 2；支持该约定的 harness 会阻断工具。安装器保留既有 hook，并按完整命令去重。

自动文件工具识别 `file_path`、`path`、`notebook_path`，仅处理 OpenClaw 主目录内的路径。shell 中明确的只读 OpenClaw 命令直接放行；其他涉及 OpenClaw 的 shell 命令按写操作登记，目标无法静态确定时写 `<shell-command-target>`，不伪造文件路径。不支持 `tool_use_id` 的写事件会被拒绝，因为前后事件无法可靠关联。

## MCP stdio

```text
python scripts/oc_log.py install --harness mcp --print
python scripts/oc_log.py install --harness mcp --apply --settings <MCP JSON 配置路径>
```

MCP 进程只监听标准输入输出，不开放网络端口。客户端调用 `openclaw_log_begin` / `commit` / `abort`；`isError=true` 表示硬门未通过。

## 操作人配置

优先级固定为：显式参数 > `OPENCLAW_HARNESS_NAME` > 插件 `config.json` 的 `operator`。可选 `OPENCLAW_HARNESS_VERSION` 提供版本。缺失时拒绝登记。

## 独立日志策略

显式 `--location`、`OPENCLAW_CHANGELOG_HOME` 或配置 `log_home` 属于用户指定位置。显式位置若指向旧台账会冲突退出，不会混入旧记录。

没有显式位置时，先找本插件 marker；找到唯一插件台账则复用，多个则报歧义。发现旧 `changelog` 而没有插件台账时，选择 OpenClaw 主目录下的 `harness-changelog`。既有点位全部保持只读。

全盘扫描只检查 marker 和 `ledger.jsonl` 字段，不读取业务文件；默认最大深度 10、120 秒，跳过系统目录、依赖目录、临时目录、链接和 reparse point。扫描不完整时不会自动判定“无点位”。

## 故障恢复

事件追加成功而生成物写入失败时，CLI 返回 `persisted=true`。运行 `oc-log render --location <路径>` 后重新 `verify`。`commit` 与 `abort` 要求已有 `begin`，不会新建台账；相同内容和 `op_id` 的重复回调幂等返回，内容不同则拒绝。

写入过程中断电或进程被杀，`ledger.jsonl` 末尾可能留下无换行的半行。此时写入会返回 `archive_invalid`（不再误报 `location_unresolved`），运行 `oc-log repair --location <路径> --dry-run` 检查，再运行 `oc-log repair --location <路径>` 修复：原始 ledger 逐字节备份到 `evidence/ledger-partial-tail-*.bak`，截断残行后重建文档并严格 `verify`，校验失败会还原原始 ledger。中间行损坏、带换行的坏行、哈希链断裂一律返回 `repair_refused`，不会被自动丢弃。`amend` 相同 `op_id` 与相同内容重试幂等返回；若上次只写了 `begin`，重试会补写 `commit`。

## 完整性与维护

- `verify` 重算 `p`/`h` 哈希链：改写字段、删除中间事件、重排都会失败，并指出第几条。
- `doctor --stale-hours N` 列出未闭环操作与超期项；`--strict` 在超期时以退出码 3 结束，适合接 CI 或 cron。
- schema 1 台账在首次写入前自动迁移：原 `ledger.jsonl` 复制到 `migrations/`，升级 marker 与 schema，重建链后再校验。链已损坏或链字段只覆盖部分事件时拒绝迁移，避免把篡改内容重新"洗白"。
- 日报和索引的追加渲染只写内容发生变化的目标文件，避免每次登记都重写全部历史日报。
- 台账与插件 JSON 读取容忍 UTF-8 BOM；记录字段拒绝 U+0085、U+2028、U+2029 等行分隔符，避免一条事件被劈成多行。
- `install --apply` 先合并校验、后备份写入；合并失败不改配置、不留备份文件。已有 hook 条目（含缺少 `hooks` 或空数组的条目）原样保留。
