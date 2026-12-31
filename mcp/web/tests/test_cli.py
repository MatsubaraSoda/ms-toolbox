from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from web_mcp import config, server
from web_mcp import cli


def run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


async def mcp_call_text(name: str, arguments: dict) -> str:
    result = await server.mcp.call_tool(name, arguments)
    return "\n".join(getattr(item, "text", "") for item in result.content)


class CliParityTests(unittest.TestCase):
    """CLI 与 MCP 共用同一内核：参数、返回文本和错误文本保持一致。"""

    def setUp(self):
        env = {"PROVIDER": "tavily", "TAVILY_API_KEY": "tvly-cli-test"}
        patcher_env = patch.dict(os.environ, env, clear=True)
        patcher_env.start()
        self.addCleanup(patcher_env.stop)

        # 默认不读真实 .env；专门的 .env 测试单独启用真实 load_environment。
        self.load_patcher = patch.object(cli, "load_environment", return_value=None)
        self.load_patcher.start()
        self.addCleanup(self.load_patcher.stop)

    def test_list_tools_outputs_same_schemas_as_mcp(self):
        code, out, err = run_cli(["--list-tools"])
        self.assertEqual(code, 0)
        self.assertEqual(err, "")

        tools = asyncio.run(server.mcp.list_tools())
        expected = [
            {"name": t.name, "description": t.description, "inputSchema": t.input_schema}
            for t in tools
        ]
        self.assertEqual(json.loads(out), expected)
        self.assertEqual({t["name"] for t in expected}, {"web_search", "web_fetch"})

    def test_web_search_matches_mcp_return_text_exactly(self):
        items = [{"title": "标题", "url": "https://openrouter.ai/docs", "snippet": "摘要"}]
        with patch.object(config.tavily, "search", return_value=items) as mock_search:
            mcp_text = asyncio.run(mcp_call_text("web_search", {"query": "Realtime 文档"}))
            self.assertEqual(mock_search.call_count, 1)

            code, out, err = run_cli(["web_search", "--query", "Realtime 文档"])
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        # 逐字相同（无额外换行或包装）
        self.assertEqual(out, mcp_text)
        self.assertEqual(json.loads(out), items)

    def test_web_fetch_matches_mcp_truncation_behavior(self):
        long_text = "字" * (server.MAX_FETCH_CHARS + 50)
        with patch.object(config.tavily, "fetch", return_value=long_text) as mock_fetch:
            mcp_text = asyncio.run(
                mcp_call_text("web_fetch", {"url": "https://openrouter.ai/docs/realtime"})
            )
            code, out, err = run_cli(
                ["web_fetch", "--url", "https://openrouter.ai/docs/realtime"]
            )
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(out, mcp_text)
        self.assertIn("超出 50000 字符上限", out)
        mock_fetch.assert_called_with("https://openrouter.ai/docs/realtime", "tvly-cli-test")

    def test_missing_or_extra_arguments_rejected_before_upstream(self):
        cases = [
            ["web_search"],  # 缺必填参数
            ["web_search", "--query", "ok", "extra-positional"],  # 多出位置参数
            ["web_search", "--query", "ok", "--unknown", "x"],  # 未知参数
            ["web_fetch", "--query", "wrong-tool-arg"],  # web_fetch 不认 query
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                with (
                    patch.object(config.tavily, "search") as s1,
                    patch.object(config.tavily, "fetch") as f1,
                ):
                    code, out, err = run_cli(argv)
                self.assertNotEqual(code, 0)
                self.assertEqual(out, "")
                self.assertNotEqual(err, "")
                s1.assert_not_called()
                f1.assert_not_called()

    def test_tool_error_goes_to_stderr_with_mcp_error_text_and_exit_1(self):
        with patch.object(
            config.tavily, "search", side_effect=RuntimeError("上游服务繁忙")
        ) as mock_search:
            # MCP 进程内 call_tool 抛出的 ToolError 文本
            from mcp.server.mcpserver.exceptions import ToolError

            with self.assertRaises(ToolError) as ctx:
                asyncio.run(server.mcp.call_tool("web_search", {"query": "x"}))

            code, out, err = run_cli(["web_search", "--query", "x"])

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.strip(), str(ctx.exception))
        self.assertIn("Error executing tool web_search:", err)
        self.assertEqual(mock_search.call_count, 2)

    def test_env_validation_error_does_not_call_upstream(self):
        with patch.dict(os.environ, {"PROVIDER": "tavily", "TAVILY_API_KEY": ""}, clear=True):
            with patch.object(config.tavily, "search") as mock_search:
                code, out, err = run_cli(["web_search", "--query", "hello"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("缺少 TAVILY_API_KEY", err)
        mock_search.assert_not_called()

    def test_real_load_environment_reads_dotenv_like_mcp(self):
        # 恢复真实 load_environment（setUp 里 mock 掉了），用临时 .env 验证加载链路。
        self.load_patcher.stop()
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                env_path = Path(tmp_dir) / ".env"
                env_path.write_text(
                    "PROVIDER=tavily\nTAVILY_API_KEY=tvly-from-dotenv\n", encoding="utf-8"
                )
                with (
                    patch.object(config, "ENV_PATH", env_path),
                    patch.dict(os.environ, {}, clear=True),
                    patch.object(
                        config.tavily,
                        "search",
                        return_value=[],
                    ) as mock_search,
                ):
                    code, out, err = run_cli(["web_search", "--query", "uv"])
                    self.assertEqual(code, 0)
                    self.assertEqual(err, "")
                    self.assertEqual(out, "[]")
                    mock_search.assert_called_once_with("uv", "tvly-from-dotenv")
        finally:
            # 重新挂回 mock，保证后续 addCleanup 状态干净
            self.load_patcher.start()


    def test_tavily_official_error_matches_between_mcp_and_cli(self):
        from mcp.server.mcpserver.exceptions import ToolError

        err_resp = Mock()
        err_resp.status_code = 432
        err_resp.json.return_value = {"detail": {"error": "plan usage limit reached"}}
        err_resp.headers = {}

        with patch.object(config.tavily.requests, "post", return_value=err_resp), \
             patch.object(config.tavily, "_acquire_tavily_slot", return_value=None):
            with self.assertRaises(ToolError) as ctx:
                asyncio.run(server.mcp.call_tool("web_search", {"query": "x"}))
            code, out, err = run_cli(["web_search", "--query", "x"])

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.strip(), str(ctx.exception))
        self.assertIn(config.tavily.SEARCH_ERROR_DESCRIPTIONS[432], err)


if __name__ == "__main__":
    unittest.main()
