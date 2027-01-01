"""标准 MCP (Model Context Protocol, stdio & Streamable HTTP) 客户端引擎。

设计要点：
1. 严守 MCP 官方唯二现行标准传输协议：
   - stdio：纯标准库 NDJSON JSON-RPC 2.0 引擎；
   - http：基于 httpx（trust_env=True）的标准 Streamable HTTP（兼容 2025-03-26 / 2025-06-18 / 2025-11-25），
     支持 application/json 与 text/event-stream（W3C SSE）双模式响应、Mcp-Session-Id 生命周期、
     MCP-Protocol-Version 协商头、404 会话过期自动重握手与关闭期 HTTP DELETE（静默兼容 405）；
2. 配置文件固定读取 MSH_HOME/mcp.json（标准 {"mcpServers": {...}}），严格字段白名单 Fail-closed 校验；
   支持 env / headers 的 ${VAR_NAME} 按名展开（优先 MSH_HOME/.env，回退 os.environ，未引用密钥零泄露）；
   支持 stdio / http 通用的子工具静态过滤（includeTools 与 excludeTools 互斥，发现期过滤 + 执行期防御性二次校验）；
3. 双阶段生命周期：
   - 发现阶段按 mcp.json 文件指纹缓存元数据，拿完 tools/list 即刻关闭回收（平时 0 常驻进程/连接）；
   - 执行阶段按 (session_id, server_name) 懒启动并复用有状态会话；
   - CancelledError、传输崩溃、会话删除、reload_agents、webui/headless 退出与 atexit 均确定性回收资源。
"""

from __future__ import annotations

import asyncio
import atexit
from collections import deque
from concurrent.futures import (
    Future as ThreadFuture,
    ThreadPoolExecutor,
    TimeoutError as FutureTimeoutError,
)
import copy
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Callable, Literal
from urllib.parse import urlsplit
import weakref

from dotenv import dotenv_values
import httpx

from ms_harness.config import get_env_file, get_mcp_json_path
from ms_harness.tools.shell import IS_WIN, kill_process_tree

PROTOCOL_VERSION = "2025-03-26"
CLIENT_INFO = {"name": "ms-harness", "version": "0.1.0"}

DISCOVERY_TIMEOUT = 15.0
CALL_TIMEOUT = 60.0
_HTTP_DELETE_TIMEOUT = 3.0
_HTTP_ERROR_BODY_LIMIT = 4096

_VALID_TRANSPORTS = frozenset({"stdio", "http"})
_STDIO_ALLOWED_KEYS = frozenset(
    {"type", "command", "args", "env", "cwd", "includeTools", "excludeTools"}
)
_HTTP_ALLOWED_KEYS = frozenset(
    {"type", "url", "headers", "includeTools", "excludeTools"}
)

_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_STDERR_MAX_LINES = 30

_discovery_lock = threading.RLock()
_discovery_fingerprint: tuple | None = None
_discovery_cache: dict[str, "McpServerMeta"] = {}

_pool_lock = threading.RLock()
_runtime_clients: dict[tuple[str, str], "McpStdioProcess | McpHttpClient"] = {}
_loop_locks: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[str, str], asyncio.Lock]
] = weakref.WeakKeyDictionary()


class _McpTransportError(RuntimeError):
    """MCP 传输层断开、超时、网络异常或进程崩溃（触发销毁该会话连接/子进程）。"""


@dataclass(frozen=True)
class McpServerConfig:
    name: str
    transport: Literal["stdio", "http"] = "stdio"
    command: str = ""
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    include_tools: tuple[str, ...] | None = None
    exclude_tools: tuple[str, ...] | None = None

    def is_tool_allowed(self, raw_name: str) -> bool:
        """按静态过滤字段（includeTools / excludeTools）判断原始子工具名是否被允许。"""
        if self.include_tools is not None:
            return raw_name in self.include_tools
        if self.exclude_tools is not None:
            return raw_name not in self.exclude_tools
        return True


@dataclass(frozen=True)
class McpToolDef:
    server_name: str
    raw_name: str
    full_name: str
    description: str
    input_schema: dict
    openai_schema: dict


@dataclass(frozen=True)
class McpServerMeta:
    name: str
    tools: tuple[McpToolDef, ...]


def _validate_server_name(name: object, path: Path) -> str:
    if (
        not isinstance(name, str)
        or not name
        or name != name.strip()
        or "__" in name
        or any(ch.isspace() for ch in name)
        or not _SERVER_NAME_RE.fullmatch(name)
    ):
        raise ValueError(
            f"mcp.json 包含非法 Server 名称 {name!r}（{path}；须为仅含字母/数字/_/- 的非空标识，且不得包含双下划线 '__' 或空白）。"
        )
    return name


def _validate_http_url(raw_url: object, server_name: str, path: Path) -> str:
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError(
            f"mcp.json 中 HTTP Server {server_name!r} 缺少非空字符串 url: {path}"
        )
    url = raw_url.strip()
    if any(ch.isspace() for ch in url):
        raise ValueError(
            f"mcp.json 中 HTTP Server {server_name!r} 的 url 包含空白字符: {raw_url!r}（{path}）"
        )
    if not url.startswith(("http://", "https://")):
        raise ValueError(
            f"mcp.json 中 HTTP Server {server_name!r} 的 url 必须以 'http://' 或 'https://' 开头: {raw_url!r}（{path}）"
        )
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ValueError(
            f"mcp.json 中 HTTP Server {server_name!r} 的 url 不是合法的 HTTP(S) 地址: {raw_url!r}（{path}）"
        )
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError(
            f"mcp.json 中 HTTP Server {server_name!r} 的 url 端口非法: {raw_url!r}（{path}）"
        ) from None
    return url


def _parse_tool_filter(
    raw_cfg: dict, field_name: str, server_name: str, path: Path
) -> tuple[str, ...] | None:
    if field_name not in raw_cfg:
        return None
    raw_list = raw_cfg[field_name]
    if not isinstance(raw_list, list):
        raise ValueError(
            f"mcp.json 中 Server {server_name!r} 的 {field_name} 必须是非空字符串列表: {path}"
        )
    validated: list[str] = []
    for item in raw_list:
        if not isinstance(item, str) or not item.strip() or item != item.strip():
            raise ValueError(
                f"mcp.json 中 Server {server_name!r} 的 {field_name} 包含非法工具名 {item!r}（每个元素须为无首尾空白的非空字符串）: {path}"
            )
        validated.append(item)
    return tuple(validated)


def load_mcp_config(mcp_json_path: Path | None = None) -> dict[str, McpServerConfig]:
    """解析并 Fail-closed 校验 MSH_HOME/mcp.json；文件不存在时返回空字典。"""
    path = get_mcp_json_path() if mcp_json_path is None else Path(mcp_json_path)
    if not path.exists():
        return {}
    if not path.is_file():
        raise ValueError(f"mcp.json 路径不是普通文件: {path}")

    try:
        raw_text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"mcp.json 编码错误（须为 UTF-8）: {path}（{e}）") from None
    except OSError as e:
        raise ValueError(f"mcp.json 读取失败: {path}（{e}）") from None

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as e:
        raise ValueError(f"mcp.json JSON 解析失败: {path}（第 {e.lineno} 行: {e.msg}）") from None

    if not isinstance(data, dict):
        raise ValueError(f"mcp.json 顶层必须是 JSON 对象: {path}")

    unknown_top = [k for k in data if k != "mcpServers"]
    if unknown_top:
        raise ValueError(
            f"mcp.json 包含未知顶层键 {unknown_top}（{path}；仅允许 'mcpServers'）。"
        )

    raw_servers = data.get("mcpServers")
    if raw_servers is None:
        if "mcpServers" in data:
            raise ValueError(f"mcp.json 中 mcpServers 必须是对象: {path}")
        return {}
    if not isinstance(raw_servers, dict):
        raise ValueError(f"mcp.json 中 mcpServers 必须是对象: {path}")

    configs: dict[str, McpServerConfig] = {}
    for raw_name, raw_cfg in raw_servers.items():
        server_name = _validate_server_name(raw_name, path)
        if not isinstance(raw_cfg, dict):
            raise ValueError(f"mcp.json 中 Server {server_name!r} 的配置必须是对象: {path}")

        if "type" in raw_cfg:
            raw_type = raw_cfg["type"]
            if not isinstance(raw_type, str) or raw_type not in _VALID_TRANSPORTS:
                raise ValueError(
                    f"mcp.json 中 Server {server_name!r} 的 type={raw_type!r} 非法"
                    f"（仅支持 'stdio' 与 'http'）: {path}"
                )
            transport: Literal["stdio", "http"] = raw_type  # type: ignore[assignment]
        else:
            transport = "stdio"

        allowed_keys = _STDIO_ALLOWED_KEYS if transport == "stdio" else _HTTP_ALLOWED_KEYS
        unknown_keys = [k for k in raw_cfg if k not in allowed_keys]
        if unknown_keys:
            raise ValueError(
                f"mcp.json 中 {transport} Server {server_name!r} 包含非法或未知字段 {unknown_keys}"
                f"（仅允许 {sorted(allowed_keys)}）: {path}"
            )

        if "includeTools" in raw_cfg and "excludeTools" in raw_cfg:
            raise ValueError(
                f"mcp.json 中 Server {server_name!r} 不能同时配置 includeTools 与 excludeTools"
                f"（两者互斥，同一时间只能配置其一）: {path}"
            )
        include_tools = _parse_tool_filter(raw_cfg, "includeTools", server_name, path)
        exclude_tools = _parse_tool_filter(raw_cfg, "excludeTools", server_name, path)

        if transport == "stdio":
            command = raw_cfg.get("command")
            if not isinstance(command, str) or not command.strip():
                raise ValueError(
                    f"mcp.json 中 Server {server_name!r} 缺少非空字符串 command: {path}"
                )

            args_tuple: tuple[str, ...] = ()
            if "args" in raw_cfg:
                raw_args = raw_cfg["args"]
                if not isinstance(raw_args, list) or not all(
                    isinstance(a, str) for a in raw_args
                ):
                    raise ValueError(
                        f"mcp.json 中 Server {server_name!r} 的 args 必须是字符串列表: {path}"
                    )
                args_tuple = tuple(raw_args)

            env_dict: dict[str, str] = {}
            if "env" in raw_cfg:
                raw_env = raw_cfg["env"]
                if not isinstance(raw_env, dict) or not all(
                    isinstance(k, str) and bool(k.strip()) and isinstance(v, str)
                    for k, v in raw_env.items()
                ):
                    raise ValueError(
                        f"mcp.json 中 Server {server_name!r} 的 env 必须是非空字符串键与字符串值字典: {path}"
                    )
                env_dict = dict(raw_env)

            cwd_val: str | None = None
            if "cwd" in raw_cfg:
                raw_cwd = raw_cfg["cwd"]
                if not isinstance(raw_cwd, str):
                    raise ValueError(
                        f"mcp.json 中 Server {server_name!r} 的 cwd 必须是字符串: {path}"
                    )
                cwd_val = raw_cwd.strip() or None

            configs[server_name] = McpServerConfig(
                name=server_name,
                transport="stdio",
                command=command.strip(),
                args=args_tuple,
                env=env_dict,
                cwd=cwd_val,
                include_tools=include_tools,
                exclude_tools=exclude_tools,
            )
        else:
            url = _validate_http_url(raw_cfg.get("url"), server_name, path)

            headers_dict: dict[str, str] = {}
            if "headers" in raw_cfg:
                raw_headers = raw_cfg["headers"]
                if not isinstance(raw_headers, dict) or not all(
                    isinstance(k, str) and bool(k.strip()) and isinstance(v, str)
                    for k, v in raw_headers.items()
                ):
                    raise ValueError(
                        f"mcp.json 中 HTTP Server {server_name!r} 的 headers 必须是非空字符串键与字符串值字典: {path}"
                    )
                headers_dict = dict(raw_headers)

            configs[server_name] = McpServerConfig(
                name=server_name,
                transport="http",
                url=url,
                headers=headers_dict,
                include_tools=include_tools,
                exclude_tools=exclude_tools,
            )

    return configs


def _resolve_command(command: str) -> str:
    if IS_WIN:
        resolved = shutil.which(command)
        if resolved:
            return resolved
    return command


def _resolve_secret_mapping(
    server_name: str,
    raw_mapping: dict[str, str],
    *,
    field_name: str,
) -> dict[str, str]:
    """按 Claude Code .mcp.json 规范展开 env / headers 字符串值中的 ${VAR_NAME}。

    每次调用实时从 MSH_HOME/.env（dotenv_values）按名查找非空值，未命中时回退 os.environ 非空值；
    均未定义或为空则 Fail-closed 抛出 ValueError。未显式引用的 .env 密钥绝不外泄。
    """
    if not raw_mapping:
        return {}

    dotenv_vals: dict[str, str | None] | None = None
    env_file = get_env_file()

    def _lookup(var_name: str, item_key: str) -> str:
        nonlocal dotenv_vals
        if dotenv_vals is None:
            dotenv_vals = (
                dotenv_values(env_file, encoding="utf-8")
                if env_file.is_file()
                else {}
            )
        val = dotenv_vals.get(var_name)
        if val is not None and val != "":
            return val
        os_val = os.environ.get(var_name)
        if os_val is not None and os_val != "":
            return os_val
        raise ValueError(
            f"MCP Server '{server_name}' 的 {field_name}.{item_key} 引用了未定义或为空的环境变量 "
            f"'${{{var_name}}}'，请在 {env_file} 或系统环境变量中配置 {var_name}。"
        )

    resolved: dict[str, str] = {}
    for key, value in raw_mapping.items():
        if "${" in value:
            resolved[key] = _ENV_VAR_RE.sub(lambda m: _lookup(m.group(1), key), value)
        else:
            resolved[key] = value
    return resolved


def _format_rpc_error(error: object) -> str:
    if isinstance(error, dict):
        code = error.get("code")
        msg = error.get("message") or str(error)
        return f"[{code}] {msg}" if code is not None else str(msg)
    return str(error)


def _format_mcp_content(content: object) -> str:
    if not isinstance(content, list):
        return "" if content is None else str(content)
    parts: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            parts.append(str(item))
            continue
        ctype = item.get("type")
        if ctype == "text":
            parts.append(str(item.get("text", "")))
        elif ctype == "image":
            mime = item.get("mimeType") or "image"
            parts.append(f"[image: {mime}]")
        elif ctype == "audio":
            mime = item.get("mimeType") or "audio"
            parts.append(f"[audio: {mime}]")
        elif ctype == "resource":
            res = item.get("resource") if isinstance(item.get("resource"), dict) else {}
            if isinstance(res.get("text"), str):
                parts.append(res["text"])
            else:
                uri = res.get("uri") or ""
                mime = res.get("mimeType") or "resource"
                parts.append(f"[resource: {uri or mime}]")
        else:
            parts.append(json.dumps(item, ensure_ascii=False))
    return "\n".join(p for p in parts if p != "")


def _build_tool_defs(
    cfg: McpServerConfig, raw_tools: list[dict]
) -> tuple[McpToolDef, ...]:
    """校验服务端 tools/list 原始条目、去重、应用 includeTools/excludeTools 过滤并生成 Schema。"""
    defs: list[McpToolDef] = []
    seen_names: set[str] = set()
    for item in raw_tools:
        if not isinstance(item, dict):
            raise ValueError(
                f"MCP Server '{cfg.name}' 返回了非对象工具条目: {item!r}"
            )
        raw_name = item.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError(
                f"MCP Server '{cfg.name}' 包含缺少有效 name 的工具定义: {item!r}"
            )
        raw_name = raw_name.strip()
        if raw_name in seen_names:
            raise ValueError(f"MCP Server '{cfg.name}' 返回重复工具名: {raw_name!r}")
        seen_names.add(raw_name)

        if not cfg.is_tool_allowed(raw_name):
            continue

        description = str(item.get("description") or "").strip()
        raw_schema = item.get("inputSchema")
        if isinstance(raw_schema, dict) and raw_schema:
            input_schema = copy.deepcopy(raw_schema)
        else:
            input_schema = {"type": "object", "properties": {}}
        full_name = f"{cfg.name}__{raw_name}"
        openai_schema = {
            "type": "function",
            "function": {
                "name": full_name,
                "description": description,
                "parameters": copy.deepcopy(input_schema),
            },
        }
        defs.append(
            McpToolDef(
                server_name=cfg.name,
                raw_name=raw_name,
                full_name=full_name,
                description=description,
                input_schema=input_schema,
                openai_schema=openai_schema,
            )
        )
    return tuple(defs)


def _collect_tools_list_sync(
    cfg: McpServerConfig,
    request_fn: Callable[[str, dict], dict],
    *,
    error_suffix_fn: Callable[[], str] | None = None,
) -> tuple[McpToolDef, ...]:
    """分页拉取 tools/list（防 cursor 循环）并应用静态过滤规则。"""
    raw_tools: list[dict] = []
    cursor: str | None = None
    seen_cursors: set[str] = set()

    while True:
        params = {"cursor": cursor} if cursor is not None else {}
        resp = request_fn("tools/list", params)
        if resp.get("error") is not None:
            suffix = error_suffix_fn() if error_suffix_fn is not None else ""
            raise RuntimeError(
                f"MCP Server '{cfg.name}' tools/list 失败: {_format_rpc_error(resp['error'])}{suffix}"
            )
        result = resp.get("result")
        if not isinstance(result, dict):
            raise RuntimeError(
                f"MCP Server '{cfg.name}' tools/list 返回格式非法（result 不是对象）。"
            )
        page_tools = result.get("tools") or []
        if not isinstance(page_tools, list):
            raise RuntimeError(
                f"MCP Server '{cfg.name}' tools/list 返回格式非法（tools 不是列表）。"
            )
        raw_tools.extend(page_tools)
        next_cursor = result.get("nextCursor")
        if not next_cursor:
            break
        if not isinstance(next_cursor, str):
            raise RuntimeError(
                f"MCP Server '{cfg.name}' tools/list nextCursor 非字符串: {next_cursor!r}"
            )
        if next_cursor in seen_cursors:
            raise RuntimeError(
                f"MCP Server '{cfg.name}' tools/list 分页 cursor 循环: {next_cursor!r}"
            )
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    return _build_tool_defs(cfg, raw_tools)


# ---------------------------------------------------------------------------
# Streamable HTTP 公共协议组件（同步发现与异步执行共享同一规范状态机）
# ---------------------------------------------------------------------------


class _SseEventParser:
    """标准 W3C SSE (text/event-stream) 增量逐帧解析器。"""

    def __init__(self) -> None:
        self._event_type = ""
        self._data_lines: list[str] = []
        self._has_data = False
        self._seen_first_line = False

    def feed_line(self, raw_line: str) -> tuple[str, str] | None:
        line = raw_line.rstrip("\r\n")
        if not self._seen_first_line:
            self._seen_first_line = True
            if line.startswith("\ufeff"):
                line = line[1:]

        if line == "":
            return self.flush()
        if line.startswith(":"):
            # 心跳 / 注释行
            return None

        if ":" in line:
            field_name, value = line.split(":", 1)
            if value.startswith(" "):
                value = value[1:]
        else:
            field_name, value = line, ""

        if field_name == "event":
            self._event_type = value
        elif field_name == "data":
            self._data_lines.append(value)
            self._has_data = True
        # id / retry 及其他字段按规范接受但不干扰 JSON-RPC 帧提取
        return None

    def flush(self) -> tuple[str, str] | None:
        event_type = self._event_type or "message"
        data = "\n".join(self._data_lines)
        has_data = self._has_data
        self._event_type = ""
        self._data_lines.clear()
        self._has_data = False
        # 跳过无 data 或空 data 引导帧（如 2025-11-25 priming event）
        if not has_data or data == "":
            return None
        return event_type, data


def _match_sse_jsonrpc_response(
    event_type: str,
    data: str,
    request_id: int,
    server_name: str,
) -> dict | None:
    if event_type != "message" or not data.strip():
        return None
    try:
        msg = json.loads(data)
    except json.JSONDecodeError as e:
        raise _McpTransportError(
            f"MCP Server '{server_name}' SSE 响应包含非法 JSON: {e}"
        ) from None
    if (
        isinstance(msg, dict)
        and msg.get("id") == request_id
        and ("result" in msg or "error" in msg)
    ):
        return msg
    return None


def _media_type(content_type: str | None) -> str:
    if not content_type:
        return ""
    return content_type.split(";", 1)[0].strip().lower()


def _build_http_headers(
    config: McpServerConfig,
    *,
    include_post_headers: bool,
    protocol_version: str | None = None,
    session_id: str | None = None,
) -> dict[str, str]:
    resolved_user = _resolve_secret_mapping(
        config.name, config.headers, field_name="headers"
    )
    reserved_lower = {"mcp-protocol-version", "mcp-session-id"}
    if include_post_headers:
        reserved_lower.update({"content-type", "accept"})

    headers: dict[str, str] = {}
    for key, val in resolved_user.items():
        if key.lower() in reserved_lower:
            continue
        headers[key] = val

    if include_post_headers:
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "application/json, text/event-stream"
    if protocol_version:
        headers["MCP-Protocol-Version"] = protocol_version
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    return headers


def _extract_http_error_detail(body_bytes: bytes) -> str:
    text = body_bytes.decode("utf-8", errors="replace").strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        compact = " ".join(text.split())
        return compact[:300] + ("..." if len(compact) > 300 else "")
    if isinstance(parsed, dict):
        if parsed.get("error") is not None:
            return _format_rpc_error(parsed["error"])
        if isinstance(parsed.get("message"), str) and parsed["message"].strip():
            return parsed["message"].strip()
    compact = " ".join(text.split())
    return compact[:300] + ("..." if len(compact) > 300 else "")


def _format_http_error(server_name: str, status_code: int, body_bytes: bytes) -> str:
    detail = _extract_http_error_detail(body_bytes)
    suffix = f": {detail}" if detail else ""
    if status_code == 401:
        return (
            f"MCP Server '{server_name}' HTTP 401 鉴权失败"
            f"（请检查 mcp.json 中的 headers 凭据或 MSH_HOME/.env 密钥配置）{suffix}"
        )
    if status_code == 403:
        return (
            f"MCP Server '{server_name}' HTTP 403 拒绝访问"
            f"（权限不足或鉴权未通过）{suffix}"
        )
    if status_code == 404:
        return (
            f"MCP Server '{server_name}' HTTP 404 未找到端点"
            f"（请核对 mcp.json 中的 url）{suffix}"
        )
    return f"MCP Server '{server_name}' HTTP {status_code} 请求失败{suffix}"


def _parse_jsonrpc_http_body(
    body_bytes: bytes,
    request_id: int,
    server_name: str,
) -> dict:
    try:
        msg = json.loads(body_bytes.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as e:
        raise _McpTransportError(
            f"MCP Server '{server_name}' 返回非法 JSON 响应: {e}"
        ) from None
    if not isinstance(msg, dict) or ("result" not in msg and "error" not in msg):
        raise _McpTransportError(
            f"MCP Server '{server_name}' 返回非法 JSON-RPC 响应对象。"
        )
    if msg.get("id") is not None and msg.get("id") != request_id:
        raise _McpTransportError(
            f"MCP Server '{server_name}' 返回的 JSON-RPC id 不匹配（期望 {request_id}，实际 {msg.get('id')!r}）。"
        )
    return msg


def _extract_negotiated_protocol(resp_msg: dict, server_name: str) -> str:
    if resp_msg.get("error") is not None:
        raise _McpTransportError(
            f"MCP Server '{server_name}' initialize 失败: {_format_rpc_error(resp_msg['error'])}"
        )
    result = resp_msg.get("result")
    if not isinstance(result, dict):
        raise _McpTransportError(
            f"MCP Server '{server_name}' initialize 返回格式非法（result 不是对象）。"
        )
    raw_ver = result.get("protocolVersion")
    if isinstance(raw_ver, str) and raw_ver.strip():
        return raw_ver.strip()
    return PROTOCOL_VERSION


def _read_limited_body_sync(
    resp: httpx.Response, limit: int = _HTTP_ERROR_BODY_LIMIT
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    for chunk in resp.iter_bytes():
        if not chunk:
            continue
        remain = limit - total
        if remain <= 0:
            break
        chunks.append(chunk[:remain])
        total += len(chunks[-1])
        if total >= limit:
            break
    return b"".join(chunks)


async def _read_limited_body_async(
    resp: httpx.Response, limit: int = _HTTP_ERROR_BODY_LIMIT
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.aiter_bytes():
        if not chunk:
            continue
        remain = limit - total
        if remain <= 0:
            break
        chunks.append(chunk[:remain])
        total += len(chunks[-1])
        if total >= limit:
            break
    return b"".join(chunks)


def _check_notification_json_body(
    body_bytes: bytes, method: str, server_name: str
) -> None:
    text = body_bytes.decode("utf-8", errors="replace").strip()
    if not text:
        return
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return
    if isinstance(parsed, dict) and parsed.get("error") is not None:
        raise RuntimeError(
            f"MCP Server '{server_name}' 通知 '{method}' 失败: {_format_rpc_error(parsed['error'])}"
        )


# ---------------------------------------------------------------------------
# stdio 传输客户端
# ---------------------------------------------------------------------------


class McpStdioProcess:
    """单个 MCP stdio 子进程的纯标准库 JSON-RPC 2.0 传输封装。"""

    def __init__(self, config: McpServerConfig):
        self.config = config
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._pending: dict[int, ThreadFuture] = {}
        self._next_id = 0
        self._closed = False
        self._stderr_lines: deque[str] = deque(maxlen=_STDERR_MAX_LINES)

        resolved_env = _resolve_secret_mapping(
            config.name, config.env, field_name="env"
        )
        env = {**os.environ, **resolved_env}
        popen_kwargs: dict = (
            {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
            if IS_WIN
            else {"start_new_session": True}
        )
        cmd = [_resolve_command(config.command), *config.args]
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=config.cwd,
                env=env,
                **popen_kwargs,
            )
        except OSError as e:
            raise _McpTransportError(
                f"启动 MCP Server '{config.name}' 失败（command={config.command!r}）: {e}"
            ) from None

        self._stdout_thread = threading.Thread(
            target=self._read_stdout_loop,
            name=f"mcp-stdout-{config.name}",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stderr_loop,
            name=f"mcp-stderr-{config.name}",
            daemon=True,
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

    @property
    def pid(self) -> int:
        return self._proc.pid

    def is_alive(self) -> bool:
        return not self._closed and self._proc.poll() is None

    def stderr_tail(self) -> str:
        return "\n".join(self._stderr_lines).strip()

    def _stderr_suffix(self) -> str:
        tail = self.stderr_tail()
        return f"\nstderr:\n{tail}" if tail else ""

    def _fail_all_pending(self, exc: Exception) -> None:
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for fut in pending:
            if not fut.done():
                fut.set_exception(exc)

    def _read_stderr_loop(self) -> None:
        stream = self._proc.stderr
        if stream is None:
            return
        try:
            while True:
                raw = stream.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line:
                    self._stderr_lines.append(line)
        except (OSError, ValueError):
            pass

    def _read_stdout_loop(self) -> None:
        stream = self._proc.stdout
        if stream is None:
            return
        try:
            while True:
                raw = stream.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    # 忽略非 JSON 启动杂音行
                    continue
                if not isinstance(msg, dict) or "id" not in msg:
                    continue
                msg_id = msg["id"]
                with self._pending_lock:
                    fut = self._pending.pop(msg_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(msg)
        except (OSError, ValueError):
            pass
        finally:
            rc = self._proc.poll()
            if rc is None:
                try:
                    rc = self._proc.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    rc = None
            self._fail_all_pending(
                _McpTransportError(
                    f"MCP Server '{self.config.name}' 连接已断开（exit_code={rc}）{self._stderr_suffix()}"
                )
            )

    def _write_json(self, payload: dict) -> None:
        line = (
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        with self._write_lock:
            if self._closed or self._proc.stdin is None:
                raise _McpTransportError(f"MCP Server '{self.config.name}' 已关闭。")
            try:
                self._proc.stdin.write(line)
                self._proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as e:
                raise _McpTransportError(
                    f"向 MCP Server '{self.config.name}' 写入失败: {e}{self._stderr_suffix()}"
                ) from None

    def send_notification(self, method: str, params: dict | None = None) -> None:
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._write_json(payload)

    def _start_request(
        self, method: str, params: dict | None = None
    ) -> tuple[int, ThreadFuture]:
        fut: ThreadFuture = ThreadFuture()
        with self._pending_lock:
            if self._closed:
                raise _McpTransportError(f"MCP Server '{self.config.name}' 已关闭。")
            self._next_id += 1
            req_id = self._next_id
            self._pending[req_id] = fut

        payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        try:
            self._write_json(payload)
        except Exception:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise
        return req_id, fut

    def request_sync(
        self,
        method: str,
        params: dict | None = None,
        timeout: float = DISCOVERY_TIMEOUT,
    ) -> dict:
        req_id, fut = self._start_request(method, params)
        try:
            return fut.result(timeout=timeout)
        except FutureTimeoutError:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise _McpTransportError(
                f"MCP Server '{self.config.name}' 请求 '{method}' 超时（{timeout}s）{self._stderr_suffix()}"
            ) from None

    async def request_async(
        self,
        method: str,
        params: dict | None = None,
        timeout: float = CALL_TIMEOUT,
    ) -> dict:
        req_id, fut = self._start_request(method, params)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(fut), timeout=timeout)
        except asyncio.TimeoutError:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            fut.cancel()
            raise _McpTransportError(
                f"MCP Server '{self.config.name}' 调用 '{method}' 超时（{timeout}s）{self._stderr_suffix()}"
            ) from None
        except asyncio.CancelledError:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            fut.cancel()
            raise

    def handshake(self, timeout: float = DISCOVERY_TIMEOUT) -> None:
        resp = self.request_sync(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            },
            timeout=timeout,
        )
        if resp.get("error") is not None:
            raise _McpTransportError(
                f"MCP Server '{self.config.name}' initialize 失败: {_format_rpc_error(resp['error'])}{self._stderr_suffix()}"
            )
        self.send_notification("notifications/initialized")

    def list_tools(self, timeout: float = DISCOVERY_TIMEOUT) -> tuple[McpToolDef, ...]:
        return _collect_tools_list_sync(
            self.config,
            lambda method, params: self.request_sync(method, params, timeout=timeout),
            error_suffix_fn=self._stderr_suffix,
        )

    def close(self, *, graceful: bool = False) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True

        # 先关闭 stdin，通知子进程正常结束
        try:
            if self._proc.stdin is not None:
                self._proc.stdin.close()
        except OSError:
            pass

        if self._proc.poll() is None:
            if graceful:
                try:
                    self._proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
            if self._proc.poll() is None:
                kill_process_tree(self._proc.pid)
                try:
                    self._proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    try:
                        self._proc.kill()
                    except OSError:
                        pass

        for stream in (self._proc.stdout, self._proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass

        self._fail_all_pending(
            _McpTransportError(f"MCP Server '{self.config.name}' 连接已关闭。")
        )


# ---------------------------------------------------------------------------
# Streamable HTTP 发现期同步客户端 & 执行期异步客户端
# ---------------------------------------------------------------------------


class _McpHttpSyncClient:
    """发现阶段同步 Streamable HTTP 客户端（在发现工作线程中安全运行，拿完清单即关）。"""

    def __init__(self, config: McpServerConfig) -> None:
        self.config = config
        self._client = httpx.Client(trust_env=True)
        self._next_id = 0
        self._session_id: str | None = None
        self._protocol_version: str | None = None
        self._closed = False

    def _alloc_id(self) -> int:
        self._next_id += 1
        return self._next_id

    def _post_request(
        self,
        method: str,
        params: dict | None = None,
        *,
        timeout: float = DISCOVERY_TIMEOUT,
        is_initialize: bool = False,
        allow_reinit: bool = True,
    ) -> tuple[dict, str | None]:
        req_id = self._alloc_id()
        payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        sent_session_id = None if is_initialize else self._session_id
        headers = _build_http_headers(
            self.config,
            include_post_headers=True,
            protocol_version=None if is_initialize else self._protocol_version,
            session_id=sent_session_id,
        )

        need_reinit = False
        deadline = time.monotonic() + timeout
        try:
            with self._client.stream(
                "POST",
                self.config.url,
                headers=headers,
                content=body,
                timeout=httpx.Timeout(timeout),
            ) as resp:
                if resp.status_code == 404 and not is_initialize and sent_session_id and allow_reinit:
                    need_reinit = True
                elif not (200 <= resp.status_code < 300):
                    err_body = _read_limited_body_sync(resp)
                    raise _McpTransportError(
                        _format_http_error(self.config.name, resp.status_code, err_body)
                    )
                else:
                    resp_sid = (resp.headers.get("mcp-session-id") or "").strip() or None
                    ctype = _media_type(resp.headers.get("content-type"))
                    if ctype == "application/json":
                        raw = resp.read()
                        return _parse_jsonrpc_http_body(raw, req_id, self.config.name), resp_sid
                    if ctype == "text/event-stream":
                        parser = _SseEventParser()
                        for line in resp.iter_lines():
                            if time.monotonic() > deadline:
                                raise _McpTransportError(
                                    f"MCP Server '{self.config.name}' 请求 '{method}' SSE 读取超时（{timeout}s）。"
                                )
                            evt = parser.feed_line(line)
                            if evt is not None:
                                matched = _match_sse_jsonrpc_response(
                                    evt[0], evt[1], req_id, self.config.name
                                )
                                if matched is not None:
                                    return matched, resp_sid
                        tail = parser.flush()
                        if tail is not None:
                            matched = _match_sse_jsonrpc_response(
                                tail[0], tail[1], req_id, self.config.name
                            )
                            if matched is not None:
                                return matched, resp_sid
                        raise _McpTransportError(
                            f"MCP Server '{self.config.name}' SSE 流已结束但未收到匹配请求 id={req_id} 的响应。"
                        )
                    raise _McpTransportError(
                        f"MCP Server '{self.config.name}' 返回了不支持的 Content-Type: "
                        f"{resp.headers.get('content-type')!r}（仅支持 application/json 与 text/event-stream）。"
                    )
        except httpx.TimeoutException:
            raise _McpTransportError(
                f"MCP Server '{self.config.name}' 请求 '{method}' 超时（{timeout}s）。"
            ) from None
        except httpx.HTTPError as e:
            raise _McpTransportError(
                f"MCP Server '{self.config.name}' HTTP 请求 '{method}' 失败: {e}"
            ) from None

        if need_reinit:
            self._session_id = None
            self._protocol_version = None
            self.handshake(timeout=min(timeout, DISCOVERY_TIMEOUT))
            return self._post_request(
                method,
                params,
                timeout=timeout,
                is_initialize=False,
                allow_reinit=False,
            )
        raise AssertionError("unreachable")

    def send_notification(
        self,
        method: str,
        params: dict | None = None,
        *,
        timeout: float = DISCOVERY_TIMEOUT,
    ) -> None:
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = _build_http_headers(
            self.config,
            include_post_headers=True,
            protocol_version=self._protocol_version,
            session_id=self._session_id,
        )
        try:
            with self._client.stream(
                "POST",
                self.config.url,
                headers=headers,
                content=body,
                timeout=httpx.Timeout(timeout),
            ) as resp:
                if not (200 <= resp.status_code < 300):
                    err_body = _read_limited_body_sync(resp)
                    raise _McpTransportError(
                        _format_http_error(self.config.name, resp.status_code, err_body)
                    )
                if resp.status_code in (202, 204):
                    return
                ctype = _media_type(resp.headers.get("content-type"))
                if ctype == "application/json":
                    _check_notification_json_body(resp.read(), method, self.config.name)
                elif ctype == "text/event-stream":
                    parser = _SseEventParser()
                    for line in resp.iter_lines():
                        evt = parser.feed_line(line)
                        if evt is not None and evt[0] == "message":
                            _check_notification_json_body(
                                evt[1].encode("utf-8"), method, self.config.name
                            )
                    tail = parser.flush()
                    if tail is not None and tail[0] == "message":
                        _check_notification_json_body(
                            tail[1].encode("utf-8"), method, self.config.name
                        )
        except httpx.TimeoutException:
            raise _McpTransportError(
                f"MCP Server '{self.config.name}' 发送通知 '{method}' 超时（{timeout}s）。"
            ) from None
        except httpx.HTTPError as e:
            raise _McpTransportError(
                f"MCP Server '{self.config.name}' HTTP 通知 '{method}' 失败: {e}"
            ) from None

    def handshake(self, timeout: float = DISCOVERY_TIMEOUT) -> None:
        resp_msg, resp_sid = self._post_request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            },
            timeout=timeout,
            is_initialize=True,
            allow_reinit=False,
        )
        negotiated = _extract_negotiated_protocol(resp_msg, self.config.name)
        self._protocol_version = negotiated
        self._session_id = resp_sid
        self.send_notification("notifications/initialized", timeout=timeout)

    def list_tools(self, timeout: float = DISCOVERY_TIMEOUT) -> tuple[McpToolDef, ...]:
        return _collect_tools_list_sync(
            self.config,
            lambda method, params: self._post_request(method, params, timeout=timeout)[0],
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        sid = self._session_id
        proto = self._protocol_version
        self._session_id = None
        try:
            if sid:
                headers = _build_http_headers(
                    self.config,
                    include_post_headers=False,
                    protocol_version=proto,
                    session_id=sid,
                )
                # 静默兼容 405 Method Not Allowed 及任何关闭期异常
                self._client.delete(
                    self.config.url,
                    headers=headers,
                    timeout=httpx.Timeout(_HTTP_DELETE_TIMEOUT),
                )
        except Exception:
            pass
        finally:
            try:
                self._client.close()
            except Exception:
                pass


async def _quiet_aclose(client: httpx.AsyncClient) -> None:
    try:
        await client.aclose()
    except Exception:
        pass


class McpHttpClient:
    """执行阶段异步 Streamable HTTP 客户端（按会话懒启动复用，支持 404 自动重握手）。"""

    def __init__(self, config: McpServerConfig) -> None:
        self.config = config
        self._loop = asyncio.get_running_loop()
        self._client: httpx.AsyncClient | None = httpx.AsyncClient(trust_env=True)
        self._next_id = 0
        self._session_id: str | None = None
        self._protocol_version: str | None = None
        self._closed = False

    def is_alive(self) -> bool:
        if self._closed or self._client is None:
            return False
        if self._loop.is_closed():
            return False
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            return True
        return running is self._loop

    def _alloc_id(self) -> int:
        self._next_id += 1
        return self._next_id

    async def _post_request_async(
        self,
        method: str,
        params: dict | None = None,
        *,
        timeout: float = CALL_TIMEOUT,
        is_initialize: bool = False,
        allow_reinit: bool = True,
    ) -> tuple[dict, str | None]:
        client = self._client
        if self._closed or client is None:
            raise _McpTransportError(f"MCP Server '{self.config.name}' 连接已关闭。")

        req_id = self._alloc_id()
        payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        sent_session_id = None if is_initialize else self._session_id
        headers = _build_http_headers(
            self.config,
            include_post_headers=True,
            protocol_version=None if is_initialize else self._protocol_version,
            session_id=sent_session_id,
        )

        need_reinit = False
        deadline = time.monotonic() + timeout
        try:
            async with client.stream(
                "POST",
                self.config.url,
                headers=headers,
                content=body,
                timeout=httpx.Timeout(timeout),
            ) as resp:
                if resp.status_code == 404 and not is_initialize and sent_session_id and allow_reinit:
                    need_reinit = True
                elif not (200 <= resp.status_code < 300):
                    err_body = await _read_limited_body_async(resp)
                    raise _McpTransportError(
                        _format_http_error(self.config.name, resp.status_code, err_body)
                    )
                else:
                    resp_sid = (resp.headers.get("mcp-session-id") or "").strip() or None
                    ctype = _media_type(resp.headers.get("content-type"))
                    if ctype == "application/json":
                        raw = await resp.aread()
                        return _parse_jsonrpc_http_body(raw, req_id, self.config.name), resp_sid
                    if ctype == "text/event-stream":
                        parser = _SseEventParser()
                        async for line in resp.aiter_lines():
                            if time.monotonic() > deadline:
                                raise _McpTransportError(
                                    f"MCP Server '{self.config.name}' 调用 '{method}' SSE 读取超时（{timeout}s）。"
                                )
                            evt = parser.feed_line(line)
                            if evt is not None:
                                matched = _match_sse_jsonrpc_response(
                                    evt[0], evt[1], req_id, self.config.name
                                )
                                if matched is not None:
                                    return matched, resp_sid
                        tail = parser.flush()
                        if tail is not None:
                            matched = _match_sse_jsonrpc_response(
                                tail[0], tail[1], req_id, self.config.name
                            )
                            if matched is not None:
                                return matched, resp_sid
                        raise _McpTransportError(
                            f"MCP Server '{self.config.name}' SSE 流已结束但未收到匹配请求 id={req_id} 的响应。"
                        )
                    raise _McpTransportError(
                        f"MCP Server '{self.config.name}' 返回了不支持的 Content-Type: "
                        f"{resp.headers.get('content-type')!r}（仅支持 application/json 与 text/event-stream）。"
                    )
        except httpx.TimeoutException:
            raise _McpTransportError(
                f"MCP Server '{self.config.name}' 调用 '{method}' 超时（{timeout}s）。"
            ) from None
        except httpx.HTTPError as e:
            raise _McpTransportError(
                f"MCP Server '{self.config.name}' HTTP 调用 '{method}' 失败: {e}"
            ) from None

        if need_reinit:
            self._session_id = None
            self._protocol_version = None
            await self.handshake(timeout=min(timeout, DISCOVERY_TIMEOUT))
            return await self._post_request_async(
                method,
                params,
                timeout=timeout,
                is_initialize=False,
                allow_reinit=False,
            )
        raise AssertionError("unreachable")

    async def send_notification_async(
        self,
        method: str,
        params: dict | None = None,
        *,
        timeout: float = DISCOVERY_TIMEOUT,
    ) -> None:
        client = self._client
        if self._closed or client is None:
            raise _McpTransportError(f"MCP Server '{self.config.name}' 连接已关闭。")

        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = _build_http_headers(
            self.config,
            include_post_headers=True,
            protocol_version=self._protocol_version,
            session_id=self._session_id,
        )
        try:
            async with client.stream(
                "POST",
                self.config.url,
                headers=headers,
                content=body,
                timeout=httpx.Timeout(timeout),
            ) as resp:
                if not (200 <= resp.status_code < 300):
                    err_body = await _read_limited_body_async(resp)
                    raise _McpTransportError(
                        _format_http_error(self.config.name, resp.status_code, err_body)
                    )
                if resp.status_code in (202, 204):
                    return
                ctype = _media_type(resp.headers.get("content-type"))
                if ctype == "application/json":
                    _check_notification_json_body(
                        await resp.aread(), method, self.config.name
                    )
                elif ctype == "text/event-stream":
                    parser = _SseEventParser()
                    async for line in resp.aiter_lines():
                        evt = parser.feed_line(line)
                        if evt is not None and evt[0] == "message":
                            _check_notification_json_body(
                                evt[1].encode("utf-8"), method, self.config.name
                            )
                    tail = parser.flush()
                    if tail is not None and tail[0] == "message":
                        _check_notification_json_body(
                            tail[1].encode("utf-8"), method, self.config.name
                        )
        except httpx.TimeoutException:
            raise _McpTransportError(
                f"MCP Server '{self.config.name}' 发送通知 '{method}' 超时（{timeout}s）。"
            ) from None
        except httpx.HTTPError as e:
            raise _McpTransportError(
                f"MCP Server '{self.config.name}' HTTP 通知 '{method}' 失败: {e}"
            ) from None

    async def handshake(self, timeout: float = DISCOVERY_TIMEOUT) -> None:
        resp_msg, resp_sid = await self._post_request_async(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            },
            timeout=timeout,
            is_initialize=True,
            allow_reinit=False,
        )
        negotiated = _extract_negotiated_protocol(resp_msg, self.config.name)
        self._protocol_version = negotiated
        self._session_id = resp_sid
        await self.send_notification_async("notifications/initialized", timeout=timeout)

    async def request_async(
        self,
        method: str,
        params: dict | None = None,
        timeout: float = CALL_TIMEOUT,
    ) -> dict:
        resp_msg, _ = await self._post_request_async(
            method,
            params,
            timeout=timeout,
            is_initialize=False,
            allow_reinit=True,
        )
        return resp_msg

    async def aclose(self, *, send_delete: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        client = self._client
        sid = self._session_id
        proto = self._protocol_version
        self._client = None
        self._session_id = None

        if client is None or self._loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            return
        if running is not self._loop:
            return

        try:
            if send_delete and sid:
                headers = _build_http_headers(
                    self.config,
                    include_post_headers=False,
                    protocol_version=proto,
                    session_id=sid,
                )
                # 静默兼容 405 Method Not Allowed 及任何关闭期异常
                await client.delete(
                    self.config.url,
                    headers=headers,
                    timeout=httpx.Timeout(_HTTP_DELETE_TIMEOUT),
                )
        except Exception:
            pass
        finally:
            try:
                await client.aclose()
            except Exception:
                pass

    def close_sync(self) -> None:
        """同步安全释放引用（供 atexit / 取消 / 同步删会话使用，不阻塞、不调 asyncio.run）。"""
        self._closed = True
        self._session_id = None
        client = self._client
        self._client = None
        if client is not None and not self._loop.is_closed():
            try:
                if asyncio.get_running_loop() is self._loop:
                    self._loop.create_task(_quiet_aclose(client))
            except RuntimeError:
                pass


# ---------------------------------------------------------------------------
# 发现阶段入口与缓存
# ---------------------------------------------------------------------------


def _discover_single_server(
    cfg: McpServerConfig, timeout: float = DISCOVERY_TIMEOUT
) -> McpServerMeta:
    if cfg.transport == "http":
        http_client = _McpHttpSyncClient(cfg)
        try:
            http_client.handshake(timeout=timeout)
            tools = http_client.list_tools(timeout=timeout)
            return McpServerMeta(name=cfg.name, tools=tools)
        finally:
            http_client.close()

    stdio_client = McpStdioProcess(cfg)
    try:
        stdio_client.handshake(timeout=timeout)
        tools = stdio_client.list_tools(timeout=timeout)
        return McpServerMeta(name=cfg.name, tools=tools)
    finally:
        stdio_client.close(graceful=True)


def clear_mcp_cache() -> None:
    """清空 MCP 发现阶段元数据缓存。"""
    global _discovery_fingerprint, _discovery_cache
    with _discovery_lock:
        _discovery_fingerprint = None
        _discovery_cache = {}


def discover_mcp_servers(
    mcp_json_path: Path | None = None,
    *,
    timeout: float = DISCOVERY_TIMEOUT,
) -> dict[str, McpServerMeta]:
    """发现所有 MCP Server 的工具清单（按 mcp.json 文件指纹缓存，拿完即关，平时 0 后台进程/连接）。"""
    global _discovery_fingerprint, _discovery_cache

    use_default = mcp_json_path is None
    path = get_mcp_json_path() if use_default else Path(mcp_json_path)

    with _discovery_lock:
        if not path.exists():
            if use_default:
                _discovery_fingerprint = None
                _discovery_cache = {}
            return {}

        st = path.stat()
        fingerprint = (str(path.resolve()), st.st_mtime_ns, st.st_size)
        if use_default and _discovery_fingerprint == fingerprint:
            return dict(_discovery_cache)

        configs = load_mcp_config(path)
        if not configs:
            if use_default:
                _discovery_fingerprint = fingerprint
                _discovery_cache = {}
            return {}

        cfg_list = list(configs.values())
        if len(cfg_list) == 1:
            metas = [_discover_single_server(cfg_list[0], timeout=timeout)]
        else:
            with ThreadPoolExecutor(max_workers=min(4, len(cfg_list))) as pool:
                metas = list(
                    pool.map(
                        lambda c: _discover_single_server(c, timeout=timeout),
                        cfg_list,
                    )
                )

        result = {meta.name: meta for meta in metas}
        if use_default:
            _discovery_fingerprint = fingerprint
            _discovery_cache = result
        return dict(result)


def list_mcp_servers_meta() -> list[dict[str, object]]:
    """返回供 WebSocket 下发前端的 MCP Server 简表：[{"name", "tool_count"}]。"""
    return [
        {"name": meta.name, "tool_count": len(meta.tools)}
        for meta in discover_mcp_servers().values()
    ]


# ---------------------------------------------------------------------------
# 执行阶段运行时池与全链路确定性清理
# ---------------------------------------------------------------------------


def _get_session_lock(key: tuple[str, str]) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _loop_locks.get(loop)
    if locks is None:
        locks = {}
        _loop_locks[loop] = locks
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    return lock


async def _close_client_async(
    client: McpStdioProcess | McpHttpClient, *, send_delete: bool = True
) -> None:
    if isinstance(client, McpStdioProcess):
        await asyncio.to_thread(client.close, graceful=False)
    else:
        await client.aclose(send_delete=send_delete)


def _pop_runtime_client(
    key: tuple[str, str],
    expected: McpStdioProcess | McpHttpClient | None = None,
) -> McpStdioProcess | McpHttpClient | None:
    with _pool_lock:
        current = _runtime_clients.get(key)
        if current is None:
            return None
        if expected is not None and current is not expected:
            return None
        return _runtime_clients.pop(key, None)


def _is_client_compatible(
    client: McpStdioProcess | McpHttpClient, cfg: McpServerConfig
) -> bool:
    if not client.is_alive():
        return False
    if client.config.transport != cfg.transport:
        return False
    if cfg.transport == "http":
        return client.config.url == cfg.url and client.config.headers == cfg.headers
    return True


async def call_mcp_tool(
    session_id: str,
    server_name: str,
    raw_tool_name: str,
    arguments: dict | None = None,
    *,
    timeout: float = CALL_TIMEOUT,
) -> str:
    """在指定会话上下文中校验过滤规则、懒启动/复用 MCP 客户端（stdio 或 http）并执行 tools/call。"""
    key = (session_id, server_name)
    lock = _get_session_lock(key)
    args_dict = dict(arguments) if isinstance(arguments, dict) else {}

    async with lock:
        # 发起任何子进程或远端 HTTP 请求前，实时校验最新 mcp.json 配置与静态过滤规则
        configs = load_mcp_config()
        cfg = configs.get(server_name)
        if cfg is None:
            raise RuntimeError(f"MCP Server '{server_name}' 未在 mcp.json 中配置。")
        if not cfg.is_tool_allowed(raw_tool_name):
            raise RuntimeError(
                f"MCP 工具 '{server_name}__{raw_tool_name}' 已被 mcp.json 过滤规则"
                f"（includeTools/excludeTools）禁用。"
            )

        stale: McpStdioProcess | McpHttpClient | None = None
        with _pool_lock:
            client = _runtime_clients.get(key)
            if client is not None and not _is_client_compatible(client, cfg):
                _runtime_clients.pop(key, None)
                stale = client
                client = None
        if stale is not None:
            await _close_client_async(stale, send_delete=False)

        if client is None:
            if cfg.transport == "http":
                http_client = McpHttpClient(cfg)
                try:
                    await http_client.handshake(timeout=DISCOVERY_TIMEOUT)
                except asyncio.CancelledError:
                    http_client.close_sync()
                    raise
                except Exception:
                    await http_client.aclose(send_delete=False)
                    raise
                client = http_client
            else:
                starting_holder: list[McpStdioProcess | None] = [None]

                def _boot_stdio() -> McpStdioProcess:
                    proc = McpStdioProcess(cfg)
                    starting_holder[0] = proc
                    try:
                        proc.handshake(timeout=DISCOVERY_TIMEOUT)
                    except Exception:
                        proc.close(graceful=False)
                        raise
                    return proc

                try:
                    client = await asyncio.to_thread(_boot_stdio)
                except asyncio.CancelledError:
                    proc = starting_holder[0]
                    if proc is not None:
                        proc.close(graceful=False)
                    raise

            with _pool_lock:
                _runtime_clients[key] = client

        try:
            resp = await client.request_async(
                "tools/call",
                {"name": raw_tool_name, "arguments": args_dict},
                timeout=timeout,
            )
        except asyncio.CancelledError:
            removed = _pop_runtime_client(key, expected=client)
            if removed is not None:
                if isinstance(removed, McpStdioProcess):
                    removed.close(graceful=False)
                else:
                    removed.close_sync()
            raise
        except (_McpTransportError, OSError) as e:
            removed = _pop_runtime_client(key, expected=client)
            if removed is not None:
                await _close_client_async(removed, send_delete=False)
            raise RuntimeError(str(e)) from None

        if resp.get("error") is not None:
            raise RuntimeError(
                f"MCP 工具 '{server_name}__{raw_tool_name}' 调用失败: {_format_rpc_error(resp['error'])}"
            )

        result = resp.get("result")
        if not isinstance(result, dict):
            raise RuntimeError(
                f"MCP 工具 '{server_name}__{raw_tool_name}' 返回格式非法（result 不是对象）。"
            )

        text = _format_mcp_content(result.get("content"))
        if result.get("isError"):
            detail = (
                text
                or f"MCP 工具 '{server_name}__{raw_tool_name}' 返回错误（isError=true）。"
            )
            raise RuntimeError(detail)

        return text


def get_active_mcp_sessions() -> list[tuple[str, str]]:
    """返回当前运行时池中活跃的 (session_id, server_name) 列表。"""
    with _pool_lock:
        return [key for key, client in _runtime_clients.items() if client.is_alive()]


def _close_clients_sync(targets: list[McpStdioProcess | McpHttpClient]) -> None:
    for client in targets:
        if isinstance(client, McpStdioProcess):
            client.close(graceful=False)
        else:
            client.close_sync()


def close_mcp_session_sync(session_id: str) -> None:
    """同步关闭指定会话关联的所有活跃 MCP 连接/子进程（stdio 杀净进程树，http 安全清理引用）。"""
    with _pool_lock:
        targets = [
            _runtime_clients.pop(key)
            for key in list(_runtime_clients)
            if key[0] == session_id
        ]
    _close_clients_sync(targets)


async def close_mcp_session(session_id: str) -> None:
    """异步关闭指定会话关联的所有活跃 MCP 连接/子进程（http 尽力发送 DELETE 并 aclose）。"""
    with _pool_lock:
        targets = [
            _runtime_clients.pop(key)
            for key in list(_runtime_clients)
            if key[0] == session_id
        ]
    stdio_targets = [c for c in targets if isinstance(c, McpStdioProcess)]
    http_targets = [c for c in targets if isinstance(c, McpHttpClient)]
    if stdio_targets:
        await asyncio.to_thread(_close_clients_sync, stdio_targets)
    for client in http_targets:
        await client.aclose(send_delete=True)


def close_all_mcp_sessions_sync() -> None:
    """同步关闭全部活跃 MCP 连接/子进程（供 atexit 与测试清理使用，不阻塞死锁）。"""
    with _pool_lock:
        targets = list(_runtime_clients.values())
        _runtime_clients.clear()
    _close_clients_sync(targets)


async def close_all_mcp_sessions() -> None:
    """异步关闭全部活跃 MCP 连接/子进程（stdio 杀净进程树，http 尽力发 DELETE 并 aclose）。"""
    with _pool_lock:
        targets = list(_runtime_clients.values())
        _runtime_clients.clear()
    stdio_targets = [c for c in targets if isinstance(c, McpStdioProcess)]
    http_targets = [c for c in targets if isinstance(c, McpHttpClient)]
    if stdio_targets:
        await asyncio.to_thread(_close_clients_sync, stdio_targets)
    for client in http_targets:
        await client.aclose(send_delete=True)


atexit.register(close_all_mcp_sessions_sync)
