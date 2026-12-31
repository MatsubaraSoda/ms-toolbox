"""标准 MCP (Model Context Protocol, stdio JSON-RPC 2.0) 极简客户端引擎。

设计要点：
1. 纯标准库实现 Tools 最小四步：initialize -> notifications/initialized -> tools/list（含分页）-> tools/call；
2. 配置文件固定读取 MSH_HOME/mcp.json（标准 {"mcpServers": {...}}），Fail-closed 校验；
3. 双阶段生命周期：
   - 发现阶段按 mcp.json 文件指纹缓存元数据，拉起取完 tools/list 即刻关闭回收（平时 0 后台进程）；
   - 执行阶段按 (session_id, server_name) 懒启动并复用有状态进程；
   - CancelledError、传输崩溃、会话删除、reload_agents、webui/headless 退出与 atexit 均确定性杀净进程树。
"""

from __future__ import annotations

import asyncio
import atexit
from collections import deque
from concurrent.futures import Future as ThreadFuture, ThreadPoolExecutor, TimeoutError as FutureTimeoutError
import copy
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import weakref

from dotenv import dotenv_values

from ms_harness.config import get_env_file, get_mcp_json_path
from ms_harness.tools.shell import IS_WIN, kill_process_tree

PROTOCOL_VERSION = "2025-03-26"
CLIENT_INFO = {"name": "ms-harness", "version": "0.1.0"}

DISCOVERY_TIMEOUT = 15.0
CALL_TIMEOUT = 60.0

_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_STDERR_MAX_LINES = 30

_discovery_lock = threading.RLock()
_discovery_fingerprint: tuple | None = None
_discovery_cache: dict[str, "McpServerMeta"] = {}

_pool_lock = threading.RLock()
_runtime_clients: dict[tuple[str, str], "McpStdioProcess"] = {}
_loop_locks: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[str, str], asyncio.Lock]
] = weakref.WeakKeyDictionary()


class _McpTransportError(RuntimeError):
    """MCP 子进程通信断开、超时或进程崩溃（触发销毁该会话子进程）。"""


@dataclass(frozen=True)
class McpServerConfig:
    name: str
    command: str
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None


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

        command = raw_cfg.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ValueError(
                f"mcp.json 中 Server {server_name!r} 缺少非空字符串 command: {path}"
            )

        args_tuple: tuple[str, ...] = ()
        if "args" in raw_cfg:
            raw_args = raw_cfg["args"]
            if not isinstance(raw_args, list) or not all(isinstance(a, str) for a in raw_args):
                raise ValueError(
                    f"mcp.json 中 Server {server_name!r} 的 args 必须是字符串列表: {path}"
                )
            args_tuple = tuple(raw_args)

        env_dict: dict[str, str] = {}
        if "env" in raw_cfg:
            raw_env = raw_cfg["env"]
            if not isinstance(raw_env, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in raw_env.items()
            ):
                raise ValueError(
                    f"mcp.json 中 Server {server_name!r} 的 env 必须是字符串键值字典: {path}"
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
            command=command.strip(),
            args=args_tuple,
            env=env_dict,
            cwd=cwd_val,
        )

    return configs


def _resolve_command(command: str) -> str:
    if IS_WIN:
        resolved = shutil.which(command)
        if resolved:
            return resolved
    return command


def _resolve_server_env(server_name: str, raw_env: dict[str, str]) -> dict[str, str]:
    """按 Claude Code .mcp.json 规范展开 server.env 值中的 ${VAR_NAME}。

    优先从 MSH_HOME/.env（dotenv_values）按名查找非空值，未命中时回退 os.environ；
    均未定义则 Fail-closed 抛出 ValueError。未显式引用的 .env 密钥绝不注入子进程。
    """
    if not raw_env:
        return {}

    dotenv_vals: dict[str, str | None] | None = None
    env_file = get_env_file()

    def _lookup(var_name: str, env_key: str) -> str:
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
        if os_val is not None:
            return os_val
        raise ValueError(
            f"MCP Server '{server_name}' 的 env.{env_key} 引用了未定义的环境变量 "
            f"'${{{var_name}}}'，请在 {env_file} 或系统环境变量中配置 {var_name}。"
        )

    resolved: dict[str, str] = {}
    for key, value in raw_env.items():
        if "${" in value:
            resolved[key] = _ENV_VAR_RE.sub(lambda m: _lookup(m.group(1), key), value)
        else:
            resolved[key] = value
    return resolved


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

        resolved_env = _resolve_server_env(config.name, config.env)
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
        text = "\n".join(self._stderr_lines).strip()
        return text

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
        line = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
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

    def _start_request(self, method: str, params: dict | None = None) -> tuple[int, ThreadFuture]:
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

    def request_sync(self, method: str, params: dict | None = None, timeout: float = DISCOVERY_TIMEOUT) -> dict:
        req_id, fut = self._start_request(method, params)
        try:
            return fut.result(timeout=timeout)
        except FutureTimeoutError:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise _McpTransportError(
                f"MCP Server '{self.config.name}' 请求 '{method}' 超时（{timeout}s）{self._stderr_suffix()}"
            ) from None

    async def request_async(self, method: str, params: dict | None = None, timeout: float = CALL_TIMEOUT) -> dict:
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
        raw_tools: list[dict] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()

        while True:
            params = {"cursor": cursor} if cursor is not None else {}
            resp = self.request_sync("tools/list", params, timeout=timeout)
            if resp.get("error") is not None:
                raise RuntimeError(
                    f"MCP Server '{self.config.name}' tools/list 失败: {_format_rpc_error(resp['error'])}{self._stderr_suffix()}"
                )
            result = resp.get("result")
            if not isinstance(result, dict):
                raise RuntimeError(
                    f"MCP Server '{self.config.name}' tools/list 返回格式非法（result 不是对象）。"
                )
            page_tools = result.get("tools") or []
            if not isinstance(page_tools, list):
                raise RuntimeError(
                    f"MCP Server '{self.config.name}' tools/list 返回格式非法（tools 不是列表）。"
                )
            raw_tools.extend(page_tools)
            next_cursor = result.get("nextCursor")
            if not next_cursor:
                break
            if not isinstance(next_cursor, str):
                raise RuntimeError(
                    f"MCP Server '{self.config.name}' tools/list nextCursor 非字符串: {next_cursor!r}"
                )
            if next_cursor in seen_cursors:
                raise RuntimeError(
                    f"MCP Server '{self.config.name}' tools/list 分页 cursor 循环: {next_cursor!r}"
                )
            seen_cursors.add(next_cursor)
            cursor = next_cursor

        defs: list[McpToolDef] = []
        seen_names: set[str] = set()
        for item in raw_tools:
            if not isinstance(item, dict):
                raise ValueError(
                    f"MCP Server '{self.config.name}' 返回了非对象工具条目: {item!r}"
                )
            raw_name = item.get("name")
            if not isinstance(raw_name, str) or not raw_name.strip():
                raise ValueError(
                    f"MCP Server '{self.config.name}' 包含缺少有效 name 的工具定义: {item!r}"
                )
            raw_name = raw_name.strip()
            if raw_name in seen_names:
                raise ValueError(
                    f"MCP Server '{self.config.name}' 返回重复工具名: {raw_name!r}"
                )
            seen_names.add(raw_name)

            description = str(item.get("description") or "").strip()
            raw_schema = item.get("inputSchema")
            if isinstance(raw_schema, dict) and raw_schema:
                input_schema = copy.deepcopy(raw_schema)
            else:
                input_schema = {"type": "object", "properties": {}}
            full_name = f"{self.config.name}__{raw_name}"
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
                    server_name=self.config.name,
                    raw_name=raw_name,
                    full_name=full_name,
                    description=description,
                    input_schema=input_schema,
                    openai_schema=openai_schema,
                )
            )

        return tuple(defs)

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


def _discover_single_server(cfg: McpServerConfig, timeout: float = DISCOVERY_TIMEOUT) -> McpServerMeta:
    client = McpStdioProcess(cfg)
    try:
        client.handshake(timeout=timeout)
        tools = client.list_tools(timeout=timeout)
        return McpServerMeta(name=cfg.name, tools=tools)
    finally:
        client.close(graceful=True)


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
    """发现所有 MCP Server 的工具清单（按 mcp.json 文件指纹缓存，拉起拿完即关，平时 0 后台进程）。"""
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
                metas = list(pool.map(lambda c: _discover_single_server(c, timeout=timeout), cfg_list))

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


def _discard_client(key: tuple[str, str], expected: McpStdioProcess | None = None) -> None:
    with _pool_lock:
        current = _runtime_clients.get(key)
        if current is None:
            return
        if expected is not None and current is not expected:
            return
        _runtime_clients.pop(key, None)
    current.close(graceful=False)


def _start_runtime_client(server_name: str, timeout: float = DISCOVERY_TIMEOUT) -> McpStdioProcess:
    configs = load_mcp_config()
    cfg = configs.get(server_name)
    if cfg is None:
        raise RuntimeError(f"MCP Server '{server_name}' 未在 mcp.json 中配置。")
    client = McpStdioProcess(cfg)
    try:
        client.handshake(timeout=timeout)
    except Exception:
        client.close(graceful=False)
        raise
    return client


async def call_mcp_tool(
    session_id: str,
    server_name: str,
    raw_tool_name: str,
    arguments: dict | None = None,
    *,
    timeout: float = CALL_TIMEOUT,
) -> str:
    """在指定会话上下文中懒启动/复用 MCP Server 子进程并执行 tools/call。"""
    key = (session_id, server_name)
    lock = _get_session_lock(key)
    args_dict = dict(arguments) if isinstance(arguments, dict) else {}

    async with lock:
        with _pool_lock:
            client = _runtime_clients.get(key)
            if client is not None and not client.is_alive():
                _runtime_clients.pop(key, None)
                stale = client
                client = None
            else:
                stale = None
        if stale is not None:
            stale.close(graceful=False)

        if client is None:
            starting_holder: list[McpStdioProcess | None] = [None]

            def _boot() -> McpStdioProcess:
                configs = load_mcp_config()
                cfg = configs.get(server_name)
                if cfg is None:
                    raise RuntimeError(f"MCP Server '{server_name}' 未在 mcp.json 中配置。")
                proc = McpStdioProcess(cfg)
                starting_holder[0] = proc
                try:
                    proc.handshake(timeout=DISCOVERY_TIMEOUT)
                except Exception:
                    proc.close(graceful=False)
                    raise
                return proc

            try:
                client = await asyncio.to_thread(_boot)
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
            _discard_client(key, expected=client)
            raise
        except (_McpTransportError, OSError) as e:
            _discard_client(key, expected=client)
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
            detail = text or f"MCP 工具 '{server_name}__{raw_tool_name}' 返回错误（isError=true）。"
            raise RuntimeError(detail)

        return text


def get_active_mcp_sessions() -> list[tuple[str, str]]:
    """返回当前运行时池中活跃的 (session_id, server_name) 列表。"""
    with _pool_lock:
        return [key for key, proc in _runtime_clients.items() if proc.is_alive()]


def close_mcp_session_sync(session_id: str) -> None:
    """同步关闭指定会话关联的所有活跃 MCP 子进程并杀净进程树。"""
    with _pool_lock:
        targets = [
            _runtime_clients.pop(key)
            for key in list(_runtime_clients)
            if key[0] == session_id
        ]
    for client in targets:
        client.close(graceful=False)


async def close_mcp_session(session_id: str) -> None:
    """异步关闭指定会话关联的所有活跃 MCP 子进程。"""
    await asyncio.to_thread(close_mcp_session_sync, session_id)


def close_all_mcp_sessions_sync() -> None:
    """同步关闭全部活跃 MCP 子进程并杀净进程树（供 atexit 与测试清理使用）。"""
    with _pool_lock:
        targets = list(_runtime_clients.values())
        _runtime_clients.clear()
    for client in targets:
        client.close(graceful=False)


async def close_all_mcp_sessions() -> None:
    """异步关闭全部活跃 MCP 子进程。"""
    await asyncio.to_thread(close_all_mcp_sessions_sync)


atexit.register(close_all_mcp_sessions_sync)
