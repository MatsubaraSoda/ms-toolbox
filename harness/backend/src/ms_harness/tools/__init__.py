import copy
from pathlib import Path

from docstring_parser import parse

from ms_harness.tools.external import (
    ExternalToolEntry,
    clear_external_tools_cache,
    load_external_tools,
)
from ms_harness.tools.fs import HostFS, create_fs_tools
from ms_harness.tools.shell import create_shell_tool
# 使用别名导入，避免顶层函数名覆盖 ms_harness.tools.skill 子模块属性
from ms_harness.tools.skill import skill as _skill_tool
from ms_harness.tools.utils import function_to_tool

BUILTIN_TOOLS = (
    "read",
    "write",
    "edit",
    "shell",
    "subagent",
    "skill",
)
_BUILTIN_TOOL_SET = frozenset(BUILTIN_TOOLS)


def get_external_tools() -> dict[str, ExternalToolEntry]:
    """加载并返回当前 config.yaml tools_dir 下已注册的外部原生工具映射。"""
    return load_external_tools(builtin_names=BUILTIN_TOOLS)


def list_external_tools_meta() -> list[dict[str, str]]:
    """返回供前端展示的外部工具元数据列表：[{\"name\", \"description\"}]。"""
    return [
        {"name": entry.name, "description": entry.description}
        for entry in get_external_tools().values()
    ]


def validate_tool_names(
    tool_names: object,
    *,
    external_tools: dict[str, ExternalToolEntry] | None = None,
) -> list[str]:
    """严格 Fail-closed 校验工具列表：拒绝非列表、非字符串、空串、重复项与未知工具名。"""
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

    ext = external_tools if external_tools is not None else get_external_tools()
    unknown = [t for t in tool_names if t not in _BUILTIN_TOOL_SET and t not in ext]
    if unknown:
        available = [*BUILTIN_TOOLS, *ext.keys()]
        raise ValueError(f"tools 包含未知工具名 {unknown}（当前可用工具：{available}）。")

    return list(tool_names)


def format_tools_doc(subagent_func, indent: str = "") -> str:
    """遍历内置工具与外部原生工具，自动提取函数名与首句简述，生成动态工具清单说明。"""
    fs_tools = create_fs_tools(HostFS(""))
    tool_funcs = {
        "read": fs_tools["read"],
        "write": fs_tools["write"],
        "edit": fs_tools["edit"],
        "shell": create_shell_tool(""),
        "subagent": subagent_func,
        "skill": _skill_tool,
    }
    lines = []
    for name in BUILTIN_TOOLS:
        f = tool_funcs[name]
        desc = parse(f.__doc__).short_description.rstrip("。")
        lines.append(f'{indent}- `"{name}"`: {desc}')

    ext = get_external_tools()
    if ext:
        lines.append("")
        lines.append(f"{indent}外部工具（来自 tools_dir，按需显式加入 tools 列表启用）：")
        for entry in ext.values():
            lines.append(f'{indent}- "{entry.name}": {entry.description}')

    return "\n".join(lines)


def build_tool_schemas(
    tool_names: list[str],
    *,
    external_tools: dict[str, ExternalToolEntry] | None = None,
) -> list[dict]:
    """严格校验工具名并编译对应的 OpenAI Tool Schema 列表（供会话创建/配置更新时冻结）。"""
    ext = external_tools if external_tools is not None else get_external_tools()
    selected = validate_tool_names(tool_names, external_tools=ext)
    if not selected:
        return []

    from ms_harness.tools.subagent import create_subagent_tool

    fs_tools = None
    if any(t in ("read", "write", "edit") for t in selected):
        fs_tools = create_fs_tools(HostFS(""))

    schemas: list[dict] = []
    for name in selected:
        if name in ("read", "write", "edit"):
            schemas.append(function_to_tool(fs_tools[name]))
        elif name == "shell":
            schemas.append(function_to_tool(create_shell_tool("")))
        elif name == "subagent":
            schemas.append(function_to_tool(create_subagent_tool("")))
        elif name == "skill":
            schemas.append(function_to_tool(_skill_tool))
        else:
            schemas.append(copy.deepcopy(ext[name].schema))

    return schemas


def build_tool_map(
    tool_names: list[str],
    session_id: str,
    shell_outputs_dir: Path,
    workspace_dir: str,
    model_id: str = "",
    modalities: set[str] | frozenset[str] | None = None,
    *,
    external_tools: dict[str, ExternalToolEntry] | None = None,
) -> dict:
    """严格校验工具名并构建运行时可执行工具映射 {name: callable}。"""
    ext = external_tools if external_tools is not None else get_external_tools()
    selected = validate_tool_names(tool_names, external_tools=ext)
    if not selected:
        return {}

    from ms_harness.tools.subagent import create_subagent_tool

    fs_tools = None
    if any(t in ("read", "write", "edit") for t in selected):
        fs_tools = create_fs_tools(
            HostFS(workspace_dir),
            model_id=model_id,
            modalities=modalities,
        )

    tool_map: dict = {}
    for name in selected:
        if name in ("read", "write", "edit"):
            tool_map[name] = fs_tools[name]
        elif name == "shell":
            tool_map[name] = create_shell_tool(workspace_dir, outputs_dir=shell_outputs_dir)
        elif name == "subagent":
            tool_map[name] = create_subagent_tool(workspace_dir, session_id=session_id)
        elif name == "skill":
            tool_map[name] = _skill_tool
        else:
            tool_map[name] = ext[name].func

    return tool_map


def build_tools(
    tool_names: list[str],
    session_id: str,
    shell_outputs_dir: Path,
    workspace_dir: str,
    model_id: str = "",
    modalities: set[str] | frozenset[str] | None = None,
) -> tuple[list[dict], dict]:
    """严格校验工具名并构建 (tool_schemas, tool_map)。"""
    ext = get_external_tools()
    selected = validate_tool_names(tool_names, external_tools=ext)
    schemas = build_tool_schemas(selected, external_tools=ext)
    tool_map = build_tool_map(
        selected,
        session_id=session_id,
        shell_outputs_dir=shell_outputs_dir,
        workspace_dir=workspace_dir,
        model_id=model_id,
        modalities=modalities,
        external_tools=ext,
    )
    return schemas, tool_map


__all__ = [
    "BUILTIN_TOOLS",
    "ExternalToolEntry",
    "build_tool_map",
    "build_tool_schemas",
    "build_tools",
    "clear_external_tools_cache",
    "format_tools_doc",
    "get_external_tools",
    "list_external_tools_meta",
    "load_external_tools",
    "validate_tool_names",
]
