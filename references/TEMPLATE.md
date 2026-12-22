# 单条改动模板

本文件描述字段框架。日常记录由 `oc-log` 从 `ledger.jsonl` 生成，不手工改日报或索引。

```markdown
### OC-YYYYMMDD-NN 一句话标题

- **时间**：YYYY-MM-DD HH:MM（本地时区见 loggedAt）
- **类型**：INSTALL / VERSION / CONFIG / PLUGIN / SKILL / SCRIPT / OPS / PERSONA / CHANNEL / MODEL / BACKUP / INCIDENT / SECURITY / DOC / NONE
- **操作人**：执行修改的 harness 名
- **操作状态**：begin/planned、commit/done、abort/failed、abort/rolled_back
- **目标组件**：openclaw.json / gateway / plugin / skill 等
- **变更**：具体改动
- **影响文件**：文件或组件清单
- **原因**：触发问题或需求
- **证据**：备份、命令输出或工具事件
- **回滚**：可执行的恢复方法
- **验证**：验证命令与结果
- **置信度**：A 已证实 / B 交叉可信 / C 推定
- **操作关联**：op_id（begin 与 commit/abort 使用同一值）
- **登记来源**：CLI / Skill / MCP / hook
```

保留旧框架的 `id,d,t,ty,title,detail,files,ev,rollback,verify,conf,source,reason`，新增 `operator,operator_version,session,phase,status,target,op_id,loggedAt,p,h`。`p` 是上一条事件的摘要，`h` 是本条事件去掉 `h` 后的摘要；两者构成只追加哈希链，`verify` 会逐条重算。
