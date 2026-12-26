import json

import requests

from ms_harness.config import get_harness_config
from ms_harness.tools.fs import READ_MAX_CHARS
from ms_harness.tools.utils import ERROR_PREFIX, ToolError

WEB_TIMEOUT = 30
PROVIDERS = ("tavily",)


def _raise_for_status(response):
    if not response.ok:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:500]}")


def _call_provider(tool_name: str, action):
    """读取联网配置并执行请求，配置缺失与请求异常统一转为 ToolError"""
    try:
        cfg = get_harness_config()
        provider, api_key = cfg.get("web_provider"), cfg.get("web_api_key")
        if provider not in PROVIDERS:
            return ToolError(
                f"{ERROR_PREFIX}config.yaml 中的 web_provider={provider!r} 不受支持（当前仅支持 'tavily'），联网工具不可用。"
            )
        if not api_key:
            return ToolError(f"{ERROR_PREFIX}config.yaml 未配置 web_api_key，联网工具不可用。")
        return action(provider, api_key)
    except Exception as e:
        return ToolError(f"{ERROR_PREFIX}{tool_name} 请求失败：{type(e).__name__}: {e}")


def search(provider: str, api_key: str, query: str) -> list[dict]:
    """返回格式契约: [{"title": str, "url": str, "snippet": str}, ...]"""
    if provider == "tavily":
        response = requests.post(
            "https://api.tavily.com/search",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"query": query, "max_results": 5},
            timeout=WEB_TIMEOUT,
        )
        _raise_for_status(response)
        data = response.json()
        return [
            {
                "title": item["title"],
                "url": item["url"],
                "snippet": item["content"],
            }
            for item in data["results"]
        ]


def fetch(provider: str, api_key: str, url: str) -> str:
    """返回格式契约: Markdown 格式的网页正文"""
    if provider == "tavily":
        response = requests.post(
            "https://api.tavily.com/extract",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"urls": [url], "format": "markdown"},
            timeout=WEB_TIMEOUT,
        )
        _raise_for_status(response)
        data = response.json()
        results = data.get("results")
        if not results:
            failed = data.get("failed_results") or [{}]
            return ToolError(f"{ERROR_PREFIX}{failed[0].get('error') or '未提取到网页正文'}")
        content = results[0].get("raw_content")
        if not content:
            return ToolError(f"{ERROR_PREFIX}未提取到网页正文（返回内容为空）。")
        if len(content) <= READ_MAX_CHARS:
            return content
        return (
            f"{content[:READ_MAX_CHARS]}\n\n"
            f"[正文共 {len(content)} 字符，超出 {READ_MAX_CHARS} 字符上限，仅展示前 {READ_MAX_CHARS} 字符]"
        )


def web_search(query: str) -> str:
    """执行互联网搜索，返回相关网页的标题、链接与摘要（JSON 数组）。

    Args:
        query (str): 搜索关键词。
    """
    return _call_provider(
        "web_search",
        lambda provider, api_key: json.dumps(search(provider, api_key, query), ensure_ascii=False),
    )


def web_fetch(url: str) -> str:
    """抓取指定 URL 网页正文（Markdown 格式，上限 50000 字符）。

    Args:
        url (str): 完整网页链接（http:// 或 https://）。
    """
    return _call_provider("web_fetch", lambda provider, api_key: fetch(provider, api_key, url))