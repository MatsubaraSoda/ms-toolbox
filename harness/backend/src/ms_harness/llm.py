"""大模型 HTTP / SSE 传输层：统一封装流式与非流式请求、SSE 拼装与多模态降级。"""

import _socket
import asyncio
from contextvars import ContextVar
import json
import math
import socket
import threading
import time
from urllib.parse import urlsplit

import requests

from ms_harness.config import (
    get_env_file,
    get_harness_config,
    get_openrouter_api_key,
)

# 流式传输开关：仅在服务启动加载模块时读取一次（未填写留空时默认为 True）
_raw_stream = get_harness_config().get("stream")
STREAM = True if _raw_stream is None else bool(_raw_stream)

# 大模型请求超时（连接, 两次读到数据之间的最长间隔），单位秒
LLM_TIMEOUT = (15, 180)
# 取消/断流兜底查询 OpenRouter /generation 账单的短超时，单位秒
GENERATION_TIMEOUT = 4

# 零签名侵入地向执行循环透传在途流式请求的 gen-... ID
_current_generation: ContextVar[dict | None] = ContextVar("_current_generation", default=None)


def track_generation(state: dict):
    """绑定当前协程树的 generation 追踪槽位，供取消/断流时回填真实花费"""
    return _current_generation.set(state)


def reset_generation(token) -> None:
    """还原 generation 追踪上下文"""
    _current_generation.reset(token)


def _openrouter_api_v1(url: str) -> str | None:
    """若 url 指向 openrouter.ai，派生对应的 /api/v1 根地址，否则返回 None"""
    parsed = urlsplit((url or "").strip())
    host = (parsed.hostname or "").lower()
    if not (host == "openrouter.ai" or host.endswith(".openrouter.ai")):
        return None
    scheme = parsed.scheme or "https"
    path = parsed.path or ""
    if "/api/v1" in path:
        base_path = path.split("/api/v1", 1)[0] + "/api/v1"
    else:
        base_path = "/api/v1"
    return f"{scheme}://{parsed.netloc}{base_path}"


async def fetch_generation_cost(gen_id: str, timeout: float = GENERATION_TIMEOUT) -> float | None:
    """向 OpenRouter 查询单次 generation 实际结算的 total_cost（静默兜底，失败返回 None）"""
    if not isinstance(gen_id, str) or not gen_id.startswith("gen-"):
        return None
    try:
        cfg = get_harness_config()
        api_v1 = _openrouter_api_v1(cfg.get("url", ""))
        api_key = get_openrouter_api_key()
        if not api_v1 or not api_key:
            return None
        response = await asyncio.to_thread(
            requests.get,
            f"{api_v1}/generation",
            params={"id": gen_id},
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
        )
        if not response.ok:
            return None
        payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        total_cost = data.get("total_cost") if isinstance(data, dict) else None
        if (
            isinstance(total_cost, (int, float))
            and not isinstance(total_cost, bool)
            and math.isfinite(total_cost)
        ):
            return float(total_cost)
    except Exception:
        return None
    return None


_PART_MODALITY_OMISSION = {
    "image_url": ("image", "[图片已省略：当前模型不支持图像输入]"),
    "file": ("file", "[PDF已省略：当前模型不支持文件输入]"),
    "input_audio": ("audio", "[音频已省略：当前模型不支持音频输入]"),
    "video_url": ("video", "[视频已省略：当前模型不支持视频输入]"),
}


def strip_unsupported_modalities(
    messages: list[dict],
    modalities: set[str] | frozenset[str],
) -> list[dict]:
    """仅在当次内存请求副本中将当前模型不支持的多模态内容块替换为温和占位文本"""
    unsupported = {
        part_type: placeholder
        for part_type, (mod, placeholder) in _PART_MODALITY_OMISSION.items()
        if mod not in modalities
    }
    if not unsupported:
        return messages

    result = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") in unsupported for part in content
        ):
            new_content = [
                {"type": "text", "text": unsupported[part["type"]]}
                if isinstance(part, dict) and part.get("type") in unsupported
                else part
                for part in content
            ]
            result.append({**msg, "content": new_content})
        else:
            result.append(msg)
    return result


def iter_sse_chunks(
    lines,
    state: dict | None = None,
    stop_event: threading.Event | None = None,
):
    """过滤空行、心跳注释与结束符，逐个产出解析后的 chunk 字典。

    每读一行开头即检查 stop_event（早于空行与 `:` 心跳过滤），确保取消后不再被纯心跳流挂住。
    读到结束符 `data: [DONE]` 时置 state["done"]，供调用方识别流是否完整。
    """
    for line in lines:
        if stop_event is not None and stop_event.is_set():
            break
        if not line or line.startswith(":"):
            continue
        if line == "data: [DONE]":
            if state is not None:
                state["done"] = True
            break
        if line.startswith("data: "):
            yield json.loads(line[6:])


class StreamAssembler:
    """将流式增量 chunk 逐帧拼回与非流式结构一致的 response_body"""

    def __init__(self):
        self.id = ""
        self.model = ""
        self.provider = ""           # OpenRouter 实际路由到的上游显示名
        self.content = ""
        self.refusal = ""
        self.reasoning = ""
        self.reasoning_details = {}  # 按 (type, index) 槽位暂存，避免流式 index 撞车
        self.tool_calls = {}         # 按 index 槽位暂存
        self.finish_reason = None
        self.native_finish_reason = None
        self.choice_error = None
        self.usage = None
        self.error = None

    def feed(self, chunk: dict):
        if "error" in chunk and chunk["error"] is not None:
            self.error = chunk["error"]
            return

        self.id = chunk.get("id") or self.id
        self.model = chunk.get("model") or self.model
        self.provider = chunk.get("provider") or self.provider
        if chunk.get("usage"):
            self.usage = chunk["usage"]

        if not chunk.get("choices"):
            return

        choice = chunk["choices"][0]
        if choice.get("error") is not None:
            self.choice_error = choice["error"]
        if choice.get("finish_reason"):
            self.finish_reason = choice["finish_reason"]
        if choice.get("native_finish_reason"):
            self.native_finish_reason = choice["native_finish_reason"]

        delta = choice.get("delta") or {}

        if delta.get("content"):
            self.content += delta["content"]
        if delta.get("refusal"):
            self.refusal += delta["refusal"]
        if delta.get("reasoning"):
            self.reasoning += delta["reasoning"]

        # OpenRouter 统一将各厂商的“思考内容 + 防篡改签名”编码在 reasoning_details 中，但流式分片形态各异：
        # - Gemini 将正文（reasoning.text）与加密签名（reasoning.encrypted 的 data）拆成两个不同 type 的块；
        # - Claude 则共用同一个 reasoning.text 槽位：首帧可能仅含元数据（无 text），中间帧推 text，
        #   思考结束时的尾帧则单独下发 signature（同样无 text），若直接硬取 detail["text"] 会触发 KeyError，
        #   且若漏存 signature 会导致下一轮回传工具结果时上游校验签名失败（400 Invalid signature）；
        # - OpenAI 推理模型则通过 reasoning.summary（summary 字段）与 reasoning.encrypted（data 字段）分片下发。
        # 因此统一对各类增量负载字段做按需安全拼接，并补齐后续帧可能迟到的元数据字段。
        for detail in delta.get("reasoning_details") or []:
            key = (detail["type"], detail.get("index", 0))
            if key not in self.reasoning_details:
                self.reasoning_details[key] = dict(detail)
                continue

            target = self.reasoning_details[key]
            for field in ("text", "summary", "data", "signature"):
                if detail.get(field):
                    target[field] = (target.get(field) or "") + detail[field]
            for meta_field in ("id", "format"):
                if detail.get(meta_field) and not target.get(meta_field):
                    target[meta_field] = detail[meta_field]

        for tc in delta.get("tool_calls") or []:
            idx = tc["index"]
            if idx not in self.tool_calls:
                self.tool_calls[idx] = {
                    "index": idx,
                    "id": "",
                    "type": "function",
                    "function": {"name": "", "arguments": ""},
                }
            target = self.tool_calls[idx]
            if tc.get("id"):
                target["id"] += tc["id"]
            fn = tc.get("function") or {}
            if fn.get("name"):
                target["function"]["name"] += fn["name"]
            if fn.get("arguments"):
                target["function"]["arguments"] += fn["arguments"]

    def build(self) -> dict:
        if self.error is not None:
            return {"error": self.error}

        message = {
            "role": "assistant",
            "content": self.content or None,
        }
        if self.refusal:
            message["refusal"] = self.refusal
        if self.reasoning:
            message["reasoning"] = self.reasoning
        if self.reasoning_details:
            message["reasoning_details"] = [
                {**item, "index": i}
                for i, item in enumerate(self.reasoning_details.values())
            ]
        if self.tool_calls:
            message["tool_calls"] = [
                self.tool_calls[i] for i in sorted(self.tool_calls)
            ]

        choice = {
            "index": 0,
            "message": message,
            "finish_reason": self.finish_reason,
        }
        if self.native_finish_reason is not None:
            choice["native_finish_reason"] = self.native_finish_reason
        if self.choice_error is not None:
            choice["error"] = self.choice_error

        result = {
            "id": self.id,
            "model": self.model,
            "choices": [choice],
        }
        if self.provider:
            result["provider"] = self.provider
        if self.usage:
            result["usage"] = self.usage
        return result


def _http_error_body(response) -> dict:
    """非 2xx 响应统一为 {"error": {...}}，附带 HTTP 状态码与 Retry-After 供重试分级"""
    try:
        body = response.json()
    except ValueError:
        # 网关故障常返回 HTML 错误页
        body = response.text[:500]
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        error = dict(body["error"])
    else:
        error = {"code": response.status_code, "message": f"HTTP {response.status_code}: {body}"}
    error["http_status"] = response.status_code
    retry_after = response.headers.get("Retry-After")
    if retry_after:
        error["retry_after"] = retry_after
    return {"error": error}


async def _fetch_non_stream(url: str, headers: dict, request_body: dict) -> dict:
    """非流式请求：等待上游生成完毕后一次性返回完整 JSON"""
    response = await asyncio.to_thread(
        requests.post, url, json=request_body, headers=headers, timeout=LLM_TIMEOUT
    )
    if not response.ok:
        return _http_error_body(response)
    try:
        return response.json()
    except ValueError:
        # 2xx 但返回 HTML 等非 JSON 内容（代理或门户页）：保留状态码与正文开头
        return {"error": {
            "message": f"HTTP {response.status_code}: 响应不是合法 JSON: {response.text[:500]}",
        }}


def _close_stream_response(response) -> None:
    """安全且立即切断流式响应底层连接。

    Windows 下 `BufferedReader` 持有底层 SocketIO 的 `_io_refs` 与读锁：当后台线程阻塞在
    `socket.recv()` 时，直接调 `response.close()` 或 `socket.close()` 会因 `_io_refs > 0`
    与读锁竞争而被迫等到整个 `LLM_TIMEOUT[1]` 超时。此处先通过 `_socket.socket` 对底层真实
    TCP/TLS 套接字执行 `shutdown(SHUT_RDWR)` + `close()`（立即向远端发 FIN 释放 OpenRouter
    in-flight 额度并物理关闭 fd 唤醒阻塞中的 `recv()`），再调用 `response.close()` 回收资源。
    对已关闭连接或测试替身全程静默容错。
    """
    raw = getattr(response, "raw", None)
    if raw is not None:
        sock = None
        sock_shutdown = getattr(raw, "_sock_shutdown", None)
        if sock_shutdown is not None:
            sock = getattr(sock_shutdown, "__self__", None)
        if sock is None:
            fp = getattr(raw, "_fp", None)
            sock = getattr(getattr(getattr(fp, "fp", None), "raw", None), "_sock", None)
        if sock is None:
            sock = getattr(getattr(raw, "_connection", None), "sock", None)
        if isinstance(sock, socket.socket):
            try:
                # 直接调用底层 _socket.socket 方法，避免 SSLSocket.shutdown 改写 _sslobj
                # 以及 socket.socket.close 因 _io_refs > 0 推迟物理 closesocket
                _socket.socket.shutdown(sock, socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                _socket.socket.close(sock)
            except OSError:
                pass
        elif callable(sock_shutdown):
            try:
                sock_shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
    try:
        response.close()
    except Exception:
        pass


async def _fetch_stream(url: str, headers: dict, request_body: dict, on_delta=None) -> dict:
    """流式请求：边读 SSE 帧边通过回调推送增量，结束后拼回完整 response_body"""
    body = {
        **request_body,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    assembler = StreamAssembler()
    queue = asyncio.Queue()
    loop = asyncio.get_running_loop()
    stop_event = threading.Event()
    response_lock = threading.Lock()
    active_response = [None]
    stream_state = {"done": False}
    read_timeout = LLM_TIMEOUT[1] if isinstance(LLM_TIMEOUT, tuple) else LLM_TIMEOUT

    def enqueue(item):
        if stop_event.is_set():
            return
        try:
            loop.call_soon_threadsafe(queue.put_nowait, item)
        except RuntimeError:
            # 事件循环已关闭（调用方已退出）
            pass

    def pump_sse():
        try:
            with requests.post(
                url, json=body, headers=headers, stream=True, timeout=LLM_TIMEOUT
            ) as response:
                with response_lock:
                    if stop_event.is_set():
                        # 响应头返回前主协程已取消或超时，立即退出 with 块触发 response.close()
                        return
                    active_response[0] = response
                try:
                    response.encoding = "utf-8"
                    if not response.ok:
                        enqueue(_http_error_body(response))
                    else:
                        for chunk in iter_sse_chunks(
                            response.iter_lines(decode_unicode=True),
                            stream_state,
                            stop_event,
                        ):
                            if stop_event.is_set():
                                break
                            enqueue(chunk)
                finally:
                    with response_lock:
                        active_response[0] = None
            enqueue(None)
        except json.JSONDecodeError as e:
            if not stop_event.is_set():
                # 连接在某一帧中间被掐断
                enqueue(ConnectionError(f"上游流式数据不完整：{e}"))
        except Exception as e:
            # 主动断连/取消期间关闭底层连接引发的读异常属预期行为，不再入队或刷屏
            if not stop_event.is_set():
                enqueue(e)

    threading.Thread(target=pump_sse, daemon=True).start()

    thought_start: float | None = None
    thought_end: float | None = None

    try:
        while True:
            try:
                chunk = await asyncio.wait_for(queue.get(), timeout=read_timeout)
            except asyncio.TimeoutError:
                raise TimeoutError("上游流式响应超时（长时间未收到有效数据帧）") from None
            if chunk is None:
                break
            if isinstance(chunk, Exception):
                raise chunk

            assembler.feed(chunk)
            tracker = _current_generation.get()
            if tracker is not None and assembler.id:
                tracker["id"] = assembler.id

            if chunk.get("choices"):
                delta = chunk["choices"][0].get("delta") or {}
                if delta.get("reasoning"):
                    if thought_start is None:
                        thought_start = time.monotonic()
                    if on_delta:
                        await on_delta("thought", delta["reasoning"])
                if delta.get("content") or delta.get("tool_calls") or delta.get("refusal"):
                    if thought_start is not None and thought_end is None:
                        thought_end = time.monotonic()
                if delta.get("content") and on_delta:
                    await on_delta("text", delta["content"])
                if on_delta:
                    for tc in delta.get("tool_calls") or []:
                        # 带错误的帧不会进入拼装器
                        call = assembler.tool_calls.get(tc["index"])
                        if call:
                            # id / name 取累计值，arguments 只给本帧增量
                            await on_delta("tool_call", {
                                "index": tc["index"],
                                "call_id": call["id"],
                                "name": call["function"]["name"],
                                "delta": (tc.get("function") or {}).get("arguments") or "",
                            })
    finally:
        with response_lock:
            stop_event.set()
            resp_to_close = active_response[0]
            active_response[0] = None
        if resp_to_close is not None:
            _close_stream_response(resp_to_close)

    # 走到这里说明并非本地停止（那会抛 CancelledError）：既无结束标志也无错误，即上游提前断流
    if not (
        stream_state["done"]
        or assembler.error is not None
        or assembler.choice_error is not None
        or assembler.finish_reason
    ):
        raise ConnectionError("上游流式传输意外中断（未收到结束标志）")

    result = assembler.build()
    if thought_start is not None and "choices" in result:
        if thought_end is None:
            thought_end = time.monotonic()
        result["_thought_seconds"] = max(1, round(thought_end - thought_start))
    return result


async def fetch_llm(request_body: dict, on_delta=None) -> dict:
    """统一发送大模型请求（自动根据启动时的 STREAM 配置选择流式或非流式），返回完整 response_body"""
    cfg = get_harness_config()
    url = cfg["url"]
    api_key = get_openrouter_api_key()
    if not api_key:
        raise RuntimeError(
            f"未配置 OPENROUTER_API_KEY：请前往 {get_env_file()} 配置 OPENROUTER_API_KEY=...（或设置进程环境变量 OPENROUTER_API_KEY）。"
        )
    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://github.com/MatsubaraSoda/ms-toolbox",
        "X-OpenRouter-Title": "ms-toolbox",
        "Content-Type": "application/json",
    }

    if STREAM:
        return await _fetch_stream(url, headers, request_body, on_delta)
    return await _fetch_non_stream(url, headers, request_body)
