"""配置并发安全、停止真杀进程、流式断流保护、ToolError 状态与标题 / 通知协议。"""

import asyncio
import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from websockets.asyncio.client import connect as ws_connect

from ms_harness import config, kernel, llm, queue, webui
from ms_harness.session import Session, list_sessions, make_default_title
from ms_harness.tools import shell as shell_tools
from ms_harness.tools.shell import create_shell_tool
from ms_harness.tools.utils import ToolError, function_to_tool

from test_protocol import _recv_until, _register_webui_listeners, _start_ws_server

needs_pwsh = pytest.mark.skipif(
    not shell_tools.IS_WIN or shutil.which("pwsh") is None,
    reason="需要 Windows PowerShell 7",
)
needs_bash = pytest.mark.skipif(
    not shell_tools.IS_LINUX or shutil.which("bash") is None,
    reason="需要 Linux Bash",
)


def _tool_blocks(session_id: str) -> list[dict]:
    return [
        b
        for m in Session.load(session_id).ui_messages if m["role"] == "assistant"
        for b in m["blocks"] if b["type"] == "tool"
    ]


# ---------- 配置 ----------

def test_concurrent_config_reads_never_reset_custom_values(isolated_msh_home):
    path = isolated_msh_home / "config.yaml"
    custom_url = "https://custom-gateway.example/v1/chat/completions"
    # 只留 url，迫使并发读取同时走“补齐缺失键并回写”分支
    path.write_text(f"url: {custom_url}\n", encoding="utf-8")

    def read(i: int) -> str:
        if i % 25 == 0:
            path_tmp = isolated_msh_home / f"reset_{i}"
            with config._config_lock:
                path_tmp.write_text(f"url: {custom_url}\n", encoding="utf-8")
                path_tmp.replace(path)
        config.get_agents()
        config.get_subagents()
        return config.get_harness_config()["url"]

    with ThreadPoolExecutor(max_workers=20) as pool:
        assert set(pool.map(read, range(400))) == {custom_url}

    text = path.read_text(encoding="utf-8")
    assert custom_url in text and "openrouter.ai" not in text
    assert "max_steps" in text
    assert "api_key" not in text and "tools_dir" not in text
    assert not list(isolated_msh_home.glob("*.tmp"))


@pytest.mark.parametrize("broken", [
    'port: 9000\nurl: "未闭合\n',
    "- port: 9000\n",
    "# 只剩注释 custom-secret-token\n",
])
def test_broken_config_raises_and_keeps_file(isolated_msh_home, broken):
    path = isolated_msh_home / "config.yaml"
    path.write_text(broken, encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="配置文件解析异常") as exc_info:
        config.get_harness_config()
    assert "custom-secret-token" not in str(exc_info.value)
    assert path.read_bytes() == before


def test_empty_config_is_initialized(isolated_msh_home):
    path = isolated_msh_home / "config.yaml"
    path.write_text("", encoding="utf-8")
    cfg = config.get_harness_config()
    assert cfg["port"] == 8000
    assert "api_key" not in cfg and "tools_dir" not in cfg
    text = path.read_text(encoding="utf-8")
    assert "api_key" not in text and "tools_dir" not in text


def test_broken_config_at_run_time_becomes_error_interrupt(isolated_msh_home, make_session):
    async def case():
        session = make_session(prompt="hi")
        (isolated_msh_home / "config.yaml").write_text("- broken\n", encoding="utf-8")
        await kernel.run(session)
        interrupt = Session.load(session.id).get_interrupt()
        assert interrupt["reason"] == "error" and "配置文件解析异常" in interrupt["detail"]

    asyncio.run(case())


# ---------- 停止真杀进程 ----------

@needs_pwsh
def test_stop_kills_shell_process_tree_win(fake_llm, make_session):
    async def case():
        session = make_session(prompt="跑命令", tools=["shell"])
        workspace = Path(session.meta["workspace_dir"])
        started, marker = workspace / "started.txt", workspace / "marker.txt"
        # 再套一层子 pwsh，验证整棵进程树而非仅直接子进程被杀
        fake_llm.push_tool_call("shell", {"command": (
            "Set-Content started.txt 1; "
            "pwsh -NoProfile -Command 'Start-Sleep 3; Set-Content marker.txt x'"
        )})
        task = kernel.start(session)

        async def wait_started():
            while not started.exists():
                await asyncio.sleep(0.02)

        await asyncio.wait_for(wait_started(), timeout=15)
        await asyncio.sleep(0.3)
        t0 = time.monotonic()
        kernel.stop(session.id)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2.5)
        assert time.monotonic() - t0 < 2.0

        await asyncio.sleep(4.0)
        assert not marker.exists()
        (block,) = _tool_blocks(session.id)
        assert block["status"] == "cancelled"

    asyncio.run(case())


@needs_pwsh
def test_shell_win_timeout_exit_code_and_output_dump(tmp_path):
    async def case():
        outputs_dir = tmp_path / "shell_outputs"
        shell = create_shell_tool(str(tmp_path), outputs_dir=outputs_dir)
        ok = await shell("Write-Output hi")
        assert not isinstance(ok, ToolError) and ok.startswith("exit_code: 0\noutput:\n")
        assert "hi" in ok

        failed = await shell("exit 3")
        assert isinstance(failed, ToolError) and failed.startswith("exit_code: 3\noutput:\n")

        slow = await shell("Write-Output before; Start-Sleep 30", timeout=4)
        assert isinstance(slow, ToolError) and "超时" in slow and "before" in slow

        big = await shell_tools.exec_shell(
            "Write-Output ('A' * 300)",
            str(tmp_path),
            outputs_dir=outputs_dir,
            max_chars=80,
        )
        assert not isinstance(big, ToolError)
        saved_file = (outputs_dir / "00001.txt").resolve()
        assert saved_file.is_file()
        assert str(saved_file) in big
        assert "A" * 300 in saved_file.read_text(encoding="utf-8")

    asyncio.run(case())


@needs_bash
def test_shell_linux_exec_utf8_exit_and_output_dump(tmp_path):
    async def case():
        outputs_dir = tmp_path / "shell_outputs"
        shell = create_shell_tool(str(tmp_path), outputs_dir=outputs_dir)

        ok = await shell('echo "你好 Linux"; echo "msh=${MSH_CMD:-unset}"')
        assert not isinstance(ok, ToolError)
        assert ok.startswith("exit_code: 0\noutput:\n")
        assert "你好 Linux" in ok
        assert "msh=unset" in ok

        failed = await shell('echo "err-msg" >&2; exit 3')
        assert isinstance(failed, ToolError)
        assert failed.startswith("exit_code: 3\noutput:\n")
        assert "err-msg" in failed

        big = await shell_tools.exec_shell(
            "python3 -c 'print(\"你\" * 300)'",
            str(tmp_path),
            outputs_dir=outputs_dir,
            max_chars=80,
        )
        assert not isinstance(big, ToolError)
        saved_file = (outputs_dir / "00001.txt").resolve()
        assert saved_file.is_file()
        assert str(saved_file) in big
        assert "你" * 300 in saved_file.read_text(encoding="utf-8")

    asyncio.run(case())


@needs_bash
def test_shell_linux_timeout_kills_process_group(tmp_path):
    async def case():
        marker = tmp_path / "marker.txt"
        shell = create_shell_tool(str(tmp_path))
        slow = await shell(
            "echo before; bash -c 'sleep 2; printf x > marker.txt' & wait",
            timeout=1,
        )
        assert isinstance(slow, ToolError) and "超时" in slow and "before" in slow
        await asyncio.sleep(2.5)
        assert not marker.exists()

    asyncio.run(case())


@needs_bash
def test_stop_kills_shell_process_group_linux(fake_llm, make_session):
    async def case():
        session = make_session(prompt="跑命令", tools=["shell"])
        workspace = Path(session.meta["workspace_dir"])
        started, marker = workspace / "started.txt", workspace / "marker.txt"
        # 再套一层子 bash，验证整组子进程被 os.killpg 终止
        fake_llm.push_tool_call("shell", {"command": (
            "printf 1 > started.txt; "
            "bash -c 'sleep 3; printf x > marker.txt'"
        )})
        task = kernel.start(session)

        async def wait_started():
            while not started.exists():
                await asyncio.sleep(0.02)

        await asyncio.wait_for(wait_started(), timeout=10)
        await asyncio.sleep(0.2)
        t0 = time.monotonic()
        kernel.stop(session.id)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2.5)
        assert time.monotonic() - t0 < 2.0

        await asyncio.sleep(3.5)
        assert not marker.exists()
        (block,) = _tool_blocks(session.id)
        assert block["status"] == "cancelled"

    asyncio.run(case())


def test_shell_schema_and_unsupported_platform(monkeypatch, tmp_path):
    for doc in (shell_tools._WIN_DOC, shell_tools._LINUX_DOC, shell_tools._UNSUPPORTED_DOC):
        fn = create_shell_tool(str(tmp_path))
        fn.__doc__ = doc
        schema = function_to_tool(fn)["function"]
        assert schema["name"] == "shell"
        assert schema["parameters"]["required"] == ["command"]
        assert set(schema["parameters"]["properties"].keys()) == {"command", "timeout"}

    monkeypatch.setattr(shell_tools, "IS_WIN", False)
    monkeypatch.setattr(shell_tools, "IS_LINUX", False)
    res = asyncio.run(create_shell_tool(str(tmp_path))("echo hi"))
    assert isinstance(res, ToolError) and "不支持 shell 工具" in res


# ---------- 流式完整性 ----------

def _sse_post(lines: list[str], seen: dict):
    class Response:
        ok = True
        encoding = None
        headers: dict = {}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def iter_lines(self, decode_unicode=True):
            return iter(lines)

    def post(url, **kwargs):
        seen.update(kwargs)
        return Response()

    return post


def _delta_line(content: str, finish_reason: str | None = None) -> str:
    choice = {"delta": {"content": content}, "finish_reason": finish_reason}
    return "data: " + json.dumps({"choices": [choice]})


@pytest.mark.parametrize("tail", [["data: [DONE]"], []])
def test_truncated_stream_becomes_error_interrupt(monkeypatch, make_session, tail):
    seen = {}
    monkeypatch.setattr(llm, "STREAM", True)
    monkeypatch.setattr(llm.requests, "post", _sse_post([_delta_line("半截"), *tail], seen))

    async def case():
        session = make_session(prompt="hi")
        await kernel.run(session)
        blocks = Session.load(session.id).ui_messages[-1]["blocks"]
        if tail:
            assert blocks == [{"type": "text", "content": "半截"}]
        else:
            (block,) = blocks
            assert block["type"] == "interrupt" and block["reason"] == "error"
            assert "意外中断" in block["detail"]

    asyncio.run(case())
    assert seen["timeout"] == (15, 180)


@pytest.mark.parametrize("lines", [
    [_delta_line("完整", "stop")],
    ['data: {"error": {"message": "upstream 502"}}'],
])
def test_stream_with_finish_reason_or_error_is_not_reported_as_truncated(monkeypatch, lines):
    monkeypatch.setattr(llm.requests, "post", _sse_post(lines, {}))
    result = asyncio.run(llm._fetch_stream("http://x", {}, {}))
    assert "choices" in result or result["error"]["message"] == "upstream 502"


# ---------- ToolError -> UI 状态 ----------

def test_business_errors_mark_tool_blocks_failed(isolated_msh_home, fake_llm, make_session):
    commands = [
        ("read", {"path": "missing.txt"}, "failed"),
        ("edit", {"path": "missing.txt", "old_str": "a", "new_str": "b"}, "failed"),
        ("subagent", {"prompt": "x", "model": "nope"}, "failed"),
        ("subagent", {"session_id": "../x", "status_only": True}, "failed"),
        ("subagent", {}, "completed"),
        ("write", {"path": "a.txt", "content": "错误：这只是文件内容"}, "completed"),
        ("read", {"path": "a.txt"}, "completed"),
    ]
    if (shell_tools.IS_WIN and shutil.which("pwsh")) or (shell_tools.IS_LINUX and shutil.which("bash")):
        commands.append(("shell", {"command": "exit 3"}, "failed"))

    async def case():
        for i, (name, args, _) in enumerate(commands):
            fake_llm.push_tool_call(name, args, call_id=f"c{i}")
        fake_llm.push_text("结束")
        (isolated_msh_home / "config.yaml").write_text("max_steps: 0\n", encoding="utf-8")
        session = make_session(prompt="测", tools=["read", "write", "edit", "shell", "subagent"])
        await kernel.run(session)

        blocks = _tool_blocks(session.id)
        assert [b["status"] for b in blocks] == [status for *_, status in commands]
        assert all(type(b["result"]) is str for b in blocks)
        first = next(m for m in Session.load(session.id).api_messages if m["role"] == "tool")
        assert json.loads(first["content"]) == {"result": blocks[0]["result"]}

    asyncio.run(case())


def test_child_error_result_is_tool_error(isolated_msh_home, fake_llm, make_session):
    from ms_harness.tools.subagent import create_subagent_tool

    (isolated_msh_home / "subagents.yaml").write_text("- model: test-subagent\n", encoding="utf-8")

    def boom(_req, _on_delta):
        raise ConnectionError("net down")

    async def case():
        parent = make_session()
        tool = create_subagent_tool(parent.meta["workspace_dir"], parent.id)
        fake_llm.push(boom, boom, boom, boom)
        result = await tool(prompt="子任务", model="test-subagent")
        assert isinstance(result, ToolError) and "status: error" in result

    asyncio.run(case())


# ---------- 标题 / 应用目录 / 通知协议 ----------

def test_ws_title_on_create_and_update_and_open_app_dir(
    fake_llm, make_session, monkeypatch, isolated_msh_home,
):
    opened = []
    monkeypatch.setattr(config.os, "startfile", opened.append, raising=False)

    async def case():
        _register_webui_listeners()
        webui.webui_clients.clear()
        server, ws_url = await _start_ws_server()
        try:
            workspace = make_session().meta["workspace_dir"]
            cfg = {
                "workspace_dir": workspace, "model": "test-model", "provider": "",
                "effort": "", "tools": [], "system_prompt": "",
            }
            async with ws_connect(ws_url) as ws:
                await asyncio.wait_for(ws.recv(), timeout=2.0)

                async def request(payload: dict, reply: str) -> dict:
                    await ws.send(json.dumps(payload))
                    msg, _ = await _recv_until(ws, lambda m: m.get("type") == reply)
                    return msg

                async def create(**extra) -> dict:
                    fake_llm.push_text("好")
                    loaded = await request({
                        "type": "submit_chat", "session_id": None,
                        "content": "hi", "config": dict(cfg), **extra,
                    }, "session_loaded")
                    await _recv_until(ws, lambda m: (
                        m.get("type") == "running_state" and not m["running_sessions"]
                    ))
                    return loaded

                named = await create(title="  我的标题  ")
                assert named["meta"]["title"] == "我的标题"
                blank = await create(title="   ")
                assert blank["meta"]["title"] == make_default_title(blank["session_id"])
                sid = named["session_id"]

                async def update(config_extra=None, **extra) -> dict:
                    msg = await request({
                        "type": "update_config", "session_id": sid,
                        "config": {**cfg, **(config_extra or {})}, **extra,
                    }, "config_updated")
                    assert {s["id"]: s["title"] for s in msg["sessions"]}[sid] == msg["meta"]["title"]
                    return msg["meta"]

                assert (await update())["title"] == "我的标题"
                assert (await update({"title": "内层"}))["title"] == "内层"
                assert (await update({"title": "内层"}, title="顶层"))["title"] == "顶层"
                assert (await update(title=""))["title"] == make_default_title(sid)
                assert all(a.keys() <= {"name", "tools", "skills", "mcp", *config.TEXT_KEYS} for a in config.get_agents())

                await ws.send(json.dumps({"type": "open_app_dir"}))
                for removed in ("open_settings", "open_agents", "pick_dir"):
                    error = await request({"type": removed}, "error")
                    assert error["request_type"] == removed
                assert opened == [isolated_msh_home]
        finally:
            server.close()
            await server.wait_closed()
            webui.webui_clients.clear()

    asyncio.run(case())
    assert any(s["title"] == "test-session" for s in list_sessions())


def test_background_notification_carries_child_title(make_session):
    async def case():
        parent = make_session(title="父")
        parent.ui_messages.append({
            "role": "assistant",
            "blocks": [{"type": "interrupt", "reason": "stopped"}],
        })
        parent.save_messages()
        child = make_session(prompt="子任务", title="调研子任务")
        child.ui_messages[-1]["blocks"].append({"type": "text", "content": "结论"})
        child.save_messages()

        kernel.background_jobs[child.id] = parent.id
        kernel._settle_background_job(child.id)
        (item,) = queue.list_items(parent.id)
        assert item["child_title"] == "调研子任务"
        assert 'title="调研子任务"' in item["content"]

        session = Session.load(parent.id)
        note = session.add_queued_messages([item]) and session.ui_messages[-2]
        assert note["kind"] == "subagent_notification"
        assert note["child_title"] == "调研子任务"
        assert 'title=\\"调研子任务\\"' in json.dumps(session.api_messages[-1], ensure_ascii=False)

    asyncio.run(case())
