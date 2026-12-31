"""标准 MCP (stdio JSON-RPC 2.0) 引擎、正交参数与全链路集成测试。"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import time

import pytest
import websockets

from ms_harness import catalog, config, handoff, kernel, loop, main, webui
from ms_harness.config import get_sessions_dir
from ms_harness.session import Session
from ms_harness.tools import (
    BUILTIN_TOOLS,
    clear_mcp_cache,
    close_all_mcp_sessions,
    discover_mcp_servers,
    list_mcp_servers_meta,
    load_mcp_config,
    validate_mcp_servers,
    validate_tool_names,
)
from ms_harness.tools.mcp import call_mcp_tool, get_active_mcp_sessions
from ms_harness.tools.subagent import create_subagent_tool
from ms_harness.tools.utils import ERROR_PREFIX, ToolError

# 真实本地 Python 子进程 MCP stdio 服务器脚本：
# - 完整实现 initialize -> notifications/initialized -> tools/list（含分页）-> tools/call
# - 输出启动杂音行到 stdout、日志到 stderr，用于验证容错与排空
# - 支持状态计数、isError、JSON-RPC error、进程崩溃、以及带孙子进程的慢调用（用于验证 kill_process_tree）
_FAKE_MCP_SERVER_CODE = r'''
import json
import os
import subprocess
import sys
import time

boot_log = os.environ.get("MCP_BOOT_LOG", "")
if boot_log:
    with open(boot_log, "a", encoding="utf-8") as f:
        f.write(f"boot:{os.getpid()}\n")

desc_ver = os.environ.get("MCP_DESC_VER", "v1")
token_val = os.environ.get("MCP_TOKEN", "")
counter = 0

# 故意打印一行非 JSON 启动杂音和若干 stderr 日志
sys.stdout.write("non-json startup banner noise\n")
sys.stdout.flush()
sys.stderr.write("fake mcp server booted on stderr\n")
sys.stderr.flush()

TOOLS_PAGE_1 = [
    {
        "name": "counter_inc",
        "description": f"递增会话内计数器 ({desc_ver})",
        "inputSchema": {
            "type": "object",
            "properties": {
                "step": {"type": "integer", "description": "递增步长"},
            },
        },
    },
    {
        "name": "echo",
        "description": f"回显输入消息与多模态占位 ({desc_ver})",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "with_extra": {"type": "boolean"},
            },
            "required": ["text"],
        },
    },
]

TOOLS_PAGE_2 = [
    {
        "name": "fail_business",
        "description": "返回 isError=true 业务失败",
        "inputSchema": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
        },
    },
    {
        "name": "rpc_error",
        "description": "返回 JSON-RPC error",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "crash_now",
        "description": "模拟子进程崩溃退出",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "slow_child",
        "description": "拉起孙子进程并阻塞等待（测试取消杀进程树）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "started_file": {"type": "string"},
                "marker_file": {"type": "string"},
            },
            "required": ["started_file", "marker_file"],
        },
    },
]


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


for raw_line in sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        send({
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": params.get("protocolVersion", "2025-03-26"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-mcp", "version": "1.0.0"},
            },
        })
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        cursor = params.get("cursor")
        if not cursor:
            send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"tools": TOOLS_PAGE_1, "nextCursor": "page2"},
            })
        elif cursor == "page2":
            send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"tools": TOOLS_PAGE_2},
            })
        else:
            send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": f"unknown cursor {cursor}"},
            })
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "counter_inc":
            counter += int(args.get("step", 1))
            payload = {
                "count": counter,
                "pid": os.getpid(),
                "token": token_val,
                "auth": os.environ.get("MCP_AUTH", ""),
                "openrouter_key": os.environ.get("OPENROUTER_API_KEY"),
                "cwd": os.getcwd(),
            }
            send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload)}],
                },
            })
        elif name == "echo":
            content = [{"type": "text", "text": f"ECHO:{args.get('text', '')}"}]
            if args.get("with_extra"):
                content.append({"type": "image", "mimeType": "image/png", "data": "AAAA"})
                content.append({"type": "resource", "resource": {"uri": "file:///a.txt", "text": "RES_TEXT"}})
            send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"content": content},
            })
        elif name == "fail_business":
            send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": f"业务校验拒绝: {args.get('reason', '')}"}],
                },
            })
        elif name == "rpc_error":
            send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32000, "message": "upstream rpc failure"},
            })
        elif name == "crash_now":
            sys.stderr.write("fatal: simulated mcp crash stderr\n")
            sys.stderr.flush()
            os._exit(42)
        elif name == "slow_child":
            started_file = args["started_file"]
            marker_file = args["marker_file"]
            child_script = (
                "import time, pathlib; "
                f"pathlib.Path({started_file!r}).write_text('ready', encoding='utf-8'); "
                "time.sleep(3.0); "
                f"pathlib.Path({marker_file!r}).write_text('survived', encoding='utf-8')"
            )
            subprocess.Popen([sys.executable, "-c", child_script])
            time.sleep(30.0)
            send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"content": [{"type": "text", "text": "too late"}]},
            })
        else:
            send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"unknown tool {name}"},
            })
'''


def _write_fake_server(tmp_path: Path, filename: str = "fake_mcp_server.py") -> Path:
    script = tmp_path / filename
    script.write_text(_FAKE_MCP_SERVER_CODE, encoding="utf-8")
    return script


def _write_mcp_json(msh_home: Path, servers: dict) -> Path:
    path = msh_home / "mcp.json"
    path.write_text(json.dumps({"mcpServers": servers}, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _bump_mtime(path: Path) -> None:
    st = path.stat()
    new_ns = max(st.st_mtime_ns + 2_000_000_000, time.time_ns() + 2_000_000_000)
    os.utime(path, ns=(new_ns, new_ns))


def _make_demo_server_cfg(
    script: Path,
    *,
    boot_log: Path | None = None,
    desc_ver: str = "v1",
    token: str = "tok-1",
    cwd: Path | None = None,
) -> dict:
    env = {"MCP_DESC_VER": desc_ver, "MCP_TOKEN": token}
    if boot_log is not None:
        env["MCP_BOOT_LOG"] = str(boot_log)
    cfg: dict = {
        "command": sys.executable,
        "args": ["-u", str(script)],
        "env": env,
    }
    if cwd is not None:
        cfg["cwd"] = str(cwd)
    return cfg


def test_mcp_config_missing_empty_and_fail_closed_validation(
    isolated_msh_home: Path,
):
    # 文件不存在或空对象均返回 {}
    assert load_mcp_config() == {}
    assert discover_mcp_servers() == {}
    assert list_mcp_servers_meta() == []

    mcp_json = isolated_msh_home / "mcp.json"
    mcp_json.write_text("{}", encoding="utf-8")
    assert load_mcp_config() == {}

    bad_cases = [
        ("{not-json", "JSON 解析失败"),
        ("[]", "顶层必须是 JSON 对象"),
        ('{"unknown": {}}', "未知顶层键"),
        ('{"mcpServers": []}', "mcpServers 必须是对象"),
        ('{"mcpServers": {"bad__name": {"command": "python"}}}', "非法 Server 名称"),
        ('{"mcpServers": {"bad name": {"command": "python"}}}', "非法 Server 名称"),
        ('{"mcpServers": {"web": "not-obj"}}', "配置必须是对象"),
        ('{"mcpServers": {"web": {"command": ""}}}', "command"),
        ('{"mcpServers": {"web": {"command": "python", "args": "str"}}}', "args"),
        ('{"mcpServers": {"web": {"command": "python", "args": [123]}}}', "args"),
        ('{"mcpServers": {"web": {"command": "python", "env": {"K": 1}}}}', "env"),
        ('{"mcpServers": {"web": {"command": "python", "cwd": 123}}}', "cwd"),
    ]
    for raw_text, expected in bad_cases:
        mcp_json.write_text(raw_text, encoding="utf-8")
        with pytest.raises(ValueError, match=expected):
            load_mcp_config()


def test_mcp_discovery_pagination_fingerprint_cache_and_zero_background_processes(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    script = _write_fake_server(tmp_path)
    boot_log = tmp_path / "boots.log"
    mcp_json = _write_mcp_json(
        isolated_msh_home,
        {"demo": _make_demo_server_cfg(script, boot_log=boot_log, desc_ver="v1")},
    )

    first = discover_mcp_servers()
    assert list(first.keys()) == ["demo"]
    tools = first["demo"].tools
    # 完整拿到分页后的 6 个工具
    assert [t.raw_name for t in tools] == [
        "counter_inc",
        "echo",
        "fail_business",
        "rpc_error",
        "crash_now",
        "slow_child",
    ]
    assert [t.full_name for t in tools] == [f"demo__{t.raw_name}" for t in tools]
    assert tools[0].openai_schema["function"]["name"] == "demo__counter_inc"
    assert "(v1)" in tools[0].openai_schema["function"]["description"]

    # 发现结束后立即关闭进程，平时保持 0 后台进程
    assert get_active_mcp_sessions() == []
    assert len(boot_log.read_text(encoding="utf-8").splitlines()) == 1

    # 再次发现命中文件指纹缓存，不重新拉起子进程
    second = discover_mcp_servers()
    assert len(second["demo"].tools) == 6
    assert list_mcp_servers_meta() == [{"name": "demo", "tool_count": 6}]
    assert len(boot_log.read_text(encoding="utf-8").splitlines()) == 1

    # 更新 mcp.json（改变描述版本号）并刷新 mtime 后重新发现
    _write_mcp_json(
        isolated_msh_home,
        {"demo": _make_demo_server_cfg(script, boot_log=boot_log, desc_ver="v2")},
    )
    _bump_mtime(mcp_json)
    refreshed = discover_mcp_servers()
    assert "(v2)" in refreshed["demo"].tools[0].description
    assert len(boot_log.read_text(encoding="utf-8").splitlines()) == 2
    assert get_active_mcp_sessions() == []


def test_tools_and_mcp_orthogonal_validation_and_session_schema_freeze(
    isolated_msh_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    script = _write_fake_server(tmp_path)
    mcp_json = _write_mcp_json(
        isolated_msh_home,
        {"demo": _make_demo_server_cfg(script, desc_ver="v1")},
    )
    ws = tmp_path / "ws"
    ws.mkdir()

    # 1. tools 仅允许 6 个内置原语；传 MCP server 名或 <server>__<tool> 或 pwsh 一律 Fail-closed
    for bad_tools in (["demo"], ["demo__echo"], ["pwsh"], ["read", "read"], "read"):
        with pytest.raises(ValueError):
            validate_tool_names(bad_tools)
    assert validate_tool_names(["read", "shell"]) == ["read", "shell"]

    # 2. mcp 仅允许 mcp.json 中注册的 Server 名称
    for bad_mcp in (["unknown_srv"], ["demo", "demo"], "demo", [123]):
        with pytest.raises(ValueError):
            validate_mcp_servers(bad_mcp)
    assert validate_mcp_servers([]) == []
    assert validate_mcp_servers(["demo"]) == ["demo"]

    # 3. Session.create 持久化 mcp 并将内置 + MCP Schema 合并静态冻结进 meta.json
    session = Session.create({
        "workspace_dir": str(ws),
        "model": "test-model",
        "provider": "",
        "effort": "medium",
        "tools": ["read"],
        "mcp": ["demo"],
        "system_prompt": "",
    })
    assert session.mcp == ["demo"]
    assert session.meta["mcp"] == ["demo"]
    names = [s["function"]["name"] for s in session.meta["tool_schemas"]]
    assert names[0] == "read"
    assert "demo__counter_inc" in names and "demo__echo" in names
    orig_desc = session.meta["tool_schemas"][1]["function"]["description"]
    assert "(v1)" in orig_desc

    # 4. 修改 mcp.json 的工具描述后，已有会话的 build_request 死保冻结 Schema（KV Cache 不破坏）
    _write_mcp_json(
        isolated_msh_home,
        {"demo": _make_demo_server_cfg(script, desc_ver="v2")},
    )
    _bump_mtime(mcp_json)
    reloaded = Session.load(session.id)
    body, tool_map, _ = loop.build_request(reloaded)
    assert body["tools"][1]["function"]["description"] == orig_desc
    assert "demo__counter_inc" in tool_map

    # 仅改 system_prompt（未改 tools/mcp）保持原冻结 Schema
    reloaded.update_config({"system_prompt": "updated", "tools": ["read"], "mcp": ["demo"]})
    assert reloaded.meta["tool_schemas"][1]["function"]["description"] == orig_desc

    # 改 mcp 后重新编译冻结 Schema（空 mcp 仅剩内置工具；再加回拿到 v2 描述）
    reloaded.update_config({"mcp": []})
    assert reloaded.mcp == []
    assert [s["function"]["name"] for s in reloaded.meta["tool_schemas"]] == ["read"]

    reloaded.update_config({"mcp": ["demo"]})
    assert "(v2)" in reloaded.meta["tool_schemas"][1]["function"]["description"]

    # 5. handoff 静态接力完整继承 mcp
    next_sess = handoff.create_handoff_session(reloaded, "摘要")
    assert next_sess.mcp == ["demo"]
    assert next_sess.meta["mcp"] == ["demo"]

    # 6. 旧存档缺省 mcp 字段时无损加载为 []
    legacy_id = "20250101_000000_legacy00-0000-0000-0000-000000000077"
    legacy_dir = get_sessions_dir() / legacy_id
    legacy_dir.mkdir(parents=True)
    raw_legacy = {
        "id": legacy_id,
        "title": "legacy",
        "workspace_dir": str(ws),
        "model": "test-model",
        "provider": "",
        "effort": "medium",
        "baseline_effort": "medium",
        "tools": ["read"],
        "system_prompt": "",
    }
    (legacy_dir / "meta.json").write_text(json.dumps(raw_legacy), encoding="utf-8")
    (legacy_dir / "ui_messages.json").write_text("[]", encoding="utf-8")
    (legacy_dir / "api_messages.json").write_text("[]", encoding="utf-8")
    legacy = Session.load(legacy_id)
    assert legacy.mcp == []
    assert legacy.meta["mcp"] == []


def test_mcp_stateful_session_reuse_errors_crash_recovery_and_cancel_kills_tree(
    isolated_msh_home: Path,
    fake_llm,
    make_session,
    tmp_path: Path,
):
    script = _write_fake_server(tmp_path)
    custom_cwd = tmp_path / "mcp_cwd"
    custom_cwd.mkdir()
    _write_mcp_json(
        isolated_msh_home,
        {"demo": _make_demo_server_cfg(script, token="secret-tok", cwd=custom_cwd)},
    )

    async def run_stateful_and_errors():
        # 会话 A：连续两次 counter_inc（状态保持 + env/cwd 透传）+ echo 多块内容 + isError + rpc_error + 再次 counter_inc（进程未死）+ crash_now + 恢复后 counter_inc
        s_a = make_session(prompt="执行 MCP 测试", mcp=["demo"])
        fake_llm.push_tool_call("demo__counter_inc", {"step": 2}, call_id="c1")
        fake_llm.push_tool_call("demo__counter_inc", {"step": 3}, call_id="c2")
        fake_llm.push_tool_call("demo__echo", {"text": "你好", "with_extra": True}, call_id="c3")
        fake_llm.push_tool_call("demo__fail_business", {"reason": "余额不足"}, call_id="c4")
        fake_llm.push_tool_call("demo__rpc_error", {}, call_id="c5")
        fake_llm.push_tool_call("demo__counter_inc", {"step": 1}, call_id="c6")
        fake_llm.push_tool_call("demo__crash_now", {}, call_id="c7")
        fake_llm.push_tool_call("demo__counter_inc", {"step": 1}, call_id="c8")
        fake_llm.push_text("全部完成")

        await kernel.run(s_a)
        blocks = [
            b for b in Session.load(s_a.id).ui_messages[-1]["blocks"] if b["type"] == "tool"
        ]
        assert len(blocks) == 8

        r1 = json.loads(blocks[0]["result"])
        r2 = json.loads(blocks[1]["result"])
        assert blocks[0]["status"] == "completed" and blocks[1]["status"] == "completed"
        assert r1["count"] == 2 and r2["count"] == 5
        assert r1["pid"] == r2["pid"]  # 同一会话复用同一子进程
        assert r1["token"] == "secret-tok"
        assert Path(r1["cwd"]).resolve() == custom_cwd.resolve()

        # echo 多内容块拼接
        assert blocks[2]["status"] == "completed"
        assert "ECHO:你好" in blocks[2]["result"]
        assert "[image: image/png]" in blocks[2]["result"]
        assert "RES_TEXT" in blocks[2]["result"]

        # isError 与 JSON-RPC error 均标为 failed 且格式化为 错误：...
        assert blocks[3]["status"] == "failed"
        assert blocks[3]["result"].startswith(ERROR_PREFIX)
        assert "余额不足" in blocks[3]["result"]
        assert blocks[4]["status"] == "failed"
        assert blocks[4]["result"].startswith(ERROR_PREFIX)
        assert "upstream rpc failure" in blocks[4]["result"]

        # 业务错误未销毁健康进程，计数继续累增到 6
        r6 = json.loads(blocks[5]["result"])
        assert blocks[5]["status"] == "completed"
        assert r6["pid"] == r1["pid"] and r6["count"] == 6

        # 进程崩溃报错并附带 stderr 尾部
        assert blocks[6]["status"] == "failed"
        assert blocks[6]["result"].startswith(ERROR_PREFIX)
        assert "simulated mcp crash stderr" in blocks[6]["result"]

        # 崩溃后下一次调用自动懒重建新进程（新 PID，计数从 1 重启）
        r8 = json.loads(blocks[7]["result"])
        assert blocks[7]["status"] == "completed"
        assert r8["pid"] != r1["pid"] and r8["count"] == 1

        # 会话 B 与会话 A 进程隔离
        s_b = make_session(prompt="会话 B", mcp=["demo"])
        fake_llm.push_tool_call("demo__counter_inc", {"step": 1}, call_id="cb1")
        fake_llm.push_text("ok")
        await kernel.run(s_b)
        b_block = next(
            b for b in Session.load(s_b.id).ui_messages[-1]["blocks"] if b["type"] == "tool"
        )
        rb = json.loads(b_block["result"])
        assert rb["pid"] != r8["pid"] and rb["count"] == 1
        assert set(get_active_mcp_sessions()) == {(s_a.id, "demo"), (s_b.id, "demo")}

        await close_all_mcp_sessions()
        assert get_active_mcp_sessions() == []

    asyncio.run(run_stateful_and_errors())

    async def run_cancel_kills_process_tree():
        started_file = tmp_path / "slow_started.txt"
        marker_file = tmp_path / "slow_marker.txt"
        s_cancel = make_session(prompt="触发慢 MCP 调用", mcp=["demo"])
        fake_llm.push_tool_call(
            "demo__slow_child",
            {"started_file": str(started_file), "marker_file": str(marker_file)},
            call_id="c_slow",
        )
        task = kernel.start(s_cancel)

        async def wait_started():
            while not started_file.exists():
                await asyncio.sleep(0.02)

        await asyncio.wait_for(wait_started(), timeout=10.0)
        t0 = time.monotonic()
        kernel.stop(s_cancel.id)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=3.0)
        assert time.monotonic() - t0 < 2.5

        # 进程已从池中清除，且等待 3.5 秒后孙子进程不会生成 marker_file
        assert get_active_mcp_sessions() == []
        await asyncio.sleep(3.5)
        assert not marker_file.exists()

        reloaded = Session.load(s_cancel.id)
        assert reloaded.get_interrupt() == {"type": "interrupt", "reason": "stopped"}
        tool_block = next(b for b in reloaded.ui_messages[-1]["blocks"] if b["type"] == "tool")
        assert tool_block["status"] == "cancelled"

    asyncio.run(run_cancel_kills_process_tree())


def test_subagent_manual_and_subagent_mcp_delegation(
    isolated_msh_home: Path,
    fake_llm,
    make_session,
    tmp_path: Path,
):
    script = _write_fake_server(tmp_path)
    _write_mcp_json(isolated_msh_home, {"demo": _make_demo_server_cfg(script)})
    (isolated_msh_home / "subagents.yaml").write_text("- model: test-subagent\n", encoding="utf-8")

    async def case():
        parent = make_session(tools=["subagent"])
        sub = create_subagent_tool(parent.meta["workspace_dir"], parent.id)

        # 1. 空参手册自动列出可用 MCP Server 简表
        manual = await sub()
        assert '`"demo"` (6 tools): counter_inc, echo' in manual
        assert "tools_dir" not in manual

        # 2. 非法 mcp 参数返回 ToolError
        bad_res = await sub(prompt="hello", model="test-subagent", mcp=["no_such_mcp"])
        assert isinstance(bad_res, ToolError)
        assert "no_such_mcp" in bad_res

        # 3. 合法 mcp 委派并在子会话内成功调用 MCP 工具
        fake_llm.push_tool_call("demo__echo", {"text": "from-child"}, call_id="c_sub_mcp")
        fake_llm.push_text("子会话已拿到 ECHO:from-child")
        ok_res = await sub(prompt="用 demo__echo 测试", model="test-subagent", mcp=["demo"])
        assert not isinstance(ok_res, ToolError)
        assert "status: completed" in ok_res
        assert "ECHO:from-child" in ok_res

        child_id = ok_res.splitlines()[0].removeprefix("session_id: ").strip()
        assert Session.load(child_id).mcp == ["demo"]
        await close_all_mcp_sessions()

    asyncio.run(case())


def test_headless_task_yaml_mcp_and_cleanup(
    isolated_msh_home: Path,
    fake_llm,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    script = _write_fake_server(tmp_path)
    _write_mcp_json(isolated_msh_home, {"demo": _make_demo_server_cfg(script)})
    ws = tmp_path / "ws"
    ws.mkdir()

    # 1. 非法 mcp 返回 exit 2
    bad_task = tmp_path / "bad_mcp.yaml"
    bad_task.write_text(
        f'model: test-model\nworkspace_dir: "{ws.as_posix()}"\nmcp: [ghost]\nprompt: hi\n',
        encoding="utf-8",
    )
    with pytest.raises(SystemExit) as exc:
        main.run(["--task", str(bad_task)])
    assert exc.value.code == 2
    assert "ghost" in capsys.readouterr().err

    # 2. 合法 mcp 执行完整工具调用，且 headless 结束时自动杀净所有 MCP 子进程
    fake_llm.push_tool_call("demo__echo", {"text": "headless-ok"}, call_id="c_hd")
    fake_llm.push_text("headless 完成")
    ok_task = tmp_path / "ok_mcp.yaml"
    ok_task.write_text(
        f'model: test-model\nworkspace_dir: "{ws.as_posix()}"\nmcp:\n  - demo\nprompt: 调 mcp\n',
        encoding="utf-8",
    )
    main.run(["--task", str(ok_task)])
    out = capsys.readouterr().out
    assert "status: completed" in out
    assert "headless 完成" in out
    assert get_active_mcp_sessions() == []


def test_webui_protocol_mcp_servers_agents_preset_and_hot_reload(
    isolated_msh_home: Path,
    fake_llm,
    tmp_path: Path,
):
    script = _write_fake_server(tmp_path)
    mcp_json = _write_mcp_json(
        isolated_msh_home,
        {"demo": _make_demo_server_cfg(script)},
    )
    (isolated_msh_home / "agents.yaml").write_text(
        "- name: MCP助手\n  model: test-model\n  tools:\n    - read\n  mcp:\n    - demo\n",
        encoding="utf-8",
    )
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir()

    async def recv_until(ws, target_type: str):
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            if msg.get("type") == target_type:
                return msg

    async def run_case():
        webui.webui_clients.clear()
        async with websockets.asyncio.server.serve(
            webui.ws_handler, "127.0.0.1", 0, process_request=webui.serve_site
        ) as server:
            port = server.sockets[0].getsockname()[1]
            async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
                init = await recv_until(ws, "init_state")
                assert init["tools"] == list(BUILTIN_TOOLS)
                assert "external_tools" not in init
                assert init["mcp_servers"] == [{"name": "demo", "tool_count": 6}]
                assert init["agents"][0]["name"] == "MCP助手"
                assert init["agents"][0]["mcp"] == ["demo"]

                # submit_chat 传非法 mcp 返回 error
                await ws.send(json.dumps({
                    "type": "submit_chat",
                    "session_id": None,
                    "content": "hello",
                    "client_id": "c_bad",
                    "config": {
                        "workspace_dir": str(ws_dir),
                        "model": "test-model",
                        "provider": "",
                        "effort": "medium",
                        "tools": ["read"],
                        "mcp": ["missing_srv"],
                        "system_prompt": "",
                    },
                }))
                err = await recv_until(ws, "error")
                assert err["request_type"] == "submit_chat"
                assert "missing_srv" in err["message"]

                # submit_chat 新建会话携带合法 mcp，执行一次 MCP 工具调用
                fake_llm.push_tool_call("demo__counter_inc", {"step": 1}, call_id="c_ws_mcp")
                fake_llm.push_text("ws done")
                await ws.send(json.dumps({
                    "type": "submit_chat",
                    "session_id": None,
                    "content": "hi mcp",
                    "client_id": "c_ok",
                    "config": {
                        "workspace_dir": str(ws_dir),
                        "model": "test-model",
                        "provider": "",
                        "effort": "medium",
                        "tools": ["read"],
                        "mcp": ["demo"],
                        "system_prompt": "",
                    },
                }))
                loaded = await recv_until(ws, "session_loaded")
                sid = loaded["session_id"]
                assert loaded["meta"]["mcp"] == ["demo"]
                assert any(
                    s["function"]["name"] == "demo__counter_inc"
                    for s in loaded["meta"]["tool_schemas"]
                )
                # 等待会话跑完并确认该会话懒启动了 MCP 进程
                for _ in range(100):
                    if not kernel.is_busy(sid) and (sid, "demo") in get_active_mcp_sessions():
                        break
                    await asyncio.sleep(0.02)
                assert (sid, "demo") in get_active_mcp_sessions()

                # update_config 更新 mcp 为 [] 并回传 config_updated
                await ws.send(json.dumps({
                    "type": "update_config",
                    "session_id": sid,
                    "config": {
                        "workspace_dir": str(ws_dir),
                        "model": "test-model",
                        "provider": "",
                        "effort": "medium",
                        "tools": ["read"],
                        "mcp": [],
                        "system_prompt": "",
                    },
                }))
                updated = await recv_until(ws, "config_updated")
                assert updated["meta"]["mcp"] == []
                assert [s["function"]["name"] for s in updated["meta"]["tool_schemas"]] == ["read"]

                # reload_agents 清理活跃 MCP 进程与发现缓存，并下发最新 mcp_servers
                _write_mcp_json(
                    isolated_msh_home,
                    {
                        "demo": _make_demo_server_cfg(script),
                        "second": _make_demo_server_cfg(script),
                    },
                )
                _bump_mtime(mcp_json)
                await ws.send(json.dumps({"type": "reload_agents"}))
                reloaded_msg = await recv_until(ws, "agents_updated")
                assert "external_tools" not in reloaded_msg
                assert reloaded_msg["mcp_servers"] == [
                    {"name": "demo", "tool_count": 6},
                    {"name": "second", "tool_count": 6},
                ]
                assert get_active_mcp_sessions() == []

                # delete_session 也会销毁会话启动的 MCP 进程
                fake_llm.push_tool_call("demo__counter_inc", {"step": 1}, call_id="c_del")
                fake_llm.push_text("ok")
                sess2 = Session.create({
                    "workspace_dir": str(ws_dir),
                    "model": "test-model",
                    "provider": "",
                    "effort": "medium",
                    "tools": [],
                    "mcp": ["demo"],
                    "system_prompt": "",
                })
                sess2.add_user_message("ping")
                await kernel.run(sess2)
                assert (sess2.id, "demo") in get_active_mcp_sessions()

                await ws.send(json.dumps({"type": "delete_session", "session_id": sess2.id}))
                await recv_until(ws, "session_deleted")
                assert (sess2.id, "demo") not in get_active_mcp_sessions()

    asyncio.run(run_case())
    # 验证 agents.yaml 中非列表 mcp 会触发清晰错误
    (isolated_msh_home / "agents.yaml").write_text(
        "- name: 坏预设\n  mcp: demo\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="mcp 不是列表"):
        config.get_agents()


def test_mcp_server_env_var_expansion_priority_isolation_and_fail_closed(
    isolated_msh_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    script = _write_fake_server(tmp_path)
    # 确保宿主环境变量中不存在 OPENROUTER_API_KEY，且设置同名冲突变量验证 .env 优先
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("SHARED_SECRET", "from-os-env")
    monkeypatch.setenv("OS_ONLY_TOKEN", "os-only-val")
    monkeypatch.setenv("EMPTY_IN_DOTENV", "fallback-os-val")
    monkeypatch.delenv("MISSING_SECRET", raising=False)

    (isolated_msh_home / ".env").write_text(
        "OPENROUTER_API_KEY=sk-top-secret-do-not-leak\n"
        "SHARED_SECRET=from-dotenv\n"
        "EMPTY_IN_DOTENV=\n",
        encoding="utf-8",
    )

    mcp_json = _write_mcp_json(
        isolated_msh_home,
        {
            "demo": {
                "command": sys.executable,
                "args": ["-u", str(script)],
                "env": {
                    "MCP_TOKEN": "${SHARED_SECRET}",
                    "MCP_AUTH": "Bearer ${OS_ONLY_TOKEN}:${EMPTY_IN_DOTENV}",
                },
            }
        },
    )

    async def verify_expanded_and_isolated():
        try:
            raw = await call_mcp_tool("sess-env", "demo", "counter_inc", {"step": 1})
            payload = json.loads(raw)
            # .env 优先于 os.environ
            assert payload["token"] == "from-dotenv"
            # .env 未定义或留空占位时回退 os.environ，支持多占位符拼接
            assert payload["auth"] == "Bearer os-only-val:fallback-os-val"
            # 未在 server.env 中显式引用的 .env 密钥绝不注入给 MCP 子进程
            assert payload["openrouter_key"] is None
        finally:
            await close_all_mcp_sessions()

    asyncio.run(verify_expanded_and_isolated())

    # 引用的环境变量在 .env 与 os.environ 均未定义时 Fail-closed 抛清晰 ValueError
    _write_mcp_json(
        isolated_msh_home,
        {
            "demo": {
                "command": sys.executable,
                "args": ["-u", str(script)],
                "env": {
                    "MCP_TOKEN": "${MISSING_SECRET}",
                },
            }
        },
    )
    _bump_mtime(mcp_json)
    clear_mcp_cache()
    with pytest.raises(ValueError, match="MISSING_SECRET"):
        discover_mcp_servers()

    # .env 仅留空占位且 os.environ 未定义时同样 Fail-closed
    monkeypatch.delenv("EMPTY_IN_DOTENV", raising=False)
    _write_mcp_json(
        isolated_msh_home,
        {
            "demo": {
                "command": sys.executable,
                "args": ["-u", str(script)],
                "env": {
                    "MCP_TOKEN": "${EMPTY_IN_DOTENV}",
                },
            }
        },
    )
    _bump_mtime(mcp_json)
    clear_mcp_cache()
    with pytest.raises(ValueError, match="EMPTY_IN_DOTENV"):
        discover_mcp_servers()
