import copy
from pathlib import Path

from docstring_parser import parse

from ms_harness.tools.fs import HostFS, create_fs_tools
from ms_harness.tools.mcp import (
    McpServerConfig,
    McpServerMeta,
    McpToolDef,
    call_mcp_tool,
    clear_mcp_cache,
    close_all_mcp_sessions,
    close_all_mcp_sessions_sync,
    close_mcp_session,
    close_mcp_session_sync,
    discover_mcp_servers,
    list_mcp_servers_meta,
    load_mcp_config,
)
from ms_harness.tools.shell import create_shell_tool
from ms_harness.tools import skill as _skill_mod
from ms_harness.tools.skill import (
    build_skill_schema,
    create_skill_tool,
    discover_skills,
    format_skills_doc,
    validate_skill_names,
)
from ms_harness.tools.utils import function_to_tool

BUILTIN_TOOLS = (
    "read",
    "write",
    "edit",
    "shell",
    "subagent",
)
_BUILTIN_TOOL_SET = frozenset(BUILTIN_TOOLS)


def validate_tool_names(tool_names: object) -> list[str]:
    """严格 Fail-closed 校验内置工具列表：仅允许 5 个内置原语，拒绝非法/重复/未知工具名。"""
    if not isinstance(tool_names, list):
        raise ValueError("tools 必须是字符串列表。")

    seen: set[str] = set()
    duplicates: list[str] = []
    for item in tool_names:
        if not isinstance(item, str):
            raise ValueError(f"tools 包含非字符串项: {item!r}。")
        if not item or item != item.strip():
            raise ValueError(f"tools 包含非法工具名: {item!r}。")
        if item in seen:
            if item not in duplicates:
                duplicates.append(item)
        else:
            seen.add(item)

    if duplicates:
        raise ValueError(f"tools 包含重复工具名: {duplicates}。")

    unknown = [t for t in tool_names if t not in _BUILTIN_TOOL_SET]
    if unknown:
        raise ValueError(
            f"tools 包含未知工具名 {unknown}（仅支持内置工具：{list(BUILTIN_TOOLS)}）。"
        )

    return list(tool_names)


def validate_mcp_servers(
    mcp_names: object,
    *,
    servers: dict[str, McpServerMeta] | None = None,
) -> list[str]:
    """严格 Fail-closed 校验 MCP Server 名称列表：拒绝非列表、非法名、重复项与未注册 Server。"""
    if not isinstance(mcp_names, list):
        raise ValueError("mcp 必须是字符串列表。")

    seen: set[str] = set()
    duplicates: list[str] = []
    for item in mcp_names:
        if not isinstance(item, str):
            raise ValueError(f"mcp 包含非字符串项: {item!r}。")
        if not item or item != item.strip():
            raise ValueError(f"mcp 包含非法 Server 名称: {item!r}。")
        if item in seen:
            if item not in duplicates:
                duplicates.append(item)
        else:
            seen.add(item)

    if duplicates:
        raise ValueError(f"mcp 包含重复 Server 名称: {duplicates}。")

    if not mcp_names:
        return []

    available_map = servers if servers is not None else discover_mcp_servers()
    unknown = [name for name in mcp_names if name not in available_map]
    if unknown:
        available = list(available_map.keys())
        raise ValueError(
            f"mcp 包含未在 mcp.json 中注册的 Server {unknown}（当前可用：{available}）。"
        )

    return list(mcp_names)


def format_tools_doc(subagent_func, indent: str = "") -> str:
    """遍历内置 5 原语，自动提取函数名与首句简述，生成动态工具清单说明。"""
    fs_tools = create_fs_tools(HostFS(""))
    tool_funcs = {
        "read": fs_tools["read"],
        "write": fs_tools["write"],
        "edit": fs_tools["edit"],
        "shell": create_shell_tool(""),
        "subagent": subagent_func,
    }
    lines = []
    for name in BUILTIN_TOOLS:
        f = tool_funcs[name]
        desc = parse(f.__doc__).short_description.rstrip("。")
        lines.append(f'{indent}- `"{name}"`: {desc}')
    return "\n".join(lines)


def format_mcp_doc(indent: str = "") -> str:
    """列出当前 mcp.json 中可用的 MCP Server 简表（无配置时返回空串）。"""
    servers = discover_mcp_servers()
    if not servers:
        return ""
    lines = []
    for meta in servers.values():
        tool_names = ", ".join(t.raw_name for t in meta.tools)
        count = len(meta.tools)
        unit = "tool" if count == 1 else "tools"
        suffix = f": {tool_names}" if tool_names else ""
        lines.append(f'{indent}- `"{meta.name}"` ({count} {unit}){suffix}')
    return "\n".join(lines)


def _make_mcp_tool_caller(session_id: str, server_name: str, raw_name: str):
    async def _call(**kwargs) -> str:
        return await call_mcp_tool(session_id, server_name, raw_name, kwargs)

    _call.__name__ = f"{server_name}__{raw_name}"
    return _call


def _resolve_selected_skills(
    skills: object,
) -> tuple[list[str], list[dict[str, str]]]:
    if skills is None:
        return [], []
    if not isinstance(skills, list):
        validate_skill_names(skills, [])
    available = _skill_mod.discover_skills() if skills else []
    validated = validate_skill_names(skills, available)
    return validated, available


def build_tool_schemas(
    tool_names: list[str],
    skills: list[str] | None = None,
    mcp_names: list[str] | None = None,
    *,
    servers: dict[str, McpServerMeta] | None = None,
) -> list[dict]:
    """严格校验 tools / skills / mcp，并按 tools ➔ skills ➔ mcp 顺序编译 OpenAI Tool Schema。"""
    selected_tools = validate_tool_names(tool_names)
    selected_skills, available_skills = _resolve_selected_skills(skills)
    raw_mcp = [] if mcp_names is None else mcp_names
    available_servers = (
        servers
        if servers is not None
        else (discover_mcp_servers() if isinstance(raw_mcp, list) and raw_mcp else {})
    )
    selected_mcp = validate_mcp_servers(raw_mcp, servers=available_servers)

    if not selected_tools and not selected_skills and not selected_mcp:
        return []

    from ms_harness.tools.subagent import create_subagent_tool

    fs_tools = None
    if any(t in ("read", "write", "edit") for t in selected_tools):
        fs_tools = create_fs_tools(HostFS(""))

    schemas: list[dict] = []
    for name in selected_tools:
        if name in ("read", "write", "edit"):
            schemas.append(function_to_tool(fs_tools[name]))
        elif name == "shell":
            schemas.append(function_to_tool(create_shell_tool("")))
        elif name == "subagent":
            schemas.append(function_to_tool(create_subagent_tool("")))

    if selected_skills:
        schemas.append(build_skill_schema(selected_skills, available=available_skills))

    for server_name in selected_mcp:
        meta = available_servers[server_name]
        for tool_def in meta.tools:
            schemas.append(copy.deepcopy(tool_def.openai_schema))

    return schemas


def build_tool_map(
    tool_names: list[str],
    session_id: str,
    shell_outputs_dir: Path,
    workspace_dir: str,
    model_id: str = "",
    modalities: set[str] | frozenset[str] | None = None,
    *,
    skills: list[str] | None = None,
    mcp_names: list[str] | None = None,
    servers: dict[str, McpServerMeta] | None = None,
) -> dict:
    """严格校验 tools / skills / mcp，并按 tools ➔ skills ➔ mcp 顺序构建运行时工具映射。"""
    selected_tools = validate_tool_names(tool_names)
    selected_skills, available_skills = _resolve_selected_skills(skills)
    raw_mcp = [] if mcp_names is None else mcp_names
    available_servers = (
        servers
        if servers is not None
        else (discover_mcp_servers() if isinstance(raw_mcp, list) and raw_mcp else {})
    )
    selected_mcp = validate_mcp_servers(raw_mcp, servers=available_servers)

    if not selected_tools and not selected_skills and not selected_mcp:
        return {}

    from ms_harness.tools.subagent import create_subagent_tool

    fs_tools = None
    if any(t in ("read", "write", "edit") for t in selected_tools):
        fs_tools = create_fs_tools(
            HostFS(workspace_dir),
            model_id=model_id,
            modalities=modalities,
        )

    tool_map: dict = {}
    for name in selected_tools:
        if name in ("read", "write", "edit"):
            tool_map[name] = fs_tools[name]
        elif name == "shell":
            tool_map[name] = create_shell_tool(workspace_dir, outputs_dir=shell_outputs_dir)
        elif name == "subagent":
            tool_map[name] = create_subagent_tool(workspace_dir, session_id=session_id)

    if selected_skills:
        tool_map["skill"] = create_skill_tool(list(selected_skills), available=available_skills)

    for server_name in selected_mcp:
        meta = available_servers[server_name]
        for tool_def in meta.tools:
            tool_map[tool_def.full_name] = _make_mcp_tool_caller(
                session_id, server_name, tool_def.raw_name
            )

    return tool_map


def build_tools(
    tool_names: list[str],
    session_id: str,
    shell_outputs_dir: Path,
    workspace_dir: str,
    model_id: str = "",
    modalities: set[str] | frozenset[str] | None = None,
    *,
    skills: list[str] | None = None,
    mcp_names: list[str] | None = None,
    servers: dict[str, McpServerMeta] | None = None,
) -> tuple[list[dict], dict]:
    """严格校验 tools / skills / mcp 并构建 (tool_schemas, tool_map)。"""
    selected_tools = validate_tool_names(tool_names)
    selected_skills, _ = _resolve_selected_skills(skills)
    raw_mcp = [] if mcp_names is None else mcp_names
    available_servers = (
        servers
        if servers is not None
        else (discover_mcp_servers() if isinstance(raw_mcp, list) and raw_mcp else {})
    )
    selected_mcp = validate_mcp_servers(raw_mcp, servers=available_servers)
    schemas = build_tool_schemas(
        selected_tools,
        skills=selected_skills,
        mcp_names=selected_mcp,
        servers=available_servers,
    )
    tool_map = build_tool_map(
        selected_tools,
        session_id=session_id,
        shell_outputs_dir=shell_outputs_dir,
        workspace_dir=workspace_dir,
        model_id=model_id,
        modalities=modalities,
        skills=selected_skills,
        mcp_names=selected_mcp,
        servers=available_servers,
    )
    return schemas, tool_map


__all__ = [
    "BUILTIN_TOOLS",
    "McpServerConfig",
    "McpServerMeta",
    "McpToolDef",
    "build_skill_schema",
    "build_tool_map",
    "build_tool_schemas",
    "build_tools",
    "call_mcp_tool",
    "clear_mcp_cache",
    "close_all_mcp_sessions",
    "close_all_mcp_sessions_sync",
    "close_mcp_session",
    "close_mcp_session_sync",
    "create_skill_tool",
    "discover_mcp_servers",
    "discover_skills",
    "format_mcp_doc",
    "format_skills_doc",
    "format_tools_doc",
    "list_mcp_servers_meta",
    "load_mcp_config",
    "validate_mcp_servers",
    "validate_skill_names",
    "validate_tool_names",
]
