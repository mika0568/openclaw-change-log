#!/usr/bin/env python3
"""OpenClaw change logger: standard-library CLI used by all harness adapters."""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import html
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import uuid
import zipfile

VERSION = "1.3.4"
PLUGIN_ID = "openclaw-change-log"
MARKER = ".openclaw-changelog.json"
SCHEMA_VERSION = 2
GENESIS = "GENESIS"
CORE_KEYS = ("id", "d", "t", "ty", "title", "detail", "files", "ev", "rollback", "verify", "conf", "source", "reason")
NEW_KEYS = ("operator", "operator_version", "session", "phase", "status", "target", "op_id", "loggedAt", "p", "h")
LEGACY_CHAIN_KEYS = {"p", "h"}
ALL_KEYS = frozenset(CORE_KEYS + NEW_KEYS)
TYPES = ("INSTALL", "VERSION", "CONFIG", "PLUGIN", "SKILL", "SCRIPT", "OPS", "PERSONA", "CHANNEL", "MODEL", "BACKUP", "INCIDENT", "SECURITY", "DOC", "NONE")
PHASE_STATUS = {"begin": {"planned"}, "commit": {"done"}, "abort": {"failed", "rolled_back"}}
SECRET_PATTERNS = tuple(re.compile(p, re.I) for p in (
    r"\b(?:api[_-]?key|app[_-]?secret|access[_-]?token|auth[_-]?token|context[_-]?token|password|passwd|openid|authorization)\b\s*[:=]\s*[^\s,;]+",
    r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}",
    r"\bsk-[A-Za-z0-9_-]{12,}",
))
SKIP_NAMES = {name.lower() for name in (
    "Windows", "Program Files", "Program Files (x86)", "ProgramData", "node_modules", ".git",
    "$Recycle.Bin", "System Volume Information", "__pycache__", ".venv", "venv", "Temp", "tmp",
)}
LINE_BREAK_CHARS = frozenset("\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")
TEST_OPERATORS = frozenset({"unittestharness", "hookharness", "mcpharness", "configharness", "envharness"})


class LogError(Exception):
    def __init__(self, message, code="error", details=None, persisted=False):
        super().__init__(message)
        self.code = code
        self.details = details or {}
        self.persisted = persisted


def now_parts():
    now = dt.datetime.now().astimezone()
    return now.strftime("%Y-%m-%d"), now.strftime("%H:%M"), now.isoformat(timespec="seconds")


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def write_text(text):
    """把文本写到标准输出：有字节流就统一写 UTF-8，避免 Windows 控制台代码页拒绝部分字符。"""
    stream = getattr(sys.stdout, "buffer", None)
    if stream is None:
        sys.stdout.write(text)
        sys.stdout.flush()
        return
    stream.write(text.encode("utf-8"))
    stream.flush()


def emit(value):
    write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def package_root():
    return Path(__file__).resolve().parent.parent


_ENV_PATTERN = re.compile(r"%([^%]+)%|\$\{([^}]+)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def expand_env_vars(text):
    """跨平台展开 %VAR% / $VAR / ${VAR}；未设置的变量保持原样。"""
    def replace(match):
        name = match.group(1) or match.group(2) or match.group(3)
        value = os.environ.get(name)
        if value is not None:
            return value
        upper = name.upper()
        if upper in ("TEMP", "TMP"):
            return tempfile.gettempdir()
        if upper == "USERPROFILE":
            return str(Path.home())
        return match.group(0)

    return _ENV_PATTERN.sub(replace, text)


def expand_path_value(value, base_dir=None):
    """统一路径解析：支持 ~、%VAR%、$VAR、${VAR} 与相对 base_dir。"""
    text = expand_env_vars(str(value)).strip()
    if text.startswith("~"):
        text = str(Path.home()) + text[1:]
    path = Path(text)
    if not path.is_absolute() and base_dir is not None:
        path = Path(base_dir) / path
    return path.expanduser().absolute()


def decode_text_bytes(data):
    """配置类小文件解码：兼容 UTF-8（含 BOM）与 UTF-16 LE/BE。"""
    if data.startswith(b"\xff\xfe"):
        return data[2:].decode("utf-16-le")
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be")
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8")


def config_file_path():
    override = os.environ.get("OPENCLAW_CHANGELOG_CONFIG")
    if override:
        return expand_path_value(override, Path.cwd())
    return package_root() / "config.json"


def read_config():
    path = config_file_path()
    if not path.exists():
        return {}
    try:
        # 兼容 UTF-8 BOM 与 UTF-16（Windows 记事本 / PowerShell 常见保存格式）。
        data = json.loads(decode_text_bytes(path.read_bytes()))
    except (OSError, ValueError, UnicodeError) as exc:
        raise LogError(f"插件配置不可读：{exc}", "config_invalid")
    if not isinstance(data, dict):
        raise LogError("插件配置必须是 JSON 对象", "config_invalid")
    for key in ("operator", "log_home", "openclaw_home"):
        if key in data and not isinstance(data[key], str):
            raise LogError(f"插件配置的 {key} 必须是字符串", "config_invalid")
    return data


def resolve_operator(explicit=None):
    value = explicit or os.environ.get("OPENCLAW_HARNESS_NAME")
    if not value:
        value = read_config().get("operator")
    if value is None or not str(value).strip():
        raise LogError("缺少操作人：传 --operator、设置 OPENCLAW_HARNESS_NAME，或在 config.json 配置 operator", "operator_required")
    return clean_text(str(value), "operator", 256)


def clean_text(value, field, limit=16384):
    if not isinstance(value, str):
        raise LogError(f"{field} 必须是字符串", "field_type")
    value = value.strip()
    if len(value) > limit:
        raise LogError(f"{field} 超过 {limit} 字符", "field_too_long")
    # U+0085/U+2028/U+2029 等行分隔符会被 str.splitlines() 当成换行：写进 ledger.jsonl 后会把一条 JSON 事件劈成两行，整份台账无法再解析。
    # 代理区字符无法按 UTF-8 编码，写入前也要拒绝，不能留到写盘阶段抛 UnicodeEncodeError。
    if any(ord(c) < 32 or ord(c) == 127 or c in LINE_BREAK_CHARS or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise LogError(f"{field} 不得含换行、不可见分隔符或控制字符；请改成单行摘要", "control_character")
    return value


def clean_list(value, field, allow_empty=True):
    if not isinstance(value, list) or len(value) > 256:
        raise LogError(f"{field} 必须是至多 256 项的数组", "field_type")
    result = [clean_text(v, f"{field}[]", 4096) for v in value]
    if any(not v for v in result):
        raise LogError(f"{field} 不得含空项", "field_empty")
    if not allow_empty and not result:
        raise LogError(f"{field} 至少需要一项", "field_required")
    return result


def check_secrets(event):
    def walk(value, path=""):
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, f"{path}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{path}[{index}]")
        elif isinstance(value, str):
            for pattern in SECRET_PATTERNS:
                if pattern.search(value):
                    raise LogError(f"检测到疑似敏感值，字段 {path} 已拒绝写入", "secret_rejected")
    walk(event)


def validate_event(event, require_all_values=False, allow_legacy_chain=False):
    if not isinstance(event, dict):
        raise LogError("台账记录必须是对象", "record_type")
    missing = sorted(ALL_KEYS - event.keys())
    unknown = sorted(event.keys() - ALL_KEYS)
    if missing and not (allow_legacy_chain and set(missing) == LEGACY_CHAIN_KEYS):
        raise LogError(f"记录缺字段：{', '.join(missing)}", "record_keys")
    if unknown:
        raise LogError(f"记录含未声明字段：{', '.join(unknown)}", "record_keys")
    for key in CORE_KEYS + NEW_KEYS:
        if key in ("files", "ev"):
            clean_list(event[key], key)
        else:
            clean_text(event[key], key, 512 if key == "title" else 16384)
    required = {"id", "d", "t", "ty", "title", "detail", "files", "conf", "source", "reason", "operator", "phase", "status", "op_id"}
    if event["phase"] == "commit" or require_all_values:
        required |= {"ev", "rollback", "verify"}
    if event["status"] == "rolled_back":
        required |= {"ev", "rollback", "verify"}
    for key in sorted(required):
        value = event[key]
        if not value or (isinstance(value, str) and not value.strip()):
            raise LogError(f"{event.get('phase', '?')} 记录的 {key} 不能为空", "field_required")
    clean_list(event["files"], "files", allow_empty=False)
    if event["ty"] not in TYPES:
        raise LogError(f"未知改动类型：{event['ty']}", "type_invalid")
    if event["phase"] not in PHASE_STATUS or event["status"] not in PHASE_STATUS[event["phase"]]:
        raise LogError("phase 与 status 组合非法", "state_invalid")
    if event["conf"] not in ("A", "B", "C"):
        raise LogError("conf 必须是 A/B/C", "confidence_invalid")
    try:
        dt.date.fromisoformat(event["d"])
    except ValueError:
        raise LogError("d 必须是 YYYY-MM-DD", "date_invalid")
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", event["t"]):
        raise LogError("t 必须是 HH:MM", "time_invalid")
    compact_day = event["d"].replace("-", "")
    if not re.fullmatch(rf"OC-{re.escape(compact_day)}-\d{{2,}}", event["id"]):
        raise LogError("id 与日期不符", "id_invalid")
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", event["op_id"]):
        raise LogError("op_id 只能含字母、数字、点、下划线、冒号、连字符", "op_id_invalid")
    try:
        dt.datetime.fromisoformat(event["loggedAt"])
    except ValueError:
        raise LogError("loggedAt 必须是带时区的 ISO 时间", "timestamp_invalid")
    if dt.datetime.fromisoformat(event["loggedAt"]).tzinfo is None:
        raise LogError("loggedAt 必须带时区", "timestamp_invalid")
    if not allow_legacy_chain:
        if not re.fullmatch(r"GENESIS|[0-9a-f]{64}", event["p"]):
            raise LogError("p 必须是 GENESIS 或 64 位小写十六进制摘要", "chain_invalid")
        if not re.fullmatch(r"[0-9a-f]{64}", event["h"]):
            raise LogError("h 必须是 64 位小写十六进制摘要", "chain_invalid")
    check_secrets(event)
    if len(json_text(event).encode("utf-8")) > 1048576:
        raise LogError("单条台账事件超过 1 MiB，请拆分操作并只保留摘要", "record_too_large")


def schema_document():
    string_fields = {key: {"type": "string"} for key in ALL_KEYS if key not in ("files", "ev")}
    string_fields["ty"]["enum"] = list(TYPES)
    string_fields["phase"]["enum"] = list(PHASE_STATUS)
    string_fields["status"]["enum"] = ["planned", "done", "failed", "rolled_back"]
    string_fields["conf"]["enum"] = ["A", "B", "C"]
    string_fields["p"] = {"type": "string", "pattern": "^(GENESIS|[0-9a-f]{64})$"}
    string_fields["h"] = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
    properties = dict(string_fields)
    properties["files"] = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 256}
    properties["ev"] = {"type": "array", "items": {"type": "string"}, "maxItems": 256}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "OpenClaw harness change event",
        "type": "object",
        "additionalProperties": False,
        "required": sorted(ALL_KEYS),
        "properties": properties,
        "x-required-by-phase": {
            "begin": ["id", "d", "t", "ty", "title", "detail", "files", "reason", "operator", "op_id"],
            "commit": ["id", "d", "t", "ty", "title", "detail", "files", "ev", "rollback", "verify", "reason", "operator", "op_id"],
            "abort": ["id", "d", "t", "ty", "title", "detail", "files", "reason", "operator", "op_id"],
        },
    }


TEMPLATE_TEXT = """# 单条改动模板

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

台账保留旧框架的 `id,d,t,ty,title,detail,files,ev,rollback,verify,conf,source,reason`，并新增 `operator,operator_version,session,phase,status,target,op_id,loggedAt,p,h`。其中 `p` 是上一条事件的摘要，`h` 是本条事件的内容摘要，两者构成只追加的哈希链。每个阶段是一条独立事件，编号不复用。
"""

README_TEXT = """# OpenClaw Harness 改动日志

这是 `openclaw-change-log` 插件的独立台账，不写入旧 `changelog` 目录。

- `ledger.jsonl` 是唯一事实源，只追加事件。
- 每条事件带 `p`/`h` 链式摘要；`verify` 会重算链，检测改写、删除和重排。
- `doctor` 报告台账健康、操作人与超期未闭环操作。
- `daily/YYYY-MM-DD.md` 与 `INDEX.md` 是生成物；不要手工编辑。
- 修改前先 `begin`，成功后 `commit`，失败或回滚后 `abort`。三者用 `op_id` 关联。
- `commit`/`abort` 只作用于已存在的台账，缺省字段（含 session 与操作人版本）沿用同 `op_id` 的 `begin`。
- 写入中断留下的末尾残行用 `repair --location <路径>` 修复：先原样备份到 `evidence/`，再截断残行并严格校验；其余损坏一律拒绝。
- `amend` 按 `op_id` 幂等：相同内容重试返回原结果，上次只落盘了 begin 时补写 commit。
- `operator` 是实际操作人（harness 名），按 `--operator`、环境变量、插件配置的顺序解析。
- commit 必须填写证据、回滚与验证；begin 允许这三项暂空。
- 禁止写入密钥值、令牌值、聊天原文或个人隐私。
- 本插件只写此日志目录；安装器只有在显式 `--apply --settings` 时才写指定 harness 配置。
"""


def is_reparse(path):
    try:
        info = os.lstat(path)
    except OSError:
        return True
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def replace_file(temp_name, path):
    if os.name != "nt":
        os.replace(temp_name, path)
        return
    # A reader that does not share delete can transiently block Windows replace.
    # Retry without degrading to a non-atomic overwrite.
    for attempt in range(11):
        try:
            os.replace(temp_name, path)
            return
        except PermissionError:
            if attempt == 10:
                raise
            time.sleep(0.05 * (attempt + 1))


def atomic_write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and is_reparse(path):
        raise LogError(f"拒绝覆盖链接或 reparse point：{path}", "unsafe_path")
    fd, temp_name = tempfile.mkstemp(prefix=".oc-log-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        replace_file(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def atomic_write_text(path, text):
    atomic_write_bytes(path, text.encode("utf-8"))


def read_small_json(path, max_bytes=65536):
    path = Path(path)
    if path.stat().st_size > max_bytes:
        raise ValueError("JSON 文件过大")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sniff_ledger(path, owned=False, required=None):
    path = Path(path)
    required = set(required) if required else set(ALL_KEYS if owned else CORE_KEYS)
    count = 0
    latest = 0.0
    with path.open("r", encoding="utf-8-sig") as handle:
        for line_number, line in enumerate(handle, 1):
            if line_number > 64 or len(line) > 1048576:
                break
            if not line.strip():
                continue
            item = json.loads(line)
            if not isinstance(item, dict) or not required.issubset(item):
                raise ValueError("ledger 字段不兼容")
            count += 1
    if path.exists():
        latest = path.stat().st_mtime
    return {"compatible": True, "records_sampled": count, "mtime": latest}


def inspect_candidate(path):
    path = expand_path_value(path, Path.cwd())
    result = {"path": str(path), "kind": "none", "compatible": False, "owned": False, "records_sampled": 0, "score": 0}
    if not path.exists():
        result["available_new"] = not path.parent.exists() or path.parent.is_dir()
        return result
    if is_reparse(path) or not path.is_dir():
        result["kind"] = "unsafe"
        return result
    marker = path / MARKER
    ledger = path / "ledger.jsonl"
    try:
        if marker.exists():
            data = read_small_json(marker)
            if not isinstance(data, dict) or data.get("plugin") != PLUGIN_ID:
                result["kind"] = "foreign-marker"
                return result
            version = data.get("schema_version")
            if version not in (1, SCHEMA_VERSION):
                result["kind"] = "foreign-marker"
                result["marker_version"] = version
                return result
            if version != SCHEMA_VERSION:
                result["needs_migration"] = True
                result["marker_version"] = version
            result["owned"] = True
            result["kind"] = "plugin"
            result["score"] += 10000
        if ledger.exists():
            required = None
            if result["owned"]:
                required = ALL_KEYS - LEGACY_CHAIN_KEYS if result.get("needs_migration") else ALL_KEYS
            sniff = sniff_ledger(ledger, owned=result["owned"], required=required)
            result.update(sniff)
            result["compatible"] = result["owned"] or sniff["records_sampled"] > 0
            if not result["compatible"]:
                result["kind"] = "unrecognized"
                return result
            result["score"] += (5000 if result["owned"] else 1000) + min(sniff["records_sampled"], 100)
            if not result["owned"]:
                result["kind"] = "legacy"
        elif result["owned"]:
            result["kind"] = "incomplete"
        else:
            entries = list(os.scandir(path))
            result["available_new"] = not entries
            result["kind"] = "empty" if not entries else "unrecognized"
        if result["owned"] and result["compatible"]:
            result["score"] += int(result.get("mtime", 0)) % 100000
    except (OSError, UnicodeError, ValueError) as exc:
        result["kind"] = "invalid"
        result["error"] = str(exc)
    return result


def fixed_scan_roots():
    if os.name != "nt":
        return [Path("/")]
    roots = []
    try:
        import ctypes
        get_type = ctypes.windll.kernel32.GetDriveTypeW
    except (AttributeError, OSError):
        get_type = None
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        root = f"{letter}:\\"
        if not os.path.exists(root):
            continue
        if get_type is not None and get_type(root) != 3:
            continue
        roots.append(Path(root))
    return roots


def scan_disk(roots=None, max_depth=10, timeout=120):
    started = time.monotonic()
    selected_roots = [Path(root) for root in (roots or fixed_scan_roots())]
    for root in selected_roots:
        if not root.exists() or not root.is_dir() or is_reparse(root):
            raise LogError(f"扫描根不存在、不是目录或属于链接：{root}", "scan_root_invalid")
    queue = collections.deque((root, 0) for root in selected_roots)
    seen = set()
    candidates = []
    errors = []
    visited = 0
    partial = False
    while queue:
        if time.monotonic() - started >= timeout:
            partial = True
            break
        directory, depth = queue.popleft()
        try:
            key = str(directory.resolve())
        except OSError:
            key = str(directory.absolute())
        normalized_key = key.lower() if os.name == "nt" else key
        if normalized_key in seen:
            continue
        seen.add(normalized_key)
        if is_reparse(directory):
            continue
        visited += 1
        try:
            entries = list(os.scandir(directory))
        except OSError as exc:
            if len(errors) < 200:
                errors.append({"path": str(directory), "error": type(exc).__name__})
            continue
        names = {entry.name for entry in entries}
        if MARKER in names or "ledger.jsonl" in names:
            candidate = inspect_candidate(directory)
            if candidate["compatible"] or candidate["kind"] in ("plugin", "legacy", "incomplete", "invalid"):
                candidates.append(candidate)
            continue
        if depth >= max_depth:
            continue
        for entry in entries:
            try:
                if not entry.is_dir(follow_symlinks=False) or entry.name.lower() in SKIP_NAMES or is_reparse(entry.path):
                    continue
                queue.append((Path(entry.path), depth + 1))
            except OSError:
                continue
    return {"candidates": candidates, "partial": partial, "visited_directories": visited, "errors": errors, "elapsed_seconds": round(time.monotonic() - started, 3)}


def unique_paths(paths):
    output = []
    seen = set()
    for path in paths:
        path = expand_path_value(path, Path.cwd())
        key = str(path).lower() if os.name == "nt" else str(path)
        if key not in seen:
            seen.add(key)
            output.append(path)
    return output


def openclaw_home():
    env_home = os.environ.get("OPENCLAW_HOME")
    if env_home:
        return expand_path_value(env_home, Path.cwd())
    config = read_config()
    configured = config.get("openclaw_home")
    if configured:
        return expand_path_value(configured, config_file_path().parent)
    return (Path.home() / ".openclaw").resolve()


def default_independent_home():
    return openclaw_home() / "harness-changelog"


def writable_candidate(path):
    path = Path(path)
    existing = path
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    return existing.is_dir() and os.access(str(existing), os.W_OK) and not is_reparse(existing)


def discover_location(explicit=None, deep=True, scan_roots=None, max_depth=10, timeout=120, auto_select=False):
    if max_depth < 0 or timeout <= 0:
        raise LogError("max-depth 必须非负，scan-timeout 必须大于零", "scan_argument")
    config = None
    configured_path = None
    env_configured = os.environ.get("OPENCLAW_CHANGELOG_HOME")
    if explicit:
        configured_path = expand_path_value(explicit, Path.cwd())
    else:
        config = read_config()
        if env_configured:
            configured_path = expand_path_value(env_configured, Path.cwd())
        elif config.get("log_home"):
            configured_path = expand_path_value(config.get("log_home"), config_file_path().parent)
    if configured_path is not None:
        candidate = inspect_candidate(configured_path)
        if candidate["kind"] == "legacy":
            return {"status": "conflict", "reason": "独立日志策略拒绝复用旧台账；显式位置指向了 legacy ledger", "legacy": candidate, "suggested": str(default_independent_home())}
        if candidate["kind"] in ("invalid", "foreign-marker", "incomplete", "unsafe", "unrecognized"):
            return {"status": "conflict", "reason": "显式位置已存在但不是可安全复用的插件台账", "candidate": candidate}
        return {"status": "selected", "location": str(configured_path), "needs_init": not candidate["compatible"], "source": "user-specified", "candidate": candidate}

    home = openclaw_home()
    own_standard = unique_paths([Path.cwd() / ".openclaw" / "harness-changelog", default_independent_home()])
    inspected_standard = [inspect_candidate(path) for path in own_standard]
    own = [c for c in inspected_standard if c["owned"] and c["compatible"]]
    conflicts = [c for c in inspected_standard if c["owned"] and not c["compatible"]]
    legacy_standard = unique_paths([Path.cwd() / ".openclaw" / "changelog", home / "changelog"])
    legacy = [c for c in (inspect_candidate(path) for path in legacy_standard) if c["kind"] == "legacy" and c["compatible"]]
    scan = None
    if not own and deep:
        scan = scan_disk(scan_roots, max_depth=max_depth, timeout=timeout)
        own.extend(c for c in scan["candidates"] if c["owned"] and c["compatible"])
        legacy.extend(c for c in scan["candidates"] if c["kind"] == "legacy" and c["compatible"])
    dedup = {}
    for candidate in own:
        dedup[str(Path(candidate["path"])).lower() if os.name == "nt" else candidate["path"]] = candidate
    own = sorted(dedup.values(), key=lambda c: c["score"], reverse=True)
    if len(own) == 1:
        return {"status": "selected", "location": own[0]["path"], "needs_init": False, "source": "existing-plugin-marker", "candidate": own[0], "scan": scan}
    if len(own) > 1:
        return {"status": "ambiguous", "reason": "发现多个插件台账，不自动合并", "candidates": own, "scan": scan}
    if conflicts:
        return {"status": "conflict", "reason": "标准独立日志位置存在损坏或外来标记", "candidates": conflicts, "scan": scan}
    if scan and scan["partial"]:
        return {"status": "partial", "reason": "扫描未完整结束，不能把未发现点位当成不存在", "candidates": [str(default_independent_home()), str(Path.cwd() / ".openclaw" / "harness-changelog")], "legacy_candidates": legacy, "scan": scan}
    if legacy:
        target = default_independent_home()
        candidate = inspect_candidate(target)
        if candidate["kind"] not in ("none", "empty"):
            return {"status": "conflict", "reason": "需要独立日志，但默认独立位置已被占用", "target": candidate, "legacy_candidates": legacy, "scan": scan}
        return {"status": "selected", "location": str(target), "needs_init": True, "source": "separate-from-existing", "legacy_candidates": legacy, "candidate": candidate, "scan": scan}
    choices = unique_paths([default_independent_home(), Path.cwd() / ".openclaw" / "harness-changelog"])
    available = [str(path) for path in choices if writable_candidate(path)]
    if auto_select and available:
        return {"status": "selected", "location": available[0], "needs_init": True, "source": "harness-judgment", "decision_reason": "未发现既有点位；优先选择 OpenClaw 主目录下可写的独立台账，避免写入业务目录", "candidates": available, "scan": scan}
    return {"status": "decision_required", "reason": "未发现既有点位，由 harness 智能体从可写候选中选择", "candidates": available, "scan": scan}


def require_healthy_archive(root):
    """追加前校验台账（调用方必须已持有写锁）。

    生成物漂移不算台账损坏，按只追加台账重建后复检；台账或哈希链损坏则拒绝追加。
    """
    health = verify_archive(root)
    if not health["ok"] and health.get("ledger_ok") and not health.get("doc_ok", True):
        # 生成物漂移不等于台账损坏：按只追加台账重建后复检，再决定是否放行。
        render_archive(root)
        health = verify_archive(root)
    if not health["ok"]:
        raise LogError("现有独立台账未通过校验，拒绝继续追加；如为写入中断留下的末尾残行，运行 repair --location 检查修复", "archive_invalid", health)
    return health


def resolve_for_write(args, operator, allow_init=True):
    result = discover_location(args.location, deep=args.deep, scan_roots=args.scan_root, max_depth=args.max_depth, timeout=args.scan_timeout, auto_select=args.auto_select)
    if result["status"] != "selected":
        candidate = result.get("candidate") if isinstance(result.get("candidate"), dict) else {}
        if result["status"] == "conflict" and candidate.get("kind") == "invalid":
            # 台账点位存在但解析失败（例如写入中断留下的末尾残行）：要报具体台账错误，不能含糊地说“位置尚未确定”。
            detail = str(candidate.get("error") or "未知解析错误")[:300]
            path = candidate.get("path") or candidate.get("error_path") or ""
            raise LogError(
                f"台账存在但无法解析：{path}（{detail}）；如为写入中断留下的末尾残行，运行 repair --location 检查修复",
                "archive_invalid",
                result,
            )
        raise LogError("日志位置尚未确定", "location_unresolved", result)
    root = Path(result["location"])
    if result["needs_init"]:
        if not allow_init:
            # hook、commit、abort 不能因为位置漂移或写错就静默新建一个空台账，把历史切走。
            raise LogError(f"日志位置尚未初始化：{root}；请检查 --location 是否正确，新台账用 init 或 begin 建立", "archive_not_initialized")
        init_archive(root, operator, result.get("decision_reason") or result["source"])
    try:
        marker_version = read_small_json(root / MARKER).get("schema_version")
    except Exception:
        marker_version = None
    if marker_version == 1:
        migrate_archive(root, operator, "写前自动升级到链式台账")
    with FileLock(root / ".oc-log.lock"):
        require_healthy_archive(root)
    return root, result


class FileLock:
    """台账写锁。read-only 调用传 create=False：锁文件不存在时退化为不加锁读取，避免读操作在建错路径时创建文件。"""

    def __init__(self, path, timeout=30, create=True):
        self.path = Path(path)
        self.timeout = timeout
        self.create = create
        self.handle = None
        self.enabled = True

    def __enter__(self):
        if not self.create and not self.path.exists():
            self.enabled = False
            return self
        try:
            self.handle = self.path.open("a+b")
        except FileNotFoundError:
            raise LogError(f"台账目录不存在，无法加锁：{self.path.parent}", "lock_path_missing")
        except OSError as exc:
            raise LogError(f"台账写锁无法打开：{self.path}（{exc}）", "lock_open_failed")
        if self.path.stat().st_size == 0:
            self.handle.write(b"0")
            self.handle.flush()
        self.handle.seek(0)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except (OSError, IOError):
                if time.monotonic() >= deadline:
                    self.handle.close()
                    self.handle = None
                    raise LogError(f"等待台账写锁超时：{self.path}（已等待 {self.timeout:g} 秒）", "lock_timeout")
                time.sleep(0.1)

    def __exit__(self, exc_type, exc, tb):
        if self.handle is None:
            return
        try:
            self.handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            self.handle.close()


def parse_ledger_text(text, allow_legacy=False, tolerate_partial=False):
    """解析并校验 ledger 文本（load_ledger 与 repair 共用）。"""
    rows = []
    # 只按真正的换行符 \n 分行（并去掉每行末尾的 \r），不用 str.splitlines()：
    # 后者还会在 U+2028、U+2029、U+0085 等字符处断行，而这些字符可以合法出现在 JSON 字符串里。
    raw_lines = text.split("\n")
    if raw_lines and raw_lines[-1] == "":
        raw_lines.pop()
    lines = [line[:-1] if line.endswith("\r") else line for line in raw_lines]
    tail_may_be_partial = bool(tolerate_partial and text and not text.endswith("\n"))
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        is_last = line_number == len(lines)
        try:
            item = json.loads(line)
        except ValueError as exc:
            if tail_may_be_partial and is_last:
                break
            raise LogError(f"ledger 第 {line_number} 行无法解析：{exc}", "ledger_parse")
        if allow_legacy and isinstance(item, dict):
            if not LEGACY_CHAIN_KEYS <= item.keys():
                item.setdefault("p", "")
                item.setdefault("h", "")
        try:
            validate_event(item, allow_legacy_chain=allow_legacy)
        except LogError:
            if tail_may_be_partial and is_last:
                break
            raise
        rows.append(item)
    return rows


def load_ledger(root, allow_legacy=False, tolerate_partial=False):
    """读取并校验台账。

    tolerate_partial 用于无锁读取：写入方正在追加时，最后一行可能只写了一半。
    只在文件末尾没有换行、且最后一行不是合法事件时丢弃它；如果最后一行是完整事件
    （只是缺了结尾换行），必须照常计入，不能静默少读一条。
    """
    path = Path(root) / "ledger.jsonl"
    if not path.exists():
        raise LogError("ledger.jsonl 不存在", "ledger_missing")
    try:
        # 接受带 BOM 的 UTF-8：Windows 记事本或 PowerShell 5.1 另存后常在文件头留 BOM，它不属于台账内容。
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise LogError(f"ledger 不是 UTF-8：{exc}", "ledger_encoding")
    return parse_ledger_text(text, allow_legacy=allow_legacy, tolerate_partial=tolerate_partial)


def init_archive(root, operator, reason):
    root = Path(root).expanduser().absolute()
    operator = resolve_operator(operator)
    reason = clean_text(reason or "harness 初始化独立日志", "reason")
    check_secrets({"operator": operator, "reason": reason})
    if root.exists() and (is_reparse(root) or not root.is_dir()):
        raise LogError("日志根不是安全目录", "unsafe_path")
    existing = inspect_candidate(root)
    if existing["kind"] == "legacy":
        raise LogError("独立日志策略禁止覆盖旧台账", "legacy_separation")
    if existing["kind"] not in ("none", "empty", "plugin"):
        raise LogError(f"目标目录不可初始化：{existing['kind']}", "init_conflict", existing)
    if existing["kind"] == "plugin" and existing["compatible"]:
        if existing.get("needs_migration"):
            return migrate_archive(root, operator, reason or "初始化时升级到链式台账")
        return {"location": str(root), "initialized": False}
    root.mkdir(parents=True, exist_ok=True)
    (root / "daily").mkdir(exist_ok=True)
    (root / "evidence").mkdir(exist_ok=True)
    for name, content in (
        ("README.md", README_TEXT), ("TEMPLATE.md", TEMPLATE_TEXT),
        ("schema.json", json.dumps(schema_document(), ensure_ascii=False, indent=2) + "\n"),
        ("INDEX.md", render_index([])),
    ):
        atomic_write_text(root / name, content)
    if not (root / "ledger.jsonl").exists():
        atomic_write_text(root / "ledger.jsonl", "")
    if not (root / ".oc-log.lock").exists():
        atomic_write_text(root / ".oc-log.lock", "0")
    decision = {"plugin": PLUGIN_ID, "schema_version": SCHEMA_VERSION, "operator": operator, "reason": reason, "decidedAt": now_parts()[2]}
    atomic_write_text(root / "location-decision.json", json.dumps(decision, ensure_ascii=False, indent=2) + "\n")
    marker = {"plugin": PLUGIN_ID, "schema_version": SCHEMA_VERSION, "plugin_version": VERSION, "createdAt": now_parts()[2]}
    atomic_write_text(root / MARKER, json.dumps(marker, ensure_ascii=False, indent=2) + "\n")
    return {"location": str(root), "initialized": True}


def one_line(value):
    # Markdown 普通文本不需要转义反斜杠；保留竖线与反引号，避免表格断列。
    escaped = html.escape(str(value), quote=False)
    return escaped.replace("|", "\\|").replace("`", "\\`")


def bullets(values):
    if not values:
        return "  - 未填写"
    return "\n".join(f"  - `{one_line(value)}`" for value in values)


def render_daily(day, rows):
    lines = [
        f"# {day} 改动日志", "", "<!-- generated-by: openclaw-change-log -->", "",
        f"> 本日收录 {len(rows)} 条阶段事件；begin/commit/abort 通过 op_id 关联。", "",
        "## 本日摘要", "",
    ]
    for row in rows:
        lines.append(f"- {one_line(row['title'])}（{row['t']}，{one_line(row['operator'])}，{row['phase']}/{row['status']}）")
    lines += ["", "## 改动明细", "", "| 编号 | 时间 | 类型 | 改动 | 操作人 | 阶段/状态 | 置信度 |", "|---|---|---|---|---|---|---|"]
    for row in rows:
        lines.append(f"| {row['id']} | {row['t']} | {row['ty']} | {one_line(row['title'])} | {one_line(row['operator'])} | {row['phase']}/{row['status']} | {row['conf']} |")
    lines += ["", "## 条目详情", ""]
    for row in rows:
        lines += [
            "---", "", f"### {row['id']} {one_line(row['title'])}", "",
            f"- **时间**：{row['d']} {row['t']}（{row['loggedAt']}）",
            f"- **类型**：{row['ty']}", f"- **操作人**：{one_line(row['operator'])}",
            f"- **操作人版本**：{one_line(row['operator_version']) or '未填写'}",
            f"- **会话**：{one_line(row['session']) or '未填写'}",
            f"- **操作状态**：{row['phase']} / {row['status']}", f"- **目标组件**：{one_line(row['target'])}",
            f"- **变更**：{one_line(row['detail'])}", "- **影响文件**：", bullets(row["files"]),
            f"- **原因**：{one_line(row['reason'])}", "- **证据**：", bullets(row["ev"]),
            f"- **回滚**：{one_line(row['rollback']) or '未填写'}", f"- **验证**：{one_line(row['verify']) or '未填写'}",
            f"- **置信度**：{row['conf']}", f"- **操作关联**：{row['op_id']}", f"- **登记来源**：{one_line(row['source'])}", "",
        ]
    return "\n".join(lines).rstrip() + "\n"


def render_index(rows):
    days = collections.Counter(row["d"] for row in rows)
    confidence = collections.Counter(row["conf"] for row in rows)
    status = collections.Counter(row["status"] for row in rows)
    operators = collections.Counter(row["operator"] for row in rows)
    lines = [
        "# OpenClaw Harness 改动总索引", "", "<!-- generated-by: openclaw-change-log -->", "",
        f"- 总事件：**{len(rows)}**", f"- 有记录日期：**{len(days)}**",
        f"- 已证实（A）：**{confidence['A']}**；交叉可信（B）：**{confidence['B']}**；推定（C）：**{confidence['C']}**",
        f"- planned：**{status['planned']}**；done：**{status['done']}**；failed：**{status['failed']}**；rolled_back：**{status['rolled_back']}**", "",
        "## 操作人", "",
    ]
    for operator, count in sorted(operators.items()):
        lines.append(f"- {one_line(operator)}：{count} 条阶段事件")
    if not operators:
        lines.append("- 暂无")
    grouped = collections.defaultdict(list)
    for row in rows:
        grouped[row["op_id"]].append(row)
    pending = sorted(
        ((op_id, events[0]) for op_id, events in grouped.items() if len(events) == 1),
        key=lambda item: item[1]["loggedAt"],
    )
    lines += ["", "## 未闭环操作", ""]
    if pending:
        lines += ["| op_id | 编号 | 开始时间 | 操作人 | 标题 |", "|---|---|---|---|---|"]
        for op_id, row in pending:
            lines.append(f"| {one_line(op_id)} | {row['id']} | {row['loggedAt']} | {one_line(row['operator'])} | {one_line(row['title'])} |")
    else:
        lines.append("- 无")
    lines += ["", "## 日期索引", "", "| 日期 | 阶段事件 | 入口 |", "|---|---:|---|"]
    for day in sorted(days, reverse=True):
        lines.append(f"| {day} | {days[day]} | [daily/{day}.md](daily/{day}.md) |")
    return "\n".join(lines).rstrip() + "\n"


def expected_documents(rows):
    by_day = collections.defaultdict(list)
    for row in rows:
        by_day[row["d"]].append(row)
    documents = {"INDEX.md": render_index(rows)}
    for day, items in by_day.items():
        items.sort(key=lambda row: (row["loggedAt"], row["id"]))
        documents[f"daily/{day}.md"] = render_daily(day, items)
    return documents


def render_archive(root, rows=None, changed_only=False):
    root = Path(root)
    rows = load_ledger(root) if rows is None else rows
    documents = expected_documents(rows)
    written = 0
    for relative, content in documents.items():
        target = root / Path(relative)
        if changed_only:
            try:
                if target.read_text(encoding="utf-8") == content:
                    continue
            except (OSError, UnicodeError):
                pass
        atomic_write_text(target, content)
        written += 1
    expected_daily = {Path(name).name for name in documents if name.startswith("daily/")}
    daily = root / "daily"
    if daily.exists():
        for path in daily.glob("*.md"):
            if path.name not in expected_daily:
                try:
                    content = path.read_text(encoding="utf-8")
                except UnicodeError:
                    continue
                if "generated-by: openclaw-change-log" in content:
                    path.unlink()
    return {"documents": len(documents), "events": len(rows), "written": written}


def next_id(rows, day):
    prefix = "OC-" + day.replace("-", "") + "-"
    highest = 0
    for row in rows:
        if row["id"].startswith(prefix):
            match = re.fullmatch(re.escape(prefix) + r"(\d{2,})", row["id"])
            if match:
                highest = max(highest, int(match.group(1)))
    return f"{prefix}{highest + 1:02d}"


def fingerprint(event):
    ignored = {"id", "d", "t", "loggedAt", "p", "h"}
    return hashlib.sha256(json_text({k: v for k, v in event.items() if k not in ignored}).encode("utf-8")).hexdigest()


def chain_hash(event):
    body = {key: value for key, value in event.items() if key != "h"}
    return hashlib.sha256(json_text(body).encode("utf-8")).hexdigest()


def apply_chain(rows):
    prev = GENESIS
    chained = []
    for row in rows:
        item = {key: value for key, value in row.items() if key != "h"}
        item["p"] = prev
        item["h"] = chain_hash(item)
        prev = item["h"]
        chained.append(item)
    return chained


def chain_problems(rows):
    issues = []
    prev = GENESIS
    for index, row in enumerate(rows, 1):
        if row.get("p") != prev:
            issues.append(f"第 {index} 条事件（{row.get('id', '?')}）链断裂：p 未指向上一事件")
        if chain_hash(row) != row.get("h"):
            issues.append(f"第 {index} 条事件（{row.get('id', '?')}）内容与摘要不符，疑似被改写")
        prev = row.get("h", "")
    return issues


def base_event(args, phase, status, operator):
    day, clock, logged_at = now_parts()
    return {
        "id": "", "d": day, "t": clock,
        "ty": getattr(args, "type", None) or "CONFIG",
        "title": getattr(args, "title", None) or "",
        "detail": getattr(args, "detail", None) or "",
        "files": getattr(args, "files", None) or [],
        "ev": getattr(args, "evidence", None) or [],
        "rollback": getattr(args, "rollback", None) or "",
        "verify": getattr(args, "verification", None) or "",
        "conf": getattr(args, "confidence", None) or ("C" if phase == "begin" else "A"),
        "source": getattr(args, "source", None) or "cli",
        "reason": getattr(args, "reason", None) or "",
        "operator": operator,
        "operator_version": getattr(args, "operator_version", None) or os.environ.get("OPENCLAW_HARNESS_VERSION", ""),
        "session": getattr(args, "session", None) or "",
        "phase": phase, "status": status,
        "target": getattr(args, "target", None) or "openclaw",
        "op_id": getattr(args, "op_id", None) or uuid.uuid4().hex,
        "loggedAt": logged_at,
    }


def prevalidate_begin(args, operator):
    """在可能触发台账初始化之前校验 begin 字段，避免非法输入先留下一个空台账。"""
    draft = base_event(args, "begin", "planned", operator)
    draft["id"] = f"OC-{draft['d'].replace('-', '')}-00"
    draft["p"] = GENESIS
    draft["h"] = "0" * 64
    validate_event(draft)
    return draft


def _replay_result(root, record):
    try:
        render = render_archive(root, changed_only=True)
    except Exception as exc:
        raise LogError(f"事件已存在，但日报/索引修复失败：{exc}；运行 render 修复生成物", "render_failed", persisted=True)
    return {"record": record, "idempotent": True, "render": render}


def append_event(root, args, phase, status, operator):
    root = Path(root)
    with FileLock(root / ".oc-log.lock"):
        rows = load_ledger(root)
        op_id = getattr(args, "op_id", None)
        related = [row for row in rows if row["op_id"] == op_id] if op_id else []
        begin = next((row for row in related if row["phase"] == "begin"), None)
        if phase != "begin":
            if begin is None:
                raise LogError("commit/abort 必须对应一个已落盘的 begin", "begin_required")
            # 缺省字段沿用 begin：会话与操作人版本也必须继承，否则 commit/abort 记录会丢失溯源信息。
            for arg_name, key in (("title", "title"), ("detail", "detail"), ("files", "files"), ("reason", "reason"), ("target", "target"), ("type", "ty"), ("operator_version", "operator_version"), ("session", "session")):
                if not getattr(args, arg_name, None):
                    setattr(args, arg_name, begin[key])
        event = base_event(args, phase, status, operator)
        if phase != "begin":
            event["op_id"] = begin["op_id"]
        existing_same_phase = [row for row in related if row["phase"] == phase]
        if phase == "begin" and related:
            if len(existing_same_phase) == 1 and len(related) == 1 and fingerprint(existing_same_phase[0]) == fingerprint(event):
                return _replay_result(root, existing_same_phase[0])
            raise LogError("同一 op_id 的 begin 已存在且内容不同，或已有后续状态", "duplicate_operation")
        if phase == "commit":
            if existing_same_phase:
                if len(existing_same_phase) == 1 and fingerprint(existing_same_phase[0]) == fingerprint(event):
                    return _replay_result(root, existing_same_phase[0])
                raise LogError("commit 已存在且内容不同", "commit_conflict")
            if related[-1]["phase"] != "begin":
                raise LogError("只有 planned 状态可以 commit", "state_transition")
        if phase == "abort":
            if existing_same_phase:
                if len(existing_same_phase) == 1 and fingerprint(existing_same_phase[0]) == fingerprint(event):
                    return _replay_result(root, existing_same_phase[0])
                raise LogError("abort 已存在且内容不同", "abort_conflict")
            if related[-1]["phase"] != "begin":
                raise LogError("只有 planned 状态可以 abort", "state_transition")
        event["id"] = next_id(rows, event["d"])
        event["p"] = rows[-1]["h"] if rows else GENESIS
        # 先校验字段再算摘要：字段里出现无法 UTF-8 编码的字符（如代理区字符）时要在写盘前报字段错误，而不是在算哈希时抛编码异常。
        validate_event({**event, "h": "0" * 64})
        event["h"] = chain_hash(event)
        validate_event(event)
        if any(row["id"] == event["id"] for row in rows):
            raise LogError("编号分配冲突", "id_conflict")
        line = json_text(event) + "\n"
        with (root / "ledger.jsonl").open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            render = render_archive(root, rows + [event], changed_only=True)
        except Exception as exc:
            raise LogError(f"事件已追加，但日报/索引重建失败：{exc}；运行 render 修复生成物", "render_failed", persisted=True)
        return {"record": event, "idempotent": False, "render": render}


def ledger_structure_issues(rows):
    """检查编号唯一性与操作状态机，返回 (问题列表, 按 op_id 聚合的事件)。"""
    issues = []
    ids = set()
    operations = collections.defaultdict(list)
    for row in rows:
        if row["id"] in ids:
            issues.append(f"重复编号 {row['id']}")
        ids.add(row["id"])
        operations[row["op_id"]].append(row)
    for op_id, events in operations.items():
        if len([e for e in events if e["phase"] == "begin"]) != 1 or events[0]["phase"] != "begin":
            issues.append(f"{op_id} 必须且只能以一个 begin 开始")
        if len(events) > 2:
            issues.append(f"{op_id} 含多余阶段事件")
        if len(events) == 2 and events[1]["phase"] not in ("commit", "abort"):
            issues.append(f"{op_id} 第二事件不是终态")
    return issues, operations


def verify_archive(root):
    root = Path(root)
    issues = []
    doc_issues = []
    chain_issues = []
    marker_version = None
    for relative in (MARKER, "ledger.jsonl", "README.md", "TEMPLATE.md", "schema.json", "location-decision.json"):
        if not (root / relative).is_file():
            issues.append(f"缺少 {relative}")
    if not (root / "INDEX.md").is_file():
        doc_issues.append("缺少 INDEX.md")
    try:
        marker = read_small_json(root / MARKER)
        marker_version = marker.get("schema_version")
        if marker.get("plugin") != PLUGIN_ID:
            issues.append("marker 的插件身份不符")
        elif marker_version != SCHEMA_VERSION:
            issues.append(f"marker schema 版本为 {marker_version}，当前要求 {SCHEMA_VERSION}；请先运行 migrate")
    except Exception as exc:
        issues.append(f"marker 不可读：{exc}")
    try:
        if read_small_json(root / "schema.json", max_bytes=1048576) != schema_document():
            issues.append("schema.json 与当前字段契约不一致")
    except Exception as exc:
        issues.append(f"schema.json 不可读：{exc}")
    try:
        decision = read_small_json(root / "location-decision.json")
        if not isinstance(decision, dict) or any(not str(decision.get(key, "")).strip() for key in ("operator", "reason", "decidedAt")):
            issues.append("location-decision.json 缺操作人、选择理由或时间")
    except Exception as exc:
        issues.append(f"location-decision.json 不可读：{exc}")
    try:
        rows = load_ledger(root)
    except LogError as exc:
        hint = []
        if marker_version == 1:
            hint = ["台账为 schema 1（无链字段），请先运行 oc-log migrate 完成升级"]
        return {"ok": False, "issues": issues + hint + [str(exc)], "ledger_ok": False, "doc_ok": False, "chain_ok": False,
                "events": 0, "operations": 0, "open_operations": 0, "chain_events": 0, "documents_checked": 0}
    chain_issues = chain_problems(rows)
    issues.extend(chain_issues)
    structure_issues, operations = ledger_structure_issues(rows)
    issues.extend(structure_issues)
    documents = expected_documents(rows)
    for relative, expected in documents.items():
        path = root / Path(relative)
        try:
            actual = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            doc_issues.append(f"{relative} 不可读：{exc}")
            continue
        if actual != expected:
            doc_issues.append(f"{relative} 与 ledger 生成结果不一致")
    expected_daily = {f"{day}.md" for day in {row["d"] for row in rows}}
    daily = root / "daily"
    actual_daily = {path.name for path in daily.glob("*.md")} if daily.exists() else set()
    for name in sorted(actual_daily - expected_daily):
        doc_issues.append(f"daily/{name} 没有对应 ledger 日期")
    open_ops = sum(1 for events in operations.values() if len(events) == 1)
    all_issues = issues + doc_issues
    return {"ok": not all_issues, "issues": all_issues, "ledger_ok": not issues, "doc_ok": not doc_issues, "chain_ok": not chain_issues, "events": len(rows), "operations": len(operations), "open_operations": open_ops, "chain_events": len(rows), "documents_checked": len(documents)}


def repair_archive(root, dry_run=False):
    """修复写入中断留下的 ledger.jsonl 末尾残行。

    只处理一种情况：文件末尾没有换行，且最后一个换行之后的残段不是合法事件。
    其余损坏（中间行损坏、带换行的坏行、哈希链断裂、状态机异常）一律拒绝。
    修复前把原始 ledger 逐字节备份到 evidence/，修复后重建文档并严格 verify；verify 失败则还原。
    """
    root = Path(root).expanduser().absolute()
    if is_reparse(root) or not root.is_dir():
        raise LogError(f"台账目录不存在或不安全：{root}", "unsafe_path")
    with FileLock(root / ".oc-log.lock"):
        try:
            marker = read_small_json(root / MARKER)
        except Exception as exc:
            raise LogError(f"marker 不可读：{exc}", "marker_invalid")
        if marker.get("plugin") != PLUGIN_ID:
            raise LogError("marker 不是本插件台账", "marker_invalid")
        if marker.get("schema_version") != SCHEMA_VERSION:
            raise LogError(f"仅支持修复 schema {SCHEMA_VERSION} 台账（当前 {marker.get('schema_version')}）", "schema_unsupported")
        path = root / "ledger.jsonl"
        try:
            original = path.read_bytes()
        except OSError as exc:
            raise LogError(f"ledger 不可读：{exc}", "ledger_missing")
        try:
            text = original.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise LogError(f"ledger 不是 UTF-8，无法自动修复：{exc}", "ledger_encoding")
        try:
            rows = parse_ledger_text(text)
            return {"ok": True, "repaired": False, "dry_run": bool(dry_run), "location": str(root), "events": len(rows), "reason": "ledger 完整，无需修复"}
        except LogError as exc:
            original_error = exc
        if not text or text.endswith("\n"):
            raise LogError(f"拒绝自动修复：损坏不是文件末尾无换行的残行（{original_error}）", "repair_refused", {"issues": [str(original_error)]})
        cut = text.rfind("\n")
        prefix = text[:cut + 1] if cut >= 0 else ""
        tail = text[cut + 1:]
        try:
            rows = parse_ledger_text(prefix)
        except LogError as exc:
            raise LogError(f"拒绝自动修复：损坏不在末尾残行（{exc}）", "repair_refused", {"issues": [str(exc), str(original_error)]})
        problems = chain_problems(rows) + ledger_structure_issues(rows)[0]
        if problems:
            raise LogError("拒绝自动修复：残行之前的台账本身未通过校验", "repair_refused", {"issues": problems + [str(original_error)]})
        result = {
            "ok": True, "repaired": False, "dry_run": bool(dry_run), "can_repair": True, "location": str(root),
            "events": len(rows), "removed_bytes": len(tail.encode("utf-8", "replace")), "removed_preview": one_line(tail[:80]),
        }
        if dry_run:
            return result
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup_dir = root / "evidence"
        backup_dir.mkdir(exist_ok=True)
        backup = backup_dir / f"ledger-partial-tail-{stamp}.bak"
        with backup.open("xb") as handle:
            handle.write(original)
        atomic_write_text(path, prefix)
        try:
            render_archive(root, rows)
            health = verify_archive(root)
        except Exception as exc:
            atomic_write_bytes(path, original)
            raise LogError(f"修复后重建失败，已还原原始 ledger：{exc}", "repair_verify_failed")
        if not health["ok"]:
            atomic_write_bytes(path, original)
            raise LogError("修复后校验未通过，已还原原始 ledger", "repair_verify_failed", health)
        result.update({"repaired": True, "backup": str(backup), "verify": health})
        return result


def open_operations(root, rows=None):
    rows = load_ledger(root, tolerate_partial=True) if rows is None else rows
    grouped = collections.defaultdict(list)
    for row in rows:
        grouped[row["op_id"]].append(row)
    now = dt.datetime.now().astimezone()
    items = []
    for op_id, events in grouped.items():
        if len(events) != 1:
            continue
        begin = events[0]
        try:
            started = dt.datetime.fromisoformat(begin["loggedAt"])
            if started.tzinfo is None:
                started = started.astimezone()
        except (ValueError, TypeError):
            started = now
        seconds = max(0.0, (now - started).total_seconds())
        age_hours = round(seconds / 3600, 2)
        items.append({
            "op_id": op_id, "id": begin["id"], "title": begin["title"],
            "operator": begin["operator"], "phase": begin["phase"], "status": begin["status"],
            "loggedAt": begin["loggedAt"], "age_hours": age_hours,
            "age_hours_exact": seconds / 3600,
            "files": begin["files"],
        })
    items.sort(key=lambda item: item["loggedAt"])
    return items


def collect_operations(rows):
    grouped = collections.OrderedDict()
    for row in rows:
        grouped.setdefault(row["op_id"], []).append(row)
    return grouped


def list_operations(root, op_id=None, operator=None, status=None, open_only=False,
                    since=None, until=None, limit=50, type_filter=None, grep=None):
    root = Path(root).expanduser().absolute()
    with FileLock(root / ".oc-log.lock", create=False):
        rows = load_ledger(root, tolerate_partial=True)
    needle = grep.lower() if grep else None
    items = []
    positions = {row["id"]: index for index, row in enumerate(rows)}
    for key, events in collect_operations(rows).items():
        first, last = events[0], events[-1]
        item = {
            "op_id": key,
            "id": first["id"],
            "current_id": last["id"],
            "started": first["loggedAt"],
            "day": first["d"],
            "operator": first["operator"],
            "type": first["ty"],
            "title": first["title"],
            "phase": last["phase"],
            "status": last["status"],
            "events": len(events),
            "open": len(events) == 1,
            "index": positions[last["id"]],
        }
        if op_id and key != op_id:
            continue
        if operator and item["operator"] != operator:
            continue
        if status and item["status"] != status:
            continue
        if type_filter and item["type"] != type_filter:
            continue
        if open_only and not item["open"]:
            continue
        if since and item["day"] < since:
            continue
        if until and item["day"] > until:
            continue
        if needle:
            haystack = " ".join(
                [item["title"], item["op_id"], item["operator"]]
                + [text for row in events for text in (row["detail"], row["reason"], *row["files"])]
            ).lower()
            if needle not in haystack:
                continue
        items.append(item)
    items.sort(key=lambda item: (item["started"], item["index"]), reverse=True)
    matched = len(items)
    if limit and limit > 0:
        items = items[:limit]
    return {"ok": True, "matched": matched, "returned": len(items), "operations": items}


def show_operation(root, op_id=None, event_id=None):
    root = Path(root).expanduser().absolute()
    if not op_id and not event_id:
        raise LogError("show 需要 --op-id 或 --id", "argument_required")
    with FileLock(root / ".oc-log.lock", create=False):
        rows = load_ledger(root, tolerate_partial=True)
    if event_id:
        target = next((row for row in rows if row["id"] == event_id), None)
        if target is None:
            raise LogError(f"未找到事件：{event_id}", "not_found")
        op_id = target["op_id"]
    events = [row for row in rows if row["op_id"] == op_id]
    if not events:
        raise LogError(f"未找到操作：{op_id}", "not_found")
    return {"ok": True, "op_id": op_id, "events": events}


def display_width(text):
    return sum(2 if unicodedata.east_asian_width(char) in ("W", "F") else 1 for char in str(text))


def pad_width(text, width):
    text = str(text)
    return text + " " * max(0, width - display_width(text))


def format_operations_table(items):
    if not items:
        return "无匹配操作"
    header = ("编号", "开始", "操作人", "状态", "标题", "op_id")
    rows = [
        (
            item["id"] if item["current_id"] == item["id"] else f"{item['id']}→{item['current_id']}",
            item["started"][:16].replace("T", " "), item["operator"],
            f"{item['phase']}/{item['status']}", item["title"], item["op_id"],
        )
        for item in items
    ]
    widths = [max(display_width(cell) for cell in column) for column in zip(header, *rows)]
    def line(cells):
        return "  ".join(pad_width(cell, width) for cell, width in zip(cells, widths))
    output = [line(header), "  ".join("-" * width for width in widths)]
    output.extend(line(row) for row in rows)
    return "\n".join(output)


def format_operation_markdown(payload):
    lines = [f"# 操作 {payload['op_id']}", ""]
    for row in payload["events"]:
        lines += [
            f"## {row['id']} · {row['phase']}/{row['status']} · {row['title']}", "",
            f"- 时间：{row['loggedAt']}",
            f"- 类型：{row['ty']}",
            f"- 操作人：{row['operator']}",
            f"- 目标：{row['target']}",
            f"- 变更：{row['detail']}",
            f"- 原因：{row['reason']}",
            "- 影响文件：",
        ]
        lines += [f"  - {path}" for path in row["files"]] if row["files"] else ["  - 未填写"]
        lines.append("- 证据：")
        lines += [f"  - {ev}" for ev in row["ev"]] if row["ev"] else ["  - 未填写"]
        lines += [
            f"- 回滚：{row['rollback'] or '未填写'}",
            f"- 验证：{row['verify'] or '未填写'}",
            f"- 置信度：{row['conf']}",
            "",
        ]
    return "\n".join(lines).rstrip() + "\n"


def resolve_for_read(args):
    explicit = getattr(args, "location", None)
    configured_path = None
    if explicit:
        configured_path = expand_path_value(explicit, Path.cwd())
    else:
        env_home = os.environ.get("OPENCLAW_CHANGELOG_HOME")
        if env_home:
            configured_path = expand_path_value(env_home, Path.cwd())
        else:
            configured = read_config().get("log_home")
            if configured:
                configured_path = expand_path_value(configured, config_file_path().parent)
    if configured_path is None:
        home = default_independent_home()
        if (home / MARKER).is_file():
            configured_path = home
    if configured_path is None:
        raise LogError("未找到已有台账；请用 --location 指定", "location_required")
    return configured_path


def find_existing_archive():
    """只定位已存在的台账，不初始化、不扫描；安装时用来把 hook 固定到具体位置。"""
    candidates = []
    env_home = os.environ.get("OPENCLAW_CHANGELOG_HOME")
    if env_home:
        candidates.append(expand_path_value(env_home, Path.cwd()))
    else:
        configured = read_config().get("log_home")
        if configured:
            candidates.append(expand_path_value(configured, config_file_path().parent))
    candidates.append(default_independent_home())
    for candidate in candidates:
        try:
            if (candidate / MARKER).is_file():
                return candidate
        except OSError:
            continue
    return None


def check_day(value, field):
    if value is None:
        return None
    try:
        return dt.date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise LogError(f"{field} 必须是 YYYY-MM-DD：{value}", "argument_invalid")


def doctor_archive(root, stale_hours=24):
    root = Path(root).expanduser().absolute()
    with FileLock(root / ".oc-log.lock", create=False):
        health = verify_archive(root)
        ledger_ok = True
        try:
            rows = load_ledger(root, tolerate_partial=True)
            opens = open_operations(root, rows=rows)
        except LogError as exc:
            ledger_ok = False
            rows = []
            opens = []
            message = str(exc)
            if message not in health["issues"]:
                health["issues"].append(message)
    stale = [item for item in opens if item["age_hours_exact"] >= stale_hours]
    operators = collections.Counter(row["operator"] for row in rows)
    suspicious = sorted({name for name in operators if name.strip().lower() in TEST_OPERATORS})
    warnings = []
    if suspicious:
        warnings.append(f"台账包含疑似测试操作人：{', '.join(suspicious)}；请确认这些事件是否应写入生产台账")
    result = {
        "archive": str(root),
        "ok": health["ok"],
        "issues": health["issues"],
        "warnings": warnings,
        "events": len(rows),
        "operations": len({row["op_id"] for row in rows}),
        "open_operations": opens,
        "stale_open_operations": stale,
        "stale_hours": stale_hours,
        "operators": dict(sorted(operators.items())),
        "last_event": ({"id": rows[-1]["id"], "loggedAt": rows[-1]["loggedAt"]} if rows else None),
        "chain": {"events_checked": len(rows), "ok": ledger_ok and health.get("chain_ok", False)},
    }
    advice = []
    if not health["ok"]:
        advice.append("先按 issues 修复台账，修复前不要继续追加事件")
    if stale:
        advice.append("存在超过阈值的未闭环操作：核实实际改动后补 commit，或由原操作方以 abort 终结")
    elif opens:
        advice.append(f"存在 {len(opens)} 条未闭环操作，尚未达到 {stale_hours:g} 小时阈值；达到后会被计为超期")
    if not advice:
        advice.append("台账健康，可直接继续登记")
    result["advice"] = advice
    return result


def amend_operation(root, operator, op_id, ref, detail, reason, files=None, evidence=None, verification="", source="cli-amend"):
    """追加一条更正记录：不重写历史事件，用一个新的 begin+commit 操作说明哪里记错了。

    ref 可以是事件编号（OC-YYYYMMDD-NN）或 op_id。被更正的操作必须已进入终态，
    未闭环的操作应补 commit 或用 abort 终结，而不是 amend。
    同一 op_id 与相同内容的重试按幂等返回；若上次只落盘了 begin，则补写 commit 完成同一条更正。
    """
    root = Path(root).expanduser().absolute()
    with FileLock(root / ".oc-log.lock"):
        # amend 也是追加写入：和 begin/commit 一样必须先过台账完整性校验。
        require_healthy_archive(root)
        rows = load_ledger(root, tolerate_partial=True)
    target = next((row for row in rows if row["id"] == ref), None)
    original_op = target["op_id"] if target else ref
    events = [row for row in rows if row["op_id"] == original_op]
    if not events:
        raise LogError(f"找不到被更正的记录：{ref}", "not_found")
    if len(events) == 1:
        raise LogError(f"{original_op} 仍是未闭环操作（只有 begin），请补 commit 或用 abort 终结，不要用 amend", "amend_open_operation")
    primary = target or events[0]
    base_files = [clean_text(item, "files[]", 4096) for item in (files or primary["files"])]
    base_evidence = [clean_text(item, "evidence[]", 4096) for item in (evidence or [])]
    title = f"更正 {primary['id']}"
    detail_text = clean_text(detail, "detail")
    reason_text = clean_text(reason, "reason")
    rollback_text = "仅追加更正记录，不改写历史事件；更正本身有误时再执行一次 amend"
    verification_text = clean_text(verification, "verification") if verification else f"已核对 {primary['id']} 的终态与字段，更正内容与事实一致"
    commit_evidence = base_evidence + [f"更正对象：{primary['id']}（op_id={original_op}，phase={events[-1]['phase']}）"]
    # 提前校验 commit 侧才会落盘的字段：否则 begin 已写入、commit 被拒，会留下半条未闭环更正。
    check_secrets({"title": title, "detail": detail_text, "files": base_files, "reason": reason_text,
                   "ev": commit_evidence, "rollback": rollback_text, "verify": verification_text})
    begin_args = argparse.Namespace(
        location=str(root), deep=False, scan_root=None, max_depth=0, scan_timeout=1, auto_select=False,
        operator=operator, operator_version=os.environ.get("OPENCLAW_HARNESS_VERSION", ""), session="",
        source=source, op_id=op_id, type="DOC", title=title,
        detail=detail_text, files=base_files, reason=reason_text,
        target=primary["target"], evidence=[], rollback="", verification="", confidence="B",
    )
    commit_args = argparse.Namespace(
        **{**begin_args.__dict__,
           "evidence": commit_evidence, "rollback": rollback_text, "verification": verification_text}
    )
    existing = [row for row in rows if row["op_id"] == op_id]
    if existing:
        expected_begin = fingerprint(base_event(begin_args, "begin", "planned", operator))
        expected_commit = fingerprint(base_event(commit_args, "commit", "done", operator))
        phases = [row["phase"] for row in existing]
        same = [fingerprint(row) for row in existing]
        if phases == ["begin", "commit"] and same == [expected_begin, expected_commit]:
            _replay_result(root, existing[-1])
            return {"ok": True, "op_id": op_id, "ref": primary["id"], "ref_op": original_op,
                    "events": [existing[0]["id"], existing[1]["id"]], "idempotent": True}
        if phases == ["begin"] and same == [expected_begin]:
            # 上次在 begin 后中断：同一个 op_id 继续补写 commit，避免更正卡在半条。
            commit_result = append_event(root, commit_args, "commit", "done", operator)
            return {"ok": True, "op_id": op_id, "ref": primary["id"], "ref_op": original_op,
                    "events": [existing[0]["id"], commit_result["record"]["id"]], "idempotent": True, "resumed": True}
        raise LogError(f"op_id 已存在且内容不同或状态异常：{op_id}", "duplicate_operation")
    begin_result = append_event(root, begin_args, "begin", "planned", operator)
    commit_result = append_event(root, commit_args, "commit", "done", operator)
    return {"ok": True, "op_id": op_id, "ref": primary["id"], "ref_op": original_op,
            "events": [begin_result["record"]["id"], commit_result["record"]["id"]], "idempotent": False}


def stats_archive(root):
    root = Path(root).expanduser().absolute()
    with FileLock(root / ".oc-log.lock", create=False):
        rows = load_ledger(root, tolerate_partial=True)
    by_day = collections.Counter(row["d"] for row in rows)
    by_type = collections.Counter(row["ty"] for row in rows)
    by_operator = collections.Counter(row["operator"] for row in rows)
    by_status = collections.Counter(row["status"] for row in rows)
    by_phase = collections.Counter(row["phase"] for row in rows)
    files = collections.Counter(path for row in rows for path in row["files"] if path != "<shell-command-target>")
    grouped = collect_operations(rows)
    opened = sum(1 for events in grouped.values() if len(events) == 1)
    return {
        "ok": True,
        "archive": str(root),
        "events": len(rows),
        "operations": len(grouped),
        "open_operations": opened,
        "first_day": min(by_day) if by_day else None,
        "last_day": max(by_day) if by_day else None,
        "by_day": dict(sorted(by_day.items())),
        "by_type": dict(by_type.most_common()),
        "by_operator": dict(by_operator.most_common()),
        "by_phase": dict(by_phase),
        "by_status": dict(by_status),
        "unique_files": len(files),
        "top_files": [{"path": path, "events": count} for path, count in files.most_common(10)],
    }


def format_stats(payload):
    lines = [
        f"台账：{payload['archive']}",
        f"事件：{payload['events']}；操作：{payload['operations']}；未闭环：{payload['open_operations']}",
        f"日期范围：{payload['first_day'] or '-'} ~ {payload['last_day'] or '-'}",
        f"涉及文件：{payload['unique_files']} 个",
        "", "按类型：",
    ]
    lines += [f"  {name}: {count}" for name, count in payload["by_type"].items()] or ["  无"]
    lines += ["", "按操作人："]
    lines += [f"  {name}: {count}" for name, count in payload["by_operator"].items()] or ["  无"]
    if payload["top_files"]:
        lines += ["", "改动最多的文件："]
        lines += [f"  {item['events']:>3}  {item['path']}" for item in payload["top_files"]]
    return "\n".join(lines)


def migrate_archive(root, operator=None, reason="升级链式台账 schema"):
    root = Path(root).expanduser().absolute()
    if is_reparse(root):
        raise LogError("拒绝迁移链接或 reparse point 台账根", "unsafe_path")
    operator = resolve_operator(operator)
    reason = clean_text(reason or "升级链式台账 schema", "reason")
    check_secrets({"operator": operator, "reason": reason})
    with FileLock(root / ".oc-log.lock"):
        try:
            marker = read_small_json(root / MARKER)
        except Exception as exc:
            raise LogError(f"marker 不可读，无法迁移：{exc}", "marker_invalid")
        if marker.get("plugin") != PLUGIN_ID:
            raise LogError("marker 不是本插件台账", "marker_invalid")
        if marker.get("schema_version") == SCHEMA_VERSION:
            return {"location": str(root), "migrated": False, "from": SCHEMA_VERSION, "to": SCHEMA_VERSION}
        if marker.get("schema_version") != 1:
            raise LogError(f"不支持的 schema 版本：{marker.get('schema_version')}", "schema_unsupported")
        rows = load_ledger(root, allow_legacy=True)
        chained_rows = sum(1 for row in rows if row.get("h"))
        if 0 < chained_rows < len(rows):
            raise LogError("台账链字段不完整，拒绝迁移；请先确认是否被部分改写", "chain_incomplete")
        if rows and chained_rows == len(rows):
            problems = chain_problems(rows)
            if problems:
                raise LogError("现有链已损坏，拒绝在损坏台账上重建链", "chain_invalid", {"issues": problems})
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup_dir = root / "migrations"
        backup_dir.mkdir(exist_ok=True)
        backup = backup_dir / f"ledger-schema1-{stamp}.jsonl"
        shutil.copy2(root / "ledger.jsonl", backup)
        snapshot = backup_dir / f"pre-schema2-{stamp}.zip"
        with zipfile.ZipFile(snapshot, "x", compression=zipfile.ZIP_DEFLATED) as bundle:
            for path in sorted(root.rglob("*")):
                if not path.is_file() or path.name == ".oc-log.lock":
                    continue
                relative = path.relative_to(root)
                if relative.parts and relative.parts[0] == "migrations":
                    continue
                bundle.write(path, relative.as_posix())
        snapshot_digest = sha256_file(snapshot)
        chained = apply_chain(rows)
        atomic_write_text(root / "ledger.jsonl", "".join(json_text(row) + "\n" for row in chained))
        atomic_write_text(root / "schema.json", json.dumps(schema_document(), ensure_ascii=False, indent=2) + "\n")
        atomic_write_text(root / "README.md", README_TEXT)
        atomic_write_text(root / "TEMPLATE.md", TEMPLATE_TEXT)
        if not (root / "location-decision.json").is_file():
            decision = {"plugin": PLUGIN_ID, "schema_version": SCHEMA_VERSION, "operator": operator, "reason": reason, "decidedAt": now_parts()[2]}
            atomic_write_text(root / "location-decision.json", json.dumps(decision, ensure_ascii=False, indent=2) + "\n")
        record = {"from": 1, "to": SCHEMA_VERSION, "operator": operator, "reason": reason, "events": len(chained), "at": now_parts()[2], "backup": backup.name, "snapshot": snapshot.name, "snapshot_sha256": snapshot_digest}
        atomic_write_text(backup_dir / f"migration-{stamp}.json", json.dumps(record, ensure_ascii=False, indent=2) + "\n")
        atomic_write_text(Path(str(snapshot) + ".sha256"), f"{snapshot_digest}  {snapshot.name}\n")
        new_marker = dict(marker)
        new_marker["schema_version"] = SCHEMA_VERSION
        new_marker["plugin_version"] = VERSION
        new_marker["migratedAt"] = now_parts()[2]
        atomic_write_text(root / MARKER, json.dumps(new_marker, ensure_ascii=False, indent=2) + "\n")
        render_archive(root, chained)
        health = verify_archive(root)
        if not health["ok"]:
            raise LogError("迁移后校验未通过", "migrate_verify_failed", health)
    return {"location": str(root), "migrated": True, "from": 1, "to": SCHEMA_VERSION, "events": len(chained), "backup": str(backup), "verify": health}


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def backup_archive(root, destination):
    requested_root = Path(root).expanduser().absolute()
    if is_reparse(requested_root):
        raise LogError("拒绝备份链接或 reparse point 台账根", "unsafe_path")
    root = requested_root.resolve()
    with FileLock(root / ".oc-log.lock"):
        result = verify_archive(root)
        if not result["ok"]:
            raise LogError("台账校验失败，拒绝打包", "verify_failed", result)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        if destination:
            dest = Path(destination).expanduser().absolute()
            archive = dest if dest.suffix.lower() == ".zip" else dest / f"harness-changelog-{stamp}.zip"
        else:
            dest = openclaw_home() / "backups"
            archive = dest / f"harness-changelog-{stamp}.zip"
        archive = archive.absolute()
        try:
            archive.relative_to(root)
        except ValueError:
            pass
        else:
            raise LogError("备份不得放进被备份的台账内", "backup_inside_root")
        archive.parent.mkdir(parents=True, exist_ok=True)
        files = [p for p in root.rglob("*") if p.is_file() and p.name != ".oc-log.lock" and not is_reparse(p)]
        created = False
        try:
            with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as bundle:
                created = True
                for path in sorted(files):
                    bundle.write(path, path.relative_to(root).as_posix())
        except Exception:
            # 只清理本次新建的残留压缩包；"x" 因目标已存在而失败时，那个文件不是本次创建的，不能删。
            if created:
                try:
                    archive.unlink()
                except OSError:
                    pass
            raise
        digest = sha256_file(archive)
        atomic_write_text(Path(str(archive) + ".sha256"), f"{digest}  {archive.name}\n")
        return {"archive": str(archive), "files": len(files), "bytes": archive.stat().st_size, "sha256": digest}


def command_quoted(parts, shell="cmd"):
    if shell == "pwsh":
        # PowerShell 里以引号开头的字符串是表达式而不是命令名，必须用调用运算符。
        return "& " + " ".join("'" + str(p).replace("'", "''") + "'" for p in parts)
    if os.name == "nt":
        return subprocess.list2cmdline([str(p) for p in parts])
    return " ".join(shlex.quote(str(p)) for p in parts)


def hook_configuration(operator=None, location=None, shell="cmd"):
    base = [sys.executable, str(Path(__file__).resolve()), "hook"]
    if operator:
        base += ["--operator", operator]
    if location:
        # 安装时固定台账位置：hook 不再依赖 cwd，也不会因为位置漂移去全盘扫描。
        base += ["--location", str(location)]
    def event(name):
        return command_quoted(base + ["--event", name, "--source", "claude-code-hook", "--no-deep"], shell)
    matcher = "Write|Edit|MultiEdit|NotebookEdit|Bash|PowerShell|pwsh"
    return {"hooks": {
        "PreToolUse": [{"matcher": matcher, "hooks": [{"type": "command", "command": event("pre")}]}],
        "PostToolUse": [{"matcher": matcher, "hooks": [{"type": "command", "command": event("post")}]}],
        "PostToolUseFailure": [{"matcher": matcher, "hooks": [{"type": "command", "command": event("failure")}]}],
    }}


def is_plugin_hook(hook):
    command = hook.get("command", "") if isinstance(hook, dict) else ""
    return "oc_log.py" in command and " hook " in f" {command} " and "claude-code-hook" in command


def merge_hooks(existing, generated):
    result = dict(existing)
    existing_hooks = result.get("hooks", {})
    if not isinstance(existing_hooks, dict):
        raise LogError("settings.json 的 hooks 必须是对象", "settings_invalid")
    result["hooks"] = dict(existing_hooks)
    for event, groups in generated["hooks"].items():
        existing_groups = result["hooks"].get(event, [])
        if not isinstance(existing_groups, list):
            raise LogError(f"hooks.{event} 必须是数组", "settings_invalid")
        target = list(existing_groups)
        cleaned = []
        for old in target:
            if not isinstance(old, dict):
                cleaned.append(old)
                continue
            old_hooks = old.get("hooks", [])
            if not isinstance(old_hooks, list):
                raise LogError(f"hooks.{event} 里的 hooks 必须是数组", "settings_invalid")
            retained = [hook for hook in old_hooks if not is_plugin_hook(hook)]
            # 只有“本来就带插件 hook 且全被移除”的条目才整个删掉；缺少 hooks 键、hooks 为空或还有保留项的条目原样保留，避免误删外来配置。
            if retained or not old_hooks:
                new_old = dict(old)
                if "hooks" in old:
                    new_old["hooks"] = retained
                cleaned.append(new_old)
        target = cleaned
        for group in groups:
            # 既有配置里可能有非对象条目（外来手写内容）；保留它们，只在对象条目里按完整命令去重。
            commands = {
                hook.get("command")
                for old in target if isinstance(old, dict)
                for hook in old.get("hooks", []) if isinstance(hook, dict)
            }
            additions = [hook for hook in group["hooks"] if hook.get("command") not in commands]
            if additions:
                target.append({"matcher": group["matcher"], "hooks": additions})
        result["hooks"][event] = target
    return result


def settings_backup(target):
    target = Path(target)
    candidate = Path(str(target) + ".bak-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    if candidate.exists():
        candidate = Path(str(candidate) + "-" + uuid.uuid4().hex[:8])
    shutil.copy2(target, candidate)
    return candidate


def install_plugin(harness, apply=False, settings=None, operator=None, location=None, shell="cmd"):
    python_script = str(Path(__file__).resolve())
    if harness == "claude-code":
        pinned = Path(location).expanduser().absolute() if location else find_existing_archive()
        payload = hook_configuration(operator, pinned, shell)
    elif harness == "mcp":
        env = {"OPENCLAW_HARNESS_NAME": operator} if operator else {}
        pinned = Path(location).expanduser().absolute() if location else find_existing_archive()
        if pinned:
            env["OPENCLAW_CHANGELOG_HOME"] = str(pinned)
        payload = {"mcpServers": {PLUGIN_ID: {"command": sys.executable, "args": [str(package_root() / "scripts" / "mcp_server.py")], "env": env}}}
    else:
        snippet = Path(package_root() / "references" / "AGENTS.md").read_text(encoding="utf-8").replace("{OC_LOG}", python_script)
        payload = {"AGENTS.md": snippet}
    if not apply:
        return {"applied": False, "harness": harness, "configuration": payload}
    if not settings:
        raise LogError("--apply 必须同时显式给出 --settings；插件不猜 harness 配置位置", "settings_required")
    target = Path(settings).expanduser().absolute()
    backup = None
    if harness in ("claude-code", "mcp"):
        existing = {}
        if target.exists():
            data = read_small_json(target, max_bytes=10485760)
            if not isinstance(data, dict):
                raise LogError("目标配置不是 JSON 对象", "settings_invalid")
            existing = data
        if harness == "claude-code":
            merged = merge_hooks(existing, payload)
        else:
            merged = dict(existing)
            existing_servers = merged.get("mcpServers", {})
            if not isinstance(existing_servers, dict):
                raise LogError("目标配置的 mcpServers 必须是对象", "settings_invalid")
            merged["mcpServers"] = dict(existing_servers)
            merged["mcpServers"].update(payload["mcpServers"])
        if target.exists():
            # 备份放在合并校验通过之后：配置结构非法时直接拒绝，不在目标旁边留下无用的 .bak 文件。
            backup = settings_backup(target)
        atomic_write_text(target, json.dumps(merged, ensure_ascii=False, indent=2) + "\n")
    else:
        block = payload["AGENTS.md"]
        old = target.read_text(encoding="utf-8") if target.exists() else ""
        if "<!-- openclaw-change-log:start -->" in old:
            start = old.index("<!-- openclaw-change-log:start -->")
            end_marker = "<!-- openclaw-change-log:end -->"
            if end_marker not in old[start:]:
                raise LogError("AGENTS.md 的插件块未闭合，拒绝覆盖", "settings_invalid")
            end = old.index(end_marker, start) + len(end_marker)
            new = old[:start] + block.strip() + old[end:]
        else:
            new = old.rstrip() + ("\n\n" if old.strip() else "") + block.strip() + "\n"
        if target.exists():
            backup = settings_backup(target)
        atomic_write_text(target, new)
    return {"applied": True, "harness": harness, "settings": str(target), "backup": str(backup) if backup else None}


def path_under(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (OSError, ValueError):
        return False


def hook_paths(tool_input):
    paths = []
    for key in ("file_path", "path", "notebook_path"):
        value = tool_input.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        # harness 可能传 ~、%USERPROFILE% 或 $HOME 形式；不展开会让范围内的写入被判成范围外而漏记。
        text = expand_env_vars(value.strip())
        if text.startswith("~"):
            text = str(Path.home()) + text[1:]
        paths.append(text)
    return list(dict.fromkeys(paths))


def shell_is_read_only(command):
    stripped = command.strip().lower()
    if any(token in stripped for token in ("&&", "||", ";", "|", "\n", "\r")):
        return False
    read_prefixes = ("openclaw status", "openclaw doctor", "openclaw --version", "openclaw logs", "openclaw get", "openclaw config get", "git status", "git diff", "get-content", "select-string", "get-childitem", "get-process", "get-item", "get-filehash", "test-path", "echo ", "printf ", "write-output", "dir ", "ls ", "cat ", "type ")
    return stripped.startswith(read_prefixes) and not any(token in stripped for token in (">", "set-content", "add-content", "out-file", "remove-item", "del ", "rm "))


def file_fingerprints(paths, max_bytes=16 * 1048576):
    result = []
    for name in paths:
        if name == "<shell-command-target>":
            continue
        path = Path(name)
        try:
            if not path.exists():
                result.append(f"{name} | missing")
            elif not path.is_file() or is_reparse(path):
                result.append(f"{name} | non-regular-or-linked")
            elif path.stat().st_size > max_bytes:
                # hook 在工具调用前同步执行，不能对数据库等大文件做整文件哈希。
                result.append(f"{name} | bytes={path.stat().st_size} | sha256=skipped-large")
            else:
                digest = hashlib.sha256()
                with path.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(chunk)
                result.append(f"{name} | bytes={path.stat().st_size} | sha256={digest.hexdigest().upper()}")
        except OSError as exc:
            result.append(f"{name} | unreadable={type(exc).__name__}")
    return result


def hook_indicates_failure(event, event_name):
    if event_name == "failure" or event.get("tool_use_error") or event.get("error"):
        return True
    response = event.get("tool_response")
    if isinstance(response, dict):
        return response.get("is_error") is True or bool(response.get("error")) or response.get("status") in ("error", "failed")
    return False


def run_hook(args):
    # harness 通过 stdin 传 UTF-8 JSON；Windows 控制台默认代码页会把中文路径解坏。
    if hasattr(sys.stdin, "buffer"):
        raw_bytes = sys.stdin.buffer.read()
    else:
        raw_bytes = sys.stdin.read().encode("utf-8", "replace")
    try:
        raw = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        # 少数 harness 按本地代码页写 stdin；回退而不是阻断写操作，避免漏登记。
        try:
            raw = raw_bytes.decode("gb18030")
        except UnicodeDecodeError:
            raw = raw_bytes.decode("utf-8", "replace")
    try:
        event = json.loads(raw)
    except ValueError as exc:
        raise LogError(f"hook 输入不是合法 JSON：{exc}", "hook_input")
    if not isinstance(event, dict):
        raise LogError("hook 输入必须是对象", "hook_input")
    tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    tool_name = str(event.get("tool_name") or "unknown")
    session = str(event.get("session_id") or "")
    tool_use_id = str(event.get("tool_use_id") or "")
    paths = hook_paths(tool_input)
    roots = [openclaw_home()]
    relevant = [path for path in paths if any(path_under(path, root) for root in roots)]
    if tool_name.lower() in ("bash", "shell", "powershell", "pwsh", "cmd", "cmd.exe", "sh", "zsh"):
        command = tool_input.get("command")
        if isinstance(command, str) and ("openclaw" in command.lower() or ".openclaw" in command.lower()):
            if shell_is_read_only(command):
                return {"action": "allow", "reason": "只读 OpenClaw 命令"}
            if not tool_use_id:
                raise LogError("写型 shell 命令缺 tool_use_id，无法关联前后日志", "hook_identity")
            relevant = list(dict.fromkeys(relevant + ["<shell-command-target>"]))
    if not relevant:
        return {"action": "allow", "reason": "目标不在 OpenClaw 范围内"}
    if not tool_use_id:
        raise LogError("写操作缺 tool_use_id，无法生成稳定 op_id", "hook_identity")
    args.op_id = "hook-" + hashlib.sha256((session + "\0" + tool_use_id).encode("utf-8")).hexdigest()[:24]
    args.session = session
    args.files = relevant
    args.target = "openclaw"
    args.operator_version = os.environ.get("OPENCLAW_HARNESS_VERSION", "")
    operator = resolve_operator(args.operator)
    # hook 不允许新建台账：位置漂移时应报错，而不是把历史切到一个空目录。
    root, location = resolve_for_write(args, operator, allow_init=False)
    relevant = [path for path in relevant if path == "<shell-command-target>" or not path_under(path, root)]
    if not relevant:
        return {"action": "allow", "reason": "插件自身日志写入不递归登记"}
    args.files = relevant
    if args.event == "pre":
        args.type = "SCRIPT" if tool_name.lower() in ("bash", "shell", "powershell", "pwsh", "cmd", "cmd.exe", "sh", "zsh") else "CONFIG"
        args.title = f"{tool_name} 修改 OpenClaw"
        args.detail = f"harness 计划执行 {tool_name}；输入键={','.join(sorted(tool_input))}；目标清单位于 files"
        args.reason = "修改前硬门自动登记"
        args.evidence = file_fingerprints(relevant)
        args.rollback, args.verification = "", ""
        args.confidence = "C"
        try:
            result = append_event(root, args, "begin", "planned", operator)
        except LogError as exc:
            if exc.code != "duplicate_operation":
                raise
            with FileLock(root / ".oc-log.lock"):
                rows = load_ledger(root)
                existing = [row for row in rows if row["op_id"] == args.op_id]
                if len(existing) != 1 or existing[0]["phase"] != "begin":
                    raise
                # harness 重试同一 tool_use_id 时不应二次阻断；已有 planned 记录即为本次登记。
                result = _replay_result(root, existing[0])
        result.update({"action": "allow", "location": location})
        return result
    failed = hook_indicates_failure(event, args.event)
    args.type = None
    args.title = None
    args.detail = None
    args.reason = "harness 写操作失败" if failed else "harness 写操作成功"
    args.evidence = [f"hook event={args.event}; tool={tool_name}; tool_use_id={tool_use_id}"] + file_fingerprints(relevant)
    args.rollback = "使用 harness 检查点或该文件的修改前备份恢复；本 hook 不伪造备份路径"
    args.verification = "harness 报告工具失败" if failed else "harness 报告工具成功；语义正确性由智能体另行验证"
    args.confidence = "A"
    wanted = "abort" if failed else "commit"
    try:
        if failed:
            result = append_event(root, args, "abort", "failed", operator)
        else:
            result = append_event(root, args, "commit", "done", operator)
    except LogError as exc:
        if exc.code not in ("commit_conflict", "abort_conflict"):
            raise
        with FileLock(root / ".oc-log.lock"):
            rows = load_ledger(root)
            existing = [row for row in rows if row["op_id"] == args.op_id and row["phase"] == wanted]
            if not existing:
                raise
            # 同一 session+tool_use_id 的 post/failure 重试：证据里的文件指纹已变化，按幂等处理。
            result = _replay_result(root, existing[-1])
    result.update({"action": "allow", "location": location})
    return result


def add_location_args(parser, deep_default=True):
    parser.add_argument("--location")
    parser.add_argument("--deep", action=argparse.BooleanOptionalAction, default=deep_default, help="无标准点位时扫描固定磁盘")
    parser.add_argument("--scan-root", action="append", help="限制扫描根，可重复；用于测试或受控环境")
    parser.add_argument("--max-depth", type=int, default=10)
    parser.add_argument("--scan-timeout", type=float, default=120)
    parser.add_argument("--auto-select", action="store_true", help="无点位且扫描完整时按明确规则选择首个可写候选")


def add_operator_args(parser):
    parser.add_argument("--operator")
    parser.add_argument("--operator-version")
    parser.add_argument("--session")
    parser.add_argument("--source", default="cli")


def add_change_args(parser, phase):
    begin = phase == "begin"
    commit = phase == "commit"
    parser.add_argument("--op-id")
    parser.add_argument("--type", choices=TYPES, default="CONFIG" if begin else None)
    parser.add_argument("--title", required=begin)
    parser.add_argument("--detail", required=begin)
    parser.add_argument("--files", action="append", required=begin, help="影响文件；重复传入")
    parser.add_argument("--reason", required=begin)
    parser.add_argument("--target", default="openclaw" if begin else None)
    parser.add_argument("--evidence", action="append", required=commit, default=None if commit else [])
    parser.add_argument("--rollback", required=commit, default=None if commit else "")
    parser.add_argument("--verification", required=commit, default=None if commit else "")
    parser.add_argument("--confidence", choices=("A", "B", "C"), default=None)


def build_parser():
    parser = argparse.ArgumentParser(prog="oc-log", description="OpenClaw harness change logger")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command", required=True)
    discover = sub.add_parser("discover")
    add_location_args(discover)
    init = sub.add_parser("init")
    init.add_argument("--location", required=True)
    init.add_argument("--operator")
    init.add_argument("--reason", default="harness 智能体选择独立日志位置")
    for name in ("begin", "commit", "abort"):
        item = sub.add_parser(name)
        add_location_args(item)
        add_operator_args(item)
        add_change_args(item, name)
        if name == "abort":
            item.add_argument("--status", choices=("failed", "rolled_back"), default="failed")
    for name in ("render", "verify"):
        item = sub.add_parser(name)
        item.add_argument("--location", required=True)
    backup = sub.add_parser("backup")
    backup.add_argument("--location", required=True)
    backup.add_argument("--dest")
    install = sub.add_parser("install")
    install.add_argument("--harness", choices=("claude-code", "mcp", "generic"), required=True)
    install.add_argument("--apply", action="store_true")
    install.add_argument("--print", action="store_true", help="只输出配置；默认行为")
    install.add_argument("--settings")
    install.add_argument("--operator")
    install.add_argument("--location", help="把 hook 固定到指定台账；省略时定位已有台账")
    install.add_argument("--shell", choices=("cmd", "pwsh"), default="cmd",
                         help="hook 命令的转义风格：cmd（cmd/sh 执行）或 pwsh（PowerShell 执行）")
    hook = sub.add_parser("hook")
    add_location_args(hook, deep_default=False)
    hook.add_argument("--event", choices=("pre", "post", "failure"), required=True)
    hook.add_argument("--operator")
    hook.add_argument("--source", default="hook")
    migrate = sub.add_parser("migrate")
    migrate.add_argument("--location", required=True)
    migrate.add_argument("--operator")
    migrate.add_argument("--reason", default="升级链式台账 schema")
    doctor = sub.add_parser("doctor")
    doctor.add_argument("--location", required=True)
    doctor.add_argument("--stale-hours", type=float, default=24)
    doctor.add_argument("--strict", action="store_true", help="存在超期未闭环操作时以退出码 3 结束")
    listing = sub.add_parser("list", help="按操作聚合列出事件")
    listing.add_argument("--location")
    listing.add_argument("--op-id")
    listing.add_argument("--operator")
    listing.add_argument("--status", choices=("planned", "done", "failed", "rolled_back"))
    listing.add_argument("--type", choices=TYPES, help="按改动类型过滤")
    listing.add_argument("--grep", help="在标题、变更、原因、op_id 和文件路径里做不区分大小写的子串搜索")
    listing.add_argument("--open", action="store_true", help="只看未闭环操作")
    listing.add_argument("--since", help="起始日期 YYYY-MM-DD（含）")
    listing.add_argument("--until", help="结束日期 YYYY-MM-DD（含）")
    listing.add_argument("--limit", type=int, default=50)
    listing.add_argument("--json", action="store_true", help="输出 JSON 而不是表格")
    show = sub.add_parser("show", help="查看单个操作的全部事件")
    show.add_argument("--location")
    show.add_argument("--op-id")
    show.add_argument("--id", help="事件编号；与 --op-id 二选一")
    show.add_argument("--json", action="store_true")
    stats = sub.add_parser("stats", help="按类型、操作人、文件统计台账")
    stats.add_argument("--location")
    stats.add_argument("--json", action="store_true")
    amend = sub.add_parser("amend", help="追加一条更正记录，不改写历史事件")
    amend.add_argument("--location")
    amend.add_argument("--operator")
    amend.add_argument("--op-id", required=True, help="本次更正使用的新 op_id")
    amend.add_argument("--ref", required=True, help="被更正的事件编号（OC-YYYYMMDD-NN）或 op_id")
    amend.add_argument("--detail", required=True, help="更正了什么、正确值是什么")
    amend.add_argument("--reason", required=True, help="为什么要更正")
    amend.add_argument("--files", action="append", help="影响文件；省略时沿用被更正操作")
    amend.add_argument("--evidence", action="append", help="佐证材料；会附加更正对象说明")
    amend.add_argument("--verification", default="")
    amend.add_argument("--json", action="store_true")
    repair = sub.add_parser("repair", help="修复写入中断留下的 ledger.jsonl 末尾残行（先备份，再截断残行并严格校验）")
    repair.add_argument("--location", required=True)
    repair.add_argument("--dry-run", action="store_true", help="只检查能否修复，不改动任何文件")
    repair.add_argument("--json", action="store_true")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        for attr in ("location", "settings", "dest"):
            value = getattr(args, attr, None)
            if isinstance(value, str) and value.strip():
                setattr(args, attr, str(expand_path_value(value, Path.cwd())))
        if args.command == "discover":
            if args.max_depth < 0 or args.scan_timeout <= 0:
                raise LogError("max-depth 必须非负，scan-timeout 必须大于零", "scan_argument")
            result = discover_location(args.location, args.deep, args.scan_root, args.max_depth, args.scan_timeout, args.auto_select)
            emit(result)
            return 0 if result["status"] == "selected" else 3
        if args.command == "init":
            emit(init_archive(args.location, args.operator, args.reason))
            return 0
        if args.command in ("begin", "commit", "abort"):
            if args.command != "begin" and not args.op_id:
                raise LogError(f"{args.command} 必须传 --op-id", "op_id_required")
            operator = resolve_operator(args.operator)
            if args.command == "begin":
                # 先校验字段，再允许初始化：非法输入不应在磁盘上留下一个空台账。
                prevalidate_begin(args, operator)
                root, location = resolve_for_write(args, operator, allow_init=True)
            else:
                # commit/abort 必须对应已落盘的 begin，不能因为位置写错就新建空台账。
                root, location = resolve_for_write(args, operator, allow_init=False)
            status = "planned" if args.command == "begin" else ("done" if args.command == "commit" else args.status)
            result = append_event(root, args, args.command, status, operator)
            result["location_resolution"] = location
            emit(result)
            return 0
        if args.command == "render":
            root = Path(args.location).expanduser().absolute()
            with FileLock(root / ".oc-log.lock"):
                emit(render_archive(root))
            return 0
        if args.command == "verify":
            root = Path(args.location).expanduser().absolute()
            # verify 只读：锁文件不存在时不创建、不加锁（与 list/show/stats/doctor 一致）。
            with FileLock(root / ".oc-log.lock", create=False):
                result = verify_archive(root)
            emit(result)
            return 0 if result["ok"] else 1
        if args.command == "backup":
            emit(backup_archive(args.location, args.dest))
            return 0
        if args.command == "migrate":
            emit(migrate_archive(args.location, args.operator, args.reason))
            return 0
        if args.command == "doctor":
            if args.stale_hours < 0:
                raise LogError("stale-hours 不能为负", "doctor_argument")
            result = doctor_archive(args.location, args.stale_hours)
            emit(result)
            if not result["ok"]:
                return 1
            return 3 if (args.strict and result["stale_open_operations"]) else 0
        if args.command == "list":
            if args.limit < 0:
                raise LogError("limit 不能为负", "list_argument")
            since = check_day(args.since, "--since")
            until = check_day(args.until, "--until")
            if since and until and since > until:
                raise LogError("--since 不能晚于 --until", "list_argument")
            root = resolve_for_read(args)
            result = list_operations(root, args.op_id, args.operator, args.status, args.open, since, until,
                                     args.limit, args.type, args.grep)
            if args.json:
                emit(result)
            else:
                write_text(format_operations_table(result["operations"]) + "\n")
                write_text(f"共 {result['matched']} 条，显示 {result['returned']} 条\n")
            return 0
        if args.command == "show":
            root = resolve_for_read(args)
            result = show_operation(root, args.op_id, args.id)
            if args.json:
                emit(result)
            else:
                write_text(format_operation_markdown(result))
            return 0
        if args.command == "stats":
            result = stats_archive(resolve_for_read(args))
            if args.json:
                emit(result)
            else:
                write_text(format_stats(result) + "\n")
            return 0
        if args.command == "amend":
            operator = resolve_operator(args.operator)
            root = resolve_for_read(args)
            result = amend_operation(root, operator, args.op_id, args.ref, args.detail, args.reason,
                                     args.files, args.evidence, args.verification)
            if args.json:
                emit(result)
            else:
                write_text(f"已追加更正：{result['events'][0]} → {result['events'][1]}（对象 {result['ref']}）\n")
            return 0
        if args.command == "repair":
            result = repair_archive(args.location, args.dry_run)
            if args.json:
                emit(result)
            elif result.get("repaired"):
                write_text(f"已修复末尾残行：丢弃 {result['removed_bytes']} 字节，原样备份到 {result['backup']}\n")
            elif result.get("dry_run") and result.get("can_repair"):
                write_text(f"可修复：末尾残行 {result['removed_bytes']} 字节；去掉 --dry-run 后执行修复\n")
            else:
                write_text(f"台账完整，无需修复（{result['events']} 条事件）\n")
            return 0
        if args.command == "install":
            if args.apply and args.print:
                raise LogError("--apply 与 --print 不能同时使用", "install_argument")
            emit(install_plugin(args.harness, args.apply, args.settings, args.operator, args.location, args.shell))
            return 0
        if args.command == "hook":
            result = run_hook(args)
            emit(result)
            return 0
        parser.error("未知命令")
    except LogError as exc:
        if getattr(args, "command", None) == "hook":
            # pre 失败必须阻断；post/failure 失败只告警，不能把已成功的工具改判为失败。
            sys.stderr.write(f"openclaw-change-log [{exc.code}]: {exc}\n")
            return 2 if getattr(args, "event", None) == "pre" else 0
        emit({"ok": False, "error": str(exc), "code": exc.code, "details": exc.details, "persisted": exc.persisted})
        return 1
    except (OSError, ValueError) as exc:
        if getattr(args, "command", None) == "hook":
            sys.stderr.write(f"openclaw-change-log: {exc}\n")
            return 2 if getattr(args, "event", None) == "pre" else 0
        emit({"ok": False, "error": str(exc), "code": type(exc).__name__})
        return 1
    except Exception as exc:  # noqa: BLE001 - hook 必须 fail-closed，不能因插件自身异常放行写操作
        if getattr(args, "command", None) == "hook":
            sys.stderr.write(f"openclaw-change-log: 内部错误 {type(exc).__name__}: {exc}\n")
            return 2 if getattr(args, "event", None) == "pre" else 0
        emit({"ok": False, "error": f"{type(exc).__name__}: {exc}", "code": "internal_error"})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
