---
name: openclaw-change-log
description: OpenClaw 改动日志硬门。凡用户提到 OpenClaw / openclow / .openclaw / openclaw.json 的修改、安装、卸载、升级、配置、插件、技能、脚本、网关、通道、回滚或故障处理，或准备写入 .openclaw 目录下任何文件，必须先加载本技能并执行 discover/begin；修改成功后 commit，失败 abort。独立台账、操作人署名、哈希链校验。
---

# OpenClaw Change Log

## 安装点与自动调用

本仓库是通用的 OpenClaw 改动日志插件（CLI + Skill + MCP + Hook），不硬编码本机路径：

- 操作人：`--operator` > `OPENCLAW_HARNESS_NAME` > `config.json` 的 `operator`
- 默认台账：`--location` > `OPENCLAW_CHANGELOG_HOME` > `config.json` 的 `log_home` > `~/.openclaw/harness-changelog`
- OpenClaw 主目录：`OPENCLAW_HOME` > `config.json` 的 `openclaw_home` > `~/.openclaw`

**触发时机**：当前会话一旦出现下列任一意图，必须在第一次写入或执行写型命令之前加载本技能，并按“硬门流程”执行 `discover` → `begin` → 修改 → `commit`/`abort` → `verify`：

- 修改、安装、卸载、升级 OpenClaw 本体或其插件、技能、脚本、网关、通道；
- 修改 `openclaw.json`、`~/.openclaw`（或 `OPENCLAW_HOME`）下的配置、数据或运行文件；
- 回滚、修复、排障中需要写入 OpenClaw 文件或改变其运行状态；
- 用户直接下达“改 OpenClaw / 改 openclaw 配置 / 装这个插件 / 回滚”等命令。

只读查询（读取配置、查看日志、`doctor`/`verify`、解释概念）不触发 `begin`。不得先修改后补日志；即使用户催得急，也先登记再动手。

## 硬门流程

1. 在任何修改前执行 `discover`。优先使用用户给出的位置；否则复用本插件已建立的独立台账。发现旧 `changelog` 时不复用、不改写，初始化 `harness-changelog` 独立台账。无点位时读取可写候选，由当前智能体选择并写明理由。
2. 在任何修改前执行 `begin`。命令失败、位置冲突、扫描不完整或操作人缺失时，停止修改。保存输出中的 `op_id`。
3. 执行原始修改。
4. 成功后用同一 `op_id` 执行 `commit`，填写真实证据、回滚方法和验证结果；失败或回滚后执行 `abort`。
5. 执行 `verify`。校验失败时先运行 `render` 修复生成物，再重新校验；不手改日报或索引。

## CLI

将 `<OC_LOG>` 替换为本技能 `scripts/oc_log.py` 的绝对路径。

```powershell
python <OC_LOG> discover --auto-select
python <OC_LOG> begin --title "修改配置" --detail "具体键位和值" --files "C:\path\openclaw.json" --reason "触发需求" --op-id "任务内唯一值"
python <OC_LOG> commit --op-id "同一值" --evidence "备份或工具事件" --rollback "可执行恢复步骤" --verification "命令和结果"
python <OC_LOG> verify --location "已选日志目录"
python <OC_LOG> doctor --location "已选日志目录" --stale-hours 24
python <OC_LOG> list --open --limit 20
python <OC_LOG> list --type PLUGIN --grep "tailscale"
python <OC_LOG> show --op-id "任务内唯一值"
python <OC_LOG> stats --location "已选日志目录"
python <OC_LOG> amend --op-id "更正-1" --ref "OC-20261215-01" --detail "正确值" --reason "原记录写错"
python <OC_LOG> repair --location "已选日志目录" --dry-run
python <OC_LOG> repair --location "已选日志目录"
```

`list` 按操作聚合，支持 `--op-id`、`--operator`、`--status`、`--type`、`--grep`、`--open`、`--since`、`--until`、`--limit`，默认表格输出，加 `--json` 取结构化结果。`grep` 在标题、变更、原因、op_id 和文件路径里做不区分大小写的子串搜索。`show` 用 `--op-id` 或事件 `--id` 查看该操作的全部阶段事件。`stats` 给出类型、操作人、文件分布与改动最多的文件。三者省略 `--location` 时按 `OPENCLAW_CHANGELOG_HOME`、`config.json`、标准点位依次定位，不触发全盘扫描。

**记录写错了用 `amend`，不要改台账。** `amend --op-id <新的> --ref <原事件编号或 op_id> --detail … --reason …` 会追加一条 `type=DOC` 的 begin+commit，标明“更正了哪条、为什么”。它只能更正已闭环的操作；未闭环的应补 `commit` 或 `abort`。历史事件逐字节不动，链照常校验。`amend` 和 `begin`/`commit` 一样先过台账完整性校验：台账或哈希链损坏时拒绝追加（`archive_invalid`），生成物漂移会先自动重建；更正内容在落盘前整体校验（含敏感值检查），不会留下半条未闭环更正。`amend` 按 `op_id` 幂等：相同内容重试直接返回原事件编号（`idempotent=true`），不会报 `duplicate_operation`；若上次只落盘了 `begin`，同一 `op_id` 相同内容重试会补写 `commit`（`resumed=true`）；同 `op_id` 内容不同才拒绝。MCP 调用时登记来源记为 `mcp-amend`，CLI 记为 `cli-amend`。

操作人按 `--operator`、`OPENCLAW_HARNESS_NAME`、`config.json` 的 `operator` 依次解析。不得匿名登记，不得把历史记录伪署名给当前 harness。

## 完整性与维护

- 每条事件带 `p`（上一条摘要）与 `h`（本条摘要），构成只追加哈希链。`verify` 会重算链；改写任一字段、删除中间事件或重排都会导致校验失败。
- `verify` 返回 `ledger_ok`、`doc_ok`、`chain_ok` 三态：生成物漂移（`doc_ok=false`）不算台账损坏，下一次写入会自动 `render` 自愈；只有 `ledger_ok=false` 或 `chain_ok=false` 才拒绝追加。
- `doctor` 输出未闭环操作、超期未闭环操作、操作人分布和链状态；`--strict` 在存在超期操作时以退出码 3 结束。超期判定用精确小时数，展示值才四舍五入。台账出现 `HookHarness`、`UnitTestHarness` 等测试操作人时进入 `warnings`。
- `INDEX.md` 含“未闭环操作”区块，可直接看出哪些 `op_id` 只有 `begin` 没有终态。
- 测试或维护时可把环境变量 `OPENCLAW_CHANGELOG_CONFIG` 指向独立配置文件；测试套件默认把它指向不存在的临时文件，避免读取安装点的生产 `config.json`。
- schema 1 台账在第一次写入前自动 `migrate`：先备份原 `ledger.jsonl` 到 `migrations/`，再补链并升级 marker；链已损坏时拒绝迁移。
- hook 以 UTF-8 读取 stdin，遇到本地代码页输入回退 `gb18030`；同一 `session+tool_use_id` 的 `pre`/`post`/`failure` 重试按幂等处理，不因文件指纹变化产生假冲突。
- `install` 生成的 matcher 覆盖 `Write|Edit|MultiEdit|NotebookEdit|Bash|PowerShell|pwsh`，并把台账位置固定进命令（`--location … --no-deep`）：hook 不再依赖当前目录，也不会在每次工具调用里扫描磁盘。
- hook 命令的转义风格由 `install --shell` 决定：默认 `cmd` 走 `subprocess.list2cmdline`（cmd.exe / sh 可直接执行）；`--shell pwsh` 输出 `& '…'` 形式，供 PowerShell 直接执行（PowerShell 里以引号开头的字符串是表达式，不加 `&` 会报语法错误）。
- hook 绝不自建台账：位置不存在或 marker 不匹配时直接报 `archive_not_initialized` 并阻断，避免历史被切到一个空目录。
- hook 的退出码语义：`pre` 失败返回 2（阻断写入），`post`/`failure` 失败只写 stderr 并返回 0——已经成功的工具不能因为日志写失败被改判为失败。
- `list`/`show`/`stats`/`doctor`/`verify` 是只读的：锁文件不存在时不创建、不加锁，也不在无关目录里留下 `.oc-log.lock`；读取命令只丢弃末尾写了一半的残行，若最后一行本身是完整事件（只是缺了结尾换行）仍照常计入，而 `verify` 仍然严格解析，残行会判失败。
- 表格、Markdown、统计等文本输出与 JSON 输出一样统一按 UTF-8 字节流写出，不依赖 Windows 控制台代码页，标题含表情符号等字符也不会报编码错误。
- `backup` 不会覆盖已存在的目标文件：目标路径已有文件时直接报错，原文件保持不动；只清理本次新建失败的残留压缩包。
- 记录字段拒绝换行、控制字符、代理区字符，以及 U+0085、U+2028、U+2029 这类会被当作换行的不可见分隔符：它们若写进 `ledger.jsonl`，会把一条 JSON 事件劈成多行导致台账无法解析。读取台账只按 `\n` 分行。
- 台账与插件自己的 JSON 文件读取时容忍文件头的 UTF-8 BOM（Windows 记事本或旧版 PowerShell 另存后常见），包括 `config.json`，BOM 不计入内容校验。
- `begin` 是唯一可能初始化新台账的写命令：字段先整体预校验（标题为空、含控制字符、`op_id` 非法、类型未知、含疑似密钥等），不通过就直接报错，不在磁盘上留下空台账。`commit`/`abort` 只作用于已存在的台账，位置写错时返回 `archive_not_initialized`，不会新建空台账或污染全盘点位发现。
- `commit`/`abort` 未显式提供 `session`、`operator-version` 时沿用同 `op_id` 的 `begin` 记录，不丢溯源信息；`title`/`detail`/`files`/`reason`/`target`/`type` 同样沿用。
- 写入中断（断电、进程被杀）可能在 `ledger.jsonl` 末尾留下无换行的半行。此时写入返回 `archive_invalid` 并给出具体解析错误（不再误报“日志位置尚未确定”）。用 `repair --dry-run` 检查、`repair` 修复：只处理“末尾无换行且残段不是合法事件”这一种情况，原始 ledger 逐字节备份到 `evidence/ledger-partial-tail-*.bak`，截断后重建文档并严格 `verify`，校验失败自动还原原始 ledger。带换行的坏行、中间行损坏、残行前哈希链已断一律 `repair_refused`，绝不静默丢数据。
- `install --apply` 先完成配置合并与合法性校验，再生成备份并写入；合并失败时既有配置原样保留，也不留下 `.bak` 文件。hook 合并会保留既有条目，包括没有 `hooks` 字段或 `hooks` 为空数组的条目。

## MCP

启动 `scripts/mcp_server.py`。使用 `openclaw_log_begin`、`openclaw_log_commit`、`openclaw_log_abort` 完成同一状态机；`openclaw_log_doctor` 只读诊断；`openclaw_log_list`、`openclaw_log_show`、`openclaw_log_stats` 查询与统计；`openclaw_log_amend` 追加更正（来源记 `mcp-amend`）；`openclaw_log_repair` 修复末尾残行；`openclaw_log_migrate` 升级 schema 1 台账。MCP 工具返回 `isError=true` 时不得继续修改。

## 适配与边界

读取 `references/adapters.md` 获取通用指令、Claude Code hook 与 MCP 的安装方式。只有支持阻断型 PreToolUse 的 harness 能物理阻止未登记修改；纯指令型 harness 依靠本硬门流程，不宣称能拦截绕过指令的写操作。shell 自动适配只覆盖可识别的 OpenClaw 目标和命令，复杂命令由智能体显式调用 CLI/MCP。

台账格式见 `references/TEMPLATE.md`。`ledger.jsonl` 只追加；日报和索引完全由台账生成。
