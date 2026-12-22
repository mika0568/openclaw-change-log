<!-- openclaw-change-log:start -->
## OpenClaw 改动日志硬门

对 OpenClaw 做任何写入、编辑、删除、移动、安装、升级、配置或回滚前，必须先运行：

`python "{OC_LOG}" begin --op-id "<本次任务唯一值>" --title "<标题>" --detail "<具体改动>" --files "<影响文件>" --reason "<原因>"`

`begin` 失败、位置未决、扫描不完整或操作人缺失时，不得修改。成功后使用同一 `op_id` 运行 `commit`，并填写 `--evidence`、`--rollback`、`--verification`。失败或回滚后运行 `abort`。最后运行 `verify --location "<台账路径>"`。

操作人优先取 `--operator`，其次取 `OPENCLAW_HARNESS_NAME`，最后取插件 `config.json`。发现旧 `changelog` 时使用独立 `harness-changelog`，不得写入旧台账。没有既有点位时，由当前智能体选择可写位置并记录理由。日报与索引只由 `ledger.jsonl` 生成。
<!-- openclaw-change-log:end -->
