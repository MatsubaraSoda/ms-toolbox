"""外部原生联网工具（web_search / web_fetch）。"""

from __future__ import annotations

import json
from pathlib import Path

from ruamel.yaml import YAML

from . import deepseek, tavily

CONFIG_PATH = Path(__file__).resolve().parent / "config.yaml"
MAX_FETCH_CHARS = 50000
_CLIENTS = {
    "tavily": tavily,
    "deepseek": deepseek,
}


def _get_client():
    if not CONFIG_PATH.is_file():
        raise RuntimeError(f"未找到配置文件 {CONFIG_PATH}。")
    cfg = YAML(typ="safe").load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    provider = str(cfg.get("provider") or "").strip()
    if provider not in _CLIENTS:
        raise RuntimeError(
            f"未配置有效的 provider（当前为 {provider!r}），"
            "请在 config.yaml 中将 provider 设为 tavily 或 deepseek。"
        )
    key_field = f"{provider}_api_key"
    api_key = str(cfg.get(key_field) or "").strip()
    if not api_key:
        raise RuntimeError(f"未配置 {key_field}，请在 config.yaml 中填入对应的 API Key。")
    return _CLIENTS[provider], api_key


def web_search(query: str) -> str:
    """搜索互联网，返回相关网页的标题、链接与短摘要（JSON 数组，默认 5 条）。

    Args:
        query (str): 搜索关键词。
    """
    client, api_key = _get_client()
    items = client.search(query, api_key)
    return json.dumps(items, ensure_ascii=False)


def web_fetch(url: str) -> str:
    """抓取指定网页正文（Markdown 格式，上限 50000 字符）。

    Args:
        url (str): 完整网页链接（http:// 或 https://）。
    """
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise ValueError("url 必须以 http:// 或 https:// 开头。")
    client, api_key = _get_client()
    content = client.fetch(url, api_key)
    if len(content) <= MAX_FETCH_CHARS:
        return content
    return (
        f"{content[:MAX_FETCH_CHARS]}\n\n"
        f"[正文共 {len(content)} 字符，超出 {MAX_FETCH_CHARS} 字符上限，仅展示前 {MAX_FETCH_CHARS} 字符]"
    )


TOOLS = [web_search, web_fetch]
