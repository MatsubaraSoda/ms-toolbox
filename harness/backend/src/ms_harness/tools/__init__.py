from pathlib import Path

from docstring_parser import parse

from ms_harness.tools.bash import create_bash_tool
from ms_harness.tools.fs import ContainerFS, HostFS, create_fs_tools
from ms_harness.tools.pwsh import create_pwsh_tool
# 使用别名导入，避免顶层函数名覆盖 ms_harness.tools.skill 子模块属性
from ms_harness.tools.skill import skill as _skill_tool
from ms_harness.tools.utils import function_to_tool
from ms_harness.tools.web import web_fetch, web_search

BUILTIN_TOOLS = (
    "read",
    "write",
    "edit",
    "pwsh",
    "bash",
    "web_search",
    "web_fetch",
    "subagent",
    "skill",
)
SHELL_TOOLS = ("pwsh", "bash")


def format_tools_doc(subagent_func, indent: str = "") -> str:
    """遍历扁平内置工具，自动提取函数名与首句简述，生成动态工具清单说明"""
    fs_tools = create_fs_tools(HostFS(""))
    tool_funcs = {
        "read": fs_tools["read"],
        "write": fs_tools["write"],
        "edit": fs_tools["edit"],
        "pwsh": create_pwsh_tool(""),
        "bash": create_bash_tool("", ""),
        "web_search": web_search,
        "web_fetch": web_fetch,
        "subagent": subagent_func,
        "skill": _skill_tool,
    }
    lines = []
    for name in BUILTIN_TOOLS:
        f = tool_funcs[name]
        desc = parse(f.__doc__).short_description.rstrip("。")
        lines.append(f'{indent}- `"{name}"`: {desc}')
    return "\n".join(lines)


def build_tools(
    tool_names: list[str],
    container_id: str,
    pwsh_outputs_dir: Path,
    bash_outputs_dir: Path,
    workspace_dir: str,
    model_id: str = "",
    supports_image: bool = True,
) -> tuple[list[dict], dict]:
    # 静默忽略不在内置工具表中的未知/旧配置名称（如原 base / web / image），并保持去重顺序
    selected = list(dict.fromkeys(t for t in tool_names if t in BUILTIN_TOOLS))

    active_shells = [t for t in selected if t in SHELL_TOOLS]
    if len(active_shells) > 1:
        raise ValueError(
            f"同一会话不可同时启用多个终端工具（已选: {', '.join(active_shells)}），请仅保留其一。"
        )

    from ms_harness.tools.subagent import create_subagent_tool

    fs_tools = None
    if any(t in ("read", "write", "edit") for t in selected):
        fs = (
            ContainerFS(container_id, workspace_dir)
            if "bash" in selected
            else HostFS(workspace_dir)
        )
        fs_tools = create_fs_tools(fs, model_id=model_id, supports_image=supports_image)

    funcs = []
    for name in selected:
        if name in ("read", "write", "edit"):
            funcs.append(fs_tools[name])
        elif name == "pwsh":
            funcs.append(create_pwsh_tool(workspace_dir, outputs_dir=pwsh_outputs_dir))
        elif name == "bash":
            funcs.append(create_bash_tool(container_id, workspace_dir, outputs_dir=bash_outputs_dir))
        elif name == "web_search":
            funcs.append(web_search)
        elif name == "web_fetch":
            funcs.append(web_fetch)
        elif name == "subagent":
            funcs.append(create_subagent_tool(workspace_dir, session_id=container_id))
        elif name == "skill":
            funcs.append(_skill_tool)

    tools = [function_to_tool(f) for f in funcs]
    tool_map = {f.__name__: f for f in funcs}
    return tools, tool_map