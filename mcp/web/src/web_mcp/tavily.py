"""Tavily 客户端：封装 Tavily Search / Extract 接口（支持单变量多 Key 与 1 QPS 窗口）。"""

from __future__ import annotations

import logging
import random
import threading
import time
from typing import Any, Callable

import requests

logger = logging.getLogger(__name__)

SEARCH_URL = "https://api.tavily.com/search"
EXTRACT_URL = "https://api.tavily.com/extract"
TIMEOUT = 30

# 用户确认的窗口时长：1 秒（同一进程内所有发往 Tavily 的请求共用一个发车间隔 >= 1s 的闸门）。
RATE_LIMIT_INTERVAL_SECONDS = 1.0

# 用户确认的“余额/额度”类错误：仅这两种状态码触发本轮换 Key；429 是频率问题，不触发。
QUOTA_ERROR_STATUS_CODES = frozenset({432, 433})

# ============================ 文案来源：Tavily 官方原文 ============================
# 来源 URL（本会话已通过本项目 web-cli web_fetch 实际抓取并核对）：
# - https://docs.tavily.com/api-reference/endpoint/search.md（OpenAPI responses 表）
# - https://docs.tavily.com/api-reference/endpoint/extract.md（OpenAPI responses 表）
# 官方文档为英文，以下描述与表内英文逐字一致，不自行改写。
SEARCH_ERROR_DESCRIPTIONS: dict[int, str] = {
    400: "Bad Request - Your request is invalid.",
    401: "Unauthorized - Your API key is wrong or missing.",
    422: "Request validation failed. The detail array identifies invalid fields.",
    429: "Too Many Requests. Error messages and retry delays can vary by rate-limit rule.",
    432: "Key limit or Plan Limit exceeded",
    433: "PayGo limit exceeded",
    434: "Flex tier capacity exceeded",
    500: "Internal Server Error - We had a problem with our server.",
}

EXTRACT_ERROR_DESCRIPTIONS: dict[int, str] = {
    400: (
        "Bad Request. More than 20 URLs, an empty URL list, or no URLs passing "
        "validation are rejected. When all URLs fail validation, detail.failed_results "
        "describes the individual failures."
    ),
    401: "Unauthorized - Your API key is wrong or missing.",
    429: "Too Many Requests. Error messages and retry delays can vary by rate-limit rule.",
    432: "Key limit or Plan Limit exceeded",
    433: "PayGo limit exceeded",
    500: "Internal Server Error - We had a problem with our server.",
}

# 汇总官方两表中出现过的状态码说明，用于兜底提取侧未单独列出的官方状态码（如 422/434）。
_ALL_OFFICIAL_DESCRIPTIONS: dict[int, str] = {**EXTRACT_ERROR_DESCRIPTIONS, **SEARCH_ERROR_DESCRIPTIONS}

# 官方 OpenAPI 中不带尖括号占位的具体 error 示例原文（仅在运行期上游未给 detail.error 时标注为“官方示例”展示）。
# 注意：432 官方示例是 <432 Custom Forbidden Error (e.g ...)> 模板，官方明确其文字可变，因此不把模板当固定文案硬编码。
OFFICIAL_ERROR_EXAMPLES: dict[int, str] = {
    401: "Unauthorized: missing or invalid API key.",
    429: "Your request has been blocked due to excessive requests. Please reduce the rate of requests.",
    433: "This request exceeds the pay-as-you-go limit. You can increase your limit on the Tavily dashboard.",
    434: (
        "Live content fetching is temporarily unavailable on your plan due to high "
        "demand. Retry shortly, or omit max_age_hours/fetch_timeout to be served from cache."
    ),
    500: "Internal Server Error",
}

# 官方 Retry-After 响应头说明（OpenAPI components.headers.RetryAfter.description 原文）。
OFFICIAL_RETRY_AFTER_DESCRIPTION = (
    "When present, the number of seconds to wait before retrying. "
    "Read the returned value; the delay can vary."
)

# 官方 Rate Limits 指南《Handling Rate Limit Responses》原文句子。
# 来源：https://docs.tavily.com/guides/rate-limits.md
OFFICIAL_429_RETRY_GUIDANCE = (
    "If the response includes Retry-After, wait the indicated number of seconds before retrying."
)

# ============================ 文案来源：项目自定义文案 ============================
# 所有 Tavily Key 均额度失败时的汇总说明属于客户端本地池概念，官方没有对应单句文案，故明确标注为自定义。

_RATE_LIMIT_LOCK = threading.Lock()
_last_request_monotonic: float | None = None


class TavilyAPIError(RuntimeError):
    """Tavily 非 2xx HTTP 响应；继承 RuntimeError 以兼容现有 server.py 错误捕获。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


def parse_api_keys(raw_keys: str) -> list[str]:
    """按英文半角逗号解析多个 Key，去空白、忽略空项、按顺序去重。

    明确只按半角 `,` 分隔，不按中文全角 `，` 分隔。
    """
    parts = [part.strip() for part in (raw_keys or "").split(",") if part.strip()]
    return list(dict.fromkeys(parts))


def _acquire_tavily_slot() -> None:
    """1 秒时间窗口闸门：同一进程所有 Tavily HTTP 请求按发车间隔 >= 1 秒逐个放行。

    持有锁等待可避免并发线程同时醒来越过窗口；放行后即释放锁，不阻塞其他请求在窗口外排队。
    """
    global _last_request_monotonic
    with _RATE_LIMIT_LOCK:
        now = time.monotonic()
        if _last_request_monotonic is not None:
            wait_seconds = RATE_LIMIT_INTERVAL_SECONDS - (now - _last_request_monotonic)
            if wait_seconds > 0:
                time.sleep(wait_seconds)
        _last_request_monotonic = time.monotonic()


def _extract_upstream_error(payload: Any) -> str:
    """从 Tavily 错误响应 JSON 中提取上游 error 原文（兼容 detail.error / detail / error）。"""
    if not isinstance(payload, dict):
        return ""
    detail = payload.get("detail")
    candidate: Any = None
    if isinstance(detail, dict):
        candidate = detail.get("error")
    elif isinstance(detail, str):
        candidate = detail
    elif isinstance(detail, list) and detail:
        candidate = detail  # 422 字段校验数组
    else:
        candidate = payload.get("error")

    if isinstance(candidate, str):
        return candidate.strip()[:300]
    if isinstance(candidate, (list, dict)):
        return str(candidate)[:200]
    return ""


def _format_http_error_message(
    status_code: int,
    upstream_detail: str,
    retry_after: str | None,
    descriptions: dict[int, str],
) -> str:
    """优先使用官方状态码说明原文，再附上运行期上游原文或明确标注的官方示例。"""
    description = descriptions.get(status_code) or _ALL_OFFICIAL_DESCRIPTIONS.get(status_code)
    lines: list[str] = []
    if description:
        lines.append(f"{description}（HTTP {status_code}）")
    else:
        # 项目自定义：未在官方表中列出的 HTTP 状态码兜底
        lines.append(f"请求失败（HTTP {status_code}），该状态码未在 Tavily 官方错误码表中列出。")

    if upstream_detail:
        lines.append(f"上游返回：{upstream_detail}")
    elif status_code in OFFICIAL_ERROR_EXAMPLES:
        # 官方示例仅作参考展示，明确标注“官方文档示例”以免误认为本次实时返回原文
        lines.append(f"官方文档示例：{OFFICIAL_ERROR_EXAMPLES[status_code]}")

    if status_code == 429:
        if retry_after:
            lines.append(f"Retry-After: {retry_after}")
        lines.append(OFFICIAL_RETRY_AFTER_DESCRIPTION)
        lines.append(OFFICIAL_429_RETRY_GUIDANCE)

    return "\n\n".join(lines)


def _post(
    url: str,
    body: dict[str, Any],
    api_key: str,
    descriptions: dict[int, str] | None = None,
) -> dict[str, Any]:
    # 每一次发往 Tavily 的 HTTP 请求（含换 Key 重试）都必须经过同一个 1 秒窗口闸门。
    _acquire_tavily_slot()
    resp = requests.post(
        url,
        json=body,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=TIMEOUT,
    )
    if not 200 <= resp.status_code < 300:
        payload: Any = None
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        headers = getattr(resp, "headers", None) or {}
        retry_after = headers.get("Retry-After")
        if descriptions is None:
            descriptions = SEARCH_ERROR_DESCRIPTIONS if url == SEARCH_URL else EXTRACT_ERROR_DESCRIPTIONS
        message = _format_http_error_message(
            resp.status_code, _extract_upstream_error(payload), retry_after, descriptions
        )
        raise TavilyAPIError(
            message, status_code=resp.status_code, retry_after=retry_after
        )
    return resp.json()


def _run_with_random_key_pool(raw_keys: str, action: Callable[[str], Any]) -> Any:
    """本次调用内随机抽 Key；遇到 432/433 跳过该 Key 并随机重试剩余 Key。

    - 不维护跨请求内存黑名单、不落盘：只在本次函数调用内部维护 remaining 池，结束即丢弃。
    - 非 432/433 错误（如 429 限流、401 鉴权、400/422 参数错、网络异常）原样抛出，不换 Key。
    """
    keys = parse_api_keys(raw_keys)
    if not keys:
        raise ValueError(
            "TAVILY_API_KEY 未解析到有效 Key（多个 Key 请用英文半角逗号分隔）。"
        )

    remaining = list(keys)
    last_quota_error: TavilyAPIError | None = None

    while remaining:
        key = random.choice(remaining)
        key_index = keys.index(key) + 1  # 仅用于日志序号，绝不打印 Key 内容
        try:
            return action(key)
        except TavilyAPIError as exc:
            if exc.status_code not in QUOTA_ERROR_STATUS_CODES:
                raise
            last_quota_error = exc
            remaining.remove(key)
            logger.warning(
                "Tavily Key #%d 额度限制（HTTP %s），本次调用内跳过该 Key，剩余候选 %d 个。",
                key_index,
                exc.status_code,
                len(remaining),
            )

    # 全部 Key 都因额度错误失败：不循环、不切换服务商（首行自定义汇总 + 后附最后一次官方错误说明）。
    last_status = last_quota_error.status_code if last_quota_error else None
    summary = (
        f"本次调用已尝试全部 {len(keys)} 个 Tavily API Key，当前额度均不可用，未切换到其他服务商。"
    )
    message = f"{summary}\n\n{last_quota_error}" if last_quota_error else summary
    raise TavilyAPIError(message, status_code=last_status)


def _search_once(query: str, api_key: str) -> list[dict[str, str]]:
    data = _post(SEARCH_URL, {"query": query, "max_results": 5}, api_key, SEARCH_ERROR_DESCRIPTIONS)
    results = data.get("results") or []
    return [
        {
            "title": item.get("title") or "",
            "url": item.get("url") or "",
            "snippet": item.get("content") or "",
        }
        for item in results
        if isinstance(item, dict)
    ]


def _fetch_once(url: str, api_key: str) -> str:
    data = _post(EXTRACT_URL, {"urls": [url], "format": "markdown"}, api_key, EXTRACT_ERROR_DESCRIPTIONS)
    results = data.get("results") or []
    content = results[0].get("raw_content") if results and isinstance(results[0], dict) else None
    if not content:
        failed = data.get("failed_results") or []
        detail = failed[0].get("error") if failed and isinstance(failed[0], dict) else None
        raise RuntimeError(str(detail or "未提取到网页正文。"))
    return str(content)


def search(query: str, api_key: str) -> list[dict[str, str]]:
    """Tavily Search：api_key 支持单个 Key 或半角逗号分隔的多个 Key。"""
    return _run_with_random_key_pool(api_key, lambda k: _search_once(query, k))


def fetch(url: str, api_key: str) -> str:
    """Tavily Extract：api_key 支持单个 Key 或半角逗号分隔的多个 Key。"""
    return _run_with_random_key_pool(api_key, lambda k: _fetch_once(url, k))
