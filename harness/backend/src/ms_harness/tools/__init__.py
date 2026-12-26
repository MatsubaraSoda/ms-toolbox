from pathlib import Path

from docstring_parser import parse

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
LEGACY_SHELL_ALIASES = {"pwsh": "shell"}
LEGACY_IGNORED_TOOLS = frozenset({"bash"})


def normalize_tool_names(tool_names: list[str]) -> list[str]:
    """归一化工具名：旧名 pwsh 映射为 shell，旧名 bash 静默忽略，保序去重"""
    mapped = [
        LEGACY_SHELL_ALIASES.get(t, t)
        for t in tool_names
        if t not in LEGACY_IGNORED_TOOLS
    ]
    return list(dict.fromkeys(mapped))


def format_tools_doc(subagent_func, indent: str = "") -> str:
    """遍历扁平内置工具，自动提取函数名与首句简述，生成动态工具清单说明"""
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
    return "\n".join(lines)


def build_tools(
    tool_names: list[str],
    session_id: str,
    shell_outputs_dir: Path,
    workspace_dir: str,
    model_id: str = "",
    supports_image: bool = True,
) -> tuple[list[dict], dict]:
    # 先归一化旧终端名（pwsh -> shell、bash 静默丢弃），再静默忽略不在内置表中的未知/历史工具名
    selected = [t for t in normalize_tool_names(tool_names) if t in BUILTIN_TOOLS]

    from ms_harness.tools.subagent import create_subagent_tool

    fs_tools = None
    if any(t in ("read", "write", "edit") for t in selected):
        fs_tools = create_fs_tools(
            HostFS(workspace_dir),
            model_id=model_id,
            supports_image=supports_image,
        )

    funcs = []
    for name in selected:
        if name in ("read", "write", "edit"):
            funcs.append(fs_tools[name])
        elif name == "shell":
            funcs.append(create_shell_tool(workspace_dir, outputs_dir=shell_outputs_dir))
        elif name == "subagent":
            funcs.append(create_subagent_tool(workspace_dir, session_id=session_id))
        elif name == "skill":
            funcs.append(_skill_tool)

    tools = [function_to_tool(f) for f in funcs]
    tool_map = {f.__name__: f for f in funcs}
    return tools, tool_map
