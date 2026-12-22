# openclaw-change-log

> OpenClaw 改动日志硬门：在任何写入 OpenClaw 之前先 `discover` → `begin`，修改完成后 `commit` / 失败 `abort`，再用 `verify` 校验独立台账、操作人署名与追加式哈希链。

<p>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue.svg"></a>
  <img alt="Python" src="https://img.shields.io/badge/python-%3E%3D3.9-3776ab.svg">
  <img alt="Dependencies" src="https://img.shields.io/badge/dependencies-0-10b981.svg">
  <img alt="Schema" src="https://img.shields.io/badge/schema-2-6366f1.svg">
</p>

这是一个零第三方依赖的 Python 工具，由 CLI、Skill 指令、MCP STDIO 服务端、Claude Code / 通用 harness hook 适配器组成。它把“谁在什么时候、为什么、改了 OpenClaw 的哪些文件、如何验证和回滚”记录到独立台账，日报与索引完全由台账生成。

## 为什么需要它

- **只追加哈希链**：每条事件带 `p`（上一条摘要）与 `h`（本条摘要）；改写字段、删除中间事件或重排都会让 `verify` 失败。
- **两阶段操作**：`begin` 登记意图，`commit` 填写证据、回滚方法与验证结果；失败或回滚用 `abort` 留下终态。未闭环操作在 `doctor` 与 `INDEX.md` 中可见。
- **拒绝匿名**：操作人按 `--operator` → `OPENCLAW_HARNESS_NAME` → `config.json` 的 `operator` 解析；不会伪署名给历史 harness。
- **独立台账**：不在 OpenClaw 的 `~/.openclaw` 里混写旧 `changelog`；默认写入 `~/.openclaw/harness-changelog`，也可显式指定位置。
- **写错只追加更正**：`amend` 追加 `type=DOC` 的更正记录，绝不修改历史；按 `op_id` 幂等。
- **可修复末端残行**：写入被中断留下半行时，`repair` 只处理“末尾无换行且残段不是合法事件”的唯一情况，逐字节备份后截断并重建校验；其他损坏一律拒绝。
- **可接入 harness**：支持 Claude Code 阻断型 PreToolUse / PostToolUse / PostToolUseFailure hook、通用指令型适配、MCP STDIO 工具与 CLI。
- **可与可视化控制台联动**：[深忆 DeepMemory](https://github.com/mika0568/deepmemory) 的“改动日志”页只读展示本台账、操作阶段与哈希链状态。

## 安装

前置条件：Python 3.9+，无需安装任何第三方包；Windows、macOS、Linux 通用。

```bash
git clone https://github.com/mika0568/openclaw-change-log.git
cd openclaw-change-log
cp config.example.json config.json
# 编辑 config.json，把 operator 改成你的 harness / 操作人名称
python3 scripts/oc_log.py --help      # Windows 可用 python scripts\oc_log.py --help
```

Windows 也可使用 `bin\oc-log.ps1`（自动探测 `python` / `python3` / `py`，或通过 `OC_LOG_PYTHON` 指定解释器）；POSIX 可直接运行 `bin/oc-log`。

或通过插件目录使用：把仓库放在你的 harness 能加载 Skill 的位置，并让 `config.json` 对本机可读。`plugin.json` 声明了 Skill、CLI、MCP 与 hook 入口。

配置字段：

| 键 | 说明 |
| --- | --- |
| `operator` | 默认操作人署名（必填，禁止匿名登记） |
| `log_home` | 默认台账目录；留空时依次读取 `OPENCLAW_CHANGELOG_HOME`、`~/.openclaw/harness-changelog` |
| `openclaw_home` | OpenClaw 主目录；留空时读取 `OPENCLAW_HOME` 或 `~/.openclaw` |

配置读取仓库根目录的 `config.json`；也可用环境变量 `OPENCLAW_CHANGELOG_CONFIG` 指向独立配置文件。`config.json` 已被 `.gitignore` 忽略，不要提交真实操作人或私人路径。

兼容性细节：

- 配置文件支持 UTF-8、UTF-8 BOM、UTF-16 LE/BE。
- `log_home`、`openclaw_home` 与 `OPENCLAW_CHANGELOG_HOME`、`OPENCLAW_HOME`、`--location`、`--settings`、`--dest` 支持绝对路径、相对路径（配置内相对配置文件目录，命令行/环境变量相对当前目录）、`~`、`$VAR`、`${VAR}` 与 `%VAR%`。
- hook 路径展开统一支持上述变量形式；未定义的环境变量保持原样（`%TEMP%` / `%TMP%` 在非 Windows 系统回退到系统临时目录）。
- 台账 `ledger.jsonl` 仍严格要求 UTF-8，不因兼容性放宽哈希链校验。

## 快速开始

```powershell
# 1. 在任何修改前发现/选择台账位置
python scripts\oc_log.py discover --auto-select

# 2. 登记操作意图（返回 op_id）
python scripts\oc_log.py begin --title "修改配置" --detail "具体键位和值" `
  --files "C:\Users\you\.openclaw\openclaw.json" --reason "触发需求" --op-id "task-unique-id"

# 3. 执行你的修改

# 4. 成功后闭环（失败则用 abort）
python scripts\oc_log.py commit --op-id "task-unique-id" `
  --evidence "备份或工具事件" --rollback "可执行恢复步骤" --verification "命令和结果"
python scripts\oc_log.py abort --op-id "task-unique-id" --reason "修改失败并已回滚"

# 5. 校验哈希链与生成物
python scripts\oc_log.py verify --location "已选日志目录"
```

查看与维护：

```powershell
python scripts\oc_log.py list --open --limit 20
python scripts\oc_log.py list --type PLUGIN --grep "tailscale"
python scripts\oc_log.py show --op-id "task-unique-id"
python scripts\oc_log.py stats --location "已选日志目录"
python scripts\oc_log.py doctor --location "已选日志目录" --stale-hours 24 --strict
python scripts\oc_log.py amend --op-id "更正-1" --ref "OC-20261215-01" --detail "正确值" --reason "原记录写错"
python scripts\oc_log.py repair --location "已选日志目录" --dry-run
python scripts\oc_log.py repair --location "已选日志目录"
python scripts\oc_log.py migrate --location "已选日志目录"
```

CLI 的 `begin`、`commit`、`abort`、`amend` 都会先做台账完整性校验；台账或哈希链损坏时拒绝追加。`list` / `show` / `stats` / `doctor` / `verify` 是只读的，锁文件不存在时不创建、不加锁。

## 接入 harness

```powershell
# 打印当前 harness / MCP / Claude Code 配置（不改文件）
python scripts\oc_log.py install --harness claude-code --print
python scripts\oc_log.py install --harness mcp --print
python scripts\oc_log.py install --harness generic --print

# 备份并合并写入 OpenClaw 配置
python scripts\oc_log.py install --harness claude-code --apply
```

- `install --apply` 先完成配置合并与校验，再生成备份并写入；合并失败不会覆盖既有配置，也不会留下 `.bak`。
- hook 命令会把台账位置固定进参数（`--location … --no-deep`），不再依赖当前目录或每次扫描磁盘。
- hook 绝不自动创建台账：位置不存在或 marker 不匹配时返回 `archive_not_initialized` 并阻断。
- hook 退出码：`pre` 失败返回 2 阻断写入；`post` / `failure` 失败只写 stderr 并返回 0，避免把已经成功的工具误判为失败。
- 只有支持阻断型 PreToolUse 的 harness 能物理阻止未登记修改；纯指令型 harness 依靠 Skill 硬门流程，不宣称能拦截绕过指令的写操作。

MCP 服务端：

```powershell
python scripts\mcp_server.py
```

提供 `openclaw_log_discover`、`openclaw_log_init`、`openclaw_log_begin`、`openclaw_log_commit`、`openclaw_log_abort`、`openclaw_log_verify`、`openclaw_log_doctor`、`openclaw_log_render`、`openclaw_log_backup`、`openclaw_log_list`、`openclaw_log_show`、`openclaw_log_stats`、`openclaw_log_amend`、`openclaw_log_repair`、`openclaw_log_migrate`。工具返回 `isError=true` 时不得继续修改。

适配说明与完整流程见 [SKILL.md](SKILL.md) 与 [references/adapters.md](references/adapters.md)，台账字段格式见 [references/TEMPLATE.md](references/TEMPLATE.md)。

## 测试

```powershell
python tests\test_plugin.py
```

测试套件零第三方依赖，默认通过 `OPENCLAW_CHANGELOG_CONFIG` 指向临时不存在的配置文件，不会读写安装点的生产台账。

## 目录结构

```text
openclaw-change-log/
├─ SKILL.md                    # 硬门流程与完整命令参考
├─ plugin.json                 # 插件元数据与入口声明
├─ config.example.json         # 通用配置模板
├─ scripts/
│  ├─ oc_log.py                # CLI、台账引擎、hook、install、repair、migrate
│  └─ mcp_server.py            # MCP STDIO 服务端
├─ bin/                        # oc-log / oc-log.ps1 启动器
├─ adapters/claude-code/       # Claude Code hook 适配声明
├─ references/                 # 适配指南、AGENTS 模板、台账格式
└─ tests/test_plugin.py        # 自动化测试
```

## 安全与隐私

台账会记录文件路径、变更说明、证据与验证结果。不要在其中写入 API key、Cookie、密码或 ticket；`begin` 会拒绝明显疑似密钥的内容。漏洞报告方式见 [SECURITY.md](SECURITY.md)。

## 许可证

[MIT](LICENSE) © 2026 mika0568