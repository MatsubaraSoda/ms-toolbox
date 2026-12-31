"""标准 MCP stdio 服务入口。"""

from __future__ import annotations

import json
import logging
import sys
from typing import NoReturn

import requests
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .config import ConfigError, get_client, load_environment
from .deepseek import DeepSeekAPIError
from .tavily import TavilyAPIError

logger = logging.getLogger(__name__)

MAX_FETCH_CHARS = 50_000

# 使用官方 MCP Python SDK 的 MCPServer，不自定义 JSON-RPC 协议层。
mcp = MCPServer("web")


def _friendly_upstream_error(action: str, exc: Exception) -> ToolError:
    """保留服务端诊断日志，同时向模型返回不含堆栈的温和错误。"""
    logger.error("%s失败：%s: %s", action, type(exc).__name__, exc)
    detail = str(exc).strip()
    suffix = f"（{detail[:300]}）" if detail else ""
    # 自定义兜底文案（非 DeepSeek 官方原文）：用于网络异常、空正文等非 HTTP 状态码错误。
    return ToolError(f"{action}暂时失败{suffix}。请稍后重试，或检查网络与上游服务状态。")


def _raise_config_tool_error(exc: ConfigError) -> NoReturn:
    # 此处文本来自 config.py 中标注为「自定义文案」的配置提示，原样放入 ToolError。
    raise ToolError(str(exc)) from exc


def _raise_deepseek_tool_error(exc: DeepSeekAPIError) -> NoReturn:
    logger.warning(
        "DeepSeek HTTP error: status=%s code=%s",
        exc.status_code,
        exc.error_code,
    )
    # 此处文本来自 deepseek.py 的官方文案（或明确标注的未知状态码兜底文案）。
    raise ToolError(str(exc)) from exc


def _raise_tavily_tool_error(exc: TavilyAPIError) -> NoReturn:
    logger.warning("Tavily HTTP/quota error: status=%s", exc.status_code)
    # 与 DeepSeek 一致：透传 tavily.py 的官方错误文案（或明确标注的自定义汇总文案），
    # 不套“暂时失败”外壳，避免额度耗尽/鉴权失败被误读为可立即重试。
    raise ToolError(str(exc)) from exc


@mcp.tool()
def web_search(query: str) -> str:
    """搜索互联网，返回相关网页的标题、链接与短摘要（JSON 数组，默认 5 条）。

    Args:
        query: 搜索关键词。
    """
    if not isinstance(query, str) or not query.strip():
        # 自定义文案：本地入参校验提示。
        raise ToolError("搜索关键词不能为空，请提供 query 后重试。")

    try:
        client, api_key = get_client()
    except ConfigError as exc:
        _raise_config_tool_error(exc)

    try:
        items = client.search(query, api_key)
    except DeepSeekAPIError as exc:
        _raise_deepseek_tool_error(exc)
    except TavilyAPIError as exc:
        _raise_tavily_tool_error(exc)
    except (requests.RequestException, RuntimeError, ValueError) as exc:
        raise _friendly_upstream_error("网页搜索", exc) from exc
    return json.dumps(items, ensure_ascii=False)


@mcp.tool()
def web_fetch(url: str) -> str:
    """抓取指定网页正文（Markdown 格式，上限 50000 字符）。

    Args:
        url: 完整网页链接（http:// 或 https://）。
    """
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        # 自定义文案：本地 URL 校验提示。
        raise ToolError("网页地址格式不正确：url 必须以 http:// 或 https:// 开头。")

    try:
        client, api_key = get_client()
    except ConfigError as exc:
        _raise_config_tool_error(exc)

    try:
        content = client.fetch(url, api_key)
    except DeepSeekAPIError as exc:
        _raise_deepseek_tool_error(exc)
    except TavilyAPIError as exc:
        _raise_tavily_tool_error(exc)
    except (requests.RequestException, RuntimeError, ValueError) as exc:
        raise _friendly_upstream_error("网页抓取", exc) from exc

    if len(content) <= MAX_FETCH_CHARS:
        return content
    return (
        f"{content[:MAX_FETCH_CHARS]}\n\n"
        f"[正文共 {len(content)} 字符，超出 {MAX_FETCH_CHARS} 字符上限，"
        f"仅展示前 {MAX_FETCH_CHARS} 字符]"
    )


# 文案归属补充说明（对照 MCP Python SDK 2.4.1）：
# 1. 工具内部主动抛出的 ToolError：核心文本来自 config.py / deepseek.py / tavily.py / server.py；
#    MCP SDK 会在外层自动加上前缀 `Error executing tool <工具名>: `，再封装为 isError=true。
# 2. MCP SDK 自身还会为「未知工具名、入参 Schema 校验失败」生成标准错误文本，并在 stderr 记录日志。
# 3. 未预期的代码崩溃由 MCP SDK 统一替换为通用错误提示，原始堆栈只记录在服务端日志中。

def main() -> None:
    """加载启动配置并以 stdio 传输运行 MCP 服务（日志只写 stderr）。"""
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    load_environment()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
