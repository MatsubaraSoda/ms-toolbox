import asyncio
import json
import threading
from pathlib import Path

import pytest
from websockets.asyncio.client import connect as ws_connect
from websockets.asyncio.server import serve as ws_serve
from websockets.exceptions import InvalidStatus

from ms_harness import kernel, llm, webui
from ms_harness.session import Session
from ms_harness.tools import BUILTIN_TOOLS
from ms_harness.tools.utils import TOOL_STOPPED_RESULT


async def _recv_until(ws, predicate, timeout: float = 3.0) -> tuple[dict, list[dict]]:
    """持续读取 WS 消息直到命中 predicate，返回 (命中消息, 期间收到的全部消息)。"""
    seen: list[dict] = []

    async def _loop():
        while True:
            raw = await ws.recv()
            msg = json.loads(raw)
            seen.append(msg)
            if predicate(msg):
                return msg

    hit = await asyncio.wait_for(_loop(), timeout=timeout)
    return hit, seen


def _register_webui_listeners():
    kernel.add_listener(
        on_running_change=webui._on_running_change,
        on_update=webui._on_update,
        on_delta=webui._on_delta,
        on_retry_change=webui._on_retry_change,
    )


async def _start_ws_server():
    server = await ws_serve(
        webui.ws_handler,
        "127.0.0.1",
        0,
        process_request=webui.serve_site,
        max_size=None,
    )
    port = server.sockets[0].getsockname()[1]
    return server, f"ws://127.0.0.1:{port}"


def test_ws_init_state_includes_tools(isolated_msh_home):
    async def run_case():
        _register_webui_listeners()
        webui.webui_clients.clear()
        server, ws_url = await _start_ws_server()
        try:
            async with ws_connect(ws_url) as ws:
                init_msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))
                assert init_msg["type"] == "init_state"
                assert init_msg["tools"] == list(BUILTIN_TOOLS)
                assert len(init_msg["tools"]) == 5
                assert "shell" in init_msg["tools"]
                assert "skill" not in init_msg["tools"]
                assert init_msg["skills"] == []
                keys = list(init_msg.keys())
                assert keys.index("tools") < keys.index("skills") < keys.index("mcp_servers")
                assert init_msg["running_sessions"] == []
        finally:
            server.close()
            await server.wait_closed()
            webui.webui_clients.clear()

    asyncio.run(run_case())


def test_ws_tool_running_to_completed_with_call_id(
    fake_llm,
    make_session,
    monkeypatch: pytest.MonkeyPatch,
):
    from ms_harness.tools import fs as fs_tools

    entered_write = threading.Event()
    release_write = threading.Event()
    orig_write_bytes = fs_tools.HostFS.write_bytes

    def slow_write_bytes(self, path: str, data: bytes):
        entered_write.set()
        release_write.wait(timeout=5.0)
        return orig_write_bytes(self, path, data)

    monkeypatch.setattr(fs_tools.HostFS, "write_bytes", slow_write_bytes)

    async def run_case():
        _register_webui_listeners()
        webui.webui_clients.clear()
        server, ws_url = await _start_ws_server()
        try:
            session = make_session(tools=["write"])
            fake_llm.push_tool_call(
                "write",
                {"path": "demo.txt", "content": "ok"},
                call_id="call_ws_1",
            )
            fake_llm.push_text("写入完成")

            async with ws_connect(ws_url) as ws:
                init_msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))
                assert init_msg["type"] == "init_state"

                await ws.send(json.dumps({
                    "type": "submit_chat",
                    "session_id": session.id,
                    "content": "写个文件",
                }))

                running_msg, _ = await _recv_until(
                    ws,
                    lambda m: (
                        m.get("type") == "messages"
                        and m.get("session_id") == session.id
                        and any(
                            b.get("type") == "tool" and b.get("status") == "running"
                            for msg in m["data"]
                            if msg["role"] == "assistant"
                            for b in msg["blocks"]
                        )
                    ),
                )
                tool_blocks = [
                    b
                    for msg in running_msg["data"]
                    if msg["role"] == "assistant"
                    for b in msg["blocks"]
                    if b["type"] == "tool"
                ]
                assert len(tool_blocks) == 1
                assert tool_blocks[0] == {
                    "type": "tool",
                    "call_id": "call_ws_1",
                    "name": "write",
                    "args": {"path": "demo.txt", "content": "ok"},
                    "result": "",
                    "status": "running",
                }

                # 确认工具确实处于执行阻塞中，然后放行
                while not entered_write.is_set():
                    await asyncio.sleep(0.005)
                release_write.set()

                completed_msg, _ = await _recv_until(
                    ws,
                    lambda m: (
                        m.get("type") == "messages"
                        and m.get("session_id") == session.id
                        and any(
                            b.get("type") == "tool" and b.get("status") == "completed"
                            for msg in m["data"]
                            if msg["role"] == "assistant"
                            for b in msg["blocks"]
                        )
                    ),
                )
                done_blocks = [
                    b
                    for msg in completed_msg["data"]
                    if msg["role"] == "assistant"
                    for b in msg["blocks"]
                    if b["type"] == "tool"
                ]
                assert len(done_blocks) == 1
                assert done_blocks[0]["call_id"] == "call_ws_1"
                assert done_blocks[0]["status"] == "completed"
                assert "demo.txt" in done_blocks[0]["result"]

                await _recv_until(
                    ws,
                    lambda m: (
                        m.get("type") == "running_state"
                        and session.id not in m["running_sessions"]
                    ),
                )
        finally:
            release_write.set()
            server.close()
            await server.wait_closed()
            webui.webui_clients.clear()

    asyncio.run(run_case())


def test_tool_cancel_updates_running_block_in_place_and_failed_statuses(
    fake_llm,
    make_session,
    monkeypatch: pytest.MonkeyPatch,
):
    from ms_harness.tools import fs as fs_tools

    entered_read = threading.Event()
    release_read = threading.Event()

    def blocking_read_bytes(self, path: str):
        entered_read.set()
        release_read.wait(timeout=5.0)
        return b"unreachable"

    monkeypatch.setattr(fs_tools.HostFS, "read_bytes", blocking_read_bytes)

    async def run_case():
        # 1. 取消正在运行的工具：原地更新为 cancelled，且无重复 tool 块
        two_calls_resp = {
            "id": "resp_two_tools",
            "model": "test-model",
            "choices": [{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_read_1",
                            "type": "function",
                            "function": {
                                "name": "read",
                                "arguments": json.dumps({"path": "a.txt"}),
                            },
                        },
                        {
                            "id": "call_write_2",
                            "type": "function",
                            "function": {
                                "name": "write",
                                "arguments": json.dumps({"path": "b.txt", "content": "x"}),
                            },
                        },
                    ],
                },
                "finish_reason": "tool_calls",
            }],
        }
        fake_llm.push(two_calls_resp)
        session = make_session(prompt="读并写", tools=["read", "write"])
        task = kernel.start(session)

        while not entered_read.is_set():
            await asyncio.sleep(0.005)

        # 确认此时磁盘上的 ui_messages 已经落了 running 块
        mid_reloaded = Session.load(session.id)
        mid_blocks = mid_reloaded.ui_messages[-1]["blocks"]
        assert len(mid_blocks) == 1
        assert mid_blocks[0]["call_id"] == "call_read_1"
        assert mid_blocks[0]["status"] == "running"

        kernel.stop(session.id)
        try:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2.0)
        finally:
            release_read.set()

        await asyncio.sleep(0)
        reloaded = Session.load(session.id)
        blocks = reloaded.ui_messages[-1]["blocks"]
        tool_blocks = [b for b in blocks if b["type"] == "tool"]
        assert len(tool_blocks) == 2
        assert [b["call_id"] for b in tool_blocks] == ["call_read_1", "call_write_2"]
        assert all(b["status"] == "cancelled" for b in tool_blocks)
        assert all(b["result"] == TOOL_STOPPED_RESULT for b in tool_blocks)
        assert blocks[-1] == {"type": "interrupt", "reason": "stopped"}

        # api_messages 必须对两个 tool_call 均闭合
        tool_msgs = [m for m in reloaded.api_messages if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in tool_msgs] == ["call_read_1", "call_write_2"]

    asyncio.run(run_case())


def test_tool_unknown_exception_and_business_error_set_failed(
    fake_llm,
    make_session,
    monkeypatch: pytest.MonkeyPatch,
):
    from ms_harness.tools import fs as fs_tools

    def exploding_write_bytes(self, path: str, data: bytes):
        raise ValueError("disk boom")

    monkeypatch.setattr(fs_tools.HostFS, "write_bytes", exploding_write_bytes)

    async def run_case():
        fake_llm.push_tool_call("unknown_tool", {"x": 1}, call_id="call_unk")
        fake_llm.push_tool_call(
            "write",
            {"path": "bad.txt", "content": "1"},
            call_id="call_exc",
        )
        fake_llm.push_tool_call("read", {"path": "missing.txt"}, call_id="call_biz")
        fake_llm.push_text("结束")

        session = make_session(prompt="测试失败状态", tools=["read", "write"])
        await kernel.run(session)

        reloaded = Session.load(session.id)
        tool_blocks = [
            b for b in reloaded.ui_messages[-1]["blocks"] if b["type"] == "tool"
        ]
        assert len(tool_blocks) == 3

        assert tool_blocks[0]["call_id"] == "call_unk"
        assert tool_blocks[0]["status"] == "failed"

        assert tool_blocks[1]["call_id"] == "call_exc"
        assert tool_blocks[1]["status"] == "failed"
        assert "disk boom" in tool_blocks[1]["result"]

        # read 返回“文件不存在”的 ToolError，工具本身正常返回 -> failed
        assert tool_blocks[2]["call_id"] == "call_biz"
        assert tool_blocks[2]["status"] == "failed"

    asyncio.run(run_case())


def test_thought_seconds_stream_vs_non_stream(
    fake_llm,
    make_session,
    monkeypatch: pytest.MonkeyPatch,
):
    async def run_case():
        # 流式模式：含 seconds
        monkeypatch.setattr(llm, "STREAM", True)

        async def streamed_reply(_req, on_delta):
            await on_delta("thought", "思考片段1")
            await asyncio.sleep(0.02)
            await on_delta("text", "最终回复")
            return fake_llm.text_response("最终回复", reasoning="思考片段1")

        fake_llm.push(streamed_reply)
        s1 = make_session(prompt="流式思考")
        await kernel.run(s1)

        b1 = Session.load(s1.id).ui_messages[-1]["blocks"]
        assert b1[0]["type"] == "thought"
        assert isinstance(b1[0]["seconds"], int) and b1[0]["seconds"] >= 1

        # 非流式模式：省略 seconds
        monkeypatch.setattr(llm, "STREAM", False)
        fake_llm.push_text("非流式回复", reasoning="内部思考")
        s2 = make_session(prompt="非流式思考")
        await kernel.run(s2)

        b2 = Session.load(s2.id).ui_messages[-1]["blocks"]
        assert b2[0] == {"type": "thought", "content": "内部思考"}
        assert "seconds" not in b2[0]

    asyncio.run(run_case())


def test_ws_midstream_load_session_gets_draft_and_monotonic_seq(
    fake_llm,
    make_session,
):
    async def run_case():
        _register_webui_listeners()
        webui.webui_clients.clear()
        server, ws_url = await _start_ws_server()
        try:
            first_half_sent = asyncio.Event()
            release_second_half = asyncio.Event()

            async def streamed_reply(_req, on_delta):
                await on_delta("thought", "半截思考")
                await on_delta("text", "半截正文")
                first_half_sent.set()
                await release_second_half.wait()
                await on_delta("text", "，补全结尾")
                return fake_llm.text_response("半截正文，补全结尾", reasoning="半截思考")

            fake_llm.push(streamed_reply)
            session = make_session()

            async with ws_connect(ws_url) as ws1:
                await asyncio.wait_for(ws1.recv(), timeout=2.0)  # init_state

                await ws1.send(json.dumps({
                    "type": "submit_chat",
                    "session_id": session.id,
                    "content": "流式测试",
                }))

                await asyncio.wait_for(first_half_sent.wait(), timeout=2.0)

                delta2, seen = await _recv_until(
                    ws1,
                    lambda m: m.get("type") == "stream_delta" and m.get("delta") == "半截正文",
                )
                stream_deltas = [m for m in seen if m.get("type") == "stream_delta"]
                assert [d["seq"] for d in stream_deltas] == [1, 2]
                assert delta2["seq"] == 2

                # 新客户端中途加入 load_session，应收到半截 draft 与 draft_seq=2
                async with ws_connect(ws_url) as ws2:
                    await asyncio.wait_for(ws2.recv(), timeout=2.0)  # init_state
                    await ws2.send(json.dumps({
                        "type": "load_session",
                        "session_id": session.id,
                    }))
                    loaded_msg, _ = await _recv_until(
                        ws2,
                        lambda m: m.get("type") == "session_loaded",
                    )
                    assert loaded_msg["draft"] == {
                        "thought": "半截思考",
                        "text": "半截正文",
                    }
                    assert loaded_msg["draft_seq"] == 2

                release_second_half.set()

                delta3, _ = await _recv_until(
                    ws1,
                    lambda m: m.get("type") == "stream_delta" and m.get("delta") == "，补全结尾",
                )
                assert delta3["seq"] == 3

                await _recv_until(
                    ws1,
                    lambda m: (
                        m.get("type") == "running_state"
                        and session.id not in m["running_sessions"]
                    ),
                )

                # 结束后再 load_session，draft 必须已清空，draft_seq 保持最新序号 3
                await ws1.send(json.dumps({
                    "type": "load_session",
                    "session_id": session.id,
                }))
                after_loaded, _ = await _recv_until(
                    ws1,
                    lambda m: m.get("type") == "session_loaded",
                )
                assert after_loaded["draft"] is None
                assert after_loaded["draft_seq"] == 3
        finally:
            server.close()
            await server.wait_closed()
            webui.webui_clients.clear()

    asyncio.run(run_case())


def test_ws_origin_validation(isolated_msh_home):
    async def run_case():
        _register_webui_listeners()
        webui.webui_clients.clear()
        server, ws_url = await _start_ws_server()
        try:
            for bad_origin in (
                "https://evil.example.com",
                "http://localhost.evil.com:5173",
                "null",
            ):
                with pytest.raises(InvalidStatus) as exc_info:
                    async with ws_connect(ws_url, origin=bad_origin):
                        pass
                assert exc_info.value.response.status_code == 403

            for good_origin in (
                "http://localhost:5173",
                "http://127.0.0.1:8000",
                "http://[::1]:5173",
                None,
            ):
                kwargs = {"origin": good_origin} if good_origin is not None else {}
                async with ws_connect(ws_url, **kwargs) as ws:
                    init_msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))
                    assert init_msg["type"] == "init_state"
        finally:
            server.close()
            await server.wait_closed()
            webui.webui_clients.clear()

    asyncio.run(run_case())


def test_ws_rejected_operations_return_error(
    fake_llm,
    make_session,
    tmp_path: Path,
):
    async def run_case():
        _register_webui_listeners()
        webui.webui_clients.clear()
        server, ws_url = await _start_ws_server()
        try:
            started = asyncio.Event()
            release = asyncio.Event()

            async def hanging_llm(_req, _on_delta):
                started.set()
                await release.wait()
                return fake_llm.text_response("done")

            fake_llm.push(hanging_llm)
            session = make_session()
            workspace = session.meta["workspace_dir"]

            async with ws_connect(ws_url) as ws:
                await asyncio.wait_for(ws.recv(), timeout=2.0)  # init_state

                # 缺参 & 不存在会话应直接返回 error
                await ws.send(json.dumps({"type": "load_session"}))
                err_missing, _ = await _recv_until(ws, lambda m: m.get("type") == "error")
                assert err_missing["request_type"] == "load_session"

                await ws.send(json.dumps({
                    "type": "load_session",
                    "session_id": "nonexistent_session_id",
                }))
                err_not_found, _ = await _recv_until(ws, lambda m: m.get("type") == "error")
                assert err_not_found["request_type"] == "load_session"

                # 启动会话并使其挂起在 running 状态
                await ws.send(json.dumps({
                    "type": "submit_chat",
                    "session_id": session.id,
                    "content": "运行中",
                }))
                await asyncio.wait_for(started.wait(), timeout=2.0)

                rejected_requests = [
                    {"type": "delete_session", "session_id": session.id},
                    {"type": "rename_session", "session_id": session.id, "title": "新标题"},
                    {
                        "type": "update_config",
                        "session_id": session.id,
                        "config": {
                            "workspace_dir": workspace,
                            "model": "test-model",
                            "provider": "",
                            "effort": "",
                            "tools": [],
                            "system_prompt": "",
                        },
                    },
                    {"type": "rewind_session", "session_id": session.id, "ui_index": 0},
                ]
                for req in rejected_requests:
                    await ws.send(json.dumps(req))
                    err_msg, _ = await _recv_until(
                        ws,
                        lambda m: m.get("type") == "error" and m.get("request_type") == req["type"],
                    )
                    assert err_msg["message"]

                # 运行中 delete_session 已被拒绝，会话目录仍存在
                assert (Path(session.session_dir) / "meta.json").is_file()

                release.set()
                await _recv_until(
                    ws,
                    lambda m: (
                        m.get("type") == "running_state"
                        and session.id not in m["running_sessions"]
                    ),
                )
        finally:
            server.close()
            await server.wait_closed()
            webui.webui_clients.clear()

    asyncio.run(run_case())
