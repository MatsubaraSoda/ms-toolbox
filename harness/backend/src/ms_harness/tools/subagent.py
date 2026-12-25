import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ms_harness import catalog, kernel, queue
from ms_harness.config import get_sessions_dir, get_subagents
from ms_harness.session import Session
from ms_harness.tools import BUILTIN_TOOLS, SHELL_TOOLS, format_tools_doc
from ms_harness.tools.bash import needs_container_cleanup, stop_container
from ms_harness.tools.utils import ToolError

_MODALITY_ORDER = ("text", "image", "audio", "video", "file")


def _format_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{round(count / 1_000_000, 2):g}M"
    if count >= 1_000:
        if count % 1_000 == 0 or count >= 100_000:
            return f"{round(count / 1_000)}K"
        return f"{round(count / 1_000, 1):g}K"
    return str(count)


def _format_usd(price: float) -> str:
    if price == 0:
        return "$0"
    if price < 0.0001:
        text = f"{price:.6f}".rstrip("0").rstrip(".")
        return f"${text if text and text != '0' else f'{price:g}'}"
    text = f"{price:.4f}".rstrip("0").rstrip(".")
    if "." not in text:
        return f"${text}.00"
    decimals = len(text.split(".", 1)[1])
    if decimals < 2:
        return f"${text}{'0' * (2 - decimals)}"
    return f"${text}"


def _format_pricing_line(effective: dict | None) -> str:
    if not effective:
        return ""
    pricing = effective.get("pricing") or {}
    parts = []
    for key, label in (
        ("prompt", "In"),
        ("completion", "Out"),
        ("input_cache_read", "CacheRead"),
        ("input_cache_write", "CacheWrite"),
    ):
        if key in pricing:
            parts.append(f"{label} {_format_usd(pricing[key])}")
    if not parts:
        return ""

    line = f"定价: {' / '.join(parts)} (/1M)"
    cliff_tokens = effective.get("pricing_cliff_tokens")
    if cliff_tokens:
        cliff_pricing = effective.get("pricing_cliff_pricing") or {}
        cliff_parts = []
        for key, label in (("prompt", "In"), ("completion", "Out")):
            if key in cliff_pricing:
                cliff_parts.append(f"{label} {_format_usd(cliff_pricing[key])}")
        threshold = _format_tokens(cliff_tokens)
        if cliff_parts:
            line += f"（⚠️ >{threshold} 涨至 {' / '.join(cliff_parts)}）"
        else:
            line += f"（⚠️ >{threshold} 阶梯涨价）"
    return line


def _format_model_entry(model_id: str, entry: dict, *, catalog_ready: bool) -> str:
    provider = entry.get("provider", "")
    note = entry.get("note", "")

    modalities = catalog.peek_model_modalities(model_id)
    meta = catalog.peek_model_meta(model_id)
    effective = catalog.peek_effective_pricing(model_id, provider)
    ctx_len = (effective.get("context_length") if effective else None) or catalog.peek_context_length(model_id)

    head_parts: list[str] = []
    if modalities is not None:
        sorted_mods = sorted(
            modalities,
            key=lambda m: (
                _MODALITY_ORDER.index(m) if m in _MODALITY_ORDER else len(_MODALITY_ORDER),
                m,
            ),
        )
        mods_str = ", ".join(sorted_mods)
        text_only = "（纯文本模型，请勿委派看图任务）" if "image" not in modalities else ""
        head_parts.append(f"支持模态: `{mods_str}`{text_only}")
    if ctx_len:
        head_parts.append(f"上下文: `{_format_tokens(ctx_len)}`")
    if provider:
        head_parts.append(f"provider: `{provider}`")

    header = f'- `"{model_id}"`'
    if head_parts:
        header += f" — {' | '.join(head_parts)}"
    if modalities is None:
        reason = "目录未收录该模型" if catalog_ready else "目录暂不可用"
        header += f"（{reason}，未获取到模态与定价）"

    sub_lines: list[str] = []
    pricing_line = _format_pricing_line(effective)
    if pricing_line:
        sub_lines.append(f"  - {pricing_line}")

    description = (meta.get("description") if meta else "") or ""
    if note and description:
        sub_lines.append(f"  - 备注: {note} | 简介: {description}")
    elif note:
        sub_lines.append(f"  - 备注: {note}")
    elif description:
        sub_lines.append(f"  - 简介: {description}")

    return "\n".join([header, *sub_lines])


def build_subagent_manual(subagent_func) -> str:
    """动态组装 Subagent 完整使用手册（空参调用 subagent() 时在工作线程中按需返回）"""
    subagent_map = get_subagents()
    if not subagent_map:
        models_section = (
            "（我的 `subagents.yaml` 目前还是空的，尚未配置可用模型。"
            "请不要尝试新建子会话，直接停下来提醒我去配置 `subagents.yaml`。）"
        )
    else:
        catalog_ready = catalog.ensure_model_catalog(list(subagent_map))
        if catalog_ready:
            pending_endpoints = [
                (mid, entry["provider"])
                for mid, entry in subagent_map.items()
                if entry["provider"] and (mid, entry["provider"]) not in catalog.ENDPOINT_META_CACHE
            ]
            if len(pending_endpoints) == 1:
                catalog.load_endpoint_meta(*pending_endpoints[0])
            elif len(pending_endpoints) > 1:
                with ThreadPoolExecutor(max_workers=min(4, len(pending_endpoints))) as pool:
                    list(pool.map(lambda pair: catalog.load_endpoint_meta(*pair), pending_endpoints))

        model_lines = [
            _format_model_entry(model_id, entry, catalog_ready=catalog_ready)
            for model_id, entry in subagent_map.items()
        ]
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
        "## 4. 调用模式速查\n"
        "1. **新建会话**：`session_id` 留空，传入 `prompt` 与 `model`，并按需显式指定 `tools`（不传默认为空列表无工具）、`system_prompt` 与 `title`。\n"
        "2. **多轮追问**：传入已有 `session_id` 与新 `prompt`，在同一会话上下文中继续追问或布置下一步（`tools` / `system_prompt` 不传则保持原配置，传入则覆盖更新）。\n"
        "3. **中断续跑**：当子会话返回 `status: max_steps` 或 `status: error` 时，传入 `session_id` 且将 `prompt` 留空，即可原地继续执行或重试。对已正常完成的会话传空 `prompt` 会直接返回其最终结果。\n"
        "4. **自动交接（`status: handoff`）**：当子会话达到上下文水位上限时，系统会自动提纯交接总结并静态创建已预装现场的接力新会话 `next_session_id`；请直接传入 `session_id=\"<next_session_id>\"` 与非空 `prompt` 唤醒接力新会话继续推进（无需重复传 `model` / `tools` / `system_prompt`）。\n\n"
        "## 5. 前台同步与后台异步\n"
        "- **前台同步（默认）**：阻塞等待子会话完成并直接返回结论；我停止当前会话时子会话一并停止。目标正在运行时拒绝调用。\n"
        "- **后台异步（`run_in_background=True`）**：立即返回 `status: async_launched`，子会话独立运行，停止当前会话不影响它。"
        "完工（或中断）后系统会**自动通知**当前会话，**无需轮询**；可以继续做别的事，或直接结束本轮等待通知。\n"
        "- **对运行中的后台子会话追加指令**：传 `session_id`、`prompt` 与 `run_in_background=True`，消息入队并返回 "
        "`status: queued`（此时 `tools` / `system_prompt` / `title` 不生效）。\n"
        "- **查看进度（`status_only=True`）**：传 `session_id` 只读返回当前状态与进度或结论，无任何副作用（不启动、不续跑）。仅在确有需要时使用。"
    )


def _extract_last_text(session: Session) -> str:
    blocks = session.ui_messages[-1].get("blocks", []) if session.ui_messages else []
    text_blocks = [b["content"] for b in blocks if b["type"] == "text" and b.get("content")]
    return text_blocks[-1] if text_blocks else ""


def describe_result(session: Session) -> tuple[str, str]:
    """返回已静默会话的 (status, 正文)，供工具回执与后台完工通知共用"""
    interrupt = session.get_interrupt()

    if interrupt is None:
        body = _extract_last_text(session) or "（子会话已完成执行，但未输出正文内容。）"
        if queue.list_items(session.id):
            return "max_steps", (
                "队列中仍有未汇总的子任务通知或消息（通常是自动唤醒次数已达上限），任务尚未完成。\n"
                f'如需汇总，请调用 subagent(session_id="{session.id}") 并将 prompt 留空。'
                f"以下是处理这些消息之前的中间结论：\n\n{body}"
            )
        return "completed", body

    reason = interrupt["reason"]
    if reason == "handoff":
        next_id = interrupt.get("next_session_id", "")
        summary = _extract_last_text(session) or "（该子会话未输出文字交接摘要，请结合工作区文件或接力新会话核实当前现场。）"
        if next_id:
            guide = (
                f"该子会话已达到上下文水位上限，系统已自动整理交接总结并静态创建接力新会话 "
                f"`{next_id}`（已预装交接上下文与文件足迹，尚未启动）。\n"
                f"next_session_id: {next_id}\n"
                f'如需继续推进剩余工作，请调用 subagent(session_id="{next_id}", prompt="...", run_in_background=True)'
                "（前台同步可省略 run_in_background）；若确需在原会话补问，请传入非空 prompt。"
            )
        else:
            guide = "该子会话已达到上下文水位上限并输出交接总结。"
        body = f"{guide}\n\n---\n\n{summary}"
    elif reason == "max_steps":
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

    return reason, body


def _report(session_id: str, status: str, body: str) -> str:
    report = f"session_id: {session_id}\nstatus: {status}\n\n{body}"
    return ToolError(report) if status == "error" else report


def format_subagent_result(session: Session) -> str:
    """将目标会话最终状态格式化为类 HTTP 报文文本返回给调用方"""
    return _report(session.id, *describe_result(session))


def _tail(text: str, limit: int = 500) -> str:
    return text if len(text) <= limit else "…" + text[-limit:]


def _describe_progress(session: Session) -> str:
    """运行中会话的只读进度摘要：流式草稿 > 正在执行的工具 > 最近正文"""
    draft, _ = kernel.get_draft(session.id)
    last = session.ui_messages[-1] if session.ui_messages else {}
    executing = any(b["type"] == "tool" and b.get("status") == "running" for b in last.get("blocks", []))
    if draft and draft.get("tool_calls") and not executing:
        return f"[正在生成工具参数] {draft['tool_calls'][-1]['name']}"
    if draft and draft["text"]:
        return f"[正在输出正文] {_tail(draft['text'])}"
    if draft and draft["thought"]:
        return f"[正在思考] {_tail(draft['thought'])}"

    for block in reversed(last.get("blocks", [])):
        if block["type"] == "tool" and block.get("status") == "running":
            return f"[正在执行工具] {block['name']}"
        if block["type"] == "text" and block.get("content"):
            return f"[最近正文] {_tail(block['content'])}"
    return "（暂无可展示的输出。）"


def _find_session_id(session_id: str) -> str | None:
    """校验并归一化会话 ID（拒绝路径穿越与别名写法）"""
    sessions_root = get_sessions_dir().resolve()
    target_dir = (sessions_root / session_id).resolve()
    if target_dir.parent != sessions_root or not (target_dir / "meta.json").is_file():
        return None
    return target_dir.name


def _is_finished(session: Session) -> bool:
    """空 prompt 调用时是否已无可继续的内容（已交接完结的 handoff 会话同样直接幂等返回）"""
    interrupt = session.get_interrupt()
    if interrupt is not None:
        return interrupt.get("reason") == "handoff"
    return (
        not queue.list_items(session.id)
        and not kernel.has_pending_jobs(session.id)
    )


def _not_found(session_id: str) -> str:
    return ToolError(f"未找到子会话 '{session_id}'，请核对 session_id 是否正确，或停下来向我确认。")


def _read_status(session_id: str) -> str:
    """status_only：纯只读，不启动、不弹中断、不改归属"""
    if not session_id:
        return ToolError("status_only=True 需要传入已存在的 session_id。")
    target_id = _find_session_id(session_id)
    if target_id is None:
        return _not_found(session_id)
    session = Session.load(target_id)
    if kernel.is_running(target_id):
        return _report(target_id, "running", _describe_progress(session))
    status, body = describe_result(session)
    if kernel.has_pending_jobs(target_id):
        body += "\n\n（注意：该子会话仍有后台子任务未完成，上述结论可能还会更新。）"
    return _report(target_id, status, body)


def _follow_up_busy(target_id: str, caller_id: str, prompt: str, run_in_background: bool) -> str:
    """目标忙碌时：后台追问只入队，其余拒绝"""
    if not run_in_background:
        return ToolError(
            f"目标会话 '{target_id}' 当前正在运行中，无法并发调用或调用自身。"
            "如需追加指令请使用 run_in_background=True，查看进度请使用 status_only=True。"
        )
    if not prompt:
        return _report(target_id, "running", "该子会话已在运行中，无需续跑。完工后如归属当前会话会自动通知。")
    if caller_id:
        kernel.register_background_job(target_id, caller_id)
    kernel.submit(target_id, {"kind": "user", "content": prompt})
    return _report(
        target_id,
        "queued",
        "消息已排入运行中子会话的队列（本次仅入队消息，tools / system_prompt / title 不生效）。无需轮询，完成后会自动通知当前会话。",
    )


def _launch(session: Session, caller_id: str) -> str:
    kernel.launch_background(session, caller_id)
    return _report(session.id, "async_launched", "子会话已在后台启动。无需轮询，完成后会自动通知当前会话。")


async def _preflight(session: Session) -> str | None:
    """后台启动前校验模型模态与终端互斥，避免刚启动就只能靠通知报错"""
    try:
        await asyncio.to_thread(kernel.build_request, session)
    except Exception as e:
        return ToolError(f"后台启动前置校验失败，子会话未启动：{e}")
    return None


async def _await_child(session: Session, caller_id: str) -> str:
    """前台同步执行：挂入取消穿透链，等子会话彻底静默后读取结果"""
    # 结果将直接返回给调用方，撤销旧归属避免重复通知
    kernel.release_background_job(session.id)
    kernel.reset_auto_wakes(session.id)
    kernel.add_sync_caller(session.id, caller_id)
    try:
        await kernel.run(session)
    except asyncio.CancelledError:
        task = asyncio.current_task()
        if task and task.cancelling() > 0:
            raise
    finally:
        kernel.remove_sync_caller(session.id)

    return format_subagent_result(Session.load(session.id))


def create_subagent_tool(workspace_dir: str, session_id: str = ""):
    caller_id = session_id

    async def subagent(
        prompt: str = "",
        session_id: str = "",
        title: str = "",
        system_prompt: str | None = None,
        tools: list[str] | None = None,
        model: str = "",
        run_in_background: bool = False,
        status_only: bool = False,
    ) -> str:
        """创建或唤醒独立子会话（Subagent）执行子任务，仅将最终结论带回当前对话。

        重要提示：首次调用前若不清楚当前可用的 model（及其多模态能力、上下文窗口、定价与简介）、可选 tools 清单（含终端互斥规则）或新建/追问/续跑/后台运行的传参规范，请先不传任何参数调用 subagent() 获取完整使用手册。

        Args:
            prompt (str, optional): 发送给子会话的任务指令或追问内容；查阅手册或中断续跑时留空。
            session_id (str, optional): 目标子会话 ID；新建子会话或查阅手册时留空。
            title (str, optional): 子会话标题，便于在会话列表中识别子任务用途。
            system_prompt (str, optional): 子会话的系统提示词（新建默认为空；唤醒时不传则保持原配置不变）。
            tools (list[str], optional): 为子会话启用的内置工具名称列表（pwsh 与 bash 互斥；新建默认无工具；唤醒时不传则保持原配置不变）。
            model (str, optional): 子会话模型名称（新建子会话时必填；仅在新建时生效）。
            run_in_background (bool, optional): 是否后台异步运行，默认 False（同步等待结果）。为 True 时立即返回，完工后自动通知当前会话，无需轮询；对运行中的子会话则将 prompt 排队追加。
            status_only (bool, optional): 为 True 时只读查询 session_id 的当前状态与结论，无任何副作用。
        """
        session_id = session_id.strip()
        model = model.strip()

        if status_only:
            return _read_status(session_id)

        is_empty_call = (
            not prompt
            and not session_id
            and not title.strip()
            and system_prompt is None
            and tools is None
            and not model
            and not run_in_background
        )
        if is_empty_call:
            return await asyncio.to_thread(build_subagent_manual, subagent)

        if not session_id and not prompt:
            return ToolError("新建子会话时 prompt 不能为空（若想查阅使用手册，请不传任何参数调用 subagent()）。")

        if tools is not None:
            invalid = [t for t in tools if t not in BUILTIN_TOOLS]
            if invalid:
                return ToolError(f"包含不存在的工具名称 {invalid}。请空参调用 subagent() 核对可用 tools 清单，或停下来向我确认。")
            active_shells = [t for t in dict.fromkeys(tools) if t in SHELL_TOOLS]
            if len(active_shells) > 1:
                return ToolError("同一子会话不能同时启用 pwsh 与 bash，请只保留其一；若不确定子任务该跑在宿主机还是容器环境，请停下来和我讨论。")

        if not session_id:
            subagent_map = get_subagents()
            if not subagent_map:
                return ToolError("我的 subagents.yaml 目前还是空的，尚未配置可用模型。请不要重试，直接停下来提醒我去配置 subagents.yaml（配好后无需重启即可生效）。")
            if model not in subagent_map:
                return ToolError(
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
            if not run_in_background:
                return await _await_child(session, caller_id)
            if error := await _preflight(session):
                Session.delete(session.id)
                return error
            return _launch(session, caller_id)

        target_id = _find_session_id(session_id)
        if target_id is None:
            return _not_found(session_id)
        if caller_id and kernel.is_ancestor(target_id, caller_id):
            return ToolError(f"目标会话 '{target_id}' 是当前会话自身或正在等待本会话结果的祖先会话，无法调用（会形成环路）。")
        if kernel.is_busy(target_id):
            return _follow_up_busy(target_id, caller_id, prompt, run_in_background)

        session = Session.load(target_id)
        if not prompt and _is_finished(session):
            return format_subagent_result(session)

        updates = {"workspace_dir": workspace_dir}
        if title.strip():
            updates["title"] = title.strip()
        if system_prompt is not None:
            updates["system_prompt"] = system_prompt
        if tools is not None:
            updates["tools"] = list(tools)

        workspace_changed = (
            Path(session.meta["workspace_dir"]).resolve() != Path(workspace_dir).resolve()
        )
        new_tools = updates.get("tools", session.meta["tools"])
        if needs_container_cleanup(target_id, session.meta["tools"], new_tools, workspace_changed):
            await asyncio.to_thread(stop_container, target_id)
        if run_in_background:
            # 仅在内存中套用新配置做校验，通过后才落盘
            session.meta.update(updates)
            if error := await _preflight(session):
                return error

        # 上面的 await 期间会话可能已被唤醒：重新核对并读取最新存档，此后到启动前不再 await
        if kernel.is_busy(target_id):
            return _follow_up_busy(target_id, caller_id, prompt, run_in_background)
        session = Session.load(target_id)
        if not prompt and _is_finished(session):
            return format_subagent_result(session)
        session.update_config(updates)
        if prompt:
            session.add_user_message(prompt)
        else:
            session.pop_interrupt()

        if run_in_background:
            return _launch(session, caller_id)
        return await _await_child(session, caller_id)

    return subagent
