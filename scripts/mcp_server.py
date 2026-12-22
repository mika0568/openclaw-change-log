#!/usr/bin/env python3
"""Dependency-free MCP stdio adapter for openclaw-change-log.

Transport: newline-delimited JSON-RPC 2.0. Only local stdio is exposed; this
process opens no socket and has no network authentication surface.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

from oc_log import (
    VERSION, LogError, append_event, backup_archive, discover_location,
    init_archive, render_archive, resolve_for_write, resolve_operator,
    verify_archive, doctor_archive, FileLock, list_operations, show_operation,
    migrate_archive, resolve_for_read, check_day, amend_operation, stats_archive,
    prevalidate_begin, repair_archive,
)

PROTOCOL_VERSION = "2025-03-26"


def location_schema():
    return {
        "location": {"type": "string", "description": "用户指定的日志位置；省略时按优先级发现"},
        "deep": {"type": "boolean", "default": True},
        "scan_roots": {"type": "array", "items": {"type": "string"}},
        "max_depth": {"type": "integer", "minimum": 0, "default": 10},
        "scan_timeout": {"type": "number", "exclusiveMinimum": 0, "default": 120},
        "auto_select": {"type": "boolean", "default": False},
    }


def change_schema(phase):
    required = ["op_id"]
    if phase == "begin":
        required += ["title", "detail", "files", "reason"]
    if phase == "commit":
        required += ["evidence", "rollback", "verification"]
    properties = {
        "op_id": {"type": "string"},
        "type": {"type": "string"},
        "title": {"type": "string"},
        "detail": {"type": "string"},
        "files": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
        "target": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "rollback": {"type": "string"},
        "verification": {"type": "string"},
        "confidence": {"type": "string", "enum": ["A", "B", "C"]},
        "operator": {"type": "string", "description": "覆盖环境变量和插件配置中的 harness 名"},
        "operator_version": {"type": "string"},
        "session": {"type": "string"},
        "source": {"type": "string", "default": "mcp"},
        "status": {"type": "string", "enum": ["failed", "rolled_back"]},
    }
    properties.update(location_schema())
    return {"type": "object", "additionalProperties": False, "properties": properties, "required": required}


TOOLS = [
    {"name": "openclaw_log_discover", "description": "按用户指定、既有插件点位、独立日志策略解析日志位置", "inputSchema": {"type": "object", "additionalProperties": False, "properties": location_schema()}},
    {"name": "openclaw_log_init", "description": "在明确选择的位置初始化独立台账", "inputSchema": {"type": "object", "additionalProperties": False, "properties": {"location": {"type": "string"}, "operator": {"type": "string"}, "reason": {"type": "string"}}, "required": ["location", "reason"]}},
    {"name": "openclaw_log_begin", "description": "修改 OpenClaw 前写入 planned 事件；失败时不得修改", "inputSchema": change_schema("begin")},
    {"name": "openclaw_log_commit", "description": "修改成功后写入 done 事件，必须带证据、回滚和验证", "inputSchema": change_schema("commit")},
    {"name": "openclaw_log_abort", "description": "修改失败或回滚后写入终态事件", "inputSchema": change_schema("abort")},
    {"name": "openclaw_log_verify", "description": "只读校验台账、状态机、链式摘要以及日报和索引是否完全一致", "inputSchema": {"type": "object", "additionalProperties": False, "properties": {"location": {"type": "string"}}, "required": ["location"]}},
    {"name": "openclaw_log_doctor", "description": "诊断台账健康、操作人分布与超期未闭环操作", "inputSchema": {"type": "object", "additionalProperties": False, "properties": {"location": {"type": "string"}, "stale_hours": {"type": "number", "minimum": 0, "default": 24}}, "required": ["location"]}},
    {"name": "openclaw_log_render", "description": "从只追加台账重建日报和索引", "inputSchema": {"type": "object", "additionalProperties": False, "properties": {"location": {"type": "string"}}, "required": ["location"]}},
    {"name": "openclaw_log_backup", "description": "校验后打包独立台账，禁止自包含备份", "inputSchema": {"type": "object", "additionalProperties": False, "properties": {"location": {"type": "string"}, "destination": {"type": "string"}}, "required": ["location"]}},
    {"name": "openclaw_log_list", "description": "按操作聚合查询台账，可按操作人、状态、未闭环和日期区间筛选", "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
        "location": {"type": "string", "description": "省略时按配置和标准点位发现"},
        "op_id": {"type": "string"},
        "operator": {"type": "string"},
        "status": {"type": "string", "enum": ["planned", "done", "failed", "rolled_back"]},
        "type": {"type": "string"},
        "grep": {"type": "string"},
        "open_only": {"type": "boolean", "default": False},
        "since": {"type": "string", "description": "YYYY-MM-DD，含当天"},
        "until": {"type": "string", "description": "YYYY-MM-DD，含当天"},
        "limit": {"type": "integer", "minimum": 0, "default": 50},
    }}},
    {"name": "openclaw_log_show", "description": "查看单个操作的全部阶段事件，用 op_id 或事件 id 定位", "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
        "location": {"type": "string"},
        "op_id": {"type": "string"},
        "event_id": {"type": "string"},
    }}},
    {"name": "openclaw_log_migrate", "description": "把 schema 1 台账就地升级为链式 schema 2，升级前自动备份", "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
        "location": {"type": "string"},
        "operator": {"type": "string"},
        "reason": {"type": "string"},
    }, "required": ["location"]}},
    {"name": "openclaw_log_stats", "description": "按类型、操作人、文件和日期统计台账，用于审计与汇报", "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
        "location": {"type": "string"},
    }}},
    {"name": "openclaw_log_amend", "description": "追加一条更正记录（begin+commit，type=DOC），不改写历史事件", "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
        "location": {"type": "string"},
        "operator": {"type": "string"},
        "op_id": {"type": "string", "description": "本次更正使用的新 op_id"},
        "ref": {"type": "string", "description": "被更正的事件编号或 op_id"},
        "detail": {"type": "string"},
        "reason": {"type": "string"},
        "files": {"type": "array", "items": {"type": "string"}},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "verification": {"type": "string"},
    }, "required": ["op_id", "ref", "detail", "reason"]}},
    {"name": "openclaw_log_repair", "description": "修复写入中断留下的 ledger.jsonl 末尾残行：仅处理末尾无换行的半行，先备份再截断并严格校验", "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
        "location": {"type": "string"},
        "dry_run": {"type": "boolean", "default": False},
    }, "required": ["location"]}},
]


def validate_schema(value, schema, path="arguments"):
    expected = schema.get("type")
    valid = True
    if expected == "object":
        valid = isinstance(value, dict)
    elif expected == "array":
        valid = isinstance(value, list)
    elif expected == "string":
        valid = isinstance(value, str)
    elif expected == "boolean":
        valid = isinstance(value, bool)
    elif expected == "integer":
        valid = isinstance(value, int) and not isinstance(value, bool)
    elif expected == "number":
        valid = isinstance(value, (int, float)) and not isinstance(value, bool)
    if not valid:
        raise LogError(f"{path} 类型应为 {expected}", "argument_type")
    if "enum" in schema and value not in schema["enum"]:
        raise LogError(f"{path} 不在允许枚举内", "argument_enum")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise LogError(f"{path} 小于下限", "argument_range")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            raise LogError(f"{path} 必须大于 {schema['exclusiveMinimum']}", "argument_range")
    if isinstance(value, dict):
        required = schema.get("required", [])
        missing = [key for key in required if key not in value]
        if missing:
            raise LogError(f"{path} 缺参数：{', '.join(missing)}", "argument_required")
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            unknown = sorted(set(value) - set(properties))
            if unknown:
                raise LogError(f"{path} 含未知参数：{', '.join(unknown)}", "argument_unknown")
        for key, item in value.items():
            if key in properties:
                validate_schema(item, properties[key], f"{path}.{key}")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            validate_schema(item, schema["items"], f"{path}[{index}]")


class Args:
    def __init__(self, values):
        self.__dict__.update(values)


def call_tool(name, arguments):
    if not isinstance(arguments, dict):
        raise LogError("工具参数必须是对象", "arguments_invalid")
    if name == "openclaw_log_discover":
        return discover_location(
            arguments.get("location"), arguments.get("deep", True), arguments.get("scan_roots"),
            arguments.get("max_depth", 10), arguments.get("scan_timeout", 120), arguments.get("auto_select", False),
        )
    if name == "openclaw_log_init":
        return init_archive(arguments["location"], arguments.get("operator"), arguments["reason"])
    if name in ("openclaw_log_begin", "openclaw_log_commit", "openclaw_log_abort"):
        phase = name.rsplit("_", 1)[-1]
        values = dict(arguments)
        values.setdefault("source", "mcp")
        values.setdefault("location", None)
        values.setdefault("deep", True)
        values["scan_root"] = values.get("scan_roots")
        values["scan_timeout"] = values.get("scan_timeout", 120)
        values["max_depth"] = values.get("max_depth", 10)
        values["auto_select"] = values.get("auto_select", False)
        values["type"] = values.get("type") or ("CONFIG" if phase == "begin" else None)
        if phase == "begin":
            values["target"] = values.get("target") or "openclaw"
        args = Args(values)
        operator = resolve_operator(values.get("operator"))
        if phase == "begin":
            prevalidate_begin(args, operator)
            root, resolution = resolve_for_write(args, operator, allow_init=True)
        else:
            # commit/abort 只能作用于已存在的台账，位置写错时不能新建空台账。
            root, resolution = resolve_for_write(args, operator, allow_init=False)
        status = "planned" if phase == "begin" else ("done" if phase == "commit" else values.get("status", "failed"))
        result = append_event(root, args, phase, status, operator)
        result["location_resolution"] = resolution
        return result
    if name == "openclaw_log_verify":
        # verify 只读：锁文件不存在时不创建、不加锁；路径按 ~ 展开，与 CLI 其它子命令一致。
        root = Path(arguments["location"]).expanduser().absolute()
        with FileLock(root / ".oc-log.lock", create=False):
            result = verify_archive(root)
        if not result["ok"]:
            raise LogError("台账校验失败", "verify_failed", result)
        return result
    if name == "openclaw_log_doctor":
        return doctor_archive(arguments["location"], arguments.get("stale_hours", 24))
    if name == "openclaw_log_render":
        root = Path(arguments["location"]).expanduser().absolute()
        with FileLock(root / ".oc-log.lock"):
            return render_archive(root)
    if name == "openclaw_log_backup":
        return backup_archive(arguments["location"], arguments.get("destination"))
    if name == "openclaw_log_list":
        root = resolve_for_read(Args(arguments))
        since = check_day(arguments.get("since"), "since")
        until = check_day(arguments.get("until"), "until")
        if since and until and since > until:
            raise LogError("since 不能晚于 until", "argument_invalid")
        return list_operations(
            root, arguments.get("op_id"), arguments.get("operator"), arguments.get("status"),
            arguments.get("open_only", False), since, until, arguments.get("limit", 50),
            arguments.get("type"), arguments.get("grep"),
        )
    if name == "openclaw_log_show":
        root = resolve_for_read(Args(arguments))
        return show_operation(root, arguments.get("op_id"), arguments.get("event_id"))
    if name == "openclaw_log_stats":
        return stats_archive(resolve_for_read(Args(arguments)))
    if name == "openclaw_log_amend":
        operator = resolve_operator(arguments.get("operator"))
        root = resolve_for_read(Args(arguments))
        return amend_operation(
            root, operator, arguments["op_id"], arguments["ref"], arguments["detail"],
            arguments["reason"], arguments.get("files"), arguments.get("evidence"),
            arguments.get("verification", ""), source="mcp-amend",
        )
    if name == "openclaw_log_repair":
        return repair_archive(arguments["location"], arguments.get("dry_run", False))
    if name == "openclaw_log_migrate":
        return migrate_archive(arguments["location"], arguments.get("operator"), arguments.get("reason") or "升级链式台账 schema")
    raise LogError(f"未知工具：{name}", "tool_unknown")


def response(message_id, result=None, error=None):
    payload = {"jsonrpc": "2.0", "id": message_id}
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = result
    return payload


def handle(message):
    if message.get("jsonrpc") != "2.0":
        return response(message.get("id"), error={"code": -32600, "message": "jsonrpc 必须为 2.0"})
    method = message.get("method")
    message_id = message.get("id")
    if method == "initialize":
        return response(message_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "openclaw-change-log", "version": VERSION},
            "instructions": "修改 OpenClaw 前先 begin，成功后 commit，失败或回滚后 abort；begin 失败不得修改。",
        })
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return response(message_id, {})
    if method == "tools/list":
        return response(message_id, {"tools": TOOLS})
    if method == "tools/call":
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        name = params.get("name")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            tool = next((item for item in TOOLS if item["name"] == name), None)
            if tool is None:
                raise LogError(f"未知工具：{name}", "tool_unknown")
            validate_schema(arguments, tool["inputSchema"])
            result = call_tool(name, arguments)
            return response(message_id, {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "structuredContent": result, "isError": False})
        except LogError as exc:
            result = {"ok": False, "error": str(exc), "code": exc.code, "details": exc.details, "persisted": exc.persisted}
            return response(message_id, {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "structuredContent": result, "isError": True})
        except (OSError, ValueError, KeyError) as exc:
            result = {"ok": False, "error": str(exc), "code": type(exc).__name__}
            return response(message_id, {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "structuredContent": result, "isError": True})
        except Exception as exc:  # noqa: BLE001 - 单个工具的内部异常不能终止整个 MCP 会话
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "code": "internal_error"}
            return response(message_id, {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "structuredContent": result, "isError": True})
    if message_id is None:
        return None
    return response(message_id, error={"code": -32601, "message": f"未知方法：{method}"})


def main():
    for raw in sys.stdin.buffer:
        if not raw.strip():
            continue
        message_id = None
        try:
            message = json.loads(raw.decode("utf-8"))
            if not isinstance(message, dict):
                raise ValueError("消息必须是对象")
            message_id = message.get("id")
            output = handle(message)
        except (UnicodeError, ValueError) as exc:
            output = response(message_id, error={"code": -32700, "message": f"解析失败：{exc}"})
        except Exception as exc:  # noqa: BLE001 - 单个请求失败不能终止 stdio 会话
            output = response(message_id, error={"code": -32603, "message": f"内部错误：{type(exc).__name__}: {exc}"})
        if output is not None:
            data = json.dumps(output, ensure_ascii=False, separators=(",", ":")) + "\n"
            sys.stdout.buffer.write(data.encode("utf-8"))
            sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
