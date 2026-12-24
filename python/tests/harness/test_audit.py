"""后端审计问题的回归测试：忙碌锁定、存档健壮性、回溯清理、配置容错、容器回收、工具保护与后台结算。"""

import asyncio
import json
import subprocess
from pathlib import Path

import pytest
from websockets.asyncio.client import connect as ws_connect
from websockets.asyncio.server import serve as ws_serve

from ms_toolbox.harness import config, kernel, llm, queue, webui
from ms_toolbox.harness.session import Session, list_sessions
from ms_toolbox.harness.tools import bash as bash_tools
from ms_toolbox.harness.tools import fs as fs_tools
from ms_toolbox.harness.tools import web as web_tools
from ms_toolbox.harness.tools.subagent import create_subagent_tool
from ms_toolbox.harness.tools.utils import ToolError

# 导入期捕获真实实现（autouse 夹具只替换外壳模块里的引用）
_real_stop_container = bash_tools.stop_container


async def _until(predicate, timeout: float = 3.0):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


async def _recv_type(ws, msg_type: str) -> dict:
    async with asyncio.timeout(3.0):
        while True:
            message = json.loads(await ws.recv())
            if message["type"] == msg_type:
                return message


def _run_ws(case):
    """启动临时端口的 WS 服务并执行 case(connect)"""

    async def main():
        webui.webui_clients.clear()
        kernel.add_listener(
            on_running_change=webui._on_running_change,
            on_queue_change=webui._on_queue_change,
        )
        server = await ws_serve(webui.ws_handler, "127.0.0.1", 0, max_size=None)
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        try:
            await case(lambda: ws_connect(url))
        finally:
            server.close()
            await server.wait_closed()
            webui.webui_clients.clear()

    asyncio.run(main())


async def _send(ws, **message):
    await ws.send(json.dumps(message))


# ---------- 忙碌锁定 ----------


def test_sync_waiting_session_is_locked(make_session):
    async def case(connect):
        child = make_session(prompt="x")
        async with connect() as ws:
            await _recv_type(ws, "init_state")
            kernel.add_sync_caller(child.id, "caller")
            assert (await _recv_type(ws, "running_state"))["running_sessions"] == [child.id]

            for request in (
                {"type": "copy_session"},
                {"type": "delete_session"},
                {"type": "rename_session", "title": "t"},
                {"type": "update_config", "config": {}},
                {"type": "rewind_session", "ui_index": 0},
                {"type": "continue_chat"},
            ):
                await _send(ws, session_id=child.id, **request)
                assert (await _recv_type(ws, "error"))["request_type"] == request["type"]

            kernel.remove_sync_caller(child.id)
            assert (await _recv_type(ws, "running_state"))["running_sessions"] == []

    _run_ws(case)


def test_stop_ends_sync_wait_of_idle_session(fake_llm, make_session):
    async def case():
        child = make_session(prompt="开始")
        grandchild = make_session(prompt="慢任务")
        release = asyncio.Event()

        async def respond(body, _on_delta):
            if body["messages"][-1]["content"][0]["text"] == "慢任务":
                await release.wait()
            return fake_llm.text_response("等待中")

        fake_llm.push(respond, respond)
        kernel.launch_background(grandchild, child.id)
        kernel.add_sync_caller(child.id, "caller")
        waiting = asyncio.create_task(kernel.run(child))
        await _until(lambda: child.id in kernel._idle_waiters)

        kernel.stop(child.id)
        await asyncio.wait_for(waiting, timeout=2)

        assert Session.load(child.id).get_interrupt()["reason"] == "stopped"
        assert kernel.is_running(grandchild.id)
        kernel.stop(grandchild.id)
        await _until(lambda: not kernel.running_tasks)

    asyncio.run(case())


# ---------- 存档健壮性 ----------


def test_atomic_write_keeps_old_file_on_failure(make_session, monkeypatch):
    session = make_session(prompt="x")
    path = session.session_dir / "meta.json"
    before = path.read_bytes()

    def fail(*_):
        raise OSError("boom")

    monkeypatch.setattr(config.os, "replace", fail)
    with pytest.raises(OSError):
        session.rename("new")

    assert path.read_bytes() == before
    assert not list(session.session_dir.glob("*.tmp"))


def test_corrupt_sessions_are_isolated(make_session):
    healthy, bad_meta, missing_ui, bad_ui = (make_session(prompt="x") for _ in range(4))
    (bad_meta.session_dir / "meta.json").write_text("{", encoding="utf-8")
    (missing_ui.session_dir / "ui_messages.json").unlink()
    (bad_ui.session_dir / "ui_messages.json").write_bytes(b"")

    assert {s["id"] for s in list_sessions()} == {healthy.id, bad_ui.id}

    async def case(connect):
        async with connect() as ws:
            await _recv_type(ws, "init_state")
            await _send(ws, type="load_session", session_id=bad_ui.id)
            assert (await _recv_type(ws, "error"))["session_id"] == bad_ui.id
            await _send(ws, type="load_session", session_id=healthy.id)
            await _recv_type(ws, "session_loaded")

    _run_ws(case)


# ---------- 回溯 ----------


def test_rewind_restores_effort_and_drops_old_timeline(make_session):
    session = make_session()
    session.meta.update({"effort": "high", "baseline_effort": "high"})
    session.add_user_message("one")
    session.ui_messages[-1]["blocks"].append({
        "type": "tool", "call_id": "c1", "name": "subagent", "args": {},
        "result": "session_id: kept\nstatus: async_launched\n\nok", "status": "completed",
    })
    session.meta["effort"] = "low"
    session.add_user_message("two", files=[{"name": "a.png", "data_url": "data:image/png;base64,AAAA"}])
    session.save_meta()
    assets = session.ui_messages[2]["assets"]
    kernel.background_jobs.update({"kept": session.id, "dropped": session.id, "other": "someone"})

    async def case(connect):
        queue.enqueue(session.id, {"kind": "notification", "content": "old"})
        async with connect() as ws, connect() as other:
            await _recv_type(ws, "init_state")
            await _recv_type(other, "init_state")
            await _send(ws, type="rewind_session", session_id=session.id, ui_index=2)

            reply = await _recv_type(ws, "session_rewound")
            assert reply["content"] == "two" and reply["assets"] == assets
            assert reply["meta"]["effort"] == "high"
            mirrored = await _recv_type(other, "session_rewound")
            assert mirrored["messages"] == reply["messages"]
            assert mirrored["content"] == "" and mirrored["assets"] == []
            assert (await _recv_type(ws, "queue_state"))["queue"] == []

    _run_ws(case)

    assert Session.load(session.id).meta["effort"] == "high"
    assert kernel.background_jobs == {"kept": session.id, "other": "someone"}

    # 回溯到开头后重发，基线保持不变
    restored = Session.load(session.id)
    restored.rewind(0)
    restored.add_user_message("again")
    assert restored.meta["baseline_effort"] == restored.meta["effort"] == "high"
    assert all("configuration_update" not in m for m in restored.api_messages)


# ---------- 配置容错 ----------


@pytest.mark.parametrize("text", ["name: a\n", "- plain\n", "- name: a\n  tools: 3\n", "- name: [\n"])
def test_broken_agents_yaml_keeps_connection(isolated_msh_home, text):
    (config.get_harness_dir() / "agents.yaml").write_text(text, encoding="utf-8")

    async def case(connect):
        async with connect() as ws:
            assert (await _recv_type(ws, "init_state"))["agents"] == []
            assert (await _recv_type(ws, "error"))["request_type"] == "reload_agents"
            await _send(ws, type="reload_agents")
            assert (await _recv_type(ws, "error"))["request_type"] == "reload_agents"

    _run_ws(case)


def test_subagents_yaml_must_be_a_list(isolated_msh_home):
    (config.get_harness_dir() / "subagents.yaml").write_text("model: m\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="不是列表"):
        config.get_subagents()


# ---------- 容器回收 ----------


def test_stop_container_does_not_depend_on_memory(monkeypatch):
    commands = []

    def fake_run(cmd, **_):
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(bash_tools, "active_containers", set())
    monkeypatch.setattr(bash_tools.subprocess, "run", fake_run)
    _real_stop_container("sid")

    assert commands == [["docker", "rm", "-f", "msh-sid"]]
    assert bash_tools.needs_container_cleanup("sid", ["bash"], [], False)
    assert bash_tools.needs_container_cleanup("sid", ["bash"], ["bash"], True)
    assert not bash_tools.needs_container_cleanup("sid", ["bash"], ["bash"], False)
    assert not bash_tools.needs_container_cleanup("sid", [], [], False)


def test_workspace_change_and_delete_remove_container(make_session, stopped_containers, tmp_path):
    session = make_session(tools=["bash"])
    moved = tmp_path / "moved"
    moved.mkdir()

    async def case(connect):
        async with connect() as ws, connect() as other:
            await _recv_type(ws, "init_state")
            await _recv_type(other, "init_state")
            await _send(
                ws, type="update_config", session_id=session.id,
                config={"workspace_dir": str(moved), "tools": ["bash"]},
            )
            await _recv_type(other, "config_updated")
            assert stopped_containers == [session.id]

            await _send(ws, type="delete_session", session_id=session.id)
            await _recv_type(other, "session_deleted")
            assert stopped_containers == [session.id] * 2

    _run_ws(case)


# ---------- 工具保护 ----------


def test_read_rejects_oversized_text_but_not_images(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_tools, "READ_MAX_BYTES", 16)
    (tmp_path / "big.log").write_text("x\n" * 40, encoding="utf-8")
    (tmp_path / "big.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 40)
    read = fs_tools.create_fs_tools(fs_tools.HostFS(str(tmp_path)))["read"]

    result = read("big.log")
    assert isinstance(result, ToolError) and "超过" in result
    # 图片放行到解码阶段（此处内容是假的，报损坏而非超限）
    assert "损坏" in read("big.png")


def test_container_fs_timeout_is_tool_error(tmp_path, monkeypatch):
    def hang(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(fs_tools.ContainerFS, "_ensure_running", lambda self: None)
    monkeypatch.setattr(fs_tools.subprocess, "run", hang)
    tools = fs_tools.create_fs_tools(fs_tools.ContainerFS("sid", str(tmp_path)))

    for result in (tools["read"]("a"), tools["write"]("a", "b")):
        assert isinstance(result, ToolError) and "超时" in result


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"results": [], "failed_results": []}, "未提取到网页正文"),
        ({"results": [{"raw_content": None}]}, "内容为空"),
        ({"results": [{"raw_content": "a" * 60000}]}, "超出单次 50000 字符上限"),
    ],
)
def test_web_fetch_edges(monkeypatch, payload, expected):
    class Response:
        ok = True

        def json(self):
            return payload

    monkeypatch.setattr(web_tools.requests, "post", lambda *a, **k: Response())
    result = web_tools.fetch("tavily", "key", "https://example.com")

    assert expected in result
    assert len(result) < 50200


def test_non_stream_non_json_success_page(monkeypatch):
    class Response:
        ok = True
        status_code = 200
        text = "<html>portal</html>"

        def json(self):
            raise ValueError("not json")

    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: Response())
    body = asyncio.run(llm._fetch_non_stream("u", {}, {}))
    assert "HTTP 200" in body["error"]["message"] and "portal" in body["error"]["message"]


# ---------- 后台结算 ----------


def _finished(make_session, text="中间结论") -> Session:
    session = make_session(prompt="任务")
    session.ui_messages[-1]["blocks"].append({"type": "text", "content": text})
    session.api_messages.append({"role": "assistant", "content": text})
    session.save_messages()
    return session


def test_wake_limit_reports_max_steps_and_can_resume(fake_llm, make_session):
    parent, child, grandchild = make_session(), _finished(make_session), _finished(make_session)

    async def case():
        kernel.background_jobs.update({child.id: parent.id, grandchild.id: child.id})
        kernel._auto_wakes[child.id] = kernel.MAX_AUTO_WAKES
        kernel._auto_wakes[parent.id] = kernel.MAX_AUTO_WAKES
        kernel._settle_background_job(grandchild.id)

        [notice] = queue.list_items(parent.id)
        assert notice["child_session_id"] == child.id and notice["status"] == "max_steps"
        assert queue.list_items(child.id)

        fake_llm.push_text("汇总完毕")
        subagent = create_subagent_tool(parent.meta["workspace_dir"], parent.id)
        result = await subagent(session_id=child.id)

        assert "status: completed" in result and "汇总完毕" in result
        assert queue.list_items(child.id) == []

    asyncio.run(case())


def test_deleting_pending_child_does_not_fake_completion(make_session):
    parent, child, grandchild = make_session(), _finished(make_session), _finished(make_session)

    async def case():
        kernel.background_jobs.update({child.id: parent.id, grandchild.id: child.id})
        kernel._auto_wakes[parent.id] = kernel.MAX_AUTO_WAKES
        Session.delete(grandchild.id)
        kernel.clear_session_state(grandchild.id)

        [notice] = queue.list_items(parent.id)
        assert notice["status"] == "stopped" and "已被我删除" in notice["content"]
        assert kernel.background_jobs == {}

    asyncio.run(case())


def test_empty_prompt_waits_for_pending_jobs(fake_llm, make_session):
    parent, child, grandchild = make_session(), _finished(make_session), make_session(prompt="慢任务")

    async def case():
        release = asyncio.Event()

        async def slow(_body, _on_delta):
            await release.wait()
            return fake_llm.text_response("孙结论")

        fake_llm.push(slow)
        fake_llm.push_text("最终结论")
        kernel.launch_background(grandchild, child.id)

        subagent = create_subagent_tool(parent.meta["workspace_dir"], parent.id)
        call = asyncio.create_task(subagent(session_id=child.id))
        await _until(lambda: child.id in kernel._idle_waiters)
        assert not call.done()

        release.set()
        assert "最终结论" in await asyncio.wait_for(call, timeout=3)

    asyncio.run(case())
