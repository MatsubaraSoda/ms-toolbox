"""后端审计问题的回归测试：忙碌锁定、存档健壮性、回溯清理、配置容错、工具保护与后台结算。"""

import asyncio
import base64
import io
import json

from PIL import Image
import pytest
from websockets.asyncio.client import connect as ws_connect
from websockets.asyncio.server import serve as ws_serve

from ms_harness import config, kernel, llm, queue, webui
from ms_harness.session import Session, list_sessions
from ms_harness.tools import fs as fs_tools
from ms_harness.tools.subagent import create_subagent_tool
from ms_harness.tools.utils import ToolError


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
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), color=(255, 0, 0)).save(buf, format="PNG")
    png_data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    session.add_user_message("two", files=[{"name": "a.png", "data_url": png_data_url}])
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


# ---------- 配置更新与删除 ----------


def test_workspace_change_and_delete_session(make_session, tmp_path):
    session = make_session(tools=["shell"])
    moved = tmp_path / "moved"
    moved.mkdir()

    async def case(connect):
        async with connect() as ws, connect() as other:
            await _recv_type(ws, "init_state")
            await _recv_type(other, "init_state")
            await _send(
                ws, type="update_config", session_id=session.id,
                config={"workspace_dir": str(moved), "tools": ["shell"]},
            )
            updated = await _recv_type(other, "config_updated")
            assert updated["meta"]["workspace_dir"] == str(moved)

            await _send(ws, type="delete_session", session_id=session.id)
            deleted = await _recv_type(other, "session_deleted")
            assert deleted["session_id"] == session.id

    _run_ws(case)


# ---------- 工具保护 ----------


def test_read_rejects_oversized_files(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_tools, "READ_MAX_BYTES", 16)
    (tmp_path / "big.log").write_text("x\n" * 40, encoding="utf-8")
    (tmp_path / "big.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 40)
    read = fs_tools.create_fs_tools(fs_tools.HostFS(str(tmp_path)))["read"]

    result = read("big.log")
    assert isinstance(result, ToolError) and "超过" in result
    # M2：所有模态统一 20 MiB 体积守卫，超大光栅图不再豁免读入内存
    img_result = read("big.png")
    assert isinstance(img_result, ToolError) and "超过" in img_result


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
        assert notice["status"] == "stopped" and "已被移除" in notice["content"]
        assert "已被我删除" not in notice["content"]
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


# ---------- Scoped Skills 老会话容错与原子更新 ----------


def test_legacy_session_with_skill_tool_loads_readonly_and_update_config_is_atomic(
    isolated_msh_home, make_session, tmp_path
):
    skills_root = tmp_path / "skills"
    for name, desc in (("alpha", "Alpha skill"), ("beta", "Beta skill")):
        d = skills_root / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\ndescription: {desc}\n---\n# {name}\n", encoding="utf-8")

    cfg_path = isolated_msh_home / "config.yaml"
    cfg_lines = cfg_path.read_text(encoding="utf-8").splitlines()
    cfg_path.write_text(
        "\n".join(
            f"skills_dir: {skills_root}" if line.startswith("skills_dir:") else line
            for line in cfg_lines
        )
        + "\n",
        encoding="utf-8",
    )

    ws = tmp_path / "ws"
    ws.mkdir()

    # 1. 老会话 meta.json：tools 含历史 "skill"，缺少 skills 与 mcp 字段
    legacy_id = "20250101_000000_legacy00-0000-0000-0000-000000000088"
    legacy_dir = config.get_sessions_dir() / legacy_id
    legacy_dir.mkdir(parents=True)
    legacy_meta_raw = {
        "id": legacy_id,
        "title": "老技能会话",
        "workspace_dir": str(ws),
        "model": "test-model",
        "provider": "",
        "effort": "medium",
        "baseline_effort": "medium",
        "tools": ["read", "skill"],
        "system_prompt": "legacy prompt",
    }
    (legacy_dir / "meta.json").write_text(
        json.dumps(legacy_meta_raw, ensure_ascii=False), encoding="utf-8"
    )
    legacy_ui = [
        {"role": "user", "content": "查技能", "rewind_to": 0},
        {
            "role": "assistant",
            "blocks": [
                {
                    "type": "tool",
                    "call_id": "c_old",
                    "name": "skill",
                    "args": {"name": "alpha"},
                    "result": "# Skill: alpha",
                    "status": "completed",
                },
                {"type": "text", "content": "已查阅"},
            ],
        },
    ]
    (legacy_dir / "ui_messages.json").write_text(
        json.dumps(legacy_ui, ensure_ascii=False), encoding="utf-8"
    )
    (legacy_dir / "api_messages.json").write_text("[]", encoding="utf-8")

    # 正常会话（用于验证原子更新）
    normal = make_session(tools=["read"], skills=["alpha"], system_prompt="orig prompt")
    normal_meta_path = normal.session_dir / "meta.json"
    normal_before_bytes = normal_meta_path.read_bytes()

    async def case(connect):
        async with connect() as ws_client:
            init_msg = await _recv_type(ws_client, "init_state")
            assert init_msg["skills"] == ["alpha", "beta"]

            # 老会话只读加载不崩，skills 归一化为 []，历史消息完好
            await _send(ws_client, type="load_session", session_id=legacy_id)
            loaded = await _recv_type(ws_client, "session_loaded")
            assert loaded["meta"]["skills"] == []
            assert loaded["meta"]["tools"] == ["read", "skill"]
            assert loaded["messages"] == legacy_ui

            # update_config 传 tools: ["skill"] -> Fail-closed 且不篡改原存档
            await _send(
                ws_client,
                type="update_config",
                session_id=normal.id,
                config={
                    "workspace_dir": normal.meta["workspace_dir"],
                    "tools": ["read", "skill"],
                    "skills": ["alpha"],
                    "system_prompt": "must_not_save",
                },
            )
            err = await _recv_type(ws_client, "error")
            assert err["request_type"] == "update_config"
            assert "skill" in err["message"]
            assert normal_meta_path.read_bytes() == normal_before_bytes

            # update_config 传非法 skills（非 list / 空串 / 重复 / 未知）-> 原子回滚保持原值
            for bad_skills in ("beta", [""], ["alpha", "alpha"], ["ghost"]):
                await _send(
                    ws_client,
                    type="update_config",
                    session_id=normal.id,
                    config={
                        "workspace_dir": normal.meta["workspace_dir"],
                        "tools": ["read", "shell"],
                        "skills": bad_skills,
                        "system_prompt": "must_not_save",
                    },
                )
                bad_err = await _recv_type(ws_client, "error")
                assert bad_err["request_type"] == "update_config"
                assert normal_meta_path.read_bytes() == normal_before_bytes
                reloaded = Session.load(normal.id)
                assert reloaded.meta["tools"] == ["read"]
                assert reloaded.meta["skills"] == ["alpha"]
                assert reloaded.meta["system_prompt"] == "orig prompt"

            # 合法更新 skills -> 同步落盘 meta.skills 与 tool_schemas（顺序 tools -> skills）
            await _send(
                ws_client,
                type="update_config",
                session_id=normal.id,
                config={
                    "workspace_dir": normal.meta["workspace_dir"],
                    "tools": ["read", "shell"],
                    "skills": ["beta"],
                    "system_prompt": "updated prompt",
                },
            )
            updated = await _recv_type(ws_client, "config_updated")
            assert updated["meta"]["tools"] == ["read", "shell"]
            assert updated["meta"]["skills"] == ["beta"]
            assert [s["function"]["name"] for s in updated["meta"]["tool_schemas"]] == [
                "read",
                "shell",
                "skill",
            ]
            assert (
                updated["meta"]["tool_schemas"][2]["function"]["parameters"]["properties"]["name"]["enum"]
                == ["beta"]
            )

            # 清空 skills -> tool_schemas 不再含 skill
            await _send(
                ws_client,
                type="update_config",
                session_id=normal.id,
                config={
                    "workspace_dir": normal.meta["workspace_dir"],
                    "tools": ["read"],
                    "skills": [],
                },
            )
            cleared = await _recv_type(ws_client, "config_updated")
            assert cleared["meta"]["skills"] == []
            assert [s["function"]["name"] for s in cleared["meta"]["tool_schemas"]] == ["read"]

    _run_ws(case)
