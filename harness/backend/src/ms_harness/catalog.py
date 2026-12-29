"""OpenRouter 模型目录与端点定价/涨价悬崖元数据缓存（进程级，零循环依赖）。"""

from decimal import Decimal, InvalidOperation
import re
import threading
from urllib.parse import quote

import requests

from ms_harness.config import get_harness_config

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
OPENROUTER_PROVIDERS_URL = "https://openrouter.ai/api/v1/providers"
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
PROVIDER_SLUGS: dict[str, str] = {}  # OpenRouter 品牌展示名 -> API slug 代码参数（如 "Moonshot AI" -> "moonshotai"）
_providers_fetched = False
_models_lock = threading.Lock()
_endpoints_lock = threading.Lock()
_providers_lock = threading.Lock()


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


def _lookup_provider_slug(raw_name: str) -> str | None:
    if raw_name in PROVIDER_SLUGS:
        return PROVIDER_SLUGS[raw_name]
    lowered = raw_name.lower()
    for name, slug in PROVIDER_SLUGS.items():
        if name.lower() == lowered or slug.lower() == lowered:
            return slug
    return None


def resolve_provider_slug(provider_name: str) -> str:
    """将 OpenRouter 响应中的供应商展示名映射为 API 代码参数 slug（如 "Moonshot AI" -> "moonshotai"）。

    仅在 OpenRouter 渠道下按需请求一次公开 /api/v1/providers 并进程级缓存；网络失败或未命中时静默返回原值。
    """
    global _providers_fetched
    raw = (provider_name or "").strip()
    if not raw or not _uses_model_catalog():
        return raw

    cached = _lookup_provider_slug(raw)
    if cached is not None:
        return cached
    if _providers_fetched:
        return raw

    with _providers_lock:
        cached = _lookup_provider_slug(raw)
        if cached is not None:
            return cached
        if _providers_fetched:
            return raw

        try:
            response = requests.get(OPENROUTER_PROVIDERS_URL, timeout=ENDPOINT_TIMEOUT)
            response.raise_for_status()
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, list):
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    name = (item.get("name") or "").strip()
                    slug = (item.get("slug") or "").strip()
                    if name and slug:
                        PROVIDER_SLUGS[name] = slug
        except Exception as e:
            print(f"查询 OpenRouter Provider 列表失败：{e}")
        finally:
            _providers_fetched = True

    return _lookup_provider_slug(raw) or raw


def get_model_modalities(model_id: str) -> set[str]:
    """查询指定模型支持的输入模态集合；OpenRouter 渠道下若刷新缓存后仍未命中则报错"""
    model_id = (model_id or "").strip()
    if not model_id:
        raise ValueError("模型名称（model）不能为空。")

    # 先读取配置，确保 config.yaml 损坏时立即抛出异常
    get_harness_config()
    if not _uses_model_catalog():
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
                f"OpenRouter 模型目录中未找到 '{model_id}'，请检查配置中的模型 ID 是否有效。"
            )
        return MODEL_MODALITIES[model_id]
