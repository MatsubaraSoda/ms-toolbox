import asyncio
import json
import threading
from pathlib import Path

import pytest
from platformdirs import user_config_path

from ms_harness import config as harness_config
from ms_harness import catalog, kernel
from ms_harness.config import get_harness_dir, get_sessions_dir
from ms_harness.session import Session, list_sessions
from ms_harness.tools.utils import TOOL_STOPPED_RESULT, UNCAUGHT_EXCEPTION_PREFIX


def test_msh_home_isolation(
    isolated_msh_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    make_session,
):
    assert get_harness_dir() == isolated_msh_home
    assert get_sessions_dir() == isolated_msh_home / "sessions"
    assert (isolated_msh_home / "config.yaml").is_file()

    s = make_session(prompt="hello")
    assert s.session_dir.parent == isolated_msh_home / "sessions"
    assert len(list_sessions()) == 1

    # 动态切换 MSH_HOME 后，配置与会话读写立即跟随新目录
    other_home = isolated_msh_home.parent / "other_home"
    monkeypatch.setenv("MSH_HOME", str(other_home))
    assert get_harness_dir() == other_home
    assert list_sessions() == []

    # 未设置 MSH_HOME 时使用独立的 ms-harness platformdirs 目录（只校验路径计算，不写入宿主机目录）
    monkeypatch.delenv("MSH_HOME", raising=False)
    expected_default = user_config_path("ms-harness", appauthor=False)
    assert get_harness_dir() == expected_default
    assert harness_config.HARNESS_DIR == expected_default


def test_normal_turn(fake_llm, make_session):
    async def run_case():
        deltas: list[tuple[str, str, str]] = []
        running_snapshots: list[list[str]] = []
        updates = 0

        async def on_delta(session_id: str, block_type: str, delta: str):
            deltas.append((session_id, block_type, delta))

        async def on_running_change():
            running_snapshots.append(kernel.get_running_sessions())

        async def on_update(_session: Session):
            nonlocal updates
            updates += 1

        kernel.add_listener(
            on_running_change=on_running_change,
            on_update=on_update,
            on_delta=on_delta,
        )

        async def scripted_reply(req: dict, push_delta):
            assert req["messages"][0]["role"] == "system"
            assert req["messages"][-1]["role"] == "user"
            await push_delta("thought", "先思考")
            await push_delta("text", "你好！")
            return fake_llm.text_response("你好！", reasoning="先思考")

        fake_llm.push(scripted_reply)
        session = make_session(prompt="请打个招呼")

        await kernel.run(session)

        assert not kernel.is_running(session.id)
        assert kernel.get_running_sessions() == []
        assert running_snapshots[0] == [session.id]
        assert running_snapshots[-1] == []
        assert updates >= 2
        assert deltas == [
            (session.id, "thought", "先思考"),
            (session.id, "text", "你好！"),
        ]

        reloaded = Session.load(session.id)
        assert reloaded.get_interrupt() is None
        blocks = reloaded.ui_messages[-1]["blocks"]
        assert len(blocks) == 2
        assert blocks[0]["type"] == "thought"
        assert blocks[0]["content"] == "先思考"
        assert isinstance(blocks[0]["seconds"], int) and blocks[0]["seconds"] >= 1
        assert blocks[1] == {"type": "text", "content": "你好！"}
        assert reloaded.api_messages[-1] == {
            "role": "assistant",
            "content": "你好！",
        }

    asyncio.run(run_case())


def test_tool_call_execution_and_closure(fake_llm, make_session, tmp_path: Path):
    async def run_case():
        fake_llm.push_tool_call(
            "write",
            {"path": "note.txt", "content": "line1\n"},
            call_id="call_write_1",
        )
        fake_llm.push_text("文件已写入完成。")

        session = make_session(prompt="写入 note.txt", tools=["write", "read"])
        await kernel.run(session)

        written_file = Path(session.meta["workspace_dir"]) / "note.txt"
        assert written_file.read_text(encoding="utf-8") == "line1\n"

        reloaded = Session.load(session.id)
        assert reloaded.get_interrupt() is None

        # 验证 api_messages 中 assistant(tool_calls) -> tool(闭合) -> assistant(终答) 协议合法
        roles = [m["role"] for m in reloaded.api_messages]
        assert roles == ["user", "assistant", "tool", "assistant"]
        assert reloaded.api_messages[2]["tool_call_id"] == "call_write_1"
        tool_payload = json.loads(reloaded.api_messages[2]["content"])
        assert "note.txt" in tool_payload["result"]

        # 第二次请求发给模型时，已经携带合法闭合后的 tool 消息
        assert len(fake_llm.requests) == 2
        second_msgs = fake_llm.requests[1]["messages"]
        assert second_msgs[-1]["role"] == "tool"
        assert second_msgs[-1]["tool_call_id"] == "call_write_1"

        blocks = reloaded.ui_messages[-1]["blocks"]
        assert blocks[0]["type"] == "tool"
        assert blocks[0]["name"] == "write"
        assert blocks[1] == {"type": "text", "content": "文件已写入完成。"}

    asyncio.run(run_case())


def test_stop_immediately_before_scheduled(fake_llm, make_session):
    async def run_case():
        running_snapshots: list[list[str]] = []
        updated_sessions: list[str] = []

        async def on_running_change():
            running_snapshots.append(kernel.get_running_sessions())

        async def on_update(s: Session):
            updated_sessions.append(s.id)

        kernel.add_listener(
            on_running_change=on_running_change,
            on_update=on_update,
        )

        fake_llm.push_text("不应该被请求到")
        session = make_session(prompt="立即取消测试")

        task = kernel.start(session)
        assert kernel.is_running(session.id)

        # 任务尚未得到第一次事件循环调度即刻 stop
        kernel.stop(session.id)

        with pytest.raises(asyncio.CancelledError):
            await task

        # 让 add_done_callback 调度的异步通知回调也完成冲刷
        await asyncio.sleep(0)

        assert not kernel.is_running(session.id)
        assert kernel.get_running_sessions() == []
        assert fake_llm.requests == []

        reloaded = Session.load(session.id)
        assert reloaded.get_interrupt() == {"type": "interrupt", "reason": "stopped"}
        assert session.id in updated_sessions
        assert running_snapshots[-1] == []

    asyncio.run(run_case())


def test_unknown_tool_name_closes_protocol_without_crash(fake_llm, make_session):
    async def run_case():
        fake_llm.push_tool_call(
            "nonexistent_magic_tool",
            {"foo": "bar"},
            call_id="call_bad_1",
        )
        fake_llm.push_text("抱歉，刚才调用了不存在的工具，现已直接回答。")

        session = make_session(prompt="请回答问题", tools=["read"])
        await kernel.run(session)

        assert not kernel.is_running(session.id)
        reloaded = Session.load(session.id)
        assert reloaded.get_interrupt() is None

        # 协议轨必须合法闭合，不得留下悬空的 tool_calls
        roles = [m["role"] for m in reloaded.api_messages]
        assert roles == ["user", "assistant", "tool", "assistant"]
        assert reloaded.api_messages[2]["tool_call_id"] == "call_bad_1"
        tool_result_text = json.loads(reloaded.api_messages[2]["content"])["result"]
        assert "nonexistent_magic_tool" in tool_result_text
        assert "不存在" in tool_result_text

        # UI 轨记录对应工具错误提示，随后模型自纠完成回复
        blocks = reloaded.ui_messages[-1]["blocks"]
        assert blocks[0]["type"] == "tool"
        assert blocks[0]["name"] == "nonexistent_magic_tool"
        assert "nonexistent_magic_tool" in blocks[0]["result"]
        assert blocks[1] == {
            "type": "text",
            "content": "抱歉，刚才调用了不存在的工具，现已直接回答。",
        }

    asyncio.run(run_case())


def test_parent_stop_cancels_sync_subagent(
    isolated_msh_home: Path,
    fake_llm,
    make_session,
):
    (isolated_msh_home / "subagents.yaml").write_text(
        "- model: test-subagent\n",
        encoding="utf-8",
    )

    async def run_case():
        child_started = asyncio.Event()
        child_block = asyncio.Event()

        async def child_hanging_llm(_req: dict, _on_delta):
            child_started.set()
            await child_block.wait()
            return fake_llm.text_response("unreachable")

        fake_llm.push_tool_call(
            "subagent",
            {
                "prompt": "执行一个会挂起的子任务",
                "model": "test-subagent",
                "title": "child-task",
            },
            call_id="call_sub_1",
        )
        fake_llm.push(child_hanging_llm)

        parent = make_session(prompt="请委派子会话", tools=["subagent"], title="parent-task")
        parent_task = kernel.start(parent)

        await asyncio.wait_for(child_started.wait(), timeout=2.0)

        running = kernel.get_running_sessions()
        assert parent.id in running
        child_ids = [sid for sid in running if sid != parent.id]
        assert len(child_ids) == 1
        child_id = child_ids[0]

        # 仅停止父会话，应穿透取消同步子会话
        kernel.stop(parent.id)

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(parent_task, timeout=2.0)

        await asyncio.sleep(0)

        assert not kernel.is_running(parent.id)
        assert not kernel.is_running(child_id)
        assert kernel.get_running_sessions() == []

        parent_reloaded = Session.load(parent.id)
        child_reloaded = Session.load(child_id)

        assert child_reloaded.get_interrupt() == {"type": "interrupt", "reason": "stopped"}
        assert parent_reloaded.get_interrupt() == {"type": "interrupt", "reason": "stopped"}

        # 父会话未完成的 subagent tool_call 必须已被合法闭合
        assert parent_reloaded.api_messages[-1]["role"] == "tool"
        assert parent_reloaded.api_messages[-1]["tool_call_id"] == "call_sub_1"
        closed_payload = json.loads(parent_reloaded.api_messages[-1]["content"])
        assert closed_payload["result"] == TOOL_STOPPED_RESULT

    asyncio.run(run_case())


def test_uncaught_tool_exception_compacts_traceback_and_saves_error_txt(
    fake_llm,
    make_session,
    monkeypatch: pytest.MonkeyPatch,
):
    from ms_harness.tools import fs as fs_tools

    def deep_boom(depth: int):
        if depth <= 0:
            raise ValueError("deep internal failure")
        return deep_boom(depth - 1)

    def exploding_read_bytes(self, path: str):
        deep_boom(8)

    monkeypatch.setattr(fs_tools.HostFS, "read_bytes", exploding_read_bytes)

    async def run_case():
        fake_llm.push_tool_call("read", {"path": "x.txt"}, call_id="call_boom")
        fake_llm.push_text("已处理异常")

        session = make_session(prompt="触发深层异常", tools=["read"])
        await kernel.run(session)

        reloaded = Session.load(session.id)
        tool_block = next(b for b in reloaded.ui_messages[-1]["blocks"] if b["type"] == "tool")
        assert tool_block["status"] == "failed"
        result_text = tool_block["result"]
        assert result_text.startswith(f"{UNCAUGHT_EXCEPTION_PREFIX} 工具 'read' 抛出 ValueError:")
        assert "[已省略中间" in result_text and "层栈帧]" in result_text
        assert "deep internal failure" in result_text
        assert "处理指引：" in result_text
        assert "向我汇报" not in result_text

        error_txt = (session.session_dir / "error.txt").read_text(encoding="utf-8")
        assert "ValueError: deep internal failure" in error_txt
        assert error_txt.count("deep_boom") >= 8

    asyncio.run(run_case())


def test_cancel_during_build_request_writes_stopped_interrupt(
    fake_llm,
    make_session,
    monkeypatch: pytest.MonkeyPatch,
):
    async def run_case():
        entered_build = threading.Event()
        release_build = threading.Event()
        updates: list[list[dict]] = []

        async def on_update(s: Session):
            updates.append(list(s.ui_messages[-1]["blocks"]))

        kernel.add_listener(on_update=on_update)

        def blocking_modalities(_model_id: str) -> set[str]:
            entered_build.set()
            release_build.wait(timeout=5.0)
            return {"text", "image"}

        monkeypatch.setattr(catalog, "get_model_modalities", blocking_modalities)

        session = make_session(prompt="在 build_request 期间停止")
        task = kernel.start(session)

        # 等待确认内核协程已进入 build_request（阻塞在拉取模态列表期间）
        while not entered_build.is_set():
            await asyncio.sleep(0.005)

        kernel.stop(session.id)
        try:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2.0)
        finally:
            release_build.set()

        await asyncio.sleep(0)

        assert not kernel.is_running(session.id)
        assert fake_llm.requests == []

        reloaded = Session.load(session.id)
        assert reloaded.get_interrupt() == {"type": "interrupt", "reason": "stopped"}
        assert updates[-1] == [{"type": "interrupt", "reason": "stopped"}]

    asyncio.run(run_case())


def test_scoped_skills_loop_execution_whitelist_and_native_exception_routing(
    isolated_msh_home: Path,
    fake_llm,
    make_session,
    tmp_path: Path,
):
    from ms_harness.tools.utils import ERROR_PREFIX

    skills_root = tmp_path / "skills"
    alpha_dir = skills_root / "alpha"
    (alpha_dir / "references").mkdir(parents=True)
    (alpha_dir / "SKILL.md").write_text(
        "---\ndescription: Alpha skill\n---\n# Alpha\nALPHA_GUIDE\n",
        encoding="utf-8",
    )
    (alpha_dir / "references" / "guide.md").write_text("ALPHA_REF_CONTENT", encoding="utf-8")

    beta_dir = skills_root / "beta"
    beta_dir.mkdir(parents=True)
    (beta_dir / "SKILL.md").write_text(
        "---\ndescription: Beta skill\n---\n# Beta\nBETA_SECRET_CONTENT\n",
        encoding="utf-8",
    )

    cfg_path = isolated_msh_home / "config.yaml"
    lines = cfg_path.read_text(encoding="utf-8").splitlines()
    updated = [
        f"skills_dir: {skills_root}" if line.startswith("skills_dir:") else line
        for line in lines
    ]
    cfg_path.write_text("\n".join(updated) + "\n", encoding="utf-8")

    async def run_case():
        # 1. 空 skills 会话不注册 skill schema 与 tool_map
        no_skill_sess = make_session(prompt="无技能", tools=["read"])
        s0, m0 = no_skill_sess.get_frozen_tools()
        assert [s["function"]["name"] for s in s0] == ["read"]
        assert list(m0.keys()) == ["read"]

        # 2. 启用 alpha 技能：验证冻结顺序 tools -> skills、正常调用、未启用拦截与原生未捕获异常分流
        session = make_session(prompt="查阅技能", tools=["read"], skills=["alpha"])
        frozen_schemas, frozen_map = session.get_frozen_tools()
        assert [s["function"]["name"] for s in frozen_schemas] == ["read", "skill"]
        assert list(frozen_map.keys()) == ["read", "skill"]
        assert frozen_schemas[1]["function"]["parameters"]["properties"]["name"]["enum"] == ["alpha"]

        fake_llm.push_tool_call("skill", {"name": "alpha"}, call_id="c_s1")
        fake_llm.push_tool_call(
            "skill",
            {"name": "alpha", "path": "references/guide.md"},
            call_id="c_s2",
        )
        fake_llm.push_tool_call("skill", {"name": "beta"}, call_id="c_s3")
        fake_llm.push_tool_call("skill", {"unexpected_param": 1}, call_id="c_s4")
        fake_llm.push_text("技能查阅完成")

        await kernel.run(session)

        # 请求头中 tools 顺序保持 ["read", "skill"]
        assert [t["function"]["name"] for t in fake_llm.requests[0]["tools"]] == ["read", "skill"]

        reloaded = Session.load(session.id)
        assert reloaded.get_interrupt() is None
        tool_blocks = [
            b for b in reloaded.ui_messages[-1]["blocks"] if b["type"] == "tool"
        ]
        assert len(tool_blocks) == 4

        assert tool_blocks[0]["status"] == "completed"
        assert "ALPHA_GUIDE" in tool_blocks[0]["result"]
        assert "references/guide.md" in tool_blocks[0]["result"]

        assert tool_blocks[1]["status"] == "completed"
        assert tool_blocks[1]["result"] == "ALPHA_REF_CONTENT"

        # 未启用技能由白名单二次拦截返回 ToolError，loop 不崩溃
        assert tool_blocks[2]["status"] == "failed"
        assert tool_blocks[2]["result"].startswith(ERROR_PREFIX)
        assert "BETA_SECRET_CONTENT" not in tool_blocks[2]["result"]

        # loop.py 将 "skill" 归类为内核原生工具：未捕获异常走 UNCAUGHT_EXCEPTION_PREFIX 分支
        assert tool_blocks[3]["status"] == "failed"
        assert tool_blocks[3]["result"].startswith(
            f"{UNCAUGHT_EXCEPTION_PREFIX} 工具 'skill' 抛出 TypeError:"
        )
        assert "处理指引：" in tool_blocks[3]["result"]
        error_txt = (session.session_dir / "error.txt").read_text(encoding="utf-8")
        assert "TypeError" in error_txt

    asyncio.run(run_case())
