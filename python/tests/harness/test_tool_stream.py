"""工具调用参数的流式下发：拼装回调、节流与尾包、草稿快照、多工具交接、重试提示清除。"""

import asyncio
import json
import time

from websockets.asyncio.client import connect as ws_connect

from ms_toolbox.harness import kernel, llm, tool_stream, webui

from test_protocol import _recv_until, _register_webui_listeners, _start_ws_server
from test_retry import _line, _Response, upstream  # noqa: F401  (upstream 为 fixture)


def _payload(delta: str, index: int = 0, call_id: str = "call_1", name: str = "write") -> dict:
    return {"index": index, "call_id": call_id, "name": name, "delta": delta}


def _tools_response(*calls: tuple[str, str, dict]) -> dict:
    return {"choices": [{"finish_reason": "tool_calls", "message": {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"index": i, "id": call_id, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}
            for i, (call_id, name, args) in enumerate(calls)
        ],
    }}]}


def _record_deltas() -> list[tuple]:
    deltas: list[tuple] = []

    async def on_delta(_sid, block_type, delta, seq):
        deltas.append((block_type, delta, seq, time.monotonic()))

    kernel.add_listener(on_delta=on_delta)
    return deltas


def test_fetch_stream_reports_tool_call_deltas(upstream):
    def frame(**call):
        return _line({"tool_calls": [{"index": 0, **call}]})

    upstream.script.append(_Response([
        frame(id="call_a", function={"name": "write", "arguments": ""}),
        frame(function={"arguments": '{"path": '}),
        frame(function={"arguments": '"a.txt"}'}),
        _line({}, "tool_calls"),
        "data: [DONE]",
    ]))
    seen = []

    async def on_delta(block_type, delta):
        seen.append((block_type, delta))

    asyncio.run(llm._fetch_stream("http://x", {}, {}, on_delta))

    head = {"index": 0, "call_id": "call_a", "name": "write"}
    # 首帧只有 id / name 也要回调
    assert seen == [("tool_call", {**head, "delta": d}) for d in ("", '{"path": ', '"a.txt"}')]


def test_argument_deltas_are_throttled_and_flushed(fake_llm, make_session):
    fragments = ['{"path": "', *("x" * 40), '"}']
    deltas = _record_deltas()
    seen_while_stalled = []

    async def reply(_req, on_delta):
        await on_delta("tool_call", _payload(""))
        assert len(deltas) == 1  # 首帧立即下发
        for piece in fragments[:20]:
            await on_delta("tool_call", _payload(piece))
        assert len(deltas) == 1  # 窗口内只缓冲
        assert kernel.get_draft(session.id)[0]["tool_calls"][0]["args_text"] == ""
        await asyncio.sleep(tool_stream.FLUSH_INTERVAL * 3)  # 上游停顿：定时器送出
        seen_while_stalled.append(len(deltas))
        for piece in fragments[20:]:
            await on_delta("tool_call", _payload(piece))
        return _tools_response(("call_1", "nope", {}))

    fake_llm.push(reply).push_text("完成")
    session = make_session(prompt="写文件")
    asyncio.run(kernel.run(session))

    calls = [d for d in deltas if d[0] == "tool_call"]
    assert seen_while_stalled == [2]
    assert len(calls) == 3  # 首帧 + 定时器 + 流结束尾包
    assert "".join(d[1]["delta"] for d in calls) == "".join(fragments)
    assert [d[2] for d in calls] == [1, 2, 3]


def test_continuous_arguments_are_sent_once_per_window(fake_llm, make_session):
    deltas = _record_deltas()

    async def reply(_req, on_delta):
        await on_delta("tool_call", _payload(""))
        for _ in range(60):
            await on_delta("tool_call", _payload("y"))
            await asyncio.sleep(0.005)
        return _tools_response(("call_1", "nope", {}))

    fake_llm.push(reply).push_text("完成")
    asyncio.run(kernel.run(make_session(prompt="写文件")))

    calls = [d for d in deltas if d[0] == "tool_call"]
    assert 2 < len(calls) < 20
    assert "".join(d[1]["delta"] for d in calls) == "y" * 60


def test_late_name_is_sent_immediately_and_error_flushes_tail(fake_llm, make_session):
    deltas = _record_deltas()

    async def reply(_req, on_delta):
        await on_delta("tool_call", _payload("", name=""))
        await on_delta("tool_call", _payload("{", name="write"))
        assert len(deltas) == 2
        await on_delta("tool_call", _payload('"tail'))
        raise ValueError("boom")

    fake_llm.push(reply)
    session = make_session(prompt="出错")

    async def case():
        await kernel.run(session)
        await asyncio.sleep(tool_stream.FLUSH_INTERVAL * 2)

    asyncio.run(case())
    assert [d[1]["delta"] for d in deltas] == ["", "{", '"tail']  # 抛错前送出，之后无残留定时器
    assert kernel.get_draft(session.id)[0] is None


def test_stop_cancels_pending_timer(fake_llm, make_session):
    deltas = _record_deltas()

    async def case():
        buffered = asyncio.Event()

        async def reply(_req, on_delta):
            await on_delta("tool_call", _payload(""))
            await on_delta("tool_call", _payload("{"))
            buffered.set()
            await asyncio.Event().wait()

        fake_llm.push(reply)
        session = make_session(prompt="停止")
        task = kernel.start(session)
        await buffered.wait()
        kernel.stop(session.id)
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(tool_stream.FLUSH_INTERVAL * 2)
        assert kernel.get_draft(session.id)[0] is None

    asyncio.run(case())
    assert len(deltas) == 1


def test_load_session_restores_draft_tool_calls(fake_llm, make_session):
    async def case():
        _register_webui_listeners()
        webui.webui_clients.clear()
        server, ws_url = await _start_ws_server()
        try:
            session = make_session(prompt="hi")
            release = asyncio.Event()

            async def reply(_req, on_delta):
                await on_delta("tool_call", _payload('{"path": "a', index=1, call_id="c2", name="read"))
                await on_delta("tool_call", _payload('{"pa', call_id="c1", name="write"))
                await asyncio.sleep(tool_stream.FLUSH_INTERVAL * 2)
                await release.wait()
                await on_delta("tool_call", _payload('th', call_id="c1"))
                return _tools_response(("c1", "nope", {}), ("c2", "nope", {}))

            fake_llm.push(reply).push_text("完成")
            async with ws_connect(ws_url) as ws:
                await asyncio.wait_for(ws.recv(), timeout=2.0)
                task = kernel.start(session)
                first, _ = await _recv_until(ws, lambda m: m.get("type") == "stream_delta")
                assert first == {
                    "type": "stream_delta", "session_id": session.id, "block_type": "tool_call",
                    "index": 1, "call_id": "c2", "name": "read", "delta": '{"path": "a', "seq": 1,
                }
                await _recv_until(ws, lambda m: m.get("seq") == 2)

                await ws.send(json.dumps({"type": "load_session", "session_id": session.id}))
                loaded, _ = await _recv_until(ws, lambda m: m.get("type") == "session_loaded")
                assert loaded["draft_seq"] == 2
                assert loaded["draft"] == {"thought": "", "text": "", "tool_calls": [
                    {"index": 0, "call_id": "c1", "name": "write", "args_text": '{"pa'},
                    {"index": 1, "call_id": "c2", "name": "read", "args_text": '{"path": "a'},
                ]}

                release.set()
                tail, _ = await _recv_until(ws, lambda m: m.get("type") == "stream_delta")
                assert tail["delta"] == "th" and tail["seq"] == 3
                await asyncio.wait_for(task, timeout=2.0)
        finally:
            server.close()
            await server.wait_closed()
            webui.webui_clients.clear()

    asyncio.run(case())


def test_multi_tool_handoff_never_drops_a_call(fake_llm, make_session):
    """每次落盘广播时，消息块与草稿合起来恰好包含全部调用，顺序不变"""
    ids = ["c1", "c2", "c3"]
    snapshots = []

    async def on_update(session):
        blocks = session.ui_messages[-1].get("blocks", [])
        stored = [b["call_id"] for b in blocks if b["type"] == "tool"]
        draft = kernel.get_draft(session.id)[0] or {}
        snapshots.append((stored, [c["call_id"] for c in draft.get("tool_calls", [])]))

    async def reply(_req, on_delta):
        await on_delta("thought", "想")
        for i, call_id in enumerate(ids):
            await on_delta("tool_call", _payload("{}", index=i, call_id=call_id, name="nope"))
        return _tools_response(*((call_id, "nope", {}) for call_id in ids))

    kernel.add_listener(on_update=on_update)
    fake_llm.push(reply).push_text("完成")
    session = make_session(prompt="三个工具")
    asyncio.run(kernel.run(session))

    in_flight = [s + d for s, d in snapshots if s or d]
    assert in_flight and all(combined == ids for combined in in_flight)
    assert ([], ids) in snapshots                    # 执行前：全部在草稿
    assert (["c1"], ["c2", "c3"]) in snapshots       # 第一个执行中：其余不消失
    assert snapshots[-1] == (ids, [])
    assert kernel.get_draft(session.id)[0] is None


def test_first_tool_call_delta_clears_retry_state(fake_llm, make_session):
    events = []

    async def on_retry(_sid, state, _seq):
        events.append(("retry", state and state["attempt"]))

    async def on_delta(_sid, block_type, _delta, _seq):
        events.append(("delta", block_type))

    def fail(_req, _on_delta):
        raise ConnectionResetError(10054, "reset")

    async def reply(_req, on_delta):
        await on_delta("tool_call", _payload(""))
        assert kernel.get_retry(session.id) is None
        return _tools_response(("call_1", "nope", {}))

    kernel.add_listener(on_delta=on_delta, on_retry_change=on_retry)
    fake_llm.push(fail, reply).push_text("完成")
    session = make_session(prompt="重试")
    asyncio.run(kernel.run(session))

    assert events[:3] == [("retry", 1), ("retry", None), ("delta", "tool_call")]
