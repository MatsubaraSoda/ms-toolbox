import asyncio
import ctypes
import json
import mimetypes
import sys
import traceback
from http import HTTPStatus
from pathlib import Path
from tkinter import Tk, filedialog
from urllib.parse import urlparse

from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Response

from ms_toolbox.harness import kernel, queue
from ms_toolbox.harness.config import (
    get_agents,
    get_sessions_dir,
    open_agents,
    open_config,
)
from ms_toolbox.harness.session import Session, list_sessions
from ms_toolbox.harness.tools import BUILTIN_TOOLS
from ms_toolbox.harness.tools.bash import (
    active_containers,
    stop_all_containers,
    stop_container,
)

# 网页静态资源服务：自动映射同级 site/ 目录下的静态文件与 sessions/ 下的会话资源
SITE_DIR = (Path(__file__).parent / "site").resolve()
mimetypes.add_type("text/javascript", ".js")

_ALLOWED_WS_ORIGINS = {"localhost", "127.0.0.1", "::1"}

# 记录当前所有在线的 Web UI 客户端连接
webui_clients: set = set()


def _is_allowed_origin(origin: str) -> bool:
    hostname = (urlparse(origin).hostname or "").lower()
    return hostname in _ALLOWED_WS_ORIGINS


def _session_exists(session_id: str) -> bool:
    if not session_id or not isinstance(session_id, str):
        return False
    sessions_root = get_sessions_dir().resolve()
    target_dir = (sessions_root / session_id).resolve()
    return target_dir.parent == sessions_root and (target_dir / "meta.json").is_file()


def serve_site(_, request):
    is_websocket = request.headers.get("Upgrade", "").lower() == "websocket"
    if is_websocket:
        origin = request.headers.get("Origin")
        if origin is not None and not _is_allowed_origin(origin):
            return Response(
                HTTPStatus.FORBIDDEN,
                "Forbidden",
                Headers([("Content-Type", "text/plain; charset=utf-8")]),
                b"Forbidden Origin",
            )
        return None

    if request.path.startswith("/sessions/"):
        rel_path = request.path.removeprefix("/sessions/")
        base_dir = get_sessions_dir().resolve()
    else:
        rel_path = "index.html" if request.path == "/" else request.path.lstrip("/")
        base_dir = SITE_DIR

    file_path = (base_dir / rel_path).resolve()

    if file_path.is_relative_to(base_dir) and file_path.is_file():
        content_type, _ = mimetypes.guess_type(file_path)
        headers = Headers([("Content-Type", content_type or "application/octet-stream")])
        return Response(HTTPStatus.OK, "OK", headers, file_path.read_bytes())
    return Response(HTTPStatus.NOT_FOUND, "Not Found", Headers(), b"")


def pick_directory() -> str:
    """弹出系统原生文件夹选择框并返回所选路径"""
    if sys.platform == "win32":
        ctypes.windll.shcore.SetProcessDpiAwareness(2)

    root = Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    path = filedialog.askdirectory()
    root.destroy()
    return path


async def send_to_frontend(websocket, data: dict):
    """将 Python 字典序列化为 JSON 字符串并发送给指定的单个前端客户端"""
    await websocket.send(json.dumps(data, ensure_ascii=False))


async def broadcast_to_frontend(data: dict):
    """向所有在线的 Web UI 客户端广播消息"""
    for ws in list(webui_clients):
        try:
            await send_to_frontend(ws, data)
        except ConnectionClosed:
            webui_clients.discard(ws)


async def receive_from_frontend(websocket):
    """持续接收前端发来的 JSON 字符串，并解析为 Python 字典逐条产出"""
    async for raw_msg in websocket:
        yield json.loads(raw_msg)


async def _on_running_change():
    await broadcast_to_frontend({
        "type": "running_state",
        "running_sessions": kernel.get_running_sessions(),
    })


async def _on_delta(session_id: str, block_type: str, delta: str, seq: int):
    await broadcast_to_frontend({
        "type": "stream_delta",
        "session_id": session_id,
        "block_type": block_type,
        "delta": delta,
        "seq": seq,
    })


async def _on_queue_change(session_id: str, items: list[dict]):
    await broadcast_to_frontend({
        "type": "queue_state",
        "session_id": session_id,
        "queue": items,
    })


async def _on_update(session: Session):
    await broadcast_to_frontend({
        "type": "messages",
        "session_id": session.id,
        "data": session.ui_messages,
        "sessions": list_sessions(),
    })


kernel.add_listener(
    on_running_change=_on_running_change,
    on_update=_on_update,
    on_delta=_on_delta,
    on_queue_change=_on_queue_change,
)


def continue_chat(session: Session) -> bool:
    """续跑中断会话，或消费尚未处理的排队消息"""
    return kernel.continue_session(session)


async def ws_handler(websocket):
    async def send_fn(data: dict):
        await send_to_frontend(websocket, data)

    async def send_error(request_type: str, message: str):
        await send_fn({
            "type": "error",
            "request_type": request_type,
            "message": message,
        })

    async def send_init_state():
        await send_fn({
            "type": "init_state",
            "agents": get_agents(),
            "tools": list(BUILTIN_TOOLS),
            "sessions": list_sessions(),
            "running_sessions": kernel.get_running_sessions(),
        })

    webui_clients.add(websocket)
    try:
        # 连接建立后，发送 Agent 预设列表、内置工具列表、历史对话列表、运行中对话列表
        await send_init_state()

        async for data in receive_from_frontend(websocket):
            msg_type = data.get("type")
            if not msg_type:
                await send_error("", "缺少请求类型 type")
                continue

            if msg_type == "init_session":
                await send_init_state()

            elif msg_type == "load_session":
                session_id = data.get("session_id")
                if not session_id:
                    await send_error(msg_type, "缺少 session_id")
                    continue
                if not _session_exists(session_id):
                    await send_error(msg_type, f"会话不存在: {session_id}")
                    continue

                session = Session.load(session_id)
                draft, draft_seq = kernel.get_draft(session_id)
                await send_fn({
                    "type": "session_loaded",
                    "session_id": session_id,
                    "meta": session.meta,
                    "messages": session.ui_messages,
                    "sessions": list_sessions(),
                    "draft": draft,
                    "draft_seq": draft_seq,
                    "queue": queue.list_items(session_id),
                })

            elif msg_type == "copy_session":
                session_id = data.get("session_id")
                if not session_id:
                    await send_error(msg_type, "缺少 session_id")
                    continue
                if not _session_exists(session_id):
                    await send_error(msg_type, f"会话不存在: {session_id}")
                    continue

                Session.copy(session_id)
                await send_fn({
                    "type": "session_copied",
                    "sessions": list_sessions(),
                })

            elif msg_type == "rename_session":
                session_id = data.get("session_id")
                raw_title = data.get("title")
                if not session_id:
                    await send_error(msg_type, "缺少 session_id")
                    continue
                if not isinstance(raw_title, str) or not raw_title.strip():
                    await send_error(msg_type, "会话标题不能为空")
                    continue
                if not _session_exists(session_id):
                    await send_error(msg_type, f"会话不存在: {session_id}")
                    continue
                if kernel.is_running(session_id):
                    await send_error(msg_type, "会话正在运行中，无法重命名")
                    continue

                session = Session.load(session_id)
                session.rename(raw_title.strip())
                await send_fn({
                    "type": "session_renamed",
                    "sessions": list_sessions(),
                })

            elif msg_type == "delete_session":
                session_id = data.get("session_id")
                if not session_id:
                    await send_error(msg_type, "缺少 session_id")
                    continue
                if not _session_exists(session_id):
                    await send_error(msg_type, f"会话不存在: {session_id}")
                    continue
                if kernel.is_running(session_id):
                    await send_error(msg_type, "会话正在运行中，无法删除")
                    continue

                if session_id in active_containers:
                    await asyncio.to_thread(stop_container, session_id)
                    # 停容器期间可能有新消息唤醒了会话
                    if kernel.is_running(session_id):
                        await send_error(msg_type, "会话正在运行中，无法删除")
                        continue

                Session.delete(session_id)
                kernel.clear_session_state(session_id)
                await send_fn({
                    "type": "session_deleted",
                    "session_id": session_id,
                    "sessions": list_sessions(),
                })

            elif msg_type == "update_config":
                session_id = data.get("session_id")
                cfg = data.get("config")
                if not session_id:
                    await send_error(msg_type, "缺少 session_id")
                    continue
                if not isinstance(cfg, dict):
                    await send_error(msg_type, "缺少配置参数 config")
                    continue
                if not _session_exists(session_id):
                    await send_error(msg_type, f"会话不存在: {session_id}")
                    continue
                if kernel.is_running(session_id):
                    await send_error(msg_type, "会话正在运行中，无法修改配置")
                    continue

                workspace_dir = str(cfg.get("workspace_dir", "")).strip()
                if not workspace_dir or not Path(workspace_dir).is_dir():
                    await send_fn({
                        "type": "workspace_error",
                        "message": "文件夹不存在",
                    })
                    continue

                cfg["workspace_dir"] = workspace_dir
                session = Session.load(session_id)
                old_workspace = session.meta["workspace_dir"]
                session.update_config(cfg)

                workspace_changed = Path(old_workspace).resolve() != Path(workspace_dir).resolve()
                if (workspace_changed or "bash" not in session.meta["tools"]) and session_id in active_containers:
                    await asyncio.to_thread(stop_container, session_id)

                await send_fn({
                    "type": "config_updated",
                    "session_id": session_id,
                    "meta": session.meta,
                })

            elif msg_type == "submit_chat":
                session_id = data.get("session_id")
                if not isinstance(data.get("content"), str):
                    await send_error(msg_type, "缺少消息内容 content")
                    continue

                # 新对话的第一条消息：先校验工作区目录，再创建目录与初始文件并锁定 session_id
                if session_id is None:
                    cfg = data.get("config")
                    if not isinstance(cfg, dict):
                        await send_error(msg_type, "新建会话缺少配置参数 config")
                        continue
                    workspace_dir = str(cfg.get("workspace_dir", "")).strip()
                    if not workspace_dir or not Path(workspace_dir).is_dir():
                        await send_fn({
                            "type": "workspace_error",
                            "message": "文件夹不存在",
                        })
                        continue

                    cfg["workspace_dir"] = workspace_dir
                    session = Session.create(cfg)
                    await send_fn({
                        "type": "session_loaded",
                        "session_id": session.id,
                        "meta": session.meta,
                        "messages": session.ui_messages,
                        "sessions": list_sessions(),
                        "draft": None,
                        "draft_seq": 0,
                        "queue": [],
                    })
                    session_id = session.id
                else:
                    if not _session_exists(session_id):
                        await send_error(msg_type, f"会话不存在: {session_id}")
                        continue

                try:
                    kernel.submit(session_id, {
                        "id": data.get("client_id"),
                        "kind": "user",
                        "content": data["content"],
                        "files": data.get("files"),
                    })
                except (KeyError, TypeError, ValueError) as e:
                    await send_error(msg_type, f"附件无法解析: {e}")

            elif msg_type == "withdraw_queued":
                session_id = data.get("session_id")
                item_id = data.get("item_id")
                if not session_id or not item_id:
                    await send_error(msg_type, "缺少 session_id 或 item_id")
                    continue
                if not _session_exists(session_id):
                    await send_error(msg_type, f"会话不存在: {session_id}")
                    continue

                item = kernel.withdraw(session_id, item_id)
                reply = {
                    "type": "queue_withdrawn",
                    "session_id": session_id,
                    "item_id": item_id,
                    "ok": item is not None,
                }
                if item is not None:
                    reply["item"] = item
                await send_fn(reply)

            elif msg_type == "stop_chat":
                session_id = data.get("session_id")
                if not session_id:
                    await send_error(msg_type, "缺少 session_id")
                    continue
                kernel.stop(session_id)

            elif msg_type == "continue_chat":
                session_id = data.get("session_id")
                if not session_id:
                    await send_error(msg_type, "缺少 session_id")
                    continue
                if not _session_exists(session_id):
                    await send_error(msg_type, f"会话不存在: {session_id}")
                    continue
                if kernel.is_running(session_id):
                    await send_error(msg_type, "会话正在运行中，无需继续")
                    continue

                session = Session.load(session_id)
                if not continue_chat(session):
                    await send_error(msg_type, "当前会话未处于中断状态且没有排队消息，无法继续")

            elif msg_type == "rewind_session":
                session_id = data.get("session_id")
                ui_index = data.get("ui_index")
                if not session_id:
                    await send_error(msg_type, "缺少 session_id")
                    continue
                if not isinstance(ui_index, int) or isinstance(ui_index, bool):
                    await send_error(msg_type, "缺少或非法的 ui_index")
                    continue
                if not _session_exists(session_id):
                    await send_error(msg_type, f"会话不存在: {session_id}")
                    continue
                if kernel.is_running(session_id):
                    await send_error(msg_type, "会话正在运行中，无法回溯")
                    continue

                session = Session.load(session_id)
                if not (0 <= ui_index < len(session.ui_messages)) or session.ui_messages[ui_index].get("role") != "user":
                    await send_error(msg_type, "无效的回溯位置")
                    continue

                content = session.rewind(ui_index)
                await send_fn({
                    "type": "session_rewound",
                    "session_id": session_id,
                    "messages": session.ui_messages,
                    "content": content,
                    "sessions": list_sessions(),
                })

            elif msg_type == "pick_dir":
                path = await asyncio.to_thread(pick_directory)
                if path:
                    await send_fn({
                        "type": "dir_picked",
                        "path": path,
                    })

            elif msg_type == "open_settings":
                open_config()

            elif msg_type == "open_agents":
                open_agents()

            elif msg_type == "reload_agents":
                await send_fn({
                    "type": "agents_updated",
                    "agents": get_agents(),
                })

            else:
                await send_error(str(msg_type), f"未知的请求类型: {msg_type}")

    except ConnectionClosed:
        print("客户端已断开连接")
    except Exception:
        print(traceback.format_exc())
    finally:
        webui_clients.discard(websocket)


async def _serve_webui(port: int):
    try:
        async with serve(ws_handler, "localhost", port, process_request=serve_site, max_size=None):
            print(f"服务 {port} 启动成功: http://localhost:{port}")
            await asyncio.Future()
    finally:
        stop_all_containers()


def start_webui(port: int):
    asyncio.run(_serve_webui(port))
