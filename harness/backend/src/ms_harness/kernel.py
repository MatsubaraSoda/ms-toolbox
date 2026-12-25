import asyncio
import functools
import inspect
import json
import time
import traceback

from ms_harness import llm, queue, retry
from ms_harness.config import get_harness_config
from ms_harness.handoff import (
    HANDOFF_CANCELLED_TOOL_RESULT,
    HANDOFF_SUMMARY_PROMPT,
    compute_active_handoff_limit,
    create_handoff_session,
    get_session_context_tokens,
)
from ms_harness.llm import (
    fetch_llm,
    get_model_modalities,
    strip_unsupported_images,
)
from ms_harness.session import Session, make_default_title
from ms_harness.tool_stream import ToolCallThrottle
from ms_harness.tools.utils import ToolError, ToolResult
from ms_harness.usage import accumulate_usage

# 全局活跃会话进程表（session_id -> asyncio.Task）
running_tasks: dict[str, asyncio.Task] = {}

# 活跃会话流式内存草稿与单调递增序号（session_id -> draft dict / int）
# 草稿形如 {"thought", "text"}，生成工具调用时另有按 index 排序的 "tool_calls"
_session_drafts: dict[str, dict] = {}
_session_seqs: dict[str, int] = {}
# 正在自动重试 LLM 请求的会话（session_id -> {"attempt", "max_attempts"}）
_session_retries: dict[str, dict[str, int]] = {}

# 连续无用户输入时，notification 自动唤醒的次数上限（防自激）
MAX_AUTO_WAKES = 8
_auto_wakes: dict[str, int] = {}

# 后台子会话归属（child_id -> parent_id）：子会话静默时向父会话投递一次完工通知。仅存内存
background_jobs: dict[str, str] = {}
# 同步等待链（child_id -> caller_id）：调用方正阻塞在工具里等待该子会话静默
sync_callers: dict[str, str] = {}

# 同步等待中的会话空闲等待后代时挂起的唤醒器（仅供 stop 提前结束等待）
_idle_waiters: dict[str, asyncio.Future] = {}

# 同步入口调度出的广播任务（持有强引用防止被回收）
_background_broadcasts: set[asyncio.Task] = set()

# 已挂载的外壳层事件监听器列表
_listeners: list[dict] = []


def _accepts_positional_args(fn, count: int) -> bool:
    params = inspect.signature(fn).parameters.values()
    positional = [
        p for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
    return has_varargs or len(positional) >= count


def _next_seq(session_id: str) -> int:
    seq = _session_seqs.get(session_id, 0) + 1
    _session_seqs[session_id] = seq
    return seq


def _clear_draft(session_id: str):
    _session_drafts.pop(session_id, None)


def _merge_tool_call(draft: dict, payload: dict):
    calls = draft.setdefault("tool_calls", [])
    call = next((c for c in calls if c["index"] == payload["index"]), None)
    if call is None:
        call = {"index": payload["index"], "call_id": "", "name": "", "args_text": ""}
        calls.append(call)
        calls.sort(key=lambda c: c["index"])
    call["call_id"] = payload["call_id"] or call["call_id"]
    call["name"] = payload["name"] or call["name"]
    call["args_text"] += payload["delta"]


def _keep_draft_tool_calls(session_id: str, calls: list[dict]):
    """草稿只保留尚未转正的工具调用；一个不剩则整个清除"""
    if calls:
        _session_drafts[session_id] = {"thought": "", "text": "", "tool_calls": calls}
    else:
        _clear_draft(session_id)


def _promote_draft_tool(session_id: str, tool_call: dict):
    """工具块写入 ui_messages 时同步移出草稿，两边合起来每个调用始终恰好出现一次"""
    calls = (_session_drafts.get(session_id) or {}).get("tool_calls")
    if not calls:
        return
    done = next((c for c in calls if c["call_id"] == tool_call["id"]), None) or next(
        (c for c in calls if c["index"] == tool_call.get("index")), None
    )
    _keep_draft_tool_calls(session_id, [c for c in calls if c is not done])


def get_draft(session_id: str) -> tuple[dict | None, int]:
    """返回指定会话当前未落盘的流式草稿副本与最新序号"""
    draft = _session_drafts.get(session_id)
    seq = _session_seqs.get(session_id, 0)
    if draft is None:
        return None, seq
    copied = dict(draft)
    if "tool_calls" in copied:
        copied["tool_calls"] = [dict(c) for c in copied["tool_calls"]]
    return copied, seq


def get_retry(session_id: str) -> dict[str, int] | None:
    """返回指定会话当前的自动重试状态，未在重试时为 None"""
    state = _session_retries.get(session_id)
    return dict(state) if state else None


async def _set_retry(session_id: str, state: dict[str, int] | None):
    """更新重试状态并广播；状态未变化时不发事件"""
    if _session_retries.get(session_id) == state:
        return
    if state is None:
        del _session_retries[session_id]
    else:
        _session_retries[session_id] = state
    for listener in _listeners:
        if listener.get("on_retry_change"):
            await listener["on_retry_change"](
                session_id, get_retry(session_id), _session_seqs.get(session_id, 0)
            )


def clear_session_state(session_id: str):
    """清理指定会话的内存状态与待处理队列（供删除会话时调用）"""
    queue.clear(session_id)
    for child_id, parent_id in list(background_jobs.items()):
        if parent_id == session_id:
            background_jobs.pop(child_id, None)
    # 被删会话不投递通知；等待它的父会话若因此结束，也不能谎报 completed
    parent_id = background_jobs.pop(session_id, None)
    if parent_id:
        _settle_background_job(parent_id, orphaned=True)
    _auto_wakes.pop(session_id, None)
    _session_drafts.pop(session_id, None)
    _session_seqs.pop(session_id, None)
    _session_retries.pop(session_id, None)


def add_listener(
    on_running_change=None, on_update=None, on_delta=None, on_queue_change=None,
    on_retry_change=None,
):
    """注册外壳层状态监听回调（广播运行集变更、消息落盘、流式增量、队列与重试状态变动）"""
    _listeners.append({
        "on_retry_change": on_retry_change,
        "on_queue_change": on_queue_change,
        "on_running_change": on_running_change,
        "on_update": on_update,
        "on_delta": on_delta,
        "delta_takes_seq": _accepts_positional_args(on_delta, 4) if on_delta else False,
    })


async def _notify_running_change():
    for listener in _listeners:
        if listener["on_running_change"]:
            await listener["on_running_change"]()


async def _notify_update(session: Session):
    for listener in _listeners:
        if listener["on_update"]:
            await listener["on_update"](session)


async def _notify_delta(session_id: str, block_type: str, delta: str | dict, seq: int):
    for listener in _listeners:
        if listener["on_delta"]:
            if listener["delta_takes_seq"]:
                await listener["on_delta"](session_id, block_type, delta, seq)
            else:
                await listener["on_delta"](session_id, block_type, delta)


async def _notify_queue(session_id: str):
    for listener in _listeners:
        if listener.get("on_queue_change"):
            await listener["on_queue_change"](session_id, queue.list_items(session_id))


def _schedule(coro):
    task = asyncio.get_running_loop().create_task(coro)
    _background_broadcasts.add(task)
    task.add_done_callback(_background_broadcasts.discard)


def _schedule_queue_broadcast(session_id: str):
    _schedule(_notify_queue(session_id))


def add_sync_caller(child_id: str, caller_id: str):
    """登记同步等待链；忙碌集合随之变化，需广播"""
    sync_callers[child_id] = caller_id
    _schedule(_notify_running_change())


def remove_sync_caller(child_id: str):
    sync_callers.pop(child_id, None)
    _schedule(_notify_running_change())


def reset_auto_wakes(session_id: str):
    _auto_wakes.pop(session_id, None)


def rewind_session(session: Session, ui_index: int) -> tuple[str, list[dict]]:
    """回溯会话并丢弃旧时间线遗留物：排队项，以及派发记录已被截掉的后台归属。

    返回被回溯用户消息的 (原文, assets)。调用方须保证会话不忙碌。
    """
    content, assets = session.rewind(ui_index)
    queue.clear(session.id)
    reset_auto_wakes(session.id)

    # 只有 async_launched / queued 回执代表一次后台派发
    dispatched = set()
    for message in session.ui_messages:
        for block in message.get("blocks", []):
            if block["type"] == "tool" and block["name"] == "subagent":
                lines = str(block.get("result", "")).split("\n", 2)
                if lines[1:2] in (["status: async_launched"], ["status: queued"]):
                    dispatched.add(lines[0].removeprefix("session_id: "))
    for child_id, parent_id in list(background_jobs.items()):
        if parent_id == session.id and child_id not in dispatched:
            # 直接移除、不结算：回溯不应让本会话向它的上级投递通知
            del background_jobs[child_id]

    _schedule_queue_broadcast(session.id)
    return content, assets


def submit(session_id: str, item: dict) -> dict:
    """统一入口：同步入队 → 广播 → 按唤醒规则启动，返回规范化后的队列项"""
    stored = queue.enqueue(session_id, item)
    _schedule_queue_broadcast(session_id)
    _wake(session_id, by_user=stored["kind"] == "user")
    if stored["kind"] == "notification":
        # 通知没能唤醒它（中断态或达唤醒上限）时，不能让它挂着的后台归属永久悬空
        _settle_background_job(session_id)
    return stored


def withdraw(session_id: str, item_id: str) -> dict | None:
    """撤回尚未消费的队列项；已消费返回 None"""
    item = queue.withdraw(session_id, item_id)
    if item is not None:
        _schedule_queue_broadcast(session_id)
    return item


def _wake(session_id: str, by_user: bool):
    """空闲会话的唤醒判定。user 总是启动；notification 受中断态与连续次数限制"""
    if by_user:
        _auto_wakes.pop(session_id, None)
    if is_running(session_id):
        return
    session = Session.load(session_id)
    if not by_user:
        count = _auto_wakes.get(session_id, 0)
        if session.get_interrupt() is not None or count >= MAX_AUTO_WAKES:
            return
        _auto_wakes[session_id] = count + 1
    start(session)


def continue_session(session: Session) -> bool:
    """手动继续：弹出中断块续跑；无中断但队列非空时也启动消费。

    停在 handoff 中断且队列为空时，当前会话本轮已闭合结束，不盲目弹出中断发起空续跑请求。
    """
    if is_running(session.id):
        return False
    interrupt = session.get_interrupt()
    has_queued = bool(queue.list_items(session.id))
    if interrupt is not None and interrupt.get("reason") == "handoff" and not has_queued:
        return False
    if session.pop_interrupt() is None and not has_queued:
        return False
    _auto_wakes.pop(session.id, None)
    start(session)
    return True


def has_pending_jobs(session_id: str) -> bool:
    """该会话是否还有尚未结算的后台子任务"""
    return session_id in background_jobs.values()


def is_busy(session_id: str) -> bool:
    """运行中，或正被某个调用方同步等待（可能暂时空闲、等待自己的后台子任务）"""
    return is_running(session_id) or session_id in sync_callers


def is_ancestor(target_id: str, session_id: str) -> bool:
    """target 是否为 session 自身，或沿后台归属 / 同步等待链可达的祖先（调用它会成环）"""
    pending, seen = [session_id], set()
    while pending:
        current = pending.pop()
        if current == target_id:
            return True
        if current and current not in seen:
            seen.add(current)
            pending += [background_jobs.get(current), sync_callers.get(current)]
    return False


def register_background_job(child_id: str, parent_id: str):
    """登记或转移后台归属；原归属方若因此不再有未完子任务，一并结算"""
    previous = background_jobs.get(child_id)
    background_jobs[child_id] = parent_id
    if previous and previous != parent_id:
        _settle_background_job(previous)


def release_background_job(child_id: str):
    """撤销后台归属（不投递通知），并结算原归属方"""
    previous = background_jobs.pop(child_id, None)
    if previous:
        _settle_background_job(previous)


def launch_background(session: Session, parent_id: str):
    """以后台任务启动子会话：不被调用方 await，因此天然不受其 Stop 影响"""
    _auto_wakes.pop(session.id, None)
    if parent_id:
        register_background_job(session.id, parent_id)
    start(session)


def _settle_background_job(child_id: str, crashed: bool = False, orphaned: bool = False):
    """子会话静默时投递完工通知。全程同步，可安全地在任务收尾段内调用。

    orphaned 表示它等待的后台子任务被删除，结论未经汇总。

    静默 = 未在运行，且（停在中断态 / 异常退出，或自己没有未结算的后台子任务）。
    """
    if child_id not in background_jobs or is_running(child_id):
        return
    try:
        child = Session.load(child_id)
        if not crashed and child.get_interrupt() is None and has_pending_jobs(child_id):
            return
        parent_id = background_jobs.pop(child_id)

        from ms_harness.tools.subagent import describe_result

        status, body = describe_result(child)
        if crashed and child.get_interrupt() is None:
            status, body = "error", "子会话任务异常退出，结果不完整。请停下来向我汇报。"
        elif orphaned and status == "completed":
            status = "stopped"
            body = (
                "该会话等待的后台子任务已被我删除，未能汇总。请不要擅自重跑，"
                f"结合以下中间结论停下来向我确认下一步安排。\n\n{body}"
            )
        submit(parent_id, {
            "kind": "notification",
            "child_session_id": child_id,
            "child_title": child.meta.get("title") or make_default_title(child_id),
            "status": status,
            "content": (
                f'<subagent_notification session_id="{child_id}" status="{status}">\n'
                "[系统自动投递的后台子会话完工通知，非用户发言]\n\n"
                f"{body}\n"
                "</subagent_notification>"
            ),
        })
    except FileNotFoundError:
        # 父会话或子会话已删除：丢弃
        background_jobs.pop(child_id, None)
    except Exception:
        traceback.print_exc()


def _mark_stopped(session: Session) -> bool:
    """为被停止但尚未写中断块的会话补记 stopped"""
    if (
        not session.ui_messages
        or session.ui_messages[-1].get("role") != "assistant"
        or session.get_interrupt() is not None
    ):
        return False
    session.ui_messages[-1]["blocks"].append({"type": "interrupt", "reason": "stopped"})
    session.save_messages()
    return True


def _is_resumable(session: Session) -> bool:
    """未吸纳到任何队列项时，判断是否仍有可请求的内容（排队项可能在启动前已被撤回）"""
    if not session.api_messages or not session.ui_messages:
        return False
    if session.ui_messages[-1]["role"] != "assistant" or session.get_interrupt() is not None:
        return False
    last = session.api_messages[-1]
    return last["role"] != "assistant" or bool(last.get("tool_calls"))


def is_running(session_id: str) -> bool:
    """判断指定会话当前是否正在运行中"""
    return session_id in running_tasks


def get_running_sessions() -> list[str]:
    """返回当前所有正在运行的 session_id 列表"""
    return list(running_tasks)


def get_busy_sessions() -> list[str]:
    """返回所有忙碌（运行中或被同步等待）的 session_id，供外壳锁定"""
    return list(dict.fromkeys([*running_tasks, *sync_callers]))


def stop(session_id: str):
    """向指定会话发送取消信号；空闲但被同步等待时，记 stopped 并结束等待"""
    task = running_tasks.get(session_id)
    if task:
        task.cancel()
    elif session_id in sync_callers:
        session = Session.load(session_id)
        if _mark_stopped(session):
            _schedule(_notify_update(session))
        waiter = _idle_waiters.get(session_id)
        if waiter and not waiter.done():
            waiter.set_result(None)


def build_request(session: Session) -> tuple[dict, dict, bool]:
    """根据当前会话 meta 配置，校验模型模态能力并动态组装请求体外壳与工具映射表"""
    from ms_harness.tools import build_tools

    meta = session.meta
    model_id = meta["model"]
    modalities = get_model_modalities(model_id)
    supports_image = "image" in modalities

    body = {"model": model_id}

    if "openrouter.ai" in get_harness_config()["url"]:
        body["session_id"] = session.id
        if meta["provider"]:
            body["provider"] = {
                "order": [meta["provider"]],
                "allow_fallbacks": False,
            }
        baseline_effort = meta.get("baseline_effort", "")
        if baseline_effort:
            body["reasoning"] = {"effort": baseline_effort}
        # Anthropic Claude 显式缓存特别处理：
        # 与 OpenAI / Gemini 默认自动开启隐式缓存不同，Claude 全系列（含 Anthropic 官方、Google Vertex、
        # Bedrock、Azure 等渠道）默认关闭缓存，必须显式声明 cache_control 才会写入并复用前缀 KV 缓存。
        # OpenRouter 支持专门针对 Claude 模型（含 ~anthropic/ 动态别名）在请求体顶层注入 cache_control，
        # 由网关自动将断点打在末尾可缓存块上并随多轮对话推进（默认 5 分钟 TTL，不污染通用 api_messages）。
        if model_id.lstrip("~").startswith("anthropic/"):
            body["cache_control"] = {"type": "ephemeral"}

    tools, tool_map = build_tools(
        tool_names=meta["tools"],
        container_id=session.id,
        pwsh_outputs_dir=session.pwsh_outputs_dir,
        bash_outputs_dir=session.bash_outputs_dir,
        workspace_dir=meta["workspace_dir"],
        model_id=model_id,
        supports_image=supports_image,
    )
    if tools:
        body["tools"] = tools

    return body, tool_map, supports_image


async def _request_step(
    session: Session, request_body: dict, on_delta=None
) -> tuple[dict, list[dict], int | None, dict]:
    """发起一步模型请求并验货，瞬态故障按指数退避自动重试。

    返回 (assistant message, 已解析的工具参数, 思考秒数, response_body)；确定性错误或重试耗尽时抛出最后一次异常。
    此阶段不写协议轨、不执行工具，重发同一请求是幂等的。
    """
    on_delta_takes_seq = _accepts_positional_args(on_delta, 3) if on_delta else False
    attempt = 0

    while True:
        thought_start: float | None = None
        thought_end: float | None = None
        stream_lock = asyncio.Lock()

        # 草稿与序号只在下发时推进：快照里的 draft 恰好对应 draft_seq，节流缓冲中的内容不会重复
        async def publish(block_type: str, delta: str | dict):
            draft = _session_drafts.setdefault(session.id, {"thought": "", "text": ""})
            if block_type == "tool_call":
                _merge_tool_call(draft, delta)
            elif block_type in draft:
                draft[block_type] += delta
            seq = _next_seq(session.id)

            if on_delta:
                if on_delta_takes_seq:
                    await on_delta(block_type, delta, seq)
                else:
                    await on_delta(block_type, delta)

        tool_throttle = ToolCallThrottle(functools.partial(publish, "tool_call"), stream_lock)

        async def wrapped_on_delta(block_type: str, delta: str | dict):
            nonlocal thought_start, thought_end
            if not delta:
                return
            if llm.STREAM:
                if block_type == "thought" and thought_start is None:
                    thought_start = time.monotonic()
                elif block_type != "thought" and thought_start is not None and thought_end is None:
                    thought_end = time.monotonic()

            # 重试后重新收到有效流：撤掉重试提示
            await _set_retry(session.id, None)
            if block_type == "tool_call":
                await tool_throttle.feed(delta)
            else:
                async with stream_lock:
                    await publish(block_type, delta)

        try:
            response_body = await fetch_llm(request_body, on_delta=wrapped_on_delta)
            await tool_throttle.flush()
            stream_thought_seconds = response_body.pop("_thought_seconds", None)
            if thought_start is not None and thought_end is None:
                thought_end = time.monotonic()

            # 拿到响应后第一时间落盘，防止后续解析字段报错导致丢失现场
            session.save_http(request_body, response_body)

            # 1. 拦截最外层错误（如 429 限流、401 鉴权失败等）
            if "error" in response_body:
                raise retry.upstream_error(response_body["error"])

            # 2. 拦截生成中途错误（如上游 502 断流，错误藏在 choices[0] 里）
            choice = response_body["choices"][0]
            if "error" in choice or choice.get("finish_reason") == "error":
                raise retry.upstream_error(
                    choice.get("error"), "上游生成中途异常中断", transient_if_unknown=True
                )

            msg = choice["message"]

            # 3. 先验货：提前解析所有工具参数，防止半截坏 JSON 混入后续的 api_messages 和 UI
            parsed_args_list = [
                json.loads(tc["function"]["arguments"])
                for tc in msg.get("tool_calls") or []
            ]
        except Exception as e:
            await tool_throttle.flush()
            # 半截流草稿作废（前端收到重试状态时同步丢弃）
            _clear_draft(session.id)
            err = traceback.format_exc()
            print(err)
            session.save_error(err)
            if attempt >= retry.MAX_RETRIES or not retry.is_transient(e):
                await _set_retry(session.id, None)
                raise
            attempt += 1
            await _set_retry(session.id, {"attempt": attempt, "max_attempts": retry.MAX_RETRIES})
            await retry.sleep(retry.retry_delay(attempt, e))
            continue
        finally:
            tool_throttle.close()

        await _set_retry(session.id, None)
        seconds = stream_thought_seconds
        if seconds is None and thought_start is not None and thought_end is not None:
            seconds = max(1, round(thought_end - thought_start))
        return msg, parsed_args_list, seconds, response_body


async def _perform_handoff_step(
    session: Session,
    ui_assistant: dict,
    request_base: dict,
    supports_image: bool,
    on_delta=None,
):
    """执行 100% Cache-Safe 单次交接提纯步并静态创建接力新会话。

    铁律：
    - request_base 字节级不变（不改 tools / system / reasoning / cache_control，绝不加 tool_choice）；
    - 向 api_messages 持久化追加一条冷静结构化的 role="user" 提纯指令（不污染 ui_messages）；
    - 仅发起唯一一次 _request_step，绝不中途取消流；
    - 若顽固模型仍返回 tool_calls，不执行工具、不重发请求，保留 assistant_message（含 reasoning_details）
      并为每个 tool_call_id 补写合成 role="tool" 拒收消息（UI 记 status="cancelled"）合法闭合协议轨；
    - 静态创建接力新会话、通知外壳新会话诞生，并在原会话末尾追加 handoff 中断块。
    """
    session.api_messages.append({
        "role": "user",
        "content": [{"type": "text", "text": HANDOFF_SUMMARY_PROMPT}],
    })
    session.save_messages()

    api_messages = strip_unsupported_images(session.api_messages, supports_image)
    request_body = {
        **request_base,
        "messages": [
            {"role": "system", "content": session.meta["system_prompt"]},
            *api_messages,
        ],
    }

    try:
        msg, parsed_args_list, thought_seconds, response_body = await _request_step(
            session, request_body, on_delta
        )
    except Exception as e:
        ui_assistant["blocks"].append({
            "type": "interrupt",
            "reason": "error",
            "detail": str(e),
        })
        return

    assistant_message = {
        "role": "assistant",
        "content": msg["content"],
    }
    if msg.get("tool_calls"):
        assistant_message["tool_calls"] = msg["tool_calls"]
    if msg.get("reasoning_details"):
        assistant_message["reasoning_details"] = msg["reasoning_details"]

    session.api_messages.append(assistant_message)

    usage = accumulate_usage(
        ui_assistant.get("usage"), response_body, session.meta.get("provider", "")
    )
    if usage:
        ui_assistant["usage"] = usage

    if msg.get("reasoning"):
        thought_block = {
            "type": "thought",
            "content": msg["reasoning"],
        }
        if llm.STREAM and thought_seconds is not None:
            thought_block["seconds"] = thought_seconds
        ui_assistant["blocks"].append(thought_block)

    summary_text = (msg.get("content") or "").strip()
    if msg.get("content"):
        ui_assistant["blocks"].append({
            "type": "text",
            "content": msg["content"],
        })

    _clear_draft(session.id)

    # 顽固模型在交接步仍返回 tool_calls：不执行工具、不重发请求，合成拒收消息合法闭合协议轨
    if "tool_calls" in assistant_message:
        for tool_call, func_args in zip(assistant_message["tool_calls"], parsed_args_list):
            call_id = tool_call["id"]
            session.api_messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps(
                    {"result": HANDOFF_CANCELLED_TOOL_RESULT}, ensure_ascii=False
                ),
            })
            ui_assistant["blocks"].append({
                "type": "tool",
                "call_id": call_id,
                "name": tool_call["function"]["name"],
                "args": func_args,
                "result": HANDOFF_CANCELLED_TOOL_RESULT,
                "status": "cancelled",
            })

    if not summary_text:
        prior_texts = [
            b["content"].strip()
            for b in ui_assistant["blocks"]
            if b.get("type") == "text"
            and isinstance(b.get("content"), str)
            and b["content"].strip()
        ]
        summary_text = prior_texts[-1] if prior_texts else ""

    next_session = create_handoff_session(session, summary_text)
    await _notify_update(next_session)

    ui_assistant["blocks"].append({
        "type": "interrupt",
        "reason": "handoff",
        "next_session_id": next_session.id,
        "next_title": next_session.meta["title"],
    })


async def run_agent_loop(
    session: Session,
    on_delta=None,
    on_update=None,
):
    ui_assistant: dict | None = None
    pending_tool_calls: list[tuple[dict, dict]] = []
    pending_user_content: list[dict] = []
    active_tool_block: dict | None = None

    async def save_and_update():
        session.save_messages()
        if on_update:
            await on_update()

    step = 0

    async def drain_queue() -> bool:
        """安全边界吸纳队列。只能在协议轨没有悬空 tool_calls 时调用"""
        nonlocal ui_assistant, step

        def commit(items: list[dict]):
            nonlocal ui_assistant
            ui_assistant = session.add_queued_messages(items)

        items = queue.drain(session.id, commit)
        if not items:
            return False
        if any(item["kind"] == "user" for item in items):
            step = 0
            _auto_wakes.pop(session.id, None)
        await _notify_queue(session.id)
        if on_update:
            await on_update()
        return True

    try:
        # 边界 (a)：首次请求前吸纳（早于 build_request，因吸纳可能刷新 meta.baseline_effort）
        if not await drain_queue():
            if not _is_resumable(session):
                return
            ui_assistant = session.ui_messages[-1]

        # 进入主循环与发送网络请求前先校验模型与工具表（如 OpenRouter 模型名存在性、pwsh 与 bash 互斥）；
        # 校验不通过则直接记录 error 中断并提前返回，不浪费 API 请求
        try:
            raw_steps = get_harness_config().get("max_steps")
            max_steps = 5 if raw_steps in (None, "") else int(raw_steps)
            request_base, tool_map, supports_image = await asyncio.to_thread(build_request, session)
        except Exception as e:
            err = traceback.format_exc()
            print(err)
            session.save_error(err)
            ui_assistant["blocks"].append({
                "type": "interrupt",
                "reason": "error",
                "detail": str(e),
            })
            await save_and_update()
            return

        # build_request 已确保 OpenRouter 目录缓存就绪：据此计算本次循环的生效交接水位（含越线棘轮）
        initial_ctx = get_session_context_tokens(session)
        last_context_tokens = initial_ctx
        active_limit = compute_active_handoff_limit(
            session.meta.get("model", ""),
            session.meta.get("provider", ""),
            initial_ctx=initial_ctx,
        )

        while True:
            step += 1
            api_messages = strip_unsupported_images(session.api_messages, supports_image)
            request_body = {
                **request_base,
                "messages": [
                    {"role": "system", "content": session.meta["system_prompt"]},
                    *api_messages,
                ],
            }

            try:
                msg, parsed_args_list, thought_seconds, response_body = await _request_step(
                    session, request_body, on_delta
                )
            except Exception as e:
                # reason="error": 不可重试的上游报错、自动重试耗尽或工具参数 JSON 解析失败
                ui_assistant["blocks"].append({
                    "type": "interrupt",
                    "reason": "error",
                    "detail": str(e),
                })
                break

            assistant_message = {
                "role": "assistant",
                "content": msg["content"],
            }
            if msg.get("tool_calls"):
                assistant_message["tool_calls"] = msg["tool_calls"]
                pending_tool_calls = list(zip(assistant_message["tool_calls"], parsed_args_list))
            # 思考模型的防篡改签名回传要求（Anthropic Claude 全渠道 & Google Gemini 的 google-vertex 渠道）：
            # 当开启思考的模型发起工具调用（tool_calls）时，响应的 reasoning_details 中会附带加密思考签名
            # （例如 Claude 挂在 reasoning.text 上的 signature 字段，或 Gemini 独立的 reasoning.encrypted 块）。
            # google-ai-studio/flex 对此校验较宽松，但 Anthropic Claude（含官方与 Vertex 等所有渠道）以及
            # Gemini 的 google-vertex/global 渠道均强制要求下一轮回传消息历史时必须原封不动带回完整
            # reasoning_details，否则上游会因签名缺失或校验失败而报错拒收（400 Invalid signature）甚至断开连接。
            if msg.get("reasoning_details"):
                assistant_message["reasoning_details"] = msg["reasoning_details"]

            session.api_messages.append(assistant_message)

            # 随本步的块一起落盘广播；之后被中断或报错也保留已产生的消耗
            usage = accumulate_usage(
                ui_assistant.get("usage"), response_body, session.meta.get("provider", "")
            )
            if usage:
                ui_assistant["usage"] = usage
                last_context_tokens = usage["context_tokens"]

            if msg.get("reasoning"):
                thought_block = {
                    "type": "thought",
                    "content": msg["reasoning"],
                }
                if llm.STREAM and thought_seconds is not None:
                    thought_block["seconds"] = thought_seconds
                ui_assistant["blocks"].append(thought_block)

            if msg.get("content"):
                ui_assistant["blocks"].append({
                    "type": "text",
                    "content": msg["content"],
                })

            # 思考与正文已进消息块；待执行的工具调用留在草稿里，逐个转正时再移除
            draft_calls = (_session_drafts.get(session.id) or {}).get("tool_calls", [])
            _keep_draft_tool_calls(session.id, draft_calls if "tool_calls" in assistant_message else [])

            if "tool_calls" not in assistant_message:
                # 触发点 B（边界 c）：正常回复已达到水位时，禁止因后台 notification 自动续跑；
                # 队列无待吸纳的 user 消息则立即趁热缓存执行单次交接步并退出循环
                if active_limit > 0 and last_context_tokens >= active_limit:
                    await save_and_update()
                    if queue.has_user_item(session.id) and await drain_queue():
                        continue
                    await _perform_handoff_step(
                        session, ui_assistant, request_base, supports_image, on_delta
                    )
                    break
                # 边界 (c)：本应结束时队列非空则续跑；仅剩通知且步数用尽时交给收尾唤醒
                within_limit = max_steps <= 0 or step < max_steps
                if (within_limit or queue.has_user_item(session.id)) and await drain_queue():
                    continue
                break

            await save_and_update()
            added_tool_chars = 0

            while pending_tool_calls:
                tool_call, func_args = pending_tool_calls[0]
                call_id = tool_call["id"]
                func_name = tool_call["function"]["name"]

                tool_block = {
                    "type": "tool",
                    "call_id": call_id,
                    "name": func_name,
                    "args": func_args,
                    "result": "",
                    "status": "running",
                }
                ui_assistant["blocks"].append(tool_block)
                active_tool_block = tool_block
                _promote_draft_tool(session.id, tool_call)
                await save_and_update()

                tool_func = tool_map.get(func_name)
                if tool_func is None:
                    available = ", ".join(tool_map.keys()) or "（当前未启用任何工具）"
                    tool_result = ToolResult(
                        f"工具 '{func_name}' 不存在或未在当前会话中启用。"
                        f"当前可用工具：{available}。请核对工具列表后使用合法工具或直接作答。"
                    )
                    tool_status = "failed"
                else:
                    try:
                        if inspect.iscoroutinefunction(tool_func):
                            tool_result = await tool_func(**func_args)
                        else:
                            tool_result = await asyncio.to_thread(tool_func, **func_args)
                        raw = tool_result.result if isinstance(tool_result, ToolResult) else tool_result
                        tool_status = "failed" if isinstance(raw, ToolError) else "completed"
                    except Exception:
                        error_detail = traceback.format_exc()
                        tool_result = (
                            f"工具执行报错了！详细堆栈如下：\n{error_detail}\n"
                            "请分析原因：\n"
                            "1. 如果是你的参数传错了，请修正参数后重试。\n"
                            "2. 如果看起来是工具本身的 Python 代码写错了（即 Harness 存在 Bug），"
                            "请不要重试，直接停止并向我汇报这个 Bug！"
                        )
                        tool_status = "failed"

                if not isinstance(tool_result, ToolResult):
                    tool_result = ToolResult(str(tool_result))
                tool_result.result = str(tool_result.result)

                tool_block["result"] = tool_result.result
                tool_block["status"] = tool_status
                active_tool_block = None

                pending_tool_calls.pop(0)
                pending_user_content.extend(tool_result.pending_user_content)

                # 避免 OpenRouter 协议转换器误解析纯文本内容：
                # Gemini 原生接口强制要求工具返回值必须是 JSON 对象（字典）。当直接传入纯字符串且恰好以
                # "[" 或 "{" 开头（例如读取首行为 [project] 的 pyproject.toml）时，OpenRouter 会误将其
                # 当作 JSON 数组/对象强行解析，导致文件内容残缺丢失。
                # 因此在发给模型时统一包裹为合法的 JSON 对象字符串（同时对 OpenAI/Claude 等模型也完全兼容），
                # 而下方的 ui_assistant 则继续保留原始纯文本以保证前端阅读体验。
                tool_content = json.dumps({"result": tool_result.result}, ensure_ascii=False)
                added_tool_chars += len(tool_content)
                session.api_messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": tool_content,
                })

                # 所有 tool 消息闭合后，若本轮有工具请求借道传递多模态内容，统一追加一条 user 消息
                if not pending_tool_calls and pending_user_content:
                    session.api_messages.append({
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "以下是工具加载的多模态附件内容："},
                            *pending_user_content,
                        ],
                    })
                    pending_user_content.clear()

                await save_and_update()

            # 触发点 A：本轮工具已全部闭合落盘，计入新增工具输出字符估算，优先保护钱包与上下文质量
            effective_ctx = last_context_tokens + added_tool_chars // 3
            if active_limit > 0 and effective_ctx >= active_limit:
                await _perform_handoff_step(
                    session, ui_assistant, request_base, supports_image, on_delta
                )
                break

            if max_steps > 0 and step >= max_steps and not queue.has_user_item(session.id):
                # reason="max_steps": 本轮工具已执行完毕，但连续循环步数达到 max_steps 上限
                ui_assistant["blocks"].append({
                    "type": "interrupt",
                    "reason": "max_steps",
                })
                break

            # 边界 (b)：本轮 tool 消息（及借道 user 消息）已全部落盘
            await drain_queue()

    except asyncio.CancelledError:
        _clear_draft(session.id)
        await _set_retry(session.id, None)
        stop_msg = "用户手动停止了工具执行"
        for tool_call, func_args in pending_tool_calls:
            call_id = tool_call["id"]
            session.api_messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps({"result": stop_msg}, ensure_ascii=False),
            })
            if active_tool_block is not None and active_tool_block.get("call_id") == call_id:
                active_tool_block["result"] = stop_msg
                active_tool_block["status"] = "cancelled"
                active_tool_block = None
            else:
                ui_assistant["blocks"].append({
                    "type": "tool",
                    "call_id": call_id,
                    "name": tool_call["function"]["name"],
                    "args": func_args,
                    "result": stop_msg,
                    "status": "cancelled",
                })

        if pending_user_content:
            session.api_messages.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": "以下是工具加载的多模态附件内容："},
                    *pending_user_content,
                ],
            })

        # reason="stopped": 用户手动点击停止按钮取消了正在运行的请求或工具任务
        ui_assistant["blocks"].append({
            "type": "interrupt",
            "reason": "stopped",
        })
        await save_and_update()
        raise

    await save_and_update()


def start(session: Session) -> asyncio.Task:
    """非阻塞启动指定会话的后台任务并登记到 running_tasks；已在运行则返回现有任务"""
    if session.id in running_tasks:
        return running_tasks[session.id]

    async def handle_delta(block_type: str, delta: str | dict, seq: int):
        await _notify_delta(session.id, block_type, delta, seq)

    async def handle_update():
        await _notify_update(session)

    cleaned = False

    async def runner():
        nonlocal cleaned
        finished = False
        try:
            await _notify_running_change()
            await handle_update()
            await run_agent_loop(
                session,
                on_delta=handle_delta,
                on_update=handle_update,
            )
            finished = True
        finally:
            # 从这里到唤醒复查之间不得插入 await，否则收尾瞬间入队的消息会漏掉
            _clear_draft(session.id)
            _session_retries.pop(session.id, None)
            stopped = task.cancelling() > 0
            marked = stopped and _mark_stopped(session)
            if running_tasks.get(session.id) is task:
                running_tasks.pop(session.id, None)
                if finished and not stopped and session.get_interrupt() is None:
                    items = queue.list_items(session.id)
                    if items:
                        _wake(session.id, by_user=any(i["kind"] == "user" for i in items))
                # 若上面已续跑则此处自动跳过
                _settle_background_job(session.id, crashed=not finished and not stopped)
            cleaned = True
            if marked:
                await handle_update()
            await _notify_running_change()

    task = asyncio.create_task(runner())
    running_tasks[session.id] = task

    def _on_done(done_task: asyncio.Task):
        if running_tasks.get(session.id) is done_task:
            running_tasks.pop(session.id, None)
        if not cleaned:
            # 首拍前即被取消：runner 的 finally 从未执行
            if done_task.cancelled() and session.id not in running_tasks:
                _mark_stopped(session)
                _settle_background_job(session.id)

            async def _flush_callbacks():
                try:
                    if done_task.cancelled():
                        await handle_update()
                    await _notify_running_change()
                except asyncio.CancelledError:
                    pass

            try:
                asyncio.get_running_loop().create_task(_flush_callbacks())
            except RuntimeError:
                pass

    task.add_done_callback(_on_done)
    return task


def _running_descendants(session_id: str) -> set[asyncio.Task]:
    """收集后台归属树上所有仍在运行的后代任务"""
    tasks, pending = set(), [session_id]
    while pending:
        current = pending.pop()
        for child_id, parent_id in background_jobs.items():
            if parent_id == current:
                pending.append(child_id)
                if child_id in running_tasks:
                    tasks.add(running_tasks[child_id])
    return tasks


async def run(session: Session):
    """启动并等待指定会话彻底静默，父任务取消向下穿透。

    静默包含收尾瞬间续跑的新任务，以及它派出的后台子任务完工后唤醒它的汇总轮次
    （停在中断态则不再等后代）。后代任务只旁观、不取消。
    续跑任务使用从磁盘重读的 Session 实例，调用方应在返回后重新 Session.load。
    """
    task = start(session)
    while True:
        try:
            if task:
                await task
            else:
                descendants = _running_descendants(session.id)
                if not descendants:
                    return
                waiter = asyncio.get_running_loop().create_future()
                _idle_waiters[session.id] = waiter
                try:
                    await asyncio.wait({*descendants, waiter}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    _idle_waiters.pop(session.id, None)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling() > 0:
                pending = running_tasks.get(session.id)
                if pending and not pending.done():
                    pending.cancel()
                    try:
                        await pending
                    except asyncio.CancelledError:
                        pass
                raise
            # 仅子会话被单独停止：若随后又被新消息唤醒则继续等待
            if running_tasks.get(session.id) in (None, task):
                raise
        task = running_tasks.get(session.id)
        if task is None and (
            not has_pending_jobs(session.id)
            or Session.load(session.id).get_interrupt() is not None
        ):
            return
