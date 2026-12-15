from pathlib import Path

from docstring_parser import parse

from ms_toolbox.harness.tools.base import create_base_tools
from ms_toolbox.harness.tools.bash import create_bash_tool
from ms_toolbox.harness.tools.image import create_image_tools
from ms_toolbox.harness.tools.powershell import create_powershell_tool
from ms_toolbox.harness.tools.utils import function_to_tool
from ms_toolbox.harness.tools.web import create_web_tools

TOOL_GROUPS = ("base", "bash", "powershell", "web", "image", "subagent")


def format_tool_groups_doc(subagent_func, indent: str = "        ") -> str:
    """遍历全部工具组，自动提取函数名与首句简述，生成动态工具组目录说明"""
    groups = {
        "base": create_base_tools(""),
        "bash": [create_bash_tool("", "")],
        "powershell": [create_powershell_tool("")],
        "web": create_web_tools(),
        "image": create_image_tools(Path(), ""),
        "subagent": [subagent_func],
    }
    lines = []
    for group_name in TOOL_GROUPS:
        items = []
        for f in groups[group_name]:
            desc = parse(f.__doc__).short_description.rstrip("。")
            items.append(f"{f.__name__}（{desc}）")
        lines.append(f'{indent}- "{group_name}": ' + "、".join(items))
    return "\n".join(lines)


def build_tools(
    tool_names: list[str],
    container_id: str,
    assets_dir: Path,
    powershell_outputs_dir: Path,
    workspace_dir: str,
) -> tuple[list[dict], dict]:
    from ms_toolbox.harness.tools.subagent import create_subagent_tool

    funcs = []
    for name in tool_names:
        if name == "base":
            funcs.extend(create_base_tools(workspace_dir))
        elif name == "bash":
            funcs.append(create_bash_tool(container_id, workspace_dir))
        elif name == "powershell":
            funcs.append(create_powershell_tool(workspace_dir, outputs_dir=powershell_outputs_dir))
        elif name == "web":
            funcs.extend(create_web_tools())
        elif name == "image":
            funcs.extend(create_image_tools(assets_dir, workspace_dir))
        elif name == "subagent":
            funcs.append(create_subagent_tool(workspace_dir))

    tools = [function_to_tool(f) for f in funcs]
    tool_map = {f.__name__: f for f in funcs}
    return tools, tool_map
