import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re

from ms_harness import catalog, kernel, queue
from ms_harness.config import DEFAULT_EFFORT, VALID_EFFORTS, get_sessions_dir, get_subagents
from ms_harness.session import Session
from ms_harness.tools import (
    format_mcp_doc,
    format_skills_doc,
    format_tools_doc,
    validate_mcp_servers,
    validate_skill_names,
    validate_tool_names,
)
from ms_harness.tools.utils import ERROR_PREFIX, ToolError

_MODALITY_ORDER = ("text", "image", "audio", "video", "file")
_SUMMARY_MAX_CHARS = 120
BACKGROUND_DISPATCH_STATUSES = frozenset({"async_launched", "queued"})


def parse_subagent_report_header(text: str) -> tuple[str, str] | None:
    """解析 subagent 报文头，返回 (session_id, status)；非标准报文头返回 None。"""
    if not isinstance(text, str):
        return None
    lines = text.split("\n", 2)
    if len(lines) < 2:
        return None
    if not lines[0].startswith("session_id: ") or not lines[1].startswith("status: "):
        return None
    sid = lines[0].removeprefix("session_id: ").strip()
    st = lines[1].removeprefix("status: ").strip()
    return (sid, st) if sid and st else None


def _compact_inline(value: object, max_chars: int = _SUMMARY_MAX_CHARS) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) <= max_chars:
        return text
    return f"{text[:max_chars]}…"


def _summarize_running_tool(name: str, args: object) -> str:
    if not isinstance(args, dict) or not args:
        if name == "subagent":
            return "manual"
        return ""

    if name == "read":
        path = _compact_inline(args.get("path", ""))
        extras = []
        offset, limit = args.get("offset"), args.get("limit")
        if isinstance(offset, int) and not isinstance(offset, bool) and offset > 1:
            extras.append(f"offset={offset}")
        if isinstance(limit, int) and not isinstance(limit, bool) and limit != 2000:
            extras.append(f"limit={limit}")
        return f"{path} ({', '.join(extras)})" if (path and extras) else path

    if name == "write":
        path = _compact_inline(args.get("path", ""))
        content = args.get("content")
        if path and isinstance(content, str):
            return f"{path} ({len(content)} chars)"
        return path

    if name == "edit":
        return _compact_inline(args.get("path", ""))

    if name in ("shell", "pwsh", "bash"):
        cmd = _compact_inline(args.get("command", ""))
        extras = []
        if args.get("background") is True:
            extras.append("background=True")
        timeout = args.get("timeout")
        if isinstance(timeout, int) and not isinstance(timeout, bool) and timeout != 30:
            extras.append(f"timeout={timeout}s")
        return f"{cmd} ({', '.join(extras)})" if (cmd and extras) else cmd

    if name == "skill":
        target = _compact_inline(args.get("name", ""))
        rel = _compact_inline(args.get("path", ""))
        if target and rel:
            return f"skill({target}, {rel})"
        return f"skill({target})" if target else "skill"

    if name == "subagent":
        sid = _compact_inline(args.get("session_id", ""), 48)
        if args.get("status_only") is True:
            return f"status_only session_id={sid}" if sid else "status_only"
        parts = []
        if sid:
            parts.append(f"session_id={sid}")
        title = _compact_inline(args.get("title", ""), 48)
        prompt = _compact_inline(args.get("prompt", ""), 50)
        if title:
            parts.append(f'title="{title}"')
        elif prompt:
            parts.append(f'prompt="{prompt}"')
        elif sid:
            parts.append("resume")
        model = _compact_inline(args.get("model", ""), 48)
        if model:
            parts.append(f'model="{model}"')
        effort = _compact_inline(args.get("effort", ""), 16)
        if effort:
            parts.append(f'effort="{effort}"')
        ws = _compact_inline(args.get("workspace_dir", ""), 48)
        if ws:
            parts.append(f'ws="{ws}"')
        if args.get("run_in_background") is True:
            parts.append("bg=True")
        return _compact_inline(" | ".join(parts)) if parts else "manual"

    return _compact_inline(json.dumps(args, ensure_ascii=False))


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
    effort = entry.get("effort", "") or DEFAULT_EFFORT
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
    head_parts.append(f"默认 effort: `{effort}`")

    header = f'- `"{model_id}"`'
    if head_parts:
        header += f" — {' | '.join(head_parts)}"
    if modalities is None:
        reason = "目录未收录该模型" if catalog_ready else "目录暂不可用"
        header += f"（{reason}）"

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
        models_section = "[subagents.yaml 当前未配置可用模型，无法新建子会话]"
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
    skills_doc = format_skills_doc()
    skills_section = (
        "\n\n### 可用 `skills`（按名称传入 `skills` 参数启用）\n"
        f"{skills_doc}"
        if skills_doc
        else ""
    )
    mcp_doc = format_mcp_doc()
    mcp_section = (
        "\n\n### 可用 `mcp` Servers（按整组名称传入 `mcp` 参数启用）\n"
        f"{mcp_doc}"
        if mcp_doc
        else ""
    )

    return (
        "# Subagent 委派手册\n\n"
        "## 1. 可用 `model` 清单\n"
        f"{models_section}\n\n"
        "## 2. 可选 `tools`、`skills`、`mcp` 与本地环境规则\n"
        f"{tools_doc}"
        f"{skills_section}"
        f"{mcp_section}\n\n"
        "- **本地宿主机执行与工作区**：`shell` 在子会话工作区内执行（Windows 为 PowerShell 7，Linux 为 Bash）；"
        "`read` / `write` / `edit` 恒定作用于子会话宿主机工作区。`workspace_dir` 新建留空时继承当前父会话工作区，"
        "也可传独立目录（相对路径以父会话工作区为基准解析，须为已存在目录）。\n"
        "- **思考强度 `effort`**：支持 OpenRouter 7 档（`max` / `xhigh` / `high` / `medium` / `low` / `minimal` / `none`）；"
        "新建留空时采用 `subagents.yaml` 预设或默认 `medium`，追问/续跑留空保持不变（不支持 `default`）。\n"
        "- **文件交接与并发写集**：跨会话交接产物须保存在工作区内并使用**工作区相对路径**（如 `\"out/plot.png\"`），"
        "勿遗留在系统临时目录；并行派发多个写操作子会话时须划分互不重叠的文件修改范围。\n\n"
        "## 3. 委派纪律与调用模式\n"
        "- **上下文隔离**：新建子会话看不到当前对话历史，`prompt` 须自包含（明确目标范围、输入路径与期望输出）；"
        "能用 `read` 或终端单步直接确认的简单操作勿过度委派。\n"
        "- **调用模式**：\n"
        "  1. **新建**：`session_id` 留空，必传 `prompt` 与 `model`，按需传 `effort`、`workspace_dir`、`tools`（默认空列表）、`skills`（默认空列表）、`mcp`（默认空列表）、`system_prompt`、`title`。\n"
        "  2. **追问**：传已有 `session_id` 与新 `prompt`（`effort` / `workspace_dir` / `tools` / `skills` / `mcp` / `system_prompt` 不传则沿用原配置；历史 `baseline_effort` 为空的旧会话不可修改 `effort`）。\n"
        "  3. **续跑**：返回 `status: max_steps` 或瞬态 `status: error` 时，传 `session_id` 且 `prompt` 留空原地续跑；对已完结会话传空 `prompt` 幂等返回原结论。\n"
        "  4. **接力（`status: handoff`）**：子会话达上下文水位后自动静态创建预装现场的接力会话 `next_session_id`，传 `session_id=\"<next_session_id>\"` 与非空 `prompt` 继续推进。\n\n"
        "## 4. 同步等待与后台异步\n"
        "- **前台同步（默认 `run_in_background=False`）**：阻塞等待子会话静默后返回结论；当前会话被中止时取消信号同步穿透至子会话。\n"
        "- **后台异步（`run_in_background=True`）**：立即返回 `status: async_launched`，子会话独立运行（不受当前会话中止影响），"
        "静默后系统自动投递 `<subagent_notification>` 唤醒当前会话，**无需轮询**——派发后请处理其他不重叠工作或直接结束当前回合等待通知。\n"
        "- **运行中追加与只读诊断**：对忙碌子会话传 `prompt` + `run_in_background=True` 将指令入队（返回 `status: queued`，配置项不变更）；"
        "`status_only=True` 零副作用只读查询实时状态（仅用于诊断，勿用于轮询等待）。"
    )


def _extract_last_text(session: Session) -> str:
    blocks = session.ui_messages[-1].get("blocks", []) if session.ui_messages else []
    text_blocks = [
        b["content"]
        for b in blocks
        if b["type"] == "text" and isinstance(b.get("content"), str) and b["content"].strip()
    ]
    return text_blocks[-1] if text_blocks else ""


def describe_result(session: Session) -> tuple[str, str]:
    """返回已静默会话的 (status, 正文)，供工具回执与后台完工通知共用"""
    interrupt = session.get_interrupt()

    if interrupt is None:
        body = _extract_last_text(session) or "[子会话已执行完毕，未输出正文内容]"
        if queue.list_items(session.id):
            return "max_steps", (
                "[队列中有待消费消息或子任务通知（连续自动唤醒已达上限），子会话尚未收尾]\n"
                f'如需继续汇总，请调用 subagent(session_id="{session.id}")（prompt 留空）。'
                f"以下为暂停前的阶段性输出：\n\n{body}"
            )
        return "completed", body

    reason = interrupt["reason"]
    if reason == "handoff":
        next_id = interrupt.get("next_session_id", "")
        summary = _extract_last_text(session) or "[该子会话未输出文字交接摘要，请结合工作区文件或接力会话核实当前现场]"
        if next_id:
            guide = (
                f"[子会话已达上下文水位上限，已静态创建接力会话 `{next_id}`（预装交接摘要与文件足迹，尚未启动）]\n"
                f"next_session_id: {next_id}\n"
                f'继续推进剩余工作请调用 subagent(session_id="{next_id}", prompt="...")'
                "（后台异步可加 run_in_background=True）；若仅需在原会话补充提问，可对原 session_id 传非空 prompt。"
            )
        else:
            guide = "[子会话已达上下文水位上限并输出交接总结]"
        body = f"{guide}\n\n---\n\n{summary}"
    elif reason == "max_steps":
        body = (
            "[已达单次最大步数上限，子会话暂停]\n"
            f'原地续跑请调用 subagent(session_id="{session.id}")（prompt 留空）；'
            "如需调整方向可传入新 prompt，或结合当前进展向调用方反馈。"
        )
    elif reason == "error":
        detail = interrupt.get("detail", "")
        body = (
            f"[子会话请求或配置异常] {detail}\n"
            f'若属瞬态故障，可调用 subagent(session_id="{session.id}")（prompt 留空）原地重试；'
            "若属确定性配置或参数错误，请勿盲目重试，改用其他可行方案或向调用方上报异常。"
        )
    else:
        body = "[子会话已被外部中止] 请勿擅自自动重跑该子会话；请结合当前进展向调用方确认后续安排。"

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
            summary = _summarize_running_tool(block["name"], block.get("args"))
            return f"[正在执行工具] {block['name']}: {summary}" if summary else f"[正在执行工具] {block['name']}"
        if block["type"] == "text" and isinstance(block.get("content"), str) and block["content"].strip():
            return f"[最近正文] {_tail(block['content'])}"
    return "[暂无可展示的输出]"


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
    return ToolError(f"{ERROR_PREFIX}未找到子会话 '{session_id}'，请核对 session_id。")


def _read_status(session_id: str) -> str:
    """status_only：纯只读，不启动、不弹中断、不改归属"""
    if not session_id:
        return ToolError(f"{ERROR_PREFIX}status_only=True 需要传入已存在的 session_id。")
    target_id = _find_session_id(session_id)
    if target_id is None:
        return _not_found(session_id)
    session = Session.load(target_id)
    if kernel.is_running(target_id):
        return _report(target_id, "running", _describe_progress(session))
    status, body = describe_result(session)
    if kernel.has_pending_jobs(target_id):
        body += "\n\n[提示：该子会话仍有后台后代任务运行中，最终结论可能更新]"
    return _report(target_id, status, body)


def _follow_up_busy(target_id: str, caller_id: str, prompt: str, run_in_background: bool) -> str:
    """目标忙碌时：后台追问只入队，其余拒绝"""
    if not run_in_background:
        return ToolError(
            f"{ERROR_PREFIX}目标会话 '{target_id}' 正在运行中，无法同步并发调用；"
            "追加指令请传 run_in_background=True，只读查看进度请传 status_only=True。"
        )
    if not prompt:
        return _report(target_id, "running", "该子会话正在运行中，无需重复启动；静默后若归属当前会话将自动投递通知。")
    if caller_id:
        kernel.register_background_job(target_id, caller_id)
    kernel.submit(target_id, {"kind": "user", "content": prompt})
    return _report(
        target_id,
        "queued",
        "指令已排入运行中子会话的待处理队列（本次仅入队消息，effort / workspace_dir / tools / skills / mcp / system_prompt / title 不变更）。子会话静默后将自动投递通知，请勿轮询。",
    )


def _launch(session: Session, caller_id: str) -> str:
    kernel.launch_background(session, caller_id)
    return _report(
        session.id,
        "async_launched",
        "子会话已在后台启动，静默后系统将自动投递 <subagent_notification> 唤醒当前会话。请勿轮询或重复执行该子任务，可继续处理其他不重叠工作或直接结束当前回合等待通知。",
    )


async def _preflight(session: Session) -> str | None:
    """后台启动前校验模型模态，避免刚启动就只能靠通知报错"""
    try:
        await asyncio.to_thread(kernel.build_request, session)
    except Exception as e:
        msg = str(e).removeprefix(ERROR_PREFIX)
        return ToolError(f"{ERROR_PREFIX}子会话未启动（前置校验未通过）：{msg}")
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


def _resolve_subagent_workspace_dir(
    raw: str,
    parent_workspace_dir: str,
) -> tuple[str | None, str | None]:
    """解析并校验 subagent 显式传入的 workspace_dir（相对路径基于当前父会话 workspace_dir 解析）"""
    p = Path(raw).expanduser()
    target = p.resolve() if p.is_absolute() else (Path(parent_workspace_dir) / p).resolve()
    if not target.exists():
        return None, ToolError(f"{ERROR_PREFIX}workspace_dir 目录不存在：{target}")
    if not target.is_dir():
        return None, ToolError(f"{ERROR_PREFIX}workspace_dir 不是目录：{target}")
    return str(target), None


def create_subagent_tool(workspace_dir: str, session_id: str = ""):
    parent_workspace_dir = workspace_dir
    caller_id = session_id

    async def subagent(
        prompt: str = "",
        session_id: str = "",
        title: str = "",
        system_prompt: str | None = None,
        tools: list[str] | None = None,
        skills: list[str] | None = None,
        mcp: list[str] | None = None,
        model: str = "",
        effort: str = "",
        workspace_dir: str = "",
        run_in_background: bool = False,
        status_only: bool = False,
    ) -> str:
        """创建或驱动独立子会话（Subagent）执行子任务，仅回传最终状态与结论。

        子会话拥有独立上下文，看不到当前对话历史。首次委派前若未知可用 `model`、`tools`、`skills`、`mcp` 环境规则或调用模式，请先空参调用 `subagent()` 获取手册。

        Args:
            prompt (str, optional): 任务指令或追问内容；查阅手册或中断续跑时留空。
            session_id (str, optional): 目标子会话 ID；新建子会话或查阅手册时留空。
            title (str, optional): 子会话简短标题。
            system_prompt (str, optional): 子会话系统提示词（新建默认空；唤醒不传则保持不变）。
            tools (list[str], optional): 启用的内置工具列表（read / write / edit / shell / subagent，工具名须精确匹配；新建默认无工具；唤醒不传则保持不变）。
            skills (list[str], optional): 启用的技能名称列表（按名称精确选择，须来自当前可用 skills；新建默认空；唤醒已有子会话不传则保持不变）。
            mcp (list[str], optional): 启用的 MCP Server 名称列表（按整组挂载，新建默认空；唤醒已有子会话不传则保持不变）。
            model (str, optional): 模型 ID（新建必填，仅新建时生效）。
            effort (str, optional): 思考强度档位（`max` / `xhigh` / `high` / `medium` / `low` / `minimal` / `none`）；新建留空时采用 `subagents.yaml` 预设或默认 `medium`，唤醒已有子会话留空时保持不变。
            workspace_dir (str, optional): 子会话工作区目录路径（决定 `read` / `write` / `edit` 相对路径根目录与 `shell` 默认工作目录）；新建留空时继承当前父会话工作区，唤醒已有子会话留空时保持不变。
            run_in_background (bool, optional): 后台异步运行，默认 False（同步阻塞等待）。为 True 时立即返回，静默后系统自动投递通知唤醒当前会话；目标忙碌时将 `prompt` 入队追加。
            status_only (bool, optional): 为 True 时零副作用只读查询 `session_id` 当前进度或结论。
        """
        session_id = session_id.strip()
        model = model.strip()
        effort = effort.strip()
        workspace_dir = workspace_dir.strip()

        if status_only:
            return _read_status(session_id)

        is_empty_call = (
            not prompt
            and not session_id
            and not title.strip()
            and system_prompt is None
            and tools is None
            and skills is None
            and mcp is None
            and not model
            and not effort
            and not workspace_dir
            and not run_in_background
        )
        if is_empty_call:
            try:
                return await asyncio.to_thread(build_subagent_manual, subagent)
            except (ValueError, RuntimeError, OSError) as e:
                return ToolError(f"{ERROR_PREFIX}{e}")

        if not session_id and not prompt:
            return ToolError(f"{ERROR_PREFIX}新建子会话时 prompt 不能为空（查阅手册请空参调用 subagent()）。")

        if effort and effort not in VALID_EFFORTS:
            return ToolError(
                f"{ERROR_PREFIX}effort={effort!r} 非法（合法值：{list(VALID_EFFORTS)}）。"
            )

        resolved_workspace_dir: str | None = None
        if workspace_dir:
            resolved_workspace_dir, ws_error = _resolve_subagent_workspace_dir(
                workspace_dir, parent_workspace_dir
            )
            if ws_error:
                return ws_error

        if tools is not None:
            try:
                tools = validate_tool_names(tools)
            except (ValueError, RuntimeError, OSError) as e:
                return ToolError(f"{ERROR_PREFIX}{e}")

        if skills is not None:
            try:
                skills = await asyncio.to_thread(validate_skill_names, skills)
            except (ValueError, RuntimeError, OSError) as e:
                return ToolError(f"{ERROR_PREFIX}{e}")

        if mcp is not None:
            try:
                mcp = await asyncio.to_thread(validate_mcp_servers, mcp)
            except (ValueError, RuntimeError, OSError) as e:
                return ToolError(f"{ERROR_PREFIX}{e}")

        if not session_id:
            subagent_map = get_subagents()
            if not subagent_map:
                return ToolError(f"{ERROR_PREFIX}subagents.yaml 未配置任何可用模型，无法创建子会话（配置保存后无需重启即可生效）。")
            if model not in subagent_map:
                return ToolError(
                    f"{ERROR_PREFIX}model={model!r} 未在 subagents.yaml 中配置（当前可用：{list(subagent_map)}）；"
                    "如需查看各模型模态、上下文窗口与定价详情，请空参调用 subagent()。"
                )

            resolved_effort = effort or subagent_map[model]["effort"] or DEFAULT_EFFORT
            target_workspace = (
                resolved_workspace_dir
                if resolved_workspace_dir is not None
                else parent_workspace_dir
            )

            cfg = {
                "workspace_dir": target_workspace,
                "model": subagent_map[model]["model"],
                "provider": subagent_map[model]["provider"],
                "effort": resolved_effort,
                "tools": list(tools) if tools is not None else [],
                "skills": list(skills) if skills is not None else [],
                "mcp": list(mcp) if mcp is not None else [],
                "system_prompt": system_prompt if system_prompt is not None else "",
            }
            try:
                session = await asyncio.to_thread(Session.create, cfg, title.strip())
            except (ValueError, RuntimeError, OSError) as e:
                return ToolError(f"{ERROR_PREFIX}{e}")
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
            return ToolError(f"{ERROR_PREFIX}目标会话 '{target_id}' 为当前会话自身或上游等待链中的祖先会话，拒绝调用（防止环路死锁）。")
        if kernel.is_busy(target_id):
            return _follow_up_busy(target_id, caller_id, prompt, run_in_background)

        session = Session.load(target_id)
        if not prompt and _is_finished(session):
            return format_subagent_result(session)

        updates: dict = {}
        if resolved_workspace_dir is not None:
            updates["workspace_dir"] = resolved_workspace_dir
        if title.strip():
            updates["title"] = title.strip()
        if system_prompt is not None:
            updates["system_prompt"] = system_prompt
        if tools is not None:
            updates["tools"] = list(tools)
        if skills is not None:
            updates["skills"] = list(skills)
        if mcp is not None:
            updates["mcp"] = list(mcp)
        if effort:
            if session.meta.get("baseline_effort", "") == "":
                return ToolError(
                    f"{ERROR_PREFIX}该子会话 baseline_effort 为空（历史旧存档），effort 已锁定不可修改。"
                )
            updates["effort"] = effort

        if updates:
            # 仅在内存中套用新配置做校验，通过后才落盘
            orig_meta = dict(session.meta)
            mem_updates = {
                k: v
                for k, v in updates.items()
                if k not in ("effort", "baseline_effort", "total_cost")
            }
            session.meta.update(mem_updates)
            error = await _preflight(session)
            session.meta = orig_meta
            if error:
                return error

        # 上面的 await 期间会话可能已被唤醒：重新核对并读取最新存档，此后到启动前不再 await
        if kernel.is_busy(target_id):
            return _follow_up_busy(target_id, caller_id, prompt, run_in_background)
        session = Session.load(target_id)
        if not prompt and _is_finished(session):
            return format_subagent_result(session)
        if updates:
            if "effort" in updates and session.meta.get("baseline_effort", "") == "":
                return ToolError(
                    f"{ERROR_PREFIX}该子会话 baseline_effort 为空（历史旧存档），effort 已锁定不可修改。"
                )
            try:
                session.update_config(updates)
            except (ValueError, RuntimeError, OSError) as e:
                return ToolError(f"{ERROR_PREFIX}{e}")
        if prompt:
            session.add_user_message(prompt)
        else:
            session.pop_interrupt()

        if run_in_background:
            return _launch(session, caller_id)
        return await _await_child(session, caller_id)

    return subagent
