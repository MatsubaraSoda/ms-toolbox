"""全局多会话调度中枢：活跃进程表、草稿/重试/监听器总线、队列唤醒、后台归属结算与取消穿透。

单会话 ReAct 循环引擎位于 ms_harness.loop，本模块通过 LoopHooks 回调注入状态交互，
并薄导出 build_request / run_agent_loop 供外壳与测试直接调用。
"""

import asyncio
import functools
import html
import inspect
import traceback

from ms_harness import queue
from ms_harness.loop import (
    LoopHooks,
    build_request,
    run_agent_loop as _run_agent_loop,
)
from ms_harness.session import Session, make_default_title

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
    from ms_harness.tools.subagent import (
        BACKGROUND_DISPATCH_STATUSES,
        parse_subagent_report_header,
    )

    dispatched = set()
    for message in session.ui_messages:
        for block in message.get("blocks", []):
            if block["type"] == "tool" and block["name"] == "subagent":
                parsed = parse_subagent_report_header(str(block.get("result", "")))
                if parsed and parsed[1] in BACKGROUND_DISPATCH_STATUSES:
                    dispatched.add(parsed[0])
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
            status, body = (
                "error",
                "[子会话运行异常终止，未产出完整结果] 请勿盲目原样重跑，请结合当前任务判断是否调整后重试或向调用方上报异常。",
            )
        elif orphaned and status == "completed":
            status = "stopped"
            body = (
                "[子会话等待的后台后代任务已被移除，最终汇总未完成]\n"
                "请勿自动重跑被移除的子任务；请结合以下阶段性输出评估后续动作或向调用方确认。\n\n"
                f"{body}"
            )
        child_title = child.meta.get("title") or make_default_title(child_id)
        escaped_title = html.escape(child_title, quote=True)
        submit(parent_id, {
            "kind": "notification",
            "child_session_id": child_id,
            "child_title": child_title,
            "status": status,
            "content": (
                f'<subagent_notification session_id="{child_id}" title="{escaped_title}" status="{status}">\n'
                "[系统自动投递的后台子会话状态通知]\n\n"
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


def _make_loop_hooks(session_id: str) -> LoopHooks:
    """为指定会话构造注入单会话执行循环的全局状态回调集合"""

    def record_delta(block_type: str, delta: str | dict) -> int:
        draft = _session_drafts.setdefault(session_id, {"thought": "", "text": ""})
        if block_type == "tool_call":
            _merge_tool_call(draft, delta)
        elif block_type in draft:
            draft[block_type] += delta
        return _next_seq(session_id)

    def keep_draft_tool_calls(has_tool_calls: bool):
        calls = (_session_drafts.get(session_id) or {}).get("tool_calls", [])
        _keep_draft_tool_calls(session_id, calls if has_tool_calls else [])

    return LoopHooks(
        record_delta=record_delta,
        clear_draft=functools.partial(_clear_draft, session_id),
        keep_draft_tool_calls=keep_draft_tool_calls,
        promote_draft_tool=functools.partial(_promote_draft_tool, session_id),
        set_retry=functools.partial(_set_retry, session_id),
        on_queue_change=functools.partial(_notify_queue, session_id),
        on_user_drained=functools.partial(reset_auto_wakes, session_id),
        on_session_created=_notify_update,
    )


async def run_agent_loop(session: Session, on_delta=None, on_update=None):
    """薄导出：绑定全局草稿/重试/队列/新会话钩子后驱动单会话 ReAct 循环"""
    await _run_agent_loop(
        session,
        on_delta=on_delta,
        on_update=on_update,
        hooks=_make_loop_hooks(session.id),
    )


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


__all__ = [
    "MAX_AUTO_WAKES",
    "add_listener",
    "add_sync_caller",
    "background_jobs",
    "build_request",
    "clear_session_state",
    "continue_session",
    "get_busy_sessions",
    "get_draft",
    "get_retry",
    "get_running_sessions",
    "has_pending_jobs",
    "is_ancestor",
    "is_busy",
    "is_running",
    "launch_background",
    "register_background_job",
    "release_background_job",
    "remove_sync_caller",
    "reset_auto_wakes",
    "rewind_session",
    "run",
    "run_agent_loop",
    "running_tasks",
    "start",
    "stop",
    "submit",
    "sync_callers",
    "withdraw",
]
