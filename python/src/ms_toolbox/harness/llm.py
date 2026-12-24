import asyncio
import json
import threading
import time

import requests

from ms_toolbox.harness.config import get_harness_config

# 流式传输开关：仅在服务启动加载模块时读取一次（未填写留空时默认为 True）
_raw_stream = get_harness_config().get("stream")
STREAM = True if _raw_stream is None else bool(_raw_stream)

# 大模型请求超时（连接, 两次读到数据之间的最长间隔），单位秒
LLM_TIMEOUT = (15, 180)

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"

# OpenRouter 进程级模型目录缓存（随同一次拉取一起刷新）
MODEL_MODALITIES: dict[str, set[str]] = {}   # model_id -> {"text", "image", ...}
MODEL_CONTEXT_LENGTHS: dict[str, int] = {}   # model_id -> 上下文窗口；目录未给出的模型不收录
_models_lock = threading.Lock()


def _positive_int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _refresh_openrouter_models():
    """从 OpenRouter 公开目录接口拉取模型列表并刷新进程级模态与上下文窗口缓存"""
    try:
        response = requests.get(OPENROUTER_MODELS_URL, timeout=15)
        response.raise_for_status()
        data = response.json().get("data") or []
    except Exception as e:
        raise RuntimeError(f"拉取 OpenRouter 模型列表失败：{e}") from e

    mapping: dict[str, set[str]] = {}
    lengths: dict[str, int] = {}
    for item in data:
        mid = item.get("id")
        if mid:
            mods = item.get("architecture", {}).get("input_modalities") or ["text"]
            mapping[str(mid)] = set(mods)
            # 实际路由上游的窗口优先（可能小于模型标称上限）
            length = _positive_int((item.get("top_provider") or {}).get("context_length"))
            length = length or _positive_int(item.get("context_length"))
            if length:
                lengths[str(mid)] = length

    MODEL_CONTEXT_LENGTHS.clear()
    MODEL_CONTEXT_LENGTHS.update(lengths)
    MODEL_MODALITIES.clear()
    MODEL_MODALITIES.update(mapping)


def _uses_model_catalog() -> bool:
    """只有 OpenRouter 渠道的模型 ID 能在公开目录中查到；配置损坏时视为否"""
    try:
        return "openrouter.ai" in get_harness_config()["url"]
    except Exception:
        return False


def peek_context_length(model_id: str) -> int | None:
    """仅读缓存查询上下文窗口（可在事件循环中直接调用）"""
    if not _uses_model_catalog():
        return None
    return MODEL_CONTEXT_LENGTHS.get((model_id or "").strip())


def context_length_pending(model_id: str) -> bool:
    """目录尚未为该模型拉取过，值得调用 load_context_length"""
    model_id = (model_id or "").strip()
    return bool(model_id) and _uses_model_catalog() and model_id not in MODEL_MODALITIES


def load_context_length(model_id: str) -> int | None:
    """必要时联网刷新目录后查询（阻塞，须放在工作线程）；离线或未知模型返回 None，不抛异常"""
    try:
        with _models_lock:
            if context_length_pending(model_id):
                _refresh_openrouter_models()
        return peek_context_length(model_id)
    except Exception as e:
        print(f"查询模型上下文窗口失败：{e}")
        return None


def get_model_modalities(model_id: str) -> set[str]:
    """查询指定模型支持的输入模态集合；OpenRouter 渠道下若刷新缓存后仍未命中则报错"""
    model_id = (model_id or "").strip()
    if not model_id:
        raise ValueError("模型名称（model）不能为空。")

    if "openrouter.ai" not in get_harness_config()["url"]:
        return {"text", "image"}

    # 命中缓存不进锁：后台目录拉取（离线时可长达超时上限）不拖慢已知模型的请求
    cached = MODEL_MODALITIES.get(model_id)
    if cached is not None:
        return cached

    with _models_lock:
        if model_id not in MODEL_MODALITIES:
            _refresh_openrouter_models()
        if model_id not in MODEL_MODALITIES:
            raise ValueError(
                f"未在 OpenRouter 模型列表中找到模型 '{model_id}'，请检查模型名称是否正确。"
            )
        return MODEL_MODALITIES[model_id]


def strip_unsupported_images(messages: list[dict], supports_image: bool) -> list[dict]:
    """若当前模型不支持图像输入，仅在当次内存请求副本中将历史 image_url 内容块替换为占位文本"""
    if supports_image:
        return messages

    result = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "image_url" for part in content
        ):
            new_content = [
                {"type": "text", "text": "(image omitted: model does not support images)"}
                if isinstance(part, dict) and part.get("type") == "image_url"
                else part
                for part in content
            ]
            result.append({**msg, "content": new_content})
        else:
            result.append(msg)
    return result


def iter_sse_chunks(lines, state: dict | None = None):
    """过滤空行、心跳注释与结束符，逐个产出解析后的 chunk 字典。

    读到结束符 `data: [DONE]` 时置 state["done"]，供调用方识别流是否完整。
    """
    for line in lines:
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
        self.reasoning = ""
        self.reasoning_details = {}  # 按 (type, index) 槽位暂存，避免流式 index 撞车
        self.tool_calls = {}         # 按 index 槽位暂存
        self.finish_reason = None
        self.usage = None
        self.error = None

    def feed(self, chunk: dict):
        if "error" in chunk:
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
        if choice.get("finish_reason"):
            self.finish_reason = choice["finish_reason"]

        delta = choice.get("delta") or {}

        if delta.get("content"):
            self.content += delta["content"]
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
        if self.error:
            return {"error": self.error}

        message = {
            "role": "assistant",
            "content": self.content or None,
        }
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

        result = {
            "id": self.id,
            "model": self.model,
            "choices": [{
                "index": 0,
                "message": message,
                "finish_reason": self.finish_reason,
            }],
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
    stream_state = {"done": False}

    def pump_sse():
        try:
            with requests.post(
                url, json=body, headers=headers, stream=True, timeout=LLM_TIMEOUT
            ) as response:
                response.encoding = "utf-8"
                if not response.ok:
                    loop.call_soon_threadsafe(queue.put_nowait, _http_error_body(response))
                else:
                    for chunk in iter_sse_chunks(response.iter_lines(decode_unicode=True), stream_state):
                        if stop_event.is_set():
                            break
                        loop.call_soon_threadsafe(queue.put_nowait, chunk)
            loop.call_soon_threadsafe(queue.put_nowait, None)
        except json.JSONDecodeError as e:
            # 连接在某一帧中间被掐断
            loop.call_soon_threadsafe(
                queue.put_nowait, ConnectionError(f"上游流式数据不完整：{e}")
            )
        except Exception as e:
            loop.call_soon_threadsafe(queue.put_nowait, e)

    threading.Thread(target=pump_sse, daemon=True).start()

    thought_start: float | None = None
    thought_end: float | None = None

    try:
        while True:
            chunk = await queue.get()
            if chunk is None:
                break
            if isinstance(chunk, Exception):
                raise chunk

            assembler.feed(chunk)

            if chunk.get("choices"):
                delta = chunk["choices"][0].get("delta") or {}
                if delta.get("reasoning"):
                    if thought_start is None:
                        thought_start = time.monotonic()
                    if on_delta:
                        await on_delta("thought", delta["reasoning"])
                if delta.get("content") or delta.get("tool_calls"):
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
        stop_event.set()

    # 走到这里说明并非本地停止（那会抛 CancelledError）：既无结束标志也无错误，即上游提前断流
    if not (stream_state["done"] or assembler.error is not None or assembler.finish_reason):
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
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "HTTP-Referer": "https://github.com/MatsubaraSoda/ms-toolbox",
        "X-OpenRouter-Title": "ms-toolbox",
        "Content-Type": "application/json",
    }

    if STREAM:
        return await _fetch_stream(url, headers, request_body, on_delta)
    return await _fetch_non_stream(url, headers, request_body)