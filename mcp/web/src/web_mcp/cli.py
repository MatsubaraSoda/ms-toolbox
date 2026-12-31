"""Web MCP 的本地命令行（CLI）入口。

与 MCP stdio 服务共用同一个内核（``web_mcp.server.mcp`` 注册的工具）：
- 子命令名 = MCP 工具名；
- 命令行参数由 MCP ``input_schema`` 自动生成，参数名、数量、类型与 MCP 参数一致；
- 成功时 stdout 原样输出 MCP 工具结果的文本内容（不额外包装、不加多余换行）；
- 工具错误（``ToolError``）输出到 stderr（文本与 MCP ``isError`` 内容一致），退出码为 1。

本模块不修改 ``server.py``，也不改变原有 ``web-mcp`` stdio 服务行为。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any, Callable

from mcp.server.mcpserver.exceptions import ToolError

from .config import load_environment
from .server import mcp

_MISSING = object()


def _parse_bool(raw: str) -> bool:
    value = raw.strip().lower()
    if value in {"true", "1", "yes"}:
        return True
    if value in {"false", "0", "no"}:
        return False
    raise argparse.ArgumentTypeError(f"布尔值应为 true 或 false，收到 {raw!r}")


def _parse_json(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise argparse.ArgumentTypeError(f"应为合法 JSON，收到 {raw!r}: {exc}") from exc


def _arg_type_for_schema(prop_schema: dict[str, Any]) -> Callable[[str], Any]:
    """把 JSON Schema 的简单类型映射为命令行字符串的转换函数。"""
    schema_type = prop_schema.get("type")
    if schema_type == "integer":
        return int
    if schema_type == "number":
        return float
    if schema_type == "boolean":
        return _parse_bool
    if schema_type in {"array", "object"}:
        return _parse_json
    # string 或未声明类型时保持原样字符串，与 MCP 字符串参数一致。
    return str


def build_parser(tools: list[Any]) -> argparse.ArgumentParser:
    """根据 MCP ``list_tools()`` 的 schema 动态生成 CLI 参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="web-cli",
        description="Web MCP 本地命令行入口（与 MCP stdio 服务共用同一工具内核）。",
    )
    parser.add_argument(
        "--list-tools",
        action="store_true",
        help="以 JSON 输出全部 MCP 工具的名称、说明与 inputSchema 后退出。",
    )
    subparsers = parser.add_subparsers(dest="tool_name")

    for tool in tools:
        schema = tool.input_schema or {}
        properties: dict[str, dict[str, Any]] = schema.get("properties", {})
        required_names = set(schema.get("required", []))

        sub = subparsers.add_parser(
            tool.name,
            help=(tool.description or "").splitlines()[0] if tool.description else None,
            description=tool.description,
        )
        for prop_name, prop_schema in properties.items():
            description = prop_schema.get("description") or f"MCP 参数 {prop_name}"
            sub.add_argument(
                f"--{prop_name}",
                dest=prop_name,
                required=prop_name in required_names,
                default=_MISSING,
                type=_arg_type_for_schema(prop_schema),
                help=description,
            )
    return parser


def _configure_utf8_streams() -> None:
    """Windows 管道下也保证中文按 UTF-8 输出，避免乱码（不影响测试用 StringIO）。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    """CLI 入口；返回值作为进程退出码（0 成功，非 0 失败）。"""
    _configure_utf8_streams()
    # 与 server.main() 一致：启动时加载一次项目 .env（进程已有环境变量优先）。
    load_environment()

    tools = asyncio.run(mcp.list_tools())
    parser = build_parser(tools)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # argparse 的 --help（0）与参数非法（2）统一转成返回值，由入口包装为退出码。
        return int(exc.code or 0)

    if args.list_tools:
        payload = [
            {
                "name": tool.name,
                "description": tool.description,
                "inputSchema": tool.input_schema,
            }
            for tool in tools
        ]
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if not args.tool_name:
        parser.print_help(sys.stderr)
        return 2

    tool_schemas = {tool.name: tool.input_schema or {} for tool in tools}
    properties = tool_schemas[args.tool_name].get("properties", {})
    arguments = {
        name: getattr(args, name)
        for name in properties
        if getattr(args, name, _MISSING) is not _MISSING
    }

    try:
        result = asyncio.run(mcp.call_tool(args.tool_name, arguments))
    except ToolError as exc:
        # 进程内 call_tool 抛出的 ToolError 文本与 MCP 协议 isError=true 的 content 一致。
        sys.stderr.write(str(exc) + "\n")
        return 1

    text = "\n".join(getattr(item, "text", "") for item in result.content)
    is_error = bool(getattr(result, "is_error", False) or getattr(result, "isError", False))
    if is_error:
        sys.stderr.write(text + "\n")
        return 1

    # 与 MCP 文本 content 逐字一致，不额外追加换行或包装 JSON。
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
