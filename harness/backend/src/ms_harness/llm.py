import asyncio
from decimal import Decimal, InvalidOperation
import json
import re
import threading
import time
from urllib.parse import quote

import requests

from ms_harness.config import get_harness_config

# 流式传输开关：仅在服务启动加载模块时读取一次（未填写留空时默认为 True）
_raw_stream = get_harness_config().get("stream")
STREAM = True if _raw_stream is None else bool(_raw_stream)

# 大模型请求超时（连接, 两次读到数据之间的最长间隔），单位秒
LLM_TIMEOUT = (15, 180)

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
ENDPOINT_TIMEOUT = 5

_ONE_MILLION = Decimal("1000000")
_PRICING_KEYS = ("prompt", "completion", "input_cache_read", "input_cache_write")
_DESCRIPTION_MAX_CHARS = 160

_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_PAREN_URL_RE = re.compile(r"\(\s*https?://[^)\s]+\s*\)")
_RAW_URL_RE = re.compile(r"https?://[^\s)\]>]*[^\s)\]>,.;:!?]|https?://[^\s)\]>]+")
_MD_HEADING_RE = re.compile(r"^\s*(?:#{1,6}\s+|[-*•]\s+)")
_MD_STYLE_RE = re.compile(r"(\*\*|__|`)(.+?)\1")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.;:!?，。；：！？])")
_SENTENCE_END_RE = re.compile(r"(?:[.!?](?=\s|$)|[。！？])")

# OpenRouter 进程级模型目录缓存（随同一次拉取一起刷新）
MODEL_MODALITIES: dict[str, set[str]] = {}   # model_id -> {"text", "image", ...}
MODEL_CONTEXT_LENGTHS: dict[str, int] = {}   # model_id -> 上下文窗口；目录未给出的模型不收录
MODEL_CATALOG_META: dict[str, dict] = {}     # model_id -> {context_length, pricing, pricing_cliff_tokens, pricing_cliff_pricing, description}
ENDPOINT_META_CACHE: dict[tuple[str, str], dict | None] = {}  # (model_id, provider_tag) -> 端点级定价/悬崖；未命中或失败缓存 None
_models_lock = threading.Lock()
_endpoints_lock = threading.Lock()


def _positive_int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _parse_price_per_million(raw) -> float | None:
    """将 OpenRouter 的 USD/token 价格安全转换为 USD/1M tokens 浮点数（负数/无效值返回 None）"""
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        val = Decimal(text)
    except InvalidOperation:
        return None
    if not val.is_finite() or val < 0:
        return None
    return float(val * _ONE_MILLION)


def _parse_pricing_fields(raw_pricing) -> dict[str, float]:
    """提取标准定价字段并换算为每 1M tokens 的美元浮点数"""
    if not isinstance(raw_pricing, dict):
        return {}
    result: dict[str, float] = {}
    for key in _PRICING_KEYS:
        price = _parse_price_per_million(raw_pricing.get(key))
        if price is not None:
            result[key] = price
    return result


def _parse_pricing_and_cliff(
    raw_pricing,
) -> tuple[dict[str, float], int | None, dict[str, float] | None]:
    """解析基础定价与长上下文涨价悬崖（忽略纯分时 utc_* 覆写，取最小正整数 min_prompt_tokens）"""
    if not isinstance(raw_pricing, dict):
        return {}, None, None

    base = _parse_pricing_fields(raw_pricing)
    cliff_tokens: int | None = None
    cliff_entry: dict | None = None

    overrides = raw_pricing.get("overrides")
    if isinstance(overrides, list):
        for entry in overrides:
            if not isinstance(entry, dict):
                continue
            min_tokens = _positive_int(entry.get("min_prompt_tokens"))
            if min_tokens is None:
                continue
            if cliff_tokens is None or min_tokens < cliff_tokens:
                cliff_tokens = min_tokens
                cliff_entry = entry

    if cliff_tokens is None or cliff_entry is None:
        return base, None, None

    override_pricing = _parse_pricing_fields(cliff_entry)
    cliff_pricing = {**base, **override_pricing}
    return base, cliff_tokens, cliff_pricing or None


def _clean_description(raw: str | None, max_chars: int = _DESCRIPTION_MAX_CHARS) -> str:
    """清洗并精简 OpenRouter 模型简介：取首段核心描述，去 Markdown/URL 噪音并控制在 max_chars 内"""
    if not isinstance(raw, str):
        return ""
    text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if not paragraphs:
        return ""

    # 若首段仅为单行 Markdown 标题（如 "## Overview"）且有后续正文，则跳过标题段
    first = ""
    for para in paragraphs:
        if re.match(r"^#{1,6}\s+\S", para) and "\n" not in para and len(paragraphs) > 1:
            continue
        first = _MD_HEADING_RE.sub("", para)
        break
    if not first:
        first = _MD_HEADING_RE.sub("", paragraphs[0])

    first = _MD_IMAGE_RE.sub(r"\1", first)
    first = _MD_LINK_RE.sub(r"\1", first)
    first = _PAREN_URL_RE.sub("", first)
    first = _RAW_URL_RE.sub("", first)
    first = _MD_STYLE_RE.sub(r"\2", first)
    first = re.sub(r"\s+", " ", first).strip()
    first = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", first)

    if len(first) <= max_chars:
        return first

    # 优先停在 max_chars 内最后一个完整句末（要求至少保留 40 字符避免在短缩写处误截）
    sentence_ends = [
        m.end() for m in _SENTENCE_END_RE.finditer(first) if m.end() <= max_chars
    ]
    for pos in reversed(sentence_ends):
        if pos >= 40:
            return first[:pos].strip()

    cut = first[: max_chars - 1].rstrip()
    if " " in cut:
        last_space = cut.rfind(" ")
        if last_space >= int(max_chars * 0.6):
            cut = cut[:last_space]
    cut = cut.rstrip(" ,;:-—–(/")
    return f"{cut}…"


def _refresh_openrouter_models():
    """从 OpenRouter 公开目录接口拉取模型列表并刷新进程级模态、窗口与定价悬崖缓存"""
    try:
        response = requests.get(OPENROUTER_MODELS_URL, timeout=15)
        response.raise_for_status()
        data = response.json().get("data") or []
    except Exception as e:
        raise RuntimeError(f"拉取 OpenRouter 模型列表失败：{e}") from e

    mapping: dict[str, set[str]] = {}
    lengths: dict[str, int] = {}
    catalog_meta: dict[str, dict] = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        mid = item.get("id")
        if not mid:
            continue
        mid_str = str(mid)
        mods = (item.get("architecture") or {}).get("input_modalities") or ["text"]
        mapping[mid_str] = set(mods)
        # 实际路由上游的窗口优先（可能小于模型标称上限）
        length = _positive_int((item.get("top_provider") or {}).get("context_length"))
        length = length or _positive_int(item.get("context_length"))
        if length:
            lengths[mid_str] = length

        pricing, cliff_tokens, cliff_pricing = _parse_pricing_and_cliff(item.get("pricing"))
        catalog_meta[mid_str] = {
            "context_length": length,
            "pricing": pricing,
            "pricing_cliff_tokens": cliff_tokens,
            "pricing_cliff_pricing": cliff_pricing,
            "description": _clean_description(item.get("description")),
        }

    # 先写窗口与目录元数据，最后写 MODEL_MODALITIES，保证无锁快路径命中时元数据已就位
    MODEL_CONTEXT_LENGTHS.clear()
    MODEL_CONTEXT_LENGTHS.update(lengths)
    MODEL_CATALOG_META.clear()
    MODEL_CATALOG_META.update(catalog_meta)
    MODEL_MODALITIES.clear()
    MODEL_MODALITIES.update(mapping)


def _uses_model_catalog() -> bool:
    """只有 OpenRouter 渠道的模型 ID 能在公开目录中查到；配置损坏时视为否"""
    try:
        return "openrouter.ai" in get_harness_config()["url"]
    except Exception:
        return False


def ensure_model_catalog(model_ids: list[str] | tuple[str, ...] = ()) -> bool:
    """若 OpenRouter 目录下存在尚未拉取的模型则联网刷新一次（阻塞，须放工作线程）。

    返回 True 表示目录已就绪（无需刷新或刷新成功），False 表示非 OpenRouter 渠道或刷新失败，绝不抛异常。
    """
    if not _uses_model_catalog():
        return False
    targets = [(m or "").strip() for m in model_ids if (m or "").strip()]
    need_refresh = (
        any(m not in MODEL_MODALITIES for m in targets)
        if targets
        else not MODEL_MODALITIES
    )
    if not need_refresh:
        return True
    try:
        with _models_lock:
            need_refresh = (
                any(m not in MODEL_MODALITIES for m in targets)
                if targets
                else not MODEL_MODALITIES
            )
            if need_refresh:
                _refresh_openrouter_models()
        return True
    except Exception as e:
        print(f"刷新 OpenRouter 模型目录失败：{e}")
        return False


def peek_model_modalities(model_id: str) -> set[str] | None:
    """零 IO 只读查询模型支持的输入模态（非 OpenRouter 渠道返回默认图文集合，未命中返回 None）"""
    model_id = (model_id or "").strip()
    if not model_id:
        return None
    if not _uses_model_catalog():
        return {"text", "image"}
    return MODEL_MODALITIES.get(model_id)


def peek_context_length(model_id: str) -> int | None:
    """仅读缓存查询上下文窗口（可在事件循环中直接调用）"""
    if not _uses_model_catalog():
        return None
    return MODEL_CONTEXT_LENGTHS.get((model_id or "").strip())


def peek_model_meta(model_id: str) -> dict | None:
    """零 IO 只读查询模型目录元数据（窗口、定价、涨价悬崖、简介），可在事件循环中直接调用"""
    if not _uses_model_catalog():
        return None
    return MODEL_CATALOG_META.get((model_id or "").strip())


def peek_endpoint_meta(model_id: str, provider: str) -> dict | None:
    """零 IO 只读查询已缓存的端点级定价与悬崖元数据"""
    if not _uses_model_catalog():
        return None
    model_id = (model_id or "").strip()
    provider = (provider or "").strip()
    if not model_id or not provider:
        return None
    return ENDPOINT_META_CACHE.get((model_id, provider))


def peek_pricing_cliff(model_id: str, provider: str = "") -> int | None:
    """零 IO 只读查询模型长上下文涨价悬崖阈值（min_prompt_tokens）；已缓存端点优先，否则回退顶层"""
    if not _uses_model_catalog():
        return None
    model_id = (model_id or "").strip()
    provider = (provider or "").strip()
    if not model_id:
        return None
    if provider:
        ep = ENDPOINT_META_CACHE.get((model_id, provider))
        if ep and ep.get("pricing_cliff_tokens") is not None:
            return ep["pricing_cliff_tokens"]
    meta = MODEL_CATALOG_META.get(model_id)
    return meta.get("pricing_cliff_tokens") if meta else None


def peek_effective_pricing(model_id: str, provider: str = "") -> dict | None:
    """零 IO 合并端点与顶层的有效定价、涨价悬崖与上下文窗口（已缓存端点优先，缺失项回退顶层）"""
    if not _uses_model_catalog():
        return None
    model_id = (model_id or "").strip()
    provider = (provider or "").strip()
    if not model_id:
        return None

    meta = MODEL_CATALOG_META.get(model_id)
    ep = ENDPOINT_META_CACHE.get((model_id, provider)) if provider else None
    if not meta and not ep:
        return None

    ep_pricing = ep.get("pricing") if ep else None
    meta_pricing = meta.get("pricing") if meta else None
    from_endpoint = bool(ep_pricing)
    pricing = ep_pricing if from_endpoint else (meta_pricing or {})

    if ep and ep.get("pricing_cliff_tokens") is not None:
        cliff_tokens = ep["pricing_cliff_tokens"]
        cliff_pricing = ep.get("pricing_cliff_pricing")
    elif meta:
        cliff_tokens = meta.get("pricing_cliff_tokens")
        cliff_pricing = meta.get("pricing_cliff_pricing")
    else:
        cliff_tokens = None
        cliff_pricing = None

    context_length = (
        (ep.get("context_length") if ep else None)
        or (meta.get("context_length") if meta else None)
        or MODEL_CONTEXT_LENGTHS.get(model_id)
    )

    return {
        "pricing": dict(pricing),
        "pricing_cliff_tokens": cliff_tokens,
        "pricing_cliff_pricing": dict(cliff_pricing) if cliff_pricing else None,
        "context_length": context_length,
        "from_endpoint": from_endpoint,
    }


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


def load_model_meta(model_id: str) -> dict | None:
    """必要时联网刷新目录后查询模型元数据（阻塞，须放工作线程）；离线或未知模型返回 None"""
    model_id = (model_id or "").strip()
    if not model_id or not _uses_model_catalog():
        return None
    ensure_model_catalog([model_id])
    return peek_model_meta(model_id)


def _build_endpoints_url(model_id: str) -> str | None:
    parts = model_id.split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    return f"{OPENROUTER_MODELS_URL}/{quote(parts[0], safe='')}/{quote(parts[1], safe='')}/endpoints"


def load_endpoint_meta(model_id: str, provider: str) -> dict | None:
    """按需查询并进程级缓存指定 (model_id, provider) 的 OpenRouter 端点定价与悬崖（阻塞，须放工作线程）。

    非 OpenRouter 渠道、provider 为空、未命中 tag 或网络异常均静默返回 None；
    已查询过的 (model_id, provider) 即便未命中或失败也会缓存 None，避免重复发 HTTP 请求。
    """
    if not _uses_model_catalog():
        return None
    model_id = (model_id or "").strip()
    provider = (provider or "").strip()
    if not model_id or not provider:
        return None

    key = (model_id, provider)
    with _endpoints_lock:
        if key in ENDPOINT_META_CACHE:
            return ENDPOINT_META_CACHE[key]

    url = _build_endpoints_url(model_id)
    if url is None:
        with _endpoints_lock:
            ENDPOINT_META_CACHE[key] = None
        return None

    try:
        response = requests.get(url, timeout=ENDPOINT_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        endpoints = data.get("endpoints") if isinstance(data, dict) else None
        if not isinstance(endpoints, list):
            endpoints = []
    except Exception as e:
        print(f"查询 OpenRouter 端点定价失败（{model_id} @ {provider}）：{e}")
        with _endpoints_lock:
            ENDPOINT_META_CACHE[key] = None
        return None

    parsed: dict[tuple[str, str], dict] = {}
    for ep in endpoints:
        if not isinstance(ep, dict):
            continue
        tag = (ep.get("tag") or "").strip()
        if not tag:
            continue
        pricing, cliff_tokens, cliff_pricing = _parse_pricing_and_cliff(ep.get("pricing"))
        parsed[(model_id, tag)] = {
            "provider": tag,
            "context_length": _positive_int(ep.get("context_length")),
            "pricing": pricing,
            "pricing_cliff_tokens": cliff_tokens,
            "pricing_cliff_pricing": cliff_pricing,
        }

    with _endpoints_lock:
        ENDPOINT_META_CACHE.update(parsed)
        ENDPOINT_META_CACHE.setdefault(key, None)
        return ENDPOINT_META_CACHE[key]


def load_effective_pricing(model_id: str, provider: str = "") -> dict | None:
    """按需联网刷新目录与端点后返回合并定价与悬崖视图（阻塞，须放工作线程）；失败静默降级"""
    model_id = (model_id or "").strip()
    provider = (provider or "").strip()
    if not model_id or not _uses_model_catalog():
        return None
    if ensure_model_catalog([model_id]) and provider:
        load_endpoint_meta(model_id, provider)
    return peek_effective_pricing(model_id, provider)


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