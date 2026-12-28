"""基于 Tavily REST API 的外部原生联网工具（web_search / web_fetch）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
import urllib.error
import urllib.request

CONFIG_PATH = Path(__file__).resolve().parent / "config.yaml"
WEB_TIMEOUT = 30.0
MAX_FETCH_CHARS = 50000
TAVILY_SEARCH_URL = "https://api.tavily.com/search"
TAVILY_EXTRACT_URL = "https://api.tavily.com/extract"


def _redact(text: str, secret: str) -> str:
    if not secret:
        return text
    return text.replace(secret, "***")


def _strip_inline_comment(value: str) -> str:
    if not value:
        return ""
    quote = value[0]
    if quote in ("'", '"'):
        end = value.find(quote, 1)
        if end != -1:
            return value[1:end].strip()
        return value[1:].strip()
    comment_idx = value.find("#")
    if comment_idx != -1:
        value = value[:comment_idx]
    return value.strip()


def _load_api_key(config_path: Path | None = None) -> str:
    path = CONFIG_PATH if config_path is None else config_path
    if not path.is_file():
        raise RuntimeError(f"未找到配置文件 {path}，请在 tools/web/config.yaml 中配置 api_key。")
    try:
        text = path.read_text(encoding="utf-8")
    except Exception as exc:
        raise RuntimeError(f"读取 tools/web/config.yaml 失败：{type(exc).__name__}: {exc}") from None

    api_key = ""
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if raw_line[0].isspace():
            continue
        key, sep, rest = stripped.partition(":")
        if sep and key.strip() == "api_key":
            api_key = _strip_inline_comment(rest.strip())
            break

    if not api_key:
        raise RuntimeError("tools/web/config.yaml 未配置有效的 api_key，请在 tools/web/config.yaml 中配置 api_key。")
    return api_key


def _post_tavily_sync(endpoint: str, payload: dict[str, Any], api_key: str) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=WEB_TIMEOUT) as response:
            raw_text = response.read().decode("utf-8", errors="replace")
            data = json.loads(raw_text)
            if not isinstance(data, dict):
                raise RuntimeError("Tavily 响应格式异常：期望 JSON 对象。")
            return data
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            err_body = str(exc.reason)
        snippet = _redact(err_body, api_key)
        raise RuntimeError(f"HTTP {exc.code}: {snippet}") from None
    except Exception as exc:
        msg = _redact(str(exc), api_key)
        raise RuntimeError(f"{type(exc).__name__}: {msg}") from None


async def _post_tavily(endpoint: str, payload: dict[str, Any], api_key: str) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_post_tavily_sync, endpoint, payload, api_key)
    except Exception as exc:
        msg = _redact(str(exc), api_key)
        raise RuntimeError(f"Tavily 请求失败：{type(exc).__name__}: {msg}") from None


async def web_search(query: str) -> str:
    """执行互联网搜索，返回相关网页的标题、链接与摘要（JSON 数组）。

    Args:
        query (str): 搜索关键词。
    """
    api_key = _load_api_key()
    data = await _post_tavily(
        TAVILY_SEARCH_URL,
        {"query": query, "max_results": 5},
        api_key,
    )
    results = data.get("results") or []
    items = [
        {
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "snippet": item.get("content", ""),
        }
        for item in results
        if isinstance(item, dict)
    ]
    return json.dumps(items, ensure_ascii=False)


async def web_fetch(url: str) -> str:
    """抓取指定 URL 网页正文（Markdown 格式，上限 50000 字符）。

    Args:
        url (str): 完整网页链接（http:// 或 https://）。
    """
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise ValueError("url 必须以 http:// 或 https:// 开头。")
    api_key = _load_api_key()
    data = await _post_tavily(
        TAVILY_EXTRACT_URL,
        {"urls": [url], "format": "markdown"},
        api_key,
    )
    results = data.get("results")
    if not results:
        failed = data.get("failed_results") or [{}]
        detail = failed[0].get("error") if isinstance(failed[0], dict) else None
        raise RuntimeError(_redact(str(detail or "未提取到网页正文"), api_key))
    content = results[0].get("raw_content") if isinstance(results[0], dict) else None
    if not content:
        raise RuntimeError("未提取到网页正文（返回内容为空）。")
    if len(content) <= MAX_FETCH_CHARS:
        return content
    return (
        f"{content[:MAX_FETCH_CHARS]}\n\n"
        f"[正文共 {len(content)} 字符，超出 {MAX_FETCH_CHARS} 字符上限，仅展示前 {MAX_FETCH_CHARS} 字符]"
    )


TOOLS = [web_search, web_fetch]
