import asyncio
from pathlib import Path

from ms_toolbox.harness import kernel
from ms_toolbox.harness.config import get_sessions_dir, get_subagents
from ms_toolbox.harness.llm import get_model_modalities
from ms_toolbox.harness.session import Session
from ms_toolbox.harness.tools import BUILTIN_TOOLS, SHELL_TOOLS, format_tools_doc
from ms_toolbox.harness.tools.bash import active_containers, stop_container

_MODALITY_ORDER = ("text", "image", "audio", "video", "file")


def build_subagent_manual(subagent_func) -> str:
    """动态组装 Subagent 完整使用手册（空参调用 subagent() 时按需返回）"""
    subagent_map = get_subagents()
    if not subagent_map:
        models_section = (
            "（我的 `subagents.yaml` 目前还是空的，尚未配置可用模型。"
            "请不要尝试新建子会话，直接停下来提醒我去配置 `subagents.yaml`。）"
        )
    else:
        model_lines = []
        for model_id in subagent_map:
            modalities = get_model_modalities(model_id)
            sorted_mods = sorted(
                modalities,
                key=lambda m: (
                    _MODALITY_ORDER.index(m) if m in _MODALITY_ORDER else len(_MODALITY_ORDER),
                    m,
                ),
            )
            mods_str = ", ".join(sorted_mods)
            note = "（纯文本模型，请勿委派看图任务）" if "image" not in modalities else ""
            model_lines.append(f'- `"{model_id}"` — 支持模态: `{mods_str}`{note}')
        models_section = "\n".join(model_lines)

    tools_doc = format_tools_doc(subagent_func)

    return (
        "# Subagent 使用手册\n\n"
        "## 1. 当前可用 `model` 列表\n"
        f"{models_section}\n\n"
        "## 2. 可选 `tools` 清单与环境规则\n"
        f"{tools_doc}\n\n"
        "**终端互斥与文件系统跟随规则**：\n"
        "- `pwsh`（Windows 宿主机环境）与 `bash`（Linux 隔离容器环境）**不可同时传入** `tools`。\n"
        "- 当 `tools` 包含 `\"bash\"` 时，同配的 `read` / `write` / `edit` 将自动作用于该子会话专属的隔离容器内部"
        "（可安全组合分配 `[\"read\", \"write\", \"edit\", \"bash\"]`）；未包含 `\"bash\"` 时则作用于宿主机文件系统。\n\n"
        "## 3. 跨环境文件交接规范\n"
        "- 主会话与子会话可运行在不同环境中（例如主会话使用宿主机 `pwsh`，子会话使用隔离容器 `bash`），"
        "双方仅共享同一个工作区目录（宿主机工作区 <-> 容器 `/workspace`）。\n"
        "- **交接铁律**：跨会话交接代码、文档或渲染出的图片时，**必须将最终产物保存在工作区内，"
        "并在 `prompt` 与返回结论中统一使用工作区相对路径**（例如 `\"out/plot.png\"`）；"
        "切勿将需交接的最终文件遗留在容器私有的 `/tmp` 目录中，也不要向容器子会话传递宿主机盘符绝对路径。\n\n"
        "## 4. 三种调用模式速查\n"
        "1. **新建会话**：`session_id` 留空，传入 `prompt` 与 `model`，并按需显式指定 `tools`（不传默认为空列表无工具）、`system_prompt` 与 `title`。\n"
        "2. **多轮追问**：传入已有 `session_id` 与新 `prompt`，在同一会话上下文中继续追问或布置下一步（`tools` / `system_prompt` 不传则保持原配置，传入则覆盖更新）。\n"
        "3. **中断续跑**：当子会话返回 `status: max_steps` 或 `status: error` 时，传入 `session_id` 且将 `prompt` 留空，即可原地继续执行或重试。"
    )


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
            "也可传入新 prompt 调整方向，或停下来和我讨论。"
        )
    elif reason == "error":
        detail = interrupt.get("detail", "")
        body = (
            f"请求或配置异常：{detail}\n"
            f'如果是临时网络波动，可调用 subagent(session_id="{session.id}") 并将 prompt 留空原地重试；'
            "如果是模型配置或参数问题，请停下来向我汇报。"
        )
    else:
        body = "我手动停止了该子会话。请不要擅自重跑，结合当前进度停下来向我确认下一步安排。"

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
        """创建或唤醒独立子会话（Subagent）执行子任务，仅将最终结论带回当前对话。

        重要提示：首次调用前若不清楚当前可用的 model（及其多模态能力）、可选 tools 清单（含终端互斥规则）或新建/追问/续跑的传参规范，请先不传任何参数调用 subagent() 获取完整使用手册。

        Args:
            prompt (str, optional): 发送给子会话的任务指令或追问内容；查阅手册或中断续跑时留空。
            session_id (str, optional): 目标子会话 ID；新建子会话或查阅手册时留空。
            title (str, optional): 子会话标题，便于在会话列表中识别子任务用途。
            system_prompt (str, optional): 子会话的系统提示词（新建默认为空；唤醒时不传则保持原配置不变）。
            tools (list[str], optional): 为子会话启用的内置工具名称列表（pwsh 与 bash 互斥；新建默认无工具；唤醒时不传则保持原配置不变）。
            model (str, optional): 子会话模型名称（新建子会话时必填；仅在新建时生效）。
        """
        session_id = session_id.strip()
        model = model.strip()

        is_empty_call = (
            not prompt
            and not session_id
            and not title.strip()
            and system_prompt is None
            and tools is None
            and not model
        )
        if is_empty_call:
            return await asyncio.to_thread(build_subagent_manual, subagent)

        if not session_id and not prompt:
            return "新建子会话时 prompt 不能为空（若想查阅使用手册，请不传任何参数调用 subagent()）。"

        if tools is not None:
            invalid = [t for t in tools if t not in BUILTIN_TOOLS]
            if invalid:
                return f"包含不存在的工具名称 {invalid}。请空参调用 subagent() 核对可用 tools 清单，或停下来向我确认。"
            active_shells = [t for t in dict.fromkeys(tools) if t in SHELL_TOOLS]
            if len(active_shells) > 1:
                return "同一子会话不能同时启用 pwsh 与 bash，请只保留其一；若不确定子任务该跑在宿主机还是容器环境，请停下来和我讨论。"

        if not session_id:
            subagent_map = get_subagents()
            if not subagent_map:
                return "我的 subagents.yaml 目前还是空的，尚未配置可用模型。请不要重试，直接停下来提醒我去配置 subagents.yaml（配好后无需重启即可生效）。"
            if model not in subagent_map:
                return (
                    f"无法创建子会话：未传入已配置的 model（当前传入: {model!r}）。"
                    "如果你还没查阅过手册，请先空参调用 subagent() 查看可用 model 列表；"
                    "如果现有模型都不合适或你不确定该选哪个，请不要硬凑，直接停下来和我讨论。"
                )

            cfg = {
                "workspace_dir": workspace_dir,
                "model": subagent_map[model]["model"],
                "provider": subagent_map[model]["provider"],
                "effort": subagent_map[model]["effort"],
                "tools": list(tools) if tools is not None else [],
                "system_prompt": system_prompt if system_prompt is not None else "",
            }
            session = Session.create(cfg, title=title.strip())
            session.add_user_message(prompt)
        else:
            sessions_root = get_sessions_dir().resolve()
            target_dir = (sessions_root / session_id).resolve()
            if target_dir.parent != sessions_root or not (target_dir / "meta.json").is_file():
                return f"未找到子会话 '{session_id}'，请核对 session_id 是否正确，或停下来向我确认。"

            if kernel.is_running(session_id):
                return f"目标会话 '{session_id}' 当前正在运行中，无法并发调用或调用自身。"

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
                # 停容器期间会话可能已被唤醒，重新核对并读取最新存档
                if kernel.is_running(session_id):
                    return f"目标会话 '{session_id}' 当前正在运行中，无法并发调用或调用自身。"
                session = Session.load(session_id)

            if prompt:
                session.add_user_message(prompt)
            else:
                if session.get_interrupt() is None:
                    return (
                        f"session_id: {session.id}\n"
                        f"status: completed\n\n"
                        "该子会话当前未处于中断状态，无需继续执行。如需继续追问，请传入非空 prompt。"
                    )
                session.pop_interrupt()

        try:
            await kernel.run(session)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task and task.cancelling() > 0:
                raise

        return format_subagent_result(Session.load(session.id))

    return subagent
