"""DeepSeek 客户端：封装 DeepSeek 网页搜索 / 网页抓取接口及官方 HTTP 错误文案。"""

from __future__ import annotations

from typing import Any

import requests

SEARCH_URL = "https://api.deepseek.com/v1/tools/search"
FETCH_URL = "https://api.deepseek.com/v1/tools/fetch"
TIMEOUT = 30

# DeepSeek 官方文案：摘自官方在线指南「错误」表格「说明」列原文
# 来源：https://api-docs.deepseek.com/zh-cn/guides/fetch.md
FETCH_ERROR_DESCRIPTIONS: dict[int, str] = {
    400: "请求头或请求体不合法，包括 JSON 格式错误或字段值无效。",
    401: "API Key 缺失或无效。",
    402: "账号余额不足。",
    403: "Fetch 请求被安全策略拒绝。",
    404: "Fetch 未能获取可用的网页内容，例如 URL 不可用、被站点策略拦截、目标站点返回错误、内容类型不受支持或页面没有可提取的 Markdown 正文。",
    408: "读取请求体超时。",
    413: "请求体超过大小限制。",
    429: "超过 Fetch 的 QPS 限制。",
    500: "服务器内部错误。",
    504: "下游请求超时。",
}

# DeepSeek 官方文案：摘自官方在线指南「错误」表格「说明」列原文
# 来源：https://api-docs.deepseek.com/zh-cn/guides/search.md
SEARCH_ERROR_DESCRIPTIONS: dict[int, str] = {
    400: "请求头或请求体不合法，包括 JSON 格式错误或字段值无效。图片搜索中，查询图片可能无法获取、无效或格式不受支持。",
    401: "API Key 缺失或无效。",
    402: "账号余额不足。",
    408: "读取请求体超时。",
    413: "请求体超过大小限制。",
    429: "超过 Search 的 QPS 限制。",
    500: "服务器内部错误。",
    503: "图片预处理服务繁忙，请稍后重试。",
    504: "下游请求超时。",
}

# DeepSeek 官方文案：Fetch / Search 指南「错误」表格下方的重试说明，完整保留原文。
OFFICIAL_RETRY_GUIDANCE = (
    "遇到 HTTP 408、429 或 5xx 错误时，请等待后重试。"
    "遇到 HTTP 402 时，请先充值再重试。"
    "对于其它 4xx 错误，如不修改请求，请勿重试。"
)


class DeepSeekAPIError(RuntimeError):
    """DeepSeek 返回非 2xx HTTP 状态；message 可直接作为 MCP ToolError 文本。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


def _format_http_error(
    status_code: int,
    descriptions: dict[int, str],
    payload: Any,
) -> str:
    """优先拼接官方说明与官方重试指引；未列出的状态码使用自定义兜底文案。"""
    if status_code in descriptions:
        # 官方文案组合：表格「说明」+「重试说明」原文，仅外加中性的 HTTP 状态码标注。
        return f"{descriptions[status_code]}（HTTP {status_code}）\n\n{OFFICIAL_RETRY_GUIDANCE}"

    # 自定义兜底文案（非 DeepSeek 官方原文）：用于官方表格未列出的 HTTP 状态码。
    # 不直接透传可能包含 HTML 或超长内容的响应体。
    detail = ""
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        raw_message = payload["error"].get("message")
        if isinstance(raw_message, str) and raw_message.strip():
            detail = f"上游返回信息：{raw_message.strip()[:200]}。"
    return f"请求失败（HTTP {status_code}），该状态码未在官方错误码表中列出。{detail}"


def _post(url: str, body: dict[str, Any], api_key: str, descriptions: dict[int, str]) -> dict[str, Any]:
    response = requests.post(
        url,
        json=body,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=TIMEOUT,
    )
    if not 200 <= response.status_code < 300:
        payload: Any = None
        try:
            payload = response.json()
        except ValueError:
            pass

        error_code = None
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            raw_code = payload["error"].get("code")
            if isinstance(raw_code, str):
                error_code = raw_code

        raise DeepSeekAPIError(
            _format_http_error(response.status_code, descriptions, payload),
            status_code=response.status_code,
            error_code=error_code,
        )
    return response.json()


def search(query: str, api_key: str) -> list[dict[str, str]]:
    data = _post(
        SEARCH_URL,
        {"query": query, "count": 5, "type": "text", "need_content": False},
        api_key,
        SEARCH_ERROR_DESCRIPTIONS,
    )
    results = data.get("results") or []
    return [
        {
            "title": item.get("title") or "",
            "url": item.get("url") or "",
            "snippet": item.get("snippet") or "",
        }
        for item in results
        if isinstance(item, dict)
    ]


def fetch(url: str, api_key: str) -> str:
    data = _post(FETCH_URL, {"url": url}, api_key, FETCH_ERROR_DESCRIPTIONS)
    content = data.get("content")
    if not content:
        # 自定义文案（非 HTTP 状态码场景）：HTTP 200 但业务正文字段为空。
        raise RuntimeError("未提取到网页正文（返回内容为空）。")
    return str(content)
