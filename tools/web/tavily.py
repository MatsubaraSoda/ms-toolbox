"""Tavily 客户端：封装 Tavily Search / Extract 接口。"""

import requests

SEARCH_URL = "https://api.tavily.com/search"
EXTRACT_URL = "https://api.tavily.com/extract"
TIMEOUT = 30


def search(query: str, api_key: str) -> list[dict[str, str]]:
    resp = requests.post(
        SEARCH_URL,
        json={"query": query, "max_results": 5},
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    results = resp.json().get("results") or []
    return [
        {
            "title": item.get("title") or "",
            "url": item.get("url") or "",
            "snippet": item.get("content") or "",
        }
        for item in results
        if isinstance(item, dict)
    ]


def fetch(url: str, api_key: str) -> str:
    resp = requests.post(
        EXTRACT_URL,
        json={"urls": [url], "format": "markdown"},
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    results = data.get("results") or []
    content = results[0].get("raw_content") if results and isinstance(results[0], dict) else None
    if not content:
        failed = data.get("failed_results") or []
        detail = failed[0].get("error") if failed and isinstance(failed[0], dict) else None
        raise RuntimeError(str(detail or "未提取到网页正文。"))
    return str(content)
