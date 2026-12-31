"""DeepSeek 客户端：封装 DeepSeek 网页搜索 / 网页抓取接口。"""

import requests

SEARCH_URL = "https://api.deepseek.com/v1/tools/search"
FETCH_URL = "https://api.deepseek.com/v1/tools/fetch"
TIMEOUT = 30


def search(query: str, api_key: str) -> list[dict[str, str]]:
    resp = requests.post(
        SEARCH_URL,
        json={"query": query, "count": 5, "type": "text", "need_content": False},
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    results = resp.json().get("results") or []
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
    resp = requests.post(
        FETCH_URL,
        json={"url": url},
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    content = resp.json().get("content")
    if not content:
        raise RuntimeError("未提取到网页正文（返回内容为空）。")
    return str(content)
