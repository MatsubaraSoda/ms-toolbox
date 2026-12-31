from __future__ import annotations

import asyncio
import os
import unittest
from unittest.mock import Mock, patch

from mcp.server.mcpserver.exceptions import ToolError

from web_mcp import deepseek, server


class DeepSeekHTTPErrorTests(unittest.TestCase):
    def test_fetch_404_uses_official_description_and_retry_guidance(self):
        response = Mock(status_code=404)
        response.json.return_value = {
            "error": {
                "message": "failed to fetch URL",
                "type": "not_found_error",
                "param": None,
                "code": "not_found_error",
            }
        }
        with patch.object(deepseek.requests, "post", return_value=response):
            with self.assertRaises(deepseek.DeepSeekAPIError) as ctx:
                deepseek.fetch("https://example.com", "sk-secret")

        error = ctx.exception
        self.assertEqual(error.status_code, 404)
        self.assertEqual(error.error_code, "not_found_error")
        self.assertTrue(error.args[0].startswith(deepseek.FETCH_ERROR_DESCRIPTIONS[404]))
        self.assertIn(deepseek.OFFICIAL_RETRY_GUIDANCE, str(error))
        self.assertNotIn("sk-secret", str(error))

    def test_search_http_errors_use_search_table(self):
        for status in (400, 401, 402, 408, 413, 429, 500, 503, 504):
            response = Mock(status_code=status)
            response.json.return_value = {"error": {"code": "error"}}
            with patch.object(deepseek.requests, "post", return_value=response):
                with self.assertRaises(deepseek.DeepSeekAPIError) as ctx:
                    deepseek.search("test", "sk-secret")

            self.assertIn(deepseek.SEARCH_ERROR_DESCRIPTIONS[status], str(ctx.exception))

    def test_unlisted_status_uses_fallback_without_html_body(self):
        response = Mock(status_code=418)
        response.json.return_value = None
        with patch.object(deepseek.requests, "post", return_value=response):
            with self.assertRaises(deepseek.DeepSeekAPIError) as ctx:
                deepseek.fetch("https://example.com", "sk-secret")

        self.assertIn("HTTP 418", str(ctx.exception))
        self.assertIn("未在官方错误码表中列出", str(ctx.exception))

    def test_server_converts_deepseek_error_to_mcp_tool_error(self):
        official_message = deepseek._format_http_error(404, deepseek.FETCH_ERROR_DESCRIPTIONS, {})
        error = deepseek.DeepSeekAPIError(official_message, status_code=404, error_code="not_found_error")
        with (
            patch.dict(
                os.environ,
                {"PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "sk-secret"},
                clear=True,
            ),
            patch.object(deepseek, "fetch", side_effect=error),
        ):
            with self.assertRaises(ToolError) as ctx:
                asyncio.run(server.mcp.call_tool("web_fetch", {"url": "https://example.com"}))

        self.assertTrue(str(ctx.exception).startswith("Error executing tool web_fetch: "))
        self.assertTrue(str(ctx.exception).endswith(official_message))


if __name__ == "__main__":
    unittest.main()
