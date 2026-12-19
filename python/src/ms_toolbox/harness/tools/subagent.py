import asyncio
from pathlib import Path

from ms_toolbox.harness import kernel
from ms_toolbox.harness.config import SESSIONS_DIR, get_subagents
from ms_toolbox.harness.session import Session
from ms_toolbox.harness.tools import BUILTIN_TOOLS, SHELL_TOOLS, format_tools_doc
from ms_toolbox.harness.tools.bash import active_containers, stop_container

# 启动时一次性读取 subagents.yaml 并固定工具描述，保护运行期 KV 缓存
SUBAGENT_MAP = get_subagents()

if SUBAGENT_MAP:
    _model_options = "、".join(f'"{k}"' for k in SUBAGENT_MAP)
    _MODEL_DOC = f"模型挡位，可选值：{_model_options}。新建会话时必填（仅在新建会话时生效）。"
else:
    _MODEL_DOC = "模型挡位（当前未在 subagents.yaml 中配置可用挡位）。"


def format_subagent_result(session: Session) -> str:
    """将目标会话最终状态格式化为类 HTTP 报文文本返回给调用方"""
    interrupt = session.get_interrupt()

    if interrupt is None:
        blocks = session.ui_messages[-1]["blocks"] if session.ui_messages else []
        text_blocks = [b["content"] for b in blocks if b["type"] == "text" and b.get("content")]
        body = text_blocks[-1] if text_blocks else "（子会话已完成执行，但未输出正文内容。）"
        return f"session_id: {session.id}\nstatus: completed\n\n{body}"

    reason = interrupt["reason"]
    if reason == "max_steps":
        body = (
            "已达到单次最大步数上限，任务尚未完成。\n"
            f'如需接着当前进度继续执行，请调用 subagent(session_id="{session.id}") 并将 prompt 留空；'
            "也可传入新 prompt 调整方向。"
        )
    elif reason == "error":
        detail = interrupt.get("detail", "")
        body = (
            f"请求异常：{detail}\n"
            f'如需原地重试，请调用 subagent(session_id="{session.id}") 并将 prompt 留空。'
        )
    else:
        body = "该子会话已被用户手动停止。请结合当前任务判断是否需要调整方案或向用户确认。"

    return f"session_id: {session.id}\nstatus: {reason}\n\n{body}"


def create_subagent_tool(workspace_dir: str):
    async def subagent(
        prompt: str = "",
        session_id: str = "",
        title: str = "",
        system_prompt: str | None = None,
        tools: list[str] | None = None,
        model: str = "",
    ) -> str:
        """创建或唤醒一个独立会话（Subagent）来执行子任务，仅将最终结论带回当前对话。"""
        session_id = session_id.strip()
        model = model.strip()

        if not session_id and not prompt:
            return "错误：新建会话时 prompt 不能为空。请传入任务指令，或传入已有 session_id 恢复中断会话。"

        if tools is not None:
            invalid = [t for t in tools if t not in BUILTIN_TOOLS]
            if invalid:
                return (
                    f"错误：包含不支持的工具名称 {invalid}。"
                    f"可选内置工具：{list(BUILTIN_TOOLS)}"
                )
            active_shells = [t for t in dict.fromkeys(tools) if t in SHELL_TOOLS]
            if len(active_shells) > 1:
                return (
                    f"错误：同一会话不可同时启用多个终端工具（当前传入: {', '.join(active_shells)}），"
                    "请只保留其一。"
                )

        if not session_id:
            if not SUBAGENT_MAP:
                return "错误：当前未在 subagents.yaml 中配置任何模型挡位，请先配置并重启 msh。"
            if not model:
                return f"错误：新建会话时必须指定 model 挡位，可选值：{list(SUBAGENT_MAP.keys())}"
            if model not in SUBAGENT_MAP:
                return f"错误：不支持的 model 挡位 '{model}'，可选值：{list(SUBAGENT_MAP.keys())}"

            cfg = {
                "workspace_dir": workspace_dir,
                "model": SUBAGENT_MAP[model]["model"],
                "provider": SUBAGENT_MAP[model]["provider"],
                "effort": SUBAGENT_MAP[model]["effort"],
                "tools": list(tools) if tools is not None else [],
                "system_prompt": system_prompt if system_prompt is not None else "",
            }
            session = Session.create(cfg, title=title.strip())
            session.add_user_message(prompt)
        else:
            sessions_root = SESSIONS_DIR.resolve()
            target_dir = (sessions_root / session_id).resolve()
            if target_dir.parent != sessions_root or not (target_dir / "meta.json").is_file():
                return f"错误：未找到有效会话 '{session_id}'。"

            if kernel.is_running(session_id):
                return f"错误：目标会话 '{session_id}' 当前正在运行中，无法并发调用或自调用。"

            session = Session.load(session_id)
            old_workspace = session.meta["workspace_dir"]

            updates = {
                "workspace_dir": workspace_dir,
            }
            if title.strip():
                updates["title"] = title.strip()
            if system_prompt is not None:
                updates["system_prompt"] = system_prompt
            if tools is not None:
                updates["tools"] = list(tools)
            session.update_config(updates)

            workspace_changed = Path(old_workspace).resolve() != Path(workspace_dir).resolve()
            if (workspace_changed or "bash" not in session.meta["tools"]) and session_id in active_containers:
                await asyncio.to_thread(stop_container, session_id)

            if prompt:
                session.add_user_message(prompt)
            else:
                if session.get_interrupt() is None:
                    return (
                        f"session_id: {session.id}\n"
                        f"status: completed\n\n"
                        "该会话当前未处于中断状态，无需继续执行。如需继续追问，请传入非空 prompt。"
                    )
                session.pop_interrupt()

        try:
            await kernel.run(session)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task and task.cancelling() > 0:
                raise

        return format_subagent_result(session)

    tools_doc = format_tools_doc(subagent, indent="        ")
    subagent.__doc__ = (
        "创建或唤醒一个独立会话（Subagent）来执行子任务，仅将最终结论带回当前对话。\n\n"
        "目标会话与当前会话共享同一个工作区目录（如需交接代码、文档或图片，请在 prompt 中告知工作区相对路径）。\n"
        "支持三种调用方式：\n"
        "1. 新建会话：session_id 留空，传入 prompt 与 model，并按任务需要显式指定 tools 与 system_prompt。\n"
        "2. 多轮追问：传入已有的 session_id 与新的 prompt，在同一会话上下文中继续追问或布置下一步。\n"
        "3. 中断续跑：当目标会话因达到步数上限或接口报错暂停时，传入 session_id 且将 prompt 留空以原地继续执行。\n\n"
        "Args:\n"
        "    prompt (str, optional): 发送给目标会话的任务指令或追问内容；仅在恢复中断继续执行时留空，默认为空字符串。\n"
        "    session_id (str, optional): 目标会话 ID。留空表示新建独立会话；传入已有 ID 表示唤醒对应会话，默认为空字符串。\n"
        "    title (str, optional): 会话标题，便于在会话列表中识别子任务用途。新建时留空则自动生成；唤醒时传入非空字符串则更新标题。\n"
        "    system_prompt (str, optional): 目标会话的系统提示词。新建时不传默认为空白提示词；唤醒时不传则保持原配置不变，传入字符串则覆盖更新。\n"
        "    tools (list[str], optional): 为目标会话启用的内置工具名称列表（注意 pwsh 与 bash 互斥不可同时传入）。"
        "新建时不传默认为空列表（无工具纯对话）；唤醒时不传则保持原工具配置不变，传入列表则覆盖更新。可选工具如下：\n"
        f"{tools_doc}\n"
        f"    model (str, optional): {_MODEL_DOC}\n"
    )

    return subagent