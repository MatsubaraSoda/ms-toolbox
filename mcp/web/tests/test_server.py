from __future__ import annotations

import asyncio
import json
import os
import unittest
from unittest.mock import patch

from mcp.server.mcpserver.exceptions import ToolError

from web_mcp import config, server


def call_tool_text(name: str, arguments: dict) -> str:
    result = asyncio.run(server.mcp.call_tool(name, arguments))
    return "\n".join(getattr(item, "text", "") for item in result.content)


def tool_error_message(name: str, arguments: dict) -> str:
    with ToolErrorCapture() as caught:
        asyncio.run(server.mcp.call_tool(name, arguments))
    return str(caught.error)


class ToolErrorCapture:
    def __enter__(self):
        self.error: ToolError | None = None
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            raise AssertionError("预期抛出 ToolError，但调用正常返回")
        if not issubclass(exc_type, ToolError):
            return False
        self.error = exc
        return True


class WebMCPServerTests(unittest.TestCase):
    def test_missing_provider_returns_tool_error_without_fallback(self):
        with (
            patch.dict(os.environ, {"TAVILY_API_KEY": "tvly-test"}, clear=True),
            patch.object(config.tavily, "search") as tavily_search,
            patch.object(config.deepseek, "search") as deepseek_search,
        ):
            text = tool_error_message("web_search", {"query": "uv"})

        self.assertIn("缺少 PROVIDER", text)
        tavily_search.assert_not_called()
        deepseek_search.assert_not_called()

    def test_invalid_provider_does_not_fall_back(self):
        with (
            patch.dict(
                os.environ,
                {"PROVIDER": "unknown", "TAVILY_API_KEY": "tvly-test"},
                clear=True,
            ),
            patch.object(config.tavily, "search") as tavily_search,
        ):
            text = tool_error_message("web_search", {"query": "uv"})

        self.assertIn("不受支持", text)
        tavily_search.assert_not_called()

    def test_missing_selected_key_does_not_use_other_provider(self):
        with (
            patch.dict(
                os.environ,
                {"PROVIDER": "deepseek", "TAVILY_API_KEY": "tvly-test"},
                clear=True,
            ),
            patch.object(config.tavily, "search") as tavily_search,
            patch.object(config.deepseek, "search") as deepseek_search,
        ):
            text = tool_error_message("web_search", {"query": "uv"})

        self.assertIn("DEEPSEEK_API_KEY", text)
        tavily_search.assert_not_called()
        deepseek_search.assert_not_called()

    def test_search_success_contract_and_hidden_provider(self):
        items = [{"title": "Title", "url": "https://example.com", "snippet": "摘要"}]
        with (
            patch.dict(
                os.environ,
                {"PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "sk-test"},
                clear=True,
            ),
            patch.object(config.deepseek, "search", return_value=items) as search,
        ):
            text = call_tool_text("web_search", {"query": "uv 教程"})

        self.assertEqual(json.loads(text), items)
        search.assert_called_once_with("uv 教程", "sk-test")
        self.assertNotIn("deepseek", text.lower())

    def test_fetch_truncation_and_url_validation(self):
        content = "x" * (server.MAX_FETCH_CHARS + 10)
        with (
            patch.dict(
                os.environ,
                {"PROVIDER": "tavily", "TAVILY_API_KEY": "tvly-test"},
                clear=True,
            ),
            patch.object(config.tavily, "fetch", return_value=content),
        ):
            text = call_tool_text("web_fetch", {"url": "https://example.com"})

        self.assertTrue(text.startswith("x" * server.MAX_FETCH_CHARS))
        self.assertIn("超出 50000 字符上限", text)

        text = tool_error_message("web_fetch", {"url": "ftp://example.com"})
        self.assertIn("http:// 或 https://", text)

    def test_upstream_failure_is_reported_as_tool_error(self):
        with (
            patch.dict(
                os.environ,
                {"PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "sk-test"},
                clear=True,
            ),
            patch.object(config.deepseek, "search", side_effect=RuntimeError("上游服务繁忙")),
        ):
            text = tool_error_message("web_search", {"query": "uv"})

        self.assertIn("网页搜索暂时失败", text)
        self.assertIn("上游服务繁忙", text)


if __name__ == "__main__":
    unittest.main()
