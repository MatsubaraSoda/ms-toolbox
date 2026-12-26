"""M4：后台异步 Subagent、取消隔离与静默完工通知。"""

import asyncio
import json

import pytest

from ms_harness import kernel, llm, queue
from ms_harness.session import Session, list_sessions
from ms_harness.tools.subagent import create_subagent_tool


class Router:
    """按会话首条 user 文本分派脚本，使并发的多会话响应顺序确定。"""

    def __init__(self, fake):
        self.fake = fake
        self.scripts: dict[str, list] = {}
        self.requests: dict[str, list] = {}

    def script(self, key: str, *steps):
        self.scripts.setdefault(key, []).extend(steps)

    def call(self, call_id: str = "call_1", **args) -> dict:
        return self.fake.tool_call_response("subagent", args, call_id=call_id)

    def spawn(self, prompt: str, call_id: str = "call_1", background: bool = True) -> dict:
        return self.call(call_id, prompt=prompt, model="test-subagent", run_in_background=background)

    def gate(self, text: str):
        """返回 (脚本步骤, 已进入事件, 放行事件)。"""
        started, release = asyncio.Event(), asyncio.Event()

        async def step():
            started.set()
            await release.wait()
            return self.fake.text_response(text)

        return step, started, release

    async def __call__(self, body, on_delta=None):
        first = next(m for m in body["messages"] if m["role"] == "user")["content"][0]["text"]
        self.requests.setdefault(first, []).append(body)
        assert self.scripts.get(first), f"会话 {first!r} 没有预置响应"
        step = self.scripts[first].pop(0)
        if callable(step):
            return await step()
        return self.fake.text_response(step) if isinstance(step, str) else step


@pytest.fixture
def router(isolated_msh_home, fake_llm, monkeypatch):
    (isolated_msh_home / "subagents.yaml").write_text("- model: test-subagent\n", encoding="utf-8")
    stub = Router(fake_llm)
    monkeypatch.setattr(llm, "fetch_llm", stub)
    return stub


@pytest.fixture
def parent(make_session):
    def _factory(prompt="父任务"):
        return make_session(prompt=prompt, tools=["subagent", "write"])

    return _factory


def _tool(session: Session):
    return create_subagent_tool(session.meta["workspace_dir"], session.id)


async def _until(predicate):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(poll(), timeout=3.0)


async def _quiet():
    await _until(lambda: not kernel.running_tasks)


def _id_of(prompt: str) -> str:
    for item in list_sessions():
        if Session.load(item["id"]).ui_messages[0]["content"] == prompt:
            return item["id"]
    raise AssertionError(prompt)


def _notes(session_id: str) -> list[dict]:
    return [
        m for m in Session.load(session_id).ui_messages
        if m.get("kind") == "subagent_notification"
    ]


def _tool_results(session_id: str) -> list[str]:
    return [
        json.loads(m["content"])["result"]
        for m in Session.load(session_id).api_messages if m["role"] == "tool"
    ]


def _snapshot(session_id: str) -> dict:
    root = Session.load(session_id).session_dir
    return {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}


def test_background_returns_at_once_and_wakes_idle_parent(router, parent):
    async def case():
        step, started, release = router.gate("子结论")
        session = parent()
        router.script("子任务", step)
        router.script("父任务", router.spawn("子任务"), "已派出", "汇报完成")

        kernel.start(session)
        await started.wait()
        await _until(lambda: not kernel.is_running(session.id))
        child = _id_of("子任务")
        assert kernel.is_running(child)
        assert "status: async_launched" in _tool_results(session.id)[0]
        assert kernel.background_jobs == {child: session.id}

        release.set()
        await _quiet()
        (note,) = _notes(session.id)
        assert (note["child_session_id"], note["status"]) == (child, "completed")
        assert note["content"].startswith(
            f'<subagent_notification session_id="{child}" title="{note["child_title"]}" status="completed">'
        )
        assert "[系统自动投递的后台子会话状态通知]" in note["content"]
        assert "非用户发言" not in note["content"] and "子结论" in note["content"]
        assert Session.load(session.id).ui_messages[-1]["blocks"][-1]["content"] == "汇报完成"
        assert kernel.background_jobs == {}

    asyncio.run(case())


def test_busy_parent_absorbs_notification_and_running_child_queues_follow_up(router, parent):
    async def case():
        child_step, child_started, child_release = router.gate("子首轮")
        parent_started, parent_release = asyncio.Event(), asyncio.Event()

        async def busy():
            parent_started.set()
            await parent_release.wait()
            return router.fake.tool_call_response(
                "write", {"path": "a.txt", "content": "a"}, call_id="call_w",
            )

        session = parent()
        router.script("子任务", child_step, "子最终")
        router.script("父任务", router.spawn("子任务"), busy, "收到")
        kernel.start(session)
        await child_started.wait()
        await parent_started.wait()
        child = _id_of("子任务")
        tool = _tool(session)

        assert "正在运行中" in await tool(session_id=child, prompt="同步追问")
        assert "status: running" in await tool(session_id=child, run_in_background=True)
        reply = await tool(session_id=child, prompt="追加指令", run_in_background=True)
        assert "status: queued" in reply
        assert [i["content"] for i in queue.list_items(child)] == ["追加指令"]

        child_release.set()
        await _until(lambda: queue.list_items(session.id))
        assert kernel.is_running(session.id)
        parent_release.set()
        await _quiet()

        assert [m["content"] for m in Session.load(child).ui_messages if m["role"] == "user"] == [
            "子任务", "追加指令",
        ]
        api = Session.load(session.id).api_messages
        assert [m["role"] for m in api][-3:] == ["tool", "user", "assistant"]
        (note,) = _notes(session.id)
        assert "子最终" in note["content"]

    asyncio.run(case())


def test_parent_stop_spares_background_but_cancels_sync_child(router, parent):
    async def case():
        bg_step, bg_started, bg_release = router.gate("后台结论")
        sync_step, sync_started, _ = router.gate("不可达")
        session = parent()
        router.script("后台任务", bg_step)
        router.script("同步任务", sync_step)
        router.script(
            "父任务",
            router.spawn("后台任务", "c1"),
            router.spawn("同步任务", "c2", background=False),
        )
        kernel.start(session)
        await bg_started.wait()
        await sync_started.wait()
        background, sync = _id_of("后台任务"), _id_of("同步任务")

        kernel.stop(session.id)
        await _until(lambda: not kernel.is_running(session.id))
        assert kernel.is_running(background)
        assert not kernel.is_running(sync)
        assert Session.load(sync).get_interrupt()["reason"] == "stopped"
        assert kernel.sync_callers == {}

        bg_release.set()
        await _quiet()
        (item,) = queue.list_items(session.id)
        assert (item["child_session_id"], item["status"]) == (background, "completed")
        assert Session.load(session.id).get_interrupt()["reason"] == "stopped"

    asyncio.run(case())


@pytest.mark.parametrize("before_first_schedule", [False, True])
def test_stopping_background_child_notifies_parent(router, parent, before_first_schedule):
    async def case():
        step, started, _ = router.gate("不可达")
        session = parent()
        router.script("子任务", step)
        router.script("父任务", "收到停止通知")
        await _tool(session)(prompt="子任务", model="test-subagent", run_in_background=True)
        child = _id_of("子任务")
        if not before_first_schedule:
            await started.wait()
        kernel.stop(child)
        await _until(lambda: _notes(session.id))
        await _quiet()
        (note,) = _notes(session.id)
        assert (note["child_session_id"], note["status"]) == (child, "stopped")
        assert kernel.background_jobs == {}

    asyncio.run(case())


def test_nested_jobs_notify_only_after_grandchild_settles(router, parent):
    async def case():
        step, started, release = router.gate("C结论")
        session = parent("A任务")
        router.script("A任务", "A收到最终")
        router.script("B任务", router.spawn("C任务"), "B阶段性", "B汇总")
        router.script("C任务", step)
        await _tool(session)(
            prompt="B任务", model="test-subagent", tools=["subagent"], run_in_background=True,
        )
        b = _id_of("B任务")
        await started.wait()
        await _until(lambda: not kernel.is_running(b))
        c = _id_of("C任务")
        assert kernel.background_jobs == {b: session.id, c: b}
        assert queue.list_items(session.id) == [] and _notes(session.id) == []

        release.set()
        await _until(lambda: _notes(session.id))
        await _quiet()
        (note,) = _notes(session.id)
        assert note["child_session_id"] == b and "B汇总" in note["content"]
        assert [n["child_session_id"] for n in _notes(b)] == [c]

    asyncio.run(case())


def test_nested_job_settles_when_middle_session_cannot_wake(router, parent):
    async def case():
        step, started, release = router.gate("C结论")
        session = parent("A任务")
        router.script("A任务", "A收到")
        router.script("B任务", router.spawn("C任务"), "B阶段性")
        router.script("C任务", step)
        await _tool(session)(
            prompt="B任务", model="test-subagent", tools=["subagent"], run_in_background=True,
        )
        b = _id_of("B任务")
        await started.wait()
        await _until(lambda: not kernel.is_running(b))
        kernel._auto_wakes[b] = kernel.MAX_AUTO_WAKES
        release.set()
        await _until(lambda: _notes(session.id))
        await _quiet()
        assert _notes(session.id)[0]["child_session_id"] == b
        assert len(queue.list_items(b)) == 1
        assert kernel.background_jobs == {}

    asyncio.run(case())


def test_sync_call_waits_for_child_background_jobs(router, parent):
    async def case():
        step, started, release = router.gate("C结论")
        session = parent("A任务")
        router.script("B任务", router.spawn("C任务"), "B阶段性", "B汇总")
        router.script("C任务", step)
        call = asyncio.create_task(
            _tool(session)(prompt="B任务", model="test-subagent", tools=["subagent"])
        )
        await started.wait()
        b = _id_of("B任务")
        await _until(lambda: not kernel.is_running(b))
        assert not call.done()
        release.set()
        assert "B汇总" in await asyncio.wait_for(call, 3)
        assert kernel.background_jobs == {} and kernel.sync_callers == {}

    asyncio.run(case())


def test_status_only_and_completed_empty_prompt_are_side_effect_free(router, parent):
    async def case():
        session = parent()
        tool = _tool(session)
        started, release = asyncio.Event(), asyncio.Event()

        async def streaming():
            started.set()
            await release.wait()
            return router.fake.text_response("完成结论")

        router.script("子任务", streaming)
        router.script("父任务", "好")
        await tool(prompt="子任务", model="test-subagent", run_in_background=True)
        child = _id_of("子任务")
        await started.wait()
        kernel._session_drafts[child] = {"thought": "", "text": "半截草稿"}

        async def check(status: str, fragment: str):
            before = _snapshot(child), dict(kernel.background_jobs), kernel.is_running(child)
            report = await tool(session_id=child, status_only=True, prompt="应被忽略")
            assert f"status: {status}\n" in report and fragment in report
            assert before == (_snapshot(child), dict(kernel.background_jobs), kernel.is_running(child))

        await check("running", "半截草稿")
        release.set()
        await _quiet()
        await check("completed", "完成结论")

        before = _snapshot(child)
        report = await tool(session_id=child, title="不应生效")
        assert "status: completed" in report and "完成结论" in report
        assert _snapshot(child) == before

        for reason in ("stopped", "error", "max_steps"):
            target = Session.load(child)
            target.pop_interrupt()
            target.ui_messages[-1]["blocks"].append({"type": "interrupt", "reason": reason})
            target.save_messages()
            await check(reason, f"status: {reason}")
        assert not kernel.is_running(child)
        assert "需要传入" in await tool(status_only=True)
        assert "未找到" in await tool(status_only=True, session_id="../x")

    asyncio.run(case())


def test_self_and_ancestor_calls_rejected(router, parent, make_session):
    async def case():
        session = parent()
        child = make_session(prompt="子")
        tool = _tool(session)
        for kwargs in ({"prompt": "x"}, {"prompt": "x", "run_in_background": True}):
            assert "环路" in await tool(session_id=session.id, **kwargs)
        for chain in (kernel.background_jobs, kernel.sync_callers):
            chain[child.id] = session.id
            assert "环路" in await _tool(child)(
                session_id=session.id, prompt="x", run_in_background=True,
            )
            chain.clear()
        assert kernel.background_jobs == {} and queue.list_items(session.id) == []

    asyncio.run(case())


def test_sync_follow_up_drops_background_ownership(router, parent, make_session):
    async def case():
        session = parent()
        child = make_session(prompt="子任务", model="test-subagent")
        kernel.background_jobs[child.id] = session.id
        router.script("子任务", "同步结论")
        assert "同步结论" in await _tool(session)(session_id=child.id, prompt="追问")
        assert kernel.background_jobs == {} and queue.list_items(session.id) == []

    asyncio.run(case())


def test_background_preflight_failure_leaves_no_trace(router, parent, monkeypatch):
    async def case():
        session = parent()

        def broken(_session):
            raise ValueError("模型不存在")

        monkeypatch.setattr(kernel, "build_request", broken)
        report = await _tool(session)(prompt="子", model="test-subagent", run_in_background=True)
        assert "模型不存在" in report
        assert [s["id"] for s in list_sessions()] == [session.id]
        assert kernel.background_jobs == {} and not kernel.running_tasks

    asyncio.run(case())


def test_notifications_respect_auto_wake_limit_and_deleted_parent(router, parent):
    async def case():
        session = parent()
        tool = _tool(session)
        router.script("父任务", "好")
        await kernel.run(session)
        kernel._auto_wakes[session.id] = kernel.MAX_AUTO_WAKES
        router.script("子任务", "结论")
        await tool(prompt="子任务", model="test-subagent", run_in_background=True)
        await _quiet()
        assert len(queue.list_items(session.id)) == 1
        assert len(router.requests["父任务"]) == 1

        step, started, release = router.gate("无人接收")
        router.script("孤儿任务", step)
        await tool(prompt="孤儿任务", model="test-subagent", run_in_background=True)
        await started.wait()
        Session.delete(session.id)
        kernel.clear_session_state(session.id)
        assert kernel.background_jobs == {}
        release.set()
        await _quiet()

    asyncio.run(case())


def test_manual_and_schema_expose_background_params(router, parent):
    from ms_harness.tools.utils import function_to_tool

    async def case():
        tool = _tool(parent())
        manual = await tool()
        for word in ("run_in_background", "status_only", "无需轮询", "queued"):
            assert word in manual
        props = function_to_tool(tool)["function"]["parameters"]["properties"]
        assert props["run_in_background"]["type"] == props["status_only"]["type"] == "boolean"

    asyncio.run(case())


def test_status_only_summarizes_running_tool_args_with_fold_and_cap(router, parent):
    async def case():
        session = parent()
        tool = _tool(session)
        step, started, release = router.gate("done")
        router.script("进度摘要子任务", step)
        router.script("父任务", "好")
        await tool(prompt="进度摘要子任务", model="test-subagent", run_in_background=True)
        child_id = _id_of("进度摘要子任务")
        await started.wait()

        try:
            async def check_summary(block: dict, expected: str):
                child = Session.load(child_id)
                child.ui_messages[-1]["blocks"] = [block]
                child.save_messages()
                report = await tool(session_id=child_id, status_only=True)
                assert report == f"session_id: {child_id}\nstatus: running\n\n{expected}"

            await check_summary(
                {"type": "tool", "name": "read", "args": {"path": "src/ms_harness/loop.py", "offset": 201, "limit": 100}, "status": "running"},
                "[正在执行工具] read: src/ms_harness/loop.py (offset=201, limit=100)",
            )
            await check_summary(
                {"type": "tool", "name": "write", "args": {"path": "tmp/report.md", "content": "abcd"}, "status": "running"},
                "[正在执行工具] write: tmp/report.md (4 chars)",
            )
            await check_summary(
                {"type": "tool", "name": "shell", "args": {"command": "echo line1\n   echo line2\t\tline3", "timeout": 120}, "status": "running"},
                "[正在执行工具] shell: echo line1 echo line2 line3 (timeout=120s)",
            )
            await check_summary(
                {"type": "tool", "name": "pwsh", "args": {"command": "echo legacy", "timeout": 60}, "status": "running"},
                "[正在执行工具] pwsh: echo legacy (timeout=60s)",
            )
            long_cmd = "x" * 150
            await check_summary(
                {"type": "tool", "name": "bash", "args": {"command": long_cmd, "background": True}, "status": "running"},
                f"[正在执行工具] bash: {'x' * 120}… (background=True)",
            )
            await check_summary(
                {"type": "tool", "name": "subagent", "args": {"title": "审计后端文案", "model": "anthropic/claude-opus-4.6", "run_in_background": True}, "status": "running"},
                '[正在执行工具] subagent: title="审计后端文案" | model="anthropic/claude-opus-4.6" | bg=True',
            )
            await check_summary(
                {"type": "tool", "name": "subagent", "args": {}, "status": "running"},
                "[正在执行工具] subagent: manual",
            )
            await check_summary(
                {"type": "tool", "name": "read", "args": {}, "status": "running"},
                "[正在执行工具] read",
            )
        finally:
            release.set()
            await _quiet()

    asyncio.run(case())


def test_subagent_normalizes_legacy_shell_tools_on_create_and_update(router, parent):
    async def case():
        session = parent()
        tool = _tool(session)
        router.script("旧工具兼容任务", "第一轮完成", "第二轮完成")

        res1 = await tool(
            prompt="旧工具兼容任务",
            model="test-subagent",
            tools=["read", "pwsh", "bash"],
        )
        assert "status: completed" in res1 and "第一轮完成" in res1
        child_id = _id_of("旧工具兼容任务")
        assert Session.load(child_id).meta["tools"] == ["read", "shell"]

        res2 = await tool(
            session_id=child_id,
            prompt="追问更新工具",
            tools=["pwsh", "shell", "bash"],
        )
        assert "status: completed" in res2 and "第二轮完成" in res2
        assert Session.load(child_id).meta["tools"] == ["shell"]

        bad = await tool(prompt="非法工具", model="test-subagent", tools=["unknown_tool"])
        assert "未知工具名" in bad and "unknown_tool" in bad

    asyncio.run(case())
