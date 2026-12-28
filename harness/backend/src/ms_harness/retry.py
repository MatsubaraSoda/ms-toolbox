"""LLM 请求的瞬态故障分级与退避参数。

只认“重发同一请求可能成功”的故障；鉴权、参数、配置、解析等确定性错误一律不重试。
"""

import asyncio
import random

import requests

# 首次请求之外最多再试几次，及各次之前的退避基数（秒）
MAX_RETRIES = 3
RETRY_DELAYS = (2.0, 5.0, 10.0)
RETRY_JITTER = 0.5
# 429 未给出 Retry-After 时放大退避；给出时的采纳上限（秒）
RATE_LIMIT_FACTOR = 1.5
MAX_RETRY_AFTER = 30.0

# 空回复 / 畸形响应类内容级异常的有界自愈参数与长思考钱包熔断护栏
MAX_MALFORMED_RETRIES = 2
MALFORMED_RETRY_COST_CAP = 0.20
MALFORMED_LONG_COMPLETION_TOKENS = 1024

# 上游确定性安全/策略拦截原生结束码（0 次自动重试）
SAFETY_FINISH_REASONS = frozenset({
    "SAFETY",
    "RECITATION",
    "PROHIBITED_CONTENT",
    "BLOCKLIST",
    "SPII",
    "IMAGE_SAFETY",
})

# 上游畸形输出原生结束码（即使带半截 tool_calls 也须拦截重来）
MALFORMED_NATIVE_FINISH_REASONS = frozenset({
    "MALFORMED_RESPONSE",
    "MALFORMED_FUNCTION_CALL",
    "UNEXPECTED_TOOL_CALL",
})

# 退避等待（可取消）；测试可替换
sleep = asyncio.sleep

TRANSIENT_STATUS = frozenset({408, 429, 500, 502, 503, 504})
# 仅在上游没有给出数字状态码时，按错误类型名与文案识别
_TRANSIENT_HINTS = (
    "overloaded",
    "rate limit",
    "rate_limit",
    "server_error",
    "internal server error",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    "temporarily unavailable",
    "timed out",
    "timeout",
    "connection reset",
    "upstream error",
    "network error",
)


class UpstreamError(Exception):
    """上游以报文形式返回的错误（HTTP 错误体、流内 error、choices[0].error）"""

    def __init__(self, message: str, *, transient: bool, status: int | None = None,
                 retry_after: float | None = None):
        super().__init__(message)
        self.transient = transient
        self.status = status
        self.retry_after = retry_after


class MalformedResponseError(UpstreamError):
    """上游返回 200 响应但正文为空白、无有效输出或原生结束码指示畸形（有界自愈）"""

    def __init__(
        self,
        message: str,
        *,
        finish_reason: str | None = None,
        native_finish_reason: str | None = None,
        cost: float = 0.0,
        completion_tokens: int = 0,
    ):
        super().__init__(message, transient=True)
        self.finish_reason = finish_reason
        self.native_finish_reason = native_finish_reason
        self.cost = cost
        self.completion_tokens = completion_tokens


def _as_status(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def upstream_error(error, default_message: str = "", *, transient_if_unknown: bool = False) -> UpstreamError:
    """把上游的 error 对象归类。HTTP 状态码优先于报文内的 code。

    transient_if_unknown：报文没有任何可识别信息时（生成中途异常）是否按瞬态处理。
    """
    data = error if isinstance(error, dict) else {"message": error} if error else {}
    message = str(data.get("message") or default_message or error)
    status = _as_status(data.get("http_status")) or _as_status(data.get("code"))
    if status is not None:
        transient = status in TRANSIENT_STATUS
    elif data:
        text = " ".join(str(data.get(k) or "") for k in ("code", "type", "message")).lower()
        transient = any(hint in text for hint in _TRANSIENT_HINTS)
    else:
        transient = transient_if_unknown

    try:
        retry_after = float(data.get("retry_after"))
    except (TypeError, ValueError):
        retry_after = None

    if status == 429:
        message = "429 触发上游限流（Rate Limit），自动重试已耗尽，请稍后重试。"
    return UpstreamError(message, transient=transient, status=status, retry_after=retry_after)


def is_transient(error: Exception) -> bool:
    """判断异常是否值得自动重试"""
    if isinstance(error, UpstreamError):
        return error.transient
    if isinstance(error, requests.exceptions.SSLError) and "CERTIFICATE_VERIFY_FAILED" in str(error):
        return False
    return isinstance(error, (
        ConnectionError,  # 内置：连接重置（WinError 10054）、流式提前断开
        TimeoutError,
        requests.exceptions.ConnectionError,
        requests.exceptions.ChunkedEncodingError,
        requests.exceptions.Timeout,
    ))


def retry_delay(attempt: int, error: Exception) -> float:
    """第 attempt 次重试（从 1 起）前应等待的秒数"""
    retry_after = getattr(error, "retry_after", None)
    if retry_after is not None and retry_after > 0:
        return min(retry_after, MAX_RETRY_AFTER)
    delay = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS)) - 1]
    if getattr(error, "status", None) == 429:
        delay *= RATE_LIMIT_FACTOR
    return delay + random.uniform(0, RETRY_JITTER)
