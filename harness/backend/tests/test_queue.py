"""M3：会话统一队列、安全边界吸纳与 Idle-Wake。"""

import asyncio
import base64
import io
import json

import pytest
from PIL import Image
from websockets.asyncio.client import connect as ws_connect

from ms_harness import kernel, queue, webui
from ms_harness.session import Session

from test_protocol import _recv_until, _register_webui_listeners, _start_ws_server


def _user(content: str, item_id: str | None = None) -> dict:
    return {"id": item_id, "kind": "user", "content": content}


def _note(content: str, item_id: str | None = None) -> dict:
    return {
        "id": item_id,
        "kind": "notification",
        "content": content,
        "child_session_id": "child-1",
        "status": "completed",
    }


async def _settle(session_id: str):
    async def loop():
        while kernel.is_running(session_id):
            await asyncio.wait([kernel.running_tasks[session_id]])

    await asyncio.wait_for(loop(), timeout=3.0)


def _assert_protocol_legal(messages: list[dict]):
    pending: set[str] = set()
    for message in messages:
        if message["role"] == "tool":
            pending.remove(message["tool_call_id"])
            continue
        assert not pending, f"tool_calls 与 tool 之间插入了 {message['role']}"
        pending = {call["id"] for call in message.get("tool_calls", [])}
    assert not pending


def _user_texts(messages: list[dict]) -> list[str]:
    return [m["content"][0]["text"] for m in messages if m["role"] == "user"]


def _hanging(fake_llm):
    started, release = asyncio.Event(), asyncio.Event()

    async def reply(_req, _on_delta):
        started.set()
        await release.wait()
        return fake_llm.text_response("放行")

    fake_llm.push(reply)
    return started, release


def test_queued_during_tool_absorbed_after_tools_with_rewind(fake_llm, make_session):
    async def run_case():
        session = make_session(prompt="开始", tools=["write"])
        submitted = False

        async def on_update(s: Session):
            nonlocal submitted
            blocks = s.ui_messages[-1].get("blocks", [])
            if not submitted and blocks and blocks[-1].get("status") == "running":
                submitted = True
                kernel.submit(s.id, _user("追加一", "c1"))
                kernel.submit(s.id, _user("追加二", "c2"))

        kernel.add_listener(on_update=on_update)
        fake_llm.push_tool_call("write", {"path": "a.txt", "content": "a"})
        fake_llm.push_text("好的")
        await kernel.run(session)

        saved = Session.load(session.id)
        _assert_protocol_legal(saved.api_messages)
        assert [m["role"] for m in saved.api_messages] == [
            "user", "assistant", "tool", "user", "user", "assistant",
        ]
        assert [m["role"] for m in fake_llm.requests[1]["messages"]][-3:] == ["tool", "user", "user"]
        assert [m["role"] for m in saved.ui_messages] == [
            "user", "assistant", "user", "user", "assistant",
        ]
        assert [m["client_id"] for m in saved.ui_messages[2:4]] == ["c1", "c2"]
        assert [m["rewind_to"] for m in saved.ui_messages[2:4]] == [3, 4]
        assert queue.list_items(session.id) == []

        # 逆序逐条回溯，双轨都精确截断
        for ui_index, api_len in ((3, 4), (2, 3)):
            ui_before = saved.ui_messages[:ui_index]
            api_before = saved.api_messages[:api_len]
            saved.rewind(ui_index)
            saved = Session.load(session.id)
            assert saved.ui_messages == ui_before
            assert saved.api_messages == api_before

    asyncio.run(run_case())


@pytest.mark.parametrize("window", ["during_request", "after_final_check"])
def test_submit_near_finish_is_not_lost(fake_llm, make_session, window):
    async def run_case():
        session = make_session(prompt="开始")
        submitted = False

        def submit_once():
            nonlocal submitted
            if not submitted:
                submitted = True
                kernel.submit(session.id, _user("压哨消息"))

        async def first(_req, _on_delta):
            if window == "during_request":
                submit_once()  # 由边界 (c) 吸纳
            return fake_llm.text_response("第一轮")

        async def on_update(s: Session):
            # 末轮落盘广播发生在最后一次队列检查之后，只能靠收尾复查拉起
            blocks = s.ui_messages[-1].get("blocks", []) if s.ui_messages else []
            if window == "after_final_check" and blocks:
                submit_once()

        kernel.add_listener(on_update=on_update)
        fake_llm.push(first).push_text("第二轮")
        await kernel.run(session)

        assert not kernel.is_running(session.id)
        saved = Session.load(session.id)
        assert _user_texts(saved.api_messages) == ["开始", "压哨消息"]
        assert saved.ui_messages[-1]["blocks"] == [{"type": "text", "content": "第二轮"}]
        assert queue.list_items(session.id) == []

    asyncio.run(run_case())


def test_stop_keeps_queue_then_continue_consumes(fake_llm, make_session):
    async def run_case():
        started, _release = _hanging(fake_llm)
        session = make_session(prompt="开始")
        kernel.start(session)
        await started.wait()
        kernel.submit(session.id, _user("排队中", "q1"))
        kernel.stop(session.id)
        await asyncio.wait([kernel.running_tasks[session.id]])
        await asyncio.sleep(0.02)

        assert not kernel.is_running(session.id)
        assert [i["id"] for i in queue.list_items(session.id)] == ["q1"]
        assert Session.load(session.id).get_interrupt()["reason"] == "stopped"

        # 中断态下通知只排队
        kernel.submit(session.id, _note("子任务完成", "n1"))
        assert not kernel.is_running(session.id)

        fake_llm.push_text("续上了")
        assert webui.continue_chat(Session.load(session.id))
        await _settle(session.id)
        saved = Session.load(session.id)
        assert saved.get_interrupt() is None
        assert _user_texts(saved.api_messages) == ["开始", "排队中", "子任务完成"]
        assert queue.list_items(session.id) == []

    asyncio.run(run_case())


def test_stop_before_first_schedule_keeps_queue(fake_llm, make_session):
    async def run_case():
        session = make_session(prompt="旧问题")
        fake_llm.push_text("旧回答")
        await kernel.run(session)

        kernel.submit(session.id, _user("刚发就停", "q1"))
        kernel.stop(session.id)
        await asyncio.sleep(0.02)

        assert not kernel.is_running(session.id)
        assert [i["id"] for i in queue.list_items(session.id)] == ["q1"]
        assert Session.load(session.id).get_interrupt()["reason"] == "stopped"

    asyncio.run(run_case())


def test_withdraw_before_and_after_consumption(fake_llm, make_session):
    async def run_case():
        started, release = _hanging(fake_llm)
        fake_llm.push_text("处理完")
        session = make_session(prompt="开始")
        kernel.start(session)
        await started.wait()
        kernel.submit(session.id, _user("撤回我", "a"))
        kernel.submit(session.id, _user("保留我", "b"))
        assert kernel.withdraw(session.id, "a")["content"] == "撤回我"
        assert kernel.withdraw(session.id, "a") is None
        release.set()
        await _settle(session.id)
        assert kernel.withdraw(session.id, "b") is None
        assert _user_texts(Session.load(session.id).api_messages) == ["开始", "保留我"]

        # 启动后、首次吸纳前就撤回：不得凭空发请求
        requests = len(fake_llm.requests)
        kernel.submit(session.id, _user("秒撤", "c"))
        assert kernel.withdraw(session.id, "c")
        await _settle(session.id)
        assert len(fake_llm.requests) == requests

    asyncio.run(run_case())


def test_user_drains_before_notification(fake_llm, make_session):
    async def run_case():
        started, release = _hanging(fake_llm)
        fake_llm.push_text("处理完")
        session = make_session(prompt="开始")
        kernel.start(session)
        await started.wait()
        kernel.submit(session.id, _note("通知一"))
        kernel.submit(session.id, _user("用户一"))
        kernel.submit(session.id, _note("通知二"))
        kernel.submit(session.id, _user("用户二"))
        release.set()
        await _settle(session.id)

        saved = Session.load(session.id)
        assert _user_texts(saved.api_messages) == ["开始", "用户一", "用户二", "通知一", "通知二"]
        note = saved.ui_messages[-2]
        assert note["kind"] == "subagent_notification"
        assert (note["child_session_id"], note["status"]) == ("child-1", "completed")

    asyncio.run(run_case())


@pytest.mark.parametrize("kind", ["user", "notification"])
def test_max_steps_reset_only_by_user(isolated_msh_home, fake_llm, make_session, kind):
    config = isolated_msh_home / "config.yaml"
    lines = [
        line for line in config.read_text(encoding="utf-8").splitlines()
        if not line.startswith("max_steps")
    ]
    config.write_text("\n".join([*lines, "max_steps: 2", ""]), encoding="utf-8")

    async def run_case():
        session = make_session(prompt="开始", tools=["read"])

        async def first(_req, _on_delta):
            kernel.submit(session.id, _user("转向") if kind == "user" else _note("通知"))
            return fake_llm.tool_call_response("read", {"path": "x"}, call_id="c1")

        fake_llm.push(first)
        fake_llm.push_tool_call("read", {"path": "x"}, call_id="c2")
        fake_llm.push_text("完成")
        await kernel.run(session)

        saved = Session.load(session.id)
        _assert_protocol_legal(saved.api_messages)
        if kind == "user":
            # 第 1 步后吸纳并清零，因此还能再走 2 步
            assert len(fake_llm.requests) == 3
            assert saved.get_interrupt() is None
        else:
            assert len(fake_llm.requests) == 2
            assert saved.get_interrupt()["reason"] == "max_steps"

    asyncio.run(run_case())


def test_auto_wake_limit(fake_llm, make_session):
    async def run_case():
        session = make_session(prompt="开始")
        fake_llm.push_text("ok")
        await kernel.run(session)

        async def notify(expect_wake: bool):
            kernel.submit(session.id, _note("完工"))
            assert kernel.is_running(session.id) is expect_wake
            await _settle(session.id)

        for _ in range(kernel.MAX_AUTO_WAKES):
            fake_llm.push_text("ok")
            await notify(True)
        await notify(False)
        assert len(queue.list_items(session.id)) == 1

        # 用户发言：启动并重置计数
        fake_llm.push_text("ok")
        kernel.submit(session.id, _user("我来了"))
        await _settle(session.id)
        assert queue.list_items(session.id) == []
        fake_llm.push_text("ok")
        await notify(True)

        # 点继续同样能消费超限排队项
        kernel._auto_wakes[session.id] = kernel.MAX_AUTO_WAKES
        await notify(False)
        fake_llm.push_text("ok")
        assert webui.continue_chat(Session.load(session.id))
        await _settle(session.id)
        assert queue.list_items(session.id) == []
        assert session.id not in kernel._auto_wakes

    asyncio.run(run_case())


@pytest.mark.parametrize("reason", ["stopped", "error", "max_steps"])
def test_interrupted_notification_waits_user_wakes(fake_llm, make_session, reason):
    async def run_case():
        session = make_session(prompt="开始")
        session.ui_messages[-1]["blocks"].append({"type": "interrupt", "reason": reason})
        session.save_messages()

        kernel.submit(session.id, _note("完工"))
        assert not kernel.is_running(session.id)

        fake_llm.push_text("好")
        kernel.submit(session.id, _user("新问题"))
        assert kernel.is_running(session.id)
        await _settle(session.id)
        saved = Session.load(session.id)
        assert saved.get_interrupt() is None
        assert all(b["type"] != "interrupt" for m in saved.ui_messages for b in m.get("blocks", []))
        assert _user_texts(saved.api_messages) == ["开始", "新问题", "完工"]

    asyncio.run(run_case())


def test_error_turn_keeps_queue(fake_llm, make_session):
    async def run_case():
        session = make_session(prompt="开始")

        async def failing(_req, _on_delta):
            kernel.submit(session.id, _user("别丢"))
            return {"error": {"code": 500, "message": "boom"}}

        fake_llm.push(failing)
        await kernel.run(session)
        assert not kernel.is_running(session.id)
        assert len(queue.list_items(session.id)) == 1
        assert Session.load(session.id).get_interrupt()["reason"] == "error"

    asyncio.run(run_case())


def test_persistence_copy_delete_and_assets(make_session):
    session = make_session()
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, format="PNG")
    data_url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()

    stored = queue.enqueue(session.id, {
        **_user("带图", "img"),
        "files": [{"name": "a.png", "data_url": data_url}],
    })
    raw = (session.session_dir / "queue.json").read_text(encoding="utf-8")
    assert "base64" not in raw
    assert json.loads(raw) == [stored]
    assert (session.assets_dir / stored["assets"][0]["saved_name"]).is_file()

    # 重新读取即来自磁盘；同 id 重复提交幂等
    assert queue.list_items(session.id) == [stored]
    assert queue.enqueue(session.id, _user("重复", "img")) == stored

    copy_id = Session.copy(session.id)
    assert queue.list_items(copy_id) == []
    assert queue.list_items(session.id) == [stored]

    reloaded = Session.load(session.id)
    queue.drain(session.id, reloaded.add_queued_messages)
    user_parts = reloaded.api_messages[-1]["content"]
    assert user_parts[0] == {"type": "text", "text": "带图"}
    assert user_parts[1]["type"] == "text"
    assert "[用户附件: a.png | path:" in user_parts[1]["text"]
    assert user_parts[2]["type"] == "image_url"

    queue.enqueue(session.id, _user("x"))
    Session.delete(session.id)
    assert queue.list_items(session.id) == []


def test_subagent_run_waits_for_follow_up_turn(fake_llm, make_session):
    async def run_case():
        session = make_session(prompt="开始")
        submitted = False

        async def on_update(s: Session):
            nonlocal submitted
            if not submitted and s.ui_messages[-1].get("blocks"):
                submitted = True
                kernel.submit(s.id, _user("续跑"))

        release = asyncio.Event()

        async def slow(_req, _on_delta):
            await release.wait()
            return fake_llm.text_response("最终")

        kernel.add_listener(on_update=on_update)
        fake_llm.push_text("首轮").push(slow)
        runner = asyncio.create_task(kernel.run(session))
        await asyncio.sleep(0.05)
        assert not runner.done()
        release.set()
        await asyncio.wait_for(runner, timeout=3.0)
        assert Session.load(session.id).ui_messages[-1]["blocks"][-1]["content"] == "最终"

    asyncio.run(run_case())


def test_ws_queue_while_running_and_withdraw(fake_llm, make_session):
    async def run_case():
        _register_webui_listeners()
        kernel.add_listener(on_queue_change=webui._on_queue_change)
        webui.webui_clients.clear()
        server, ws_url = await _start_ws_server()
        try:
            started, release = _hanging(fake_llm)
            fake_llm.push_text("处理完")
            session = make_session()

            async with ws_connect(ws_url) as ws:

                async def send(**data):
                    await ws.send(json.dumps({"session_id": session.id, **data}))

                async def recv(predicate):
                    return (await _recv_until(ws, predicate))[0]

                await send(type="submit_chat", content="第一条", client_id="m1")
                await asyncio.wait_for(started.wait(), timeout=2.0)

                await send(type="submit_chat", content="第二条", client_id="m2")
                await send(type="submit_chat", content="第三条", client_id="m3")
                await recv(lambda m: m["type"] == "queue_state"
                           and [i["id"] for i in m["queue"]] == ["m2", "m3"])

                await send(type="load_session")
                loaded = await recv(lambda m: m["type"] == "session_loaded")
                assert [i["id"] for i in loaded["queue"]] == ["m2", "m3"]

                await send(type="withdraw_queued", item_id="m2")
                done = await recv(lambda m: m["type"] == "queue_withdrawn")
                assert done["ok"] is True
                assert done["item"]["content"] == "第二条"

                release.set()
                await recv(lambda m: m["type"] == "running_state" and not m["running_sessions"])

                await send(type="withdraw_queued", item_id="m3")
                gone = await recv(lambda m: m["type"] == "queue_withdrawn")
                assert gone == {
                    "type": "queue_withdrawn",
                    "session_id": session.id,
                    "item_id": "m3",
                    "ok": False,
                }
                saved = Session.load(session.id)
                assert _user_texts(saved.api_messages) == ["第一条", "第三条"]
        finally:
            server.close()
            await server.wait_closed()
            webui.webui_clients.clear()

    asyncio.run(run_case())
