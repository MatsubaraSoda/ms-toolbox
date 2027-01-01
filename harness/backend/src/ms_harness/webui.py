import asyncio
import json
import traceback
from http import HTTPStatus
from pathlib import Path
from urllib.parse import unquote, urlparse, urlsplit

from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Response

from ms_harness import catalog, kernel, queue
from ms_harness.config import (
    get_agents,
    get_sessions_dir,
    open_harness_dir,
)
from ms_harness.handoff import compute_effective_handoff_limit
from ms_harness.session import Session, list_sessions, make_default_title
from ms_harness.tools import (
    BUILTIN_TOOLS,
    clear_mcp_cache,
    close_all_mcp_sessions,
    close_mcp_session,
    discover_skills,
    list_mcp_servers_meta,
)
from ms_harness.tools.media import detect_media

# 前端构建产物目录：在 harness/frontend 执行 `npm run build` 生成（不入库，随 wheel 分发）
WEBDIST_DIR = (Path(__file__).parent / "webdist").resolve()

# 显式映射而非依赖 mimetypes：Windows 注册表可能把 .js 等类型改坏
_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
}

_MISSING_BUILD_PAGE = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>msh：前端尚未构建</title></head>
<body>
<h1>前端尚未构建</h1>
<p>请在仓库的 <code>harness/frontend</code> 目录运行以下命令，然后刷新本页：</p>
<pre>npm ci
npm run build</pre>
</body>
</html>
"""
_ALLOWED_WS_ORIGINS = {"localhost", "127.0.0.1", "::1"}

# 记录当前所有在线的 Web UI 客户端连接
webui_clients: set = set()

# 后台拉取模型目录的任务（持有强引用防止被回收）
_catalog_tasks: set[asyncio.Task] = set()


def _is_allowed_origin(origin: str) -> bool:
    hostname = (urlparse(origin).hostname or "").lower()
    return hostname in _ALLOWED_WS_ORIGINS


def _session_exists(session_id: str) -> bool:
    if not session_id or not isinstance(session_id, str):
        return False
    sessions_root = get_sessions_dir().resolve()
    target_dir = (sessions_root / session_id).resolve()
    return target_dir.parent == sessions_root and (target_dir / "meta.json").is_file()


def _http_response(status: HTTPStatus, content_type: str, body: bytes, extra=()) -> Response:
    headers = Headers([
        ("Content-Type", content_type),
        ("Content-Length", str(len(body))),
        ("Connection", "close"),
        ("X-Content-Type-Options", "nosniff"),
        *extra,
    ])
    return Response(status, status.phrase, headers, body)


def _error_response(status: HTTPStatus) -> Response:
    return _http_response(status, "text/plain; charset=utf-8", status.phrase.encode())


def _file_response(file_path: Path, extra=()) -> Response:
    content_type = _CONTENT_TYPES.get(file_path.suffix.lower(), "application/octet-stream")
    return _http_response(HTTPStatus.OK, content_type, file_path.read_bytes(), extra)


def _serve_session_asset(rel_path: str) -> Response:
    """只放行 <session_id>/assets/<filename>，会话目录内的其余存档一律拒绝"""
    parts = rel_path.split("/")
    if len(parts) != 3 or parts[1] != "assets" or any("\\" in p or p in ("", ".", "..") for p in parts):
        return _error_response(HTTPStatus.FORBIDDEN)

    sessions_root = get_sessions_dir().resolve()
    assets_dir = (sessions_root / parts[0] / "assets").resolve()
    file_path = (assets_dir / parts[2]).resolve()
    # resolve 后再校验一次，挡住盘符、符号链接与目录联接造成的逃逸
    if assets_dir.parent.parent != sessions_root or file_path.parent != assets_dir:
        return _error_response(HTTPStatus.FORBIDDEN)
    if not file_path.is_file():
        return _error_response(HTTPStatus.NOT_FOUND)

    raw_bytes = file_path.read_bytes()
    info = detect_media(raw_bytes, filename=file_path.name)
    if info is None:
        # 未知二进制兜底：强制下载并施加 sandbox 隔离
        return _http_response(
            HTTPStatus.OK,
            "application/octet-stream",
            raw_bytes,
            [
                ("Content-Security-Policy", "sandbox"),
                ("Content-Disposition", "attachment"),
            ],
        )
    if info.modality == "text":
        # 所有合法 UTF-8 文本附件（含 .html/.svg/.js/.ts/.py/.md 等）统一按 text/plain 返回，
        # 配合全局 X-Content-Type-Options: nosniff，杜绝同源脚本执行且支持新标签页直接阅读源码
        return _http_response(HTTPStatus.OK, "text/plain; charset=utf-8", raw_bytes)
    # 已知五模态媒体（5 种光栅图 / PDF / 音频 / 视频）不加 CSP sandbox，
    # 避免 Chromium 拦截内置 PDFium 阅读器与原生音视频播放器
    return _http_response(HTTPStatus.OK, info.mime_type, raw_bytes)


def serve_site(_, request):
    """HTTP 请求返回静态资源；WebSocket 升级请求（任意路径，含 / 与 /ws）返回 None 放行"""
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

    path = unquote(urlsplit(request.path).path)
    if "\0" in path:
        return _error_response(HTTPStatus.NOT_FOUND)
    if path.startswith("/sessions/"):
        return _serve_session_asset(path.removeprefix("/sessions/"))

    file_path = (WEBDIST_DIR / ("index.html" if path == "/" else path.lstrip("/"))).resolve()
    if file_path.is_relative_to(WEBDIST_DIR) and file_path.is_file():
        return _file_response(file_path)
    if path in ("/", "/index.html"):
        return _http_response(HTTPStatus.OK, _CONTENT_TYPES[".html"], _MISSING_BUILD_PAGE.encode())
    return _error_response(HTTPStatus.NOT_FOUND)

def _pop_title(data: dict, cfg: dict) -> str | None:
    """取出可选的会话标题（顶层优先于 config 内附带值），未提供返回 None。

    必须从 config 中摘除，避免 title 混入会话配置。
    """
    nested = cfg.pop("title", None)
    title = data["title"] if "title" in data else nested
    return title.strip() if isinstance(title, str) else None


async def send_to_frontend(websocket, data: dict):
    """将 Python 字典序列化为 JSON 字符串并发送给指定的单个前端客户端"""
    await websocket.send(json.dumps(data, ensure_ascii=False))


async def broadcast_to_frontend(data: dict, exclude=None):
    """向所有在线的 Web UI 客户端广播消息"""
    for ws in list(webui_clients):
        if ws is exclude:
            continue
        try:
            await send_to_frontend(ws, data)
        except ConnectionClosed:
            webui_clients.discard(ws)


async def receive_from_frontend(websocket):
    """持续接收前端发来的 JSON 字符串，并解析为 Python 字典逐条产出"""
    async for raw_msg in websocket:
        yield json.loads(raw_msg)


def _model_context_meta(model: str, provider: str = "") -> dict:
    """汇总前端上下文圆环所需的模型窗口、自动交接生效水位与长上下文涨价悬崖"""
    return {
        "context_length": catalog.peek_context_length(model),
        "handoff_limit": compute_effective_handoff_limit(model, provider),
        "pricing_cliff": catalog.peek_pricing_cliff(model, provider),
    }


async def _broadcast_context_length(session_id: str, model: str, provider: str = ""):
    length = await asyncio.to_thread(catalog.load_context_length, model)
    if length is not None:
        await broadcast_to_frontend({
            "type": "context_length",
            "session_id": session_id,
            "model": model,
            "context_length": length,
            "handoff_limit": compute_effective_handoff_limit(model, provider),
            "pricing_cliff": catalog.peek_pricing_cliff(model, provider),
        })


def _warm_context_length(session: Session):
    """快照里的 context_length 只读缓存；缓存未热时后台拉取，拿到后另行广播，绝不阻塞会话加载"""
    model = session.meta.get("model", "")
    provider = session.meta.get("provider", "")
    if catalog.context_length_pending(model):
        task = asyncio.create_task(_broadcast_context_length(session.id, model, provider))
        _catalog_tasks.add(task)
        task.add_done_callback(_catalog_tasks.discard)


async def _on_running_change():
    await broadcast_to_frontend({
        "type": "running_state",
        "running_sessions": kernel.get_busy_sessions(),
    })


async def _on_delta(session_id: str, block_type: str, delta: str | dict, seq: int):
    # tool_call 的 delta 是 {"index", "call_id", "name", "delta"}，字段平铺进事件
    await broadcast_to_frontend({
        "type": "stream_delta",
        "session_id": session_id,
        "block_type": block_type,
        **(delta if isinstance(delta, dict) else {"delta": delta}),
        "seq": seq,
    })


async def _on_retry_change(session_id: str, state: dict | None, seq: int):
    await broadcast_to_frontend({
        "type": "retry_state",
        "session_id": session_id,
        "retry": state,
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
        "total_cost": session.total_cost,
        # 尚未转正的工具调用（思考与正文在落盘前已清出草稿）
        "draft": kernel.get_draft(session.id)[0],
        "sessions": list_sessions(),
    })


kernel.add_listener(
    on_running_change=_on_running_change,
    on_update=_on_update,
    on_delta=_on_delta,
    on_queue_change=_on_queue_change,
    on_retry_change=_on_retry_change,
)


def continue_chat(session: Session) -> bool:
    """续跑中断会话，或消费尚未处理的排队消息"""
    return kernel.continue_session(session)


async def ws_handler(websocket):
    async def send_fn(data: dict):
        await send_to_frontend(websocket, data)

    async def send_error(request_type: str, message: str, **extra):
        await send_fn({
            "type": "error",
            "request_type": request_type,
            "message": message,
            **extra,
        })

    async def discover_skill_names() -> tuple[list[str], str | None]:
        try:
            discovered = await asyncio.to_thread(discover_skills)
            return [item["name"] for item in discovered], None
        except (ValueError, RuntimeError, OSError) as e:
            return [], str(e)

    async def send_init_state():
        agents, agents_error = [], None
        try:
            agents = get_agents()
        except (RuntimeError, OSError) as e:
            agents_error = str(e)
        skills, skills_error = await discover_skill_names()
        mcp_servers, mcp_error = [], None
        try:
            mcp_servers = await asyncio.to_thread(list_mcp_servers_meta)
        except (ValueError, RuntimeError, OSError) as e:
            mcp_error = str(e)
        await send_fn({
            "type": "init_state",
            "agents": agents,
            "tools": list(BUILTIN_TOOLS),
            "skills": skills,
            "mcp_servers": mcp_servers,
            "sessions": list_sessions(),
            "running_sessions": kernel.get_busy_sessions(),
        })
        if agents_error:
            await send_error("reload_agents", agents_error)
        if skills_error:
            await send_error("init_state", skills_error)
        if mcp_error:
            await send_error("init_state", mcp_error)

    webui_clients.add(websocket)
    try:
        # 连接建立后，发送 Agent 预设列表、内置工具列表、可用技能列表、MCP Server 列表、历史对话列表、运行中对话列表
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
                    await send_error(msg_type, f"会话不存在: {session_id}", session_id=session_id)
                    continue

                try:
                    session = Session.load(session_id)
                except (OSError, ValueError, KeyError) as e:
                    await send_error(msg_type, f"会话存档损坏，无法读取: {e}", session_id=session_id)
                    continue
                draft, draft_seq = kernel.get_draft(session_id)
                await send_fn({
                    "type": "session_loaded",
                    "session_id": session_id,
                    "meta": session.meta,
                    "messages": session.ui_messages,
                    "total_cost": session.total_cost,
                    "sessions": list_sessions(),
                    "draft": draft,
                    "draft_seq": draft_seq,
                    "retry": kernel.get_retry(session_id),
                    "queue": queue.list_items(session_id),
                    **_model_context_meta(
                        session.meta.get("model", ""),
                        session.meta.get("provider", ""),
                    ),
                })
                _warm_context_length(session)

            elif msg_type == "copy_session":
                session_id = data.get("session_id")
                if not session_id:
                    await send_error(msg_type, "缺少 session_id")
                    continue
                if not _session_exists(session_id):
                    await send_error(msg_type, f"会话不存在: {session_id}")
                    continue

                if kernel.is_busy(session_id):
                    await send_error(msg_type, "会话正在运行中，无法复制")
                    continue

                Session.copy(session_id)
                await broadcast_to_frontend({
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
                if kernel.is_busy(session_id):
                    await send_error(msg_type, "会话正在运行中，无法重命名")
                    continue

                session = Session.load(session_id)
                session.rename(raw_title.strip())
                await broadcast_to_frontend({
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
                if kernel.is_busy(session_id):
                    await send_error(msg_type, "会话正在运行中，无法删除")
                    continue

                await close_mcp_session(session_id)
                Session.delete(session_id)
                kernel.clear_session_state(session_id)
                await broadcast_to_frontend({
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
                if kernel.is_busy(session_id):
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
                title = _pop_title(data, cfg)
                session = Session.load(session_id)
                try:
                    await asyncio.to_thread(session.update_config, cfg)
                except (ValueError, RuntimeError, OSError) as e:
                    await send_error(msg_type, str(e))
                    continue
                if title is not None:
                    # 传空串即恢复默认标题
                    session.rename(title or make_default_title(session_id))

                await broadcast_to_frontend({
                    "type": "config_updated",
                    "session_id": session_id,
                    "meta": session.meta,
                    "total_cost": session.total_cost,
                    "sessions": list_sessions(),
                    **_model_context_meta(
                        session.meta.get("model", ""),
                        session.meta.get("provider", ""),
                    ),
                })
                _warm_context_length(session)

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
                    title = _pop_title(data, cfg)
                    try:
                        session = await asyncio.to_thread(Session.create, cfg, title or "")
                    except (ValueError, RuntimeError, OSError) as e:
                        await send_error(msg_type, str(e))
                        continue
                    await send_fn({
                        "type": "session_loaded",
                        "session_id": session.id,
                        "meta": session.meta,
                        "messages": session.ui_messages,
                        "total_cost": session.total_cost,
                        "sessions": list_sessions(),
                        "draft": None,
                        "draft_seq": 0,
                        "retry": None,
                        "queue": [],
                        **_model_context_meta(
                            session.meta.get("model", ""),
                            session.meta.get("provider", ""),
                        ),
                    })
                    _warm_context_length(session)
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
                if kernel.is_busy(session_id):
                    await send_error(msg_type, "会话正在运行中，无需继续")
                    continue

                session = Session.load(session_id)
                if not continue_chat(session):
                    interrupt = session.get_interrupt()
                    if interrupt and interrupt.get("reason") == "handoff":
                        await send_error(
                            msg_type,
                            "当前会话已完成上下文自动交接，请切换至接力新会话，或直接发送新消息在本会话继续追问",
                        )
                    else:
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
                if kernel.is_busy(session_id):
                    await send_error(msg_type, "会话正在运行中，无法回溯")
                    continue

                session = Session.load(session_id)
                if not (0 <= ui_index < len(session.ui_messages)) or session.ui_messages[ui_index].get("role") != "user":
                    await send_error(msg_type, "无效的回溯位置")
                    continue

                content, assets = kernel.rewind_session(session, ui_index)
                reply = {
                    "type": "session_rewound",
                    "session_id": session_id,
                    "messages": session.ui_messages,
                    "total_cost": session.total_cost,
                    "content": content,
                    "assets": assets,
                    "meta": session.meta,
                    "sessions": list_sessions(),
                }
                await send_fn(reply)
                # 其他标签页只同步历史：原文与附件仅回给发起方，避免重复回填草稿
                await broadcast_to_frontend(
                    {**reply, "content": "", "assets": []}, exclude=websocket
                )

            elif msg_type == "open_app_dir":
                try:
                    open_harness_dir()
                except OSError as e:
                    await send_error(msg_type, f"无法打开应用目录: {e}")

            elif msg_type == "reload_agents":
                try:
                    agents = get_agents()
                except (RuntimeError, OSError) as e:
                    await send_error(msg_type, str(e))
                    continue
                skills, skills_error = await discover_skill_names()
                await close_all_mcp_sessions()
                clear_mcp_cache()
                mcp_servers, mcp_error = [], None
                try:
                    mcp_servers = await asyncio.to_thread(list_mcp_servers_meta)
                except (ValueError, RuntimeError, OSError) as e:
                    mcp_error = str(e)
                await send_fn({
                    "type": "agents_updated",
                    "agents": agents,
                    "skills": skills,
                    "mcp_servers": mcp_servers,
                })
                if skills_error:
                    await send_error(msg_type, skills_error)
                if mcp_error:
                    await send_error(msg_type, mcp_error)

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
        await close_all_mcp_sessions()


def start_webui(port: int):
    asyncio.run(_serve_webui(port))
