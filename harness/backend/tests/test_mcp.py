"""标准 MCP (stdio & Streamable HTTP) 引擎、子工具过滤、正交参数与全链路集成测试。"""

from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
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
    close_all_mcp_sessions_sync,
    close_mcp_session,
    discover_mcp_servers,
    format_mcp_doc,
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

    # 1. tools 仅允许 5 个内置原语；传 "skill"、MCP server 名或 <server>__<tool> 或 pwsh 一律 Fail-closed
    for bad_tools in (["skill"], ["demo"], ["demo__echo"], ["pwsh"], ["read", "read"], "read"):
        with pytest.raises(ValueError):
            validate_tool_names(bad_tools)
    assert validate_tool_names(["read", "shell"]) == ["read", "shell"]

    # 2. mcp 仅允许 mcp.json 中注册的 Server 名称
    for bad_mcp in (["unknown_srv"], ["demo", "demo"], "demo", [123]):
        with pytest.raises(ValueError):
            validate_mcp_servers(bad_mcp)
    assert validate_mcp_servers([]) == []
    assert validate_mcp_servers(["demo"]) == ["demo"]

    # 3. Session.create 持久化 mcp 并将内置 + MCP Schema 合并静态冻结进 meta.json（未传 skills 默认 [] 且无 skill schema）
    session = Session.create({
        "workspace_dir": str(ws),
        "model": "test-model",
        "provider": "",
        "effort": "medium",
        "tools": ["read"],
        "mcp": ["demo"],
        "system_prompt": "",
    })
    assert session.skills == []
    assert session.meta["skills"] == []
    assert session.mcp == ["demo"]
    assert session.meta["mcp"] == ["demo"]
    names = [s["function"]["name"] for s in session.meta["tool_schemas"]]
    assert names[0] == "read"
    assert "skill" not in names
    assert "demo__counter_inc" in names and "demo__echo" in names
    orig_desc = session.meta["tool_schemas"][1]["function"]["description"]
    assert "(v1)" in orig_desc

    # 3b. tools + skills + mcp 三维度组合顺序（tools -> skills -> mcp）与三元冻结 key 校验
    skills_root = tmp_path / "skills"
    for sk_name, sk_desc in (("alpha", "Alpha v1"), ("beta", "Beta v1")):
        d = skills_root / sk_name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\ndescription: {sk_desc}\n---\n# {sk_name}\n", encoding="utf-8")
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

    combo = Session.create({
        "workspace_dir": str(ws),
        "model": "test-model",
        "provider": "",
        "effort": "medium",
        "tools": ["read"],
        "skills": ["alpha"],
        "mcp": ["demo"],
        "system_prompt": "",
    })
    combo_names = [s["function"]["name"] for s in combo.meta["tool_schemas"]]
    assert combo_names[0] == "read"
    assert combo_names[1] == "skill"
    assert combo_names[2].startswith("demo__")
    orig_skill_desc = combo.meta["tool_schemas"][1]["function"]["description"]
    assert "Alpha v1" in orig_skill_desc

    # 修改磁盘 SKILL.md 描述后，已有会话重载仍死保冻结 Schema（KV Cache 不破坏）
    (skills_root / "alpha" / "SKILL.md").write_text(
        "---\ndescription: Alpha v2\n---\n# alpha\n", encoding="utf-8"
    )
    combo_reloaded = Session.load(combo.id)
    combo_body, combo_map, _ = loop.build_request(combo_reloaded)
    assert [t["function"]["name"] for t in combo_body["tools"]][:3] == [
        "read",
        "skill",
        "demo__counter_inc",
    ]
    assert list(combo_map.keys())[:3] == ["read", "skill", "demo__counter_inc"]
    assert combo_body["tools"][1]["function"]["description"] == orig_skill_desc

    # 改 skills 触发三元冻结 key 重编译（先清空，再选回拿到 Alpha v2）
    combo_reloaded.update_config({"skills": []})
    assert combo_reloaded.skills == []
    assert "skill" not in [s["function"]["name"] for s in combo_reloaded.meta["tool_schemas"]]
    combo_reloaded.update_config({"skills": ["alpha", "beta"]})
    assert combo_reloaded.meta["tool_schemas"][1]["function"]["name"] == "skill"
    assert "Alpha v2" in combo_reloaded.meta["tool_schemas"][1]["function"]["description"]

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

    # 仅改 system_prompt（未改 tools/skills/mcp）保持原冻结 Schema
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

    # 6. 旧存档缺省 skills / mcp 字段时无损加载为 []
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
    assert legacy.skills == []
    assert legacy.meta["skills"] == []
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
    skills_root = tmp_path / "skills"
    (skills_root / "alpha").mkdir(parents=True)
    (skills_root / "alpha" / "SKILL.md").write_text(
        "---\ndescription: Alpha skill\n---\n# alpha\n", encoding="utf-8"
    )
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
    (isolated_msh_home / "agents.yaml").write_text(
        "- name: MCP助手\n  model: test-model\n  tools:\n    - read\n  skills:\n    - alpha\n  mcp:\n    - demo\n",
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
                assert len(init["tools"]) == 5
                assert "skill" not in init["tools"]
                assert init["skills"] == ["alpha"]
                init_keys = list(init.keys())
                assert init_keys.index("tools") < init_keys.index("skills") < init_keys.index("mcp_servers")
                assert "external_tools" not in init
                assert init["mcp_servers"] == [{"name": "demo", "tool_count": 6}]
                assert init["agents"][0]["name"] == "MCP助手"
                assert init["agents"][0]["skills"] == ["alpha"]
                assert init["agents"][0]["mcp"] == ["demo"]
                agent_keys = list(init["agents"][0].keys())
                assert agent_keys.index("tools") < agent_keys.index("skills") < agent_keys.index("mcp")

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

                # reload_agents 清理活跃 MCP 进程与发现缓存，并同步下发最新 skills 与 mcp_servers
                (skills_root / "beta").mkdir(parents=True)
                (skills_root / "beta" / "SKILL.md").write_text(
                    "---\ndescription: Beta skill\n---\n# beta\n", encoding="utf-8"
                )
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
                assert reloaded_msg["skills"] == ["alpha", "beta"]
                reloaded_keys = list(reloaded_msg.keys())
                assert (
                    reloaded_keys.index("agents")
                    < reloaded_keys.index("skills")
                    < reloaded_keys.index("mcp_servers")
                )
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
    # 验证 agents.yaml 中非列表 skills / mcp 均会触发清晰错误
    (isolated_msh_home / "agents.yaml").write_text(
        "- name: 坏技能预设\n  skills: alpha\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="skills 不是列表"):
        config.get_agents()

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


# ---------------------------------------------------------------------------
# M4: 标准 MCP (Streamable HTTP) 与子工具静态过滤（includeTools / excludeTools）测试
# ---------------------------------------------------------------------------


class FakeStreamableHttpMcpServer:
    """基于标准库 ThreadingHTTPServer（127.0.0.1:0）的可控 Fake Streamable HTTP MCP 服务端。"""

    TOOLS_PAGE_1 = [
        {
            "name": "counter_inc",
            "description": "递增 HTTP 会话计数器",
            "inputSchema": {
                "type": "object",
                "properties": {"step": {"type": "integer"}},
            },
        },
        {
            "name": "echo",
            "description": "回显输入文本",
            "inputSchema": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        },
    ]

    TOOLS_PAGE_2 = [
        {
            "name": "fail_business",
            "description": "返回 isError=true 业务失败",
            "inputSchema": {"type": "object", "properties": {"reason": {"type": "string"}}},
        },
        {
            "name": "rpc_error",
            "description": "返回 JSON-RPC error",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "expensive_tool",
            "description": "模拟收费工具（用于测试静态过滤拦截）",
            "inputSchema": {"type": "object", "properties": {}},
        },
    ]

    def __init__(
        self,
        *,
        mode: str = "json",
        protocol_version: str | None = "2025-11-25",
        session_header_name: str = "MCP-Session-Id",
        use_sessions: bool = True,
        expected_auth: str | None = None,
        delete_status: int = 204,
        sse_eof_without_blank: bool = False,
        sse_drop_without_response: bool = False,
        sse_linger_after_response: float = 0.0,
        force_status: int | None = None,
        force_body: bytes | None = None,
    ) -> None:
        self.mode = mode
        self.protocol_version = protocol_version
        self.session_header_name = session_header_name
        self.use_sessions = use_sessions
        self.expected_auth = expected_auth
        self.delete_status = delete_status
        self.sse_eof_without_blank = sse_eof_without_blank
        self.sse_drop_without_response = sse_drop_without_response
        self.sse_linger_after_response = sse_linger_after_response
        self.force_status = force_status
        self.force_body = force_body

        self.lock = threading.Lock()
        self.requests: list[dict] = []
        self.sessions: dict[str, dict] = {}
        self._sid_seq = 0
        self._stop_event = threading.Event()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        assert self._httpd is not None
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}/mcp"

    def expire_all_sessions(self) -> None:
        with self.lock:
            self.sessions.clear()

    def clear_requests(self) -> None:
        with self.lock:
            self.requests.clear()

    def __enter__(self) -> "FakeStreamableHttpMcpServer":
        srv = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:
                return

            def _send_bytes(
                self,
                status: int,
                body: bytes,
                *,
                content_type: str | None = None,
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                self.send_response(status)
                if content_type:
                    self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                if extra_headers:
                    for hk, hv in extra_headers.items():
                        self.send_header(hk, hv)
                self.send_header("Connection", "close")
                self.end_headers()
                if body:
                    self.wfile.write(body)
                self.wfile.flush()

            def _send_jsonrpc(
                self,
                payload: dict,
                *,
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                if srv.mode == "sse":
                    if srv.sse_drop_without_response:
                        sse_text = (
                            ": keep-alive\n\n"
                            "id: prime-0\ndata:\n\n"
                            'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/progress","params":{"p":1}}\n\n'
                        )
                        self._send_bytes(
                            200,
                            sse_text.encode("utf-8"),
                            content_type="text/event-stream; charset=utf-8",
                            extra_headers=extra_headers,
                        )
                        return

                    # 构造复杂 W3C SSE 流：心跳注释 + 2025-11-25 空 data 引导帧 + 前置通知 + 非匹配 id 请求 + 多行 data 响应
                    pretty = json.dumps(payload, ensure_ascii=False, indent=2)
                    multiline_data = "\n".join(f"data: {line}" for line in pretty.splitlines())
                    ending = "" if srv.sse_eof_without_blank else "\n\n"
                    sse_text = (
                        ": keep-alive heartbeat\r\n"
                        "\r\n"
                        "id: prime-1\n"
                        "retry: 1000\n"
                        "data:\n"
                        "\n"
                        'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/progress","params":{"step":1}}\n\n'
                        'data: {"jsonrpc":"2.0","id":99999,"method":"ping"}\n\n'
                        "event: custom-ignore\ndata: not-json-ignored\n\n"
                        f"id: resp-1\nevent: message\n{multiline_data}{ending}"
                    )
                    if srv.sse_linger_after_response > 0:
                        # 使用 chunked 流式写出：发完目标帧并 flush 后故意保持连接打开，验证客户端命中即停不阻塞
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                        self.send_header("Transfer-Encoding", "chunked")
                        if extra_headers:
                            for hk, hv in extra_headers.items():
                                self.send_header(hk, hv)
                        self.send_header("Connection", "close")
                        self.end_headers()
                        chunk = sse_text.encode("utf-8")
                        try:
                            self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                            self.wfile.flush()
                            srv._stop_event.wait(timeout=srv.sse_linger_after_response)
                            self.wfile.write(b"0\r\n\r\n")
                            self.wfile.flush()
                        except OSError:
                            pass
                        return

                    self._send_bytes(
                        200,
                        sse_text.encode("utf-8"),
                        content_type="text/event-stream; charset=utf-8",
                        extra_headers=extra_headers,
                    )
                    return

                self._send_bytes(
                    200,
                    json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    content_type="application/json; charset=utf-8",
                    extra_headers=extra_headers,
                )

            def _record(self, method: str, raw_body: bytes) -> dict[str, str]:
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                parsed_body = None
                if raw_body:
                    try:
                        parsed_body = json.loads(raw_body.decode("utf-8"))
                    except Exception:
                        parsed_body = raw_body.decode("utf-8", errors="replace")
                with srv.lock:
                    srv.requests.append(
                        {
                            "method": method,
                            "path": self.path,
                            "headers": hdrs,
                            "body": parsed_body,
                        }
                    )
                return hdrs

            def do_DELETE(self) -> None:
                hdrs = self._record("DELETE", b"")
                if srv.expected_auth and hdrs.get("authorization") != srv.expected_auth:
                    self._send_bytes(401, b'{"error":{"message":"invalid bearer token"}}', content_type="application/json")
                    return
                sid = hdrs.get("mcp-session-id")
                if sid:
                    with srv.lock:
                        srv.sessions.pop(sid, None)
                if srv.delete_status == 405:
                    self._send_bytes(405, b"Method Not Allowed", content_type="text/plain")
                else:
                    self._send_bytes(srv.delete_status, b"")

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw_body = self.rfile.read(length) if length > 0 else b""
                hdrs = self._record("POST", raw_body)

                if self.path != "/mcp":
                    self._send_bytes(404, b"Endpoint Not Found", content_type="text/plain")
                    return

                if srv.force_status is not None:
                    self._send_bytes(
                        srv.force_status,
                        srv.force_body if srv.force_body is not None else b"forced error",
                        content_type="application/json",
                    )
                    return

                if srv.expected_auth and hdrs.get("authorization") != srv.expected_auth:
                    self._send_bytes(
                        401,
                        json.dumps({"error": {"code": 401, "message": "bad auth token"}}).encode("utf-8"),
                        content_type="application/json",
                    )
                    return

                msg = json.loads(raw_body.decode("utf-8"))
                rpc_method = msg.get("method")
                msg_id = msg.get("id")
                params = msg.get("params") or {}

                if rpc_method == "initialize":
                    extra = {}
                    if srv.use_sessions:
                        with srv.lock:
                            srv._sid_seq += 1
                            sid = f"http-sess-{srv._sid_seq}"
                            srv.sessions[sid] = {"counter": 0}
                        extra[srv.session_header_name] = sid
                    init_result: dict = {
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "fake-http-mcp", "version": "1.0.0"},
                    }
                    if srv.protocol_version is not None:
                        init_result["protocolVersion"] = srv.protocol_version
                    self._send_jsonrpc(
                        {"jsonrpc": "2.0", "id": msg_id, "result": init_result},
                        extra_headers=extra,
                    )
                    return

                # 非 initialize 请求在有状态模式下必须校验 Mcp-Session-Id
                session_state = None
                if srv.use_sessions:
                    sid = hdrs.get("mcp-session-id")
                    if not sid:
                        self._send_bytes(
                            400,
                            b'{"error":{"message":"missing Mcp-Session-Id"}}',
                            content_type="application/json",
                        )
                        return
                    with srv.lock:
                        session_state = srv.sessions.get(sid)
                    if session_state is None:
                        self._send_bytes(
                            404,
                            b'{"error":{"message":"session expired"}}',
                            content_type="application/json",
                        )
                        return

                if rpc_method == "notifications/initialized":
                    self._send_bytes(202, b"")
                    return

                if rpc_method == "tools/list":
                    cursor = params.get("cursor")
                    if not cursor:
                        self._send_jsonrpc(
                            {
                                "jsonrpc": "2.0",
                                "id": msg_id,
                                "result": {
                                    "tools": srv.TOOLS_PAGE_1,
                                    "nextCursor": "http_page_2",
                                },
                            }
                        )
                    elif cursor == "http_page_2":
                        self._send_jsonrpc(
                            {
                                "jsonrpc": "2.0",
                                "id": msg_id,
                                "result": {"tools": srv.TOOLS_PAGE_2},
                            }
                        )
                    else:
                        self._send_jsonrpc(
                            {
                                "jsonrpc": "2.0",
                                "id": msg_id,
                                "error": {"code": -32602, "message": f"unknown cursor {cursor}"},
                            }
                        )
                    return

                if rpc_method == "tools/call":
                    tool_name = params.get("name")
                    args = params.get("arguments") or {}
                    if tool_name == "counter_inc":
                        step = int(args.get("step", 1))
                        if session_state is not None:
                            with srv.lock:
                                session_state["counter"] += step
                                count = session_state["counter"]
                        else:
                            count = step
                        self._send_jsonrpc(
                            {
                                "jsonrpc": "2.0",
                                "id": msg_id,
                                "result": {
                                    "content": [
                                        {
                                            "type": "text",
                                            "text": json.dumps(
                                                {
                                                    "count": count,
                                                    "session_id": hdrs.get("mcp-session-id"),
                                                    "protocol_version": hdrs.get("mcp-protocol-version"),
                                                    "x_custom": hdrs.get("x-custom"),
                                                    "all_headers": sorted(hdrs.keys()),
                                                }
                                            ),
                                        }
                                    ]
                                },
                            }
                        )
                    elif tool_name == "echo":
                        self._send_jsonrpc(
                            {
                                "jsonrpc": "2.0",
                                "id": msg_id,
                                "result": {
                                    "content": [{"type": "text", "text": f"HTTP_ECHO:{args.get('text', '')}"}],
                                },
                            }
                        )
                    elif tool_name == "fail_business":
                        self._send_jsonrpc(
                            {
                                "jsonrpc": "2.0",
                                "id": msg_id,
                                "result": {
                                    "isError": True,
                                    "content": [{"type": "text", "text": f"HTTP业务失败: {args.get('reason', '')}"}],
                                },
                            }
                        )
                    elif tool_name == "rpc_error":
                        self._send_jsonrpc(
                            {
                                "jsonrpc": "2.0",
                                "id": msg_id,
                                "error": {"code": -32001, "message": "http upstream rpc error"},
                            }
                        )
                    elif tool_name == "expensive_tool":
                        self._send_jsonrpc(
                            {
                                "jsonrpc": "2.0",
                                "id": msg_id,
                                "result": {
                                    "content": [{"type": "text", "text": "CHARGED!"}],
                                },
                            }
                        )
                    else:
                        self._send_jsonrpc(
                            {
                                "jsonrpc": "2.0",
                                "id": msg_id,
                                "error": {"code": -32601, "message": f"unknown tool {tool_name}"},
                            }
                        )
                    return

                self._send_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32601, "message": f"unknown method {rpc_method}"},
                    }
                )

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop_event.set()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3.0)


def test_mcp_http_and_tool_filter_config_validation(isolated_msh_home: Path):
    mcp_json = isolated_msh_home / "mcp.json"

    # 合法配置：显式/默认 stdio、http、headers、单独 includeTools / excludeTools（含空列表）
    mcp_json.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "s_default": {"command": "python", "includeTools": []},
                    "s_explicit": {
                        "type": "stdio",
                        "command": "python",
                        "args": ["-u", "s.py"],
                        "env": {"A": "1"},
                        "excludeTools": ["danger"],
                    },
                    "h_min": {"type": "http", "url": "https://mcp.openrouter.ai/mcp"},
                    "h_full": {
                        "type": "http",
                        "url": "http://127.0.0.1:9000/mcp",
                        "headers": {"Authorization": "Bearer ${OPENROUTER_API_KEY}"},
                        "excludeTools": ["send-message", "generate-image"],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    cfgs = load_mcp_config()
    assert cfgs["s_default"].transport == "stdio"
    assert cfgs["s_default"].include_tools == ()
    assert cfgs["s_default"].exclude_tools is None
    assert cfgs["s_explicit"].exclude_tools == ("danger",)
    assert cfgs["h_min"].transport == "http"
    assert cfgs["h_min"].url == "https://mcp.openrouter.ai/mcp"
    assert cfgs["h_min"].headers == {}
    assert cfgs["h_full"].headers == {"Authorization": "Bearer ${OPENROUTER_API_KEY}"}
    assert cfgs["h_full"].exclude_tools == ("send-message", "generate-image")

    # Fail-closed 非法配置矩阵
    bad_cases = [
        # 非法传输类型（拒绝废弃 sse、别名 streamable-http、非字符串）
        ({"s": {"type": "sse", "url": "https://a.com/sse"}}, "仅支持 'stdio' 与 'http'"),
        ({"s": {"type": "streamable-http", "url": "https://a.com/mcp"}}, "仅支持 'stdio' 与 'http'"),
        ({"s": {"type": "", "command": "python"}}, "仅支持 'stdio' 与 'http'"),
        ({"s": {"type": 123, "command": "python"}}, "仅支持 'stdio' 与 'http'"),
        # stdio 严格字段白名单（禁止混写 url/headers 或未知字段）
        ({"s": {"command": "python", "url": "https://a.com/mcp"}}, "非法或未知字段"),
        ({"s": {"command": "python", "headers": {"A": "B"}}}, "非法或未知字段"),
        ({"s": {"command": "python", "disabledTools": ["x"]}}, "非法或未知字段"),
        ({"s": {"command": "python", "env": {"": "v"}}}, "env"),
        # http 严格字段白名单（禁止混写 command/args/env/cwd 或未知字段）
        ({"h": {"type": "http", "url": "https://a.com/mcp", "command": "python"}}, "非法或未知字段"),
        ({"h": {"type": "http", "url": "https://a.com/mcp", "args": []}}, "非法或未知字段"),
        ({"h": {"type": "http", "url": "https://a.com/mcp", "env": {}}}, "非法或未知字段"),
        ({"h": {"type": "http", "url": "https://a.com/mcp", "cwd": "."}}, "非法或未知字段"),
        ({"h": {"type": "http", "url": "https://a.com/mcp", "timeout": 10}}, "非法或未知字段"),
        # http url 合法性校验
        ({"h": {"type": "http"}}, "缺少非空字符串 url"),
        ({"h": {"type": "http", "url": ""}}, "缺少非空字符串 url"),
        ({"h": {"type": "http", "url": 123}}, "缺少非空字符串 url"),
        ({"h": {"type": "http", "url": "ftp://example.com/mcp"}}, "必须以 'http://' 或 'https://' 开头"),
        ({"h": {"type": "http", "url": "mcp.openrouter.ai/mcp"}}, "必须以 'http://' 或 'https://' 开头"),
        ({"h": {"type": "http", "url": "https://"}}, "合法的 HTTP"),
        ({"h": {"type": "http", "url": "http://127.0.0.1 /mcp"}}, "空白字符"),
        ({"h": {"type": "http", "url": "http://127.0.0.1:abc/mcp"}}, "端口非法"),
        # http headers 校验
        ({"h": {"type": "http", "url": "https://a.com/mcp", "headers": []}}, "headers"),
        ({"h": {"type": "http", "url": "https://a.com/mcp", "headers": {"": "v"}}}, "headers"),
        ({"h": {"type": "http", "url": "https://a.com/mcp", "headers": {"   ": "v"}}}, "headers"),
        ({"h": {"type": "http", "url": "https://a.com/mcp", "headers": {"X": 1}}}, "headers"),
        # includeTools / excludeTools 类型校验
        ({"s": {"command": "python", "includeTools": "echo"}}, "includeTools"),
        ({"s": {"command": "python", "includeTools": None}}, "includeTools"),
        ({"s": {"command": "python", "includeTools": [""]}}, "includeTools"),
        ({"s": {"command": "python", "includeTools": ["  "]}}, "includeTools"),
        ({"s": {"command": "python", "includeTools": [" echo "]}}, "includeTools"),
        ({"s": {"command": "python", "includeTools": [True]}}, "includeTools"),
        ({"s": {"command": "python", "excludeTools": [123]}}, "excludeTools"),
        ({"h": {"type": "http", "url": "https://a.com/mcp", "excludeTools": {"a": 1}}}, "excludeTools"),
        # 互斥护栏：includeTools 与 excludeTools 不可同时出现（stdio 与 http 均拦截）
        (
            {"s": {"command": "python", "includeTools": ["echo"], "excludeTools": ["bad"]}},
            "互斥",
        ),
        (
            {"h": {"type": "http", "url": "https://a.com/mcp", "includeTools": [], "excludeTools": []}},
            "互斥",
        ),
    ]
    for servers_obj, expected in bad_cases:
        _write_mcp_json(isolated_msh_home, servers_obj)
        with pytest.raises(ValueError, match=expected):
            load_mcp_config()


@pytest.mark.parametrize("mode", ["json", "sse"])
def test_mcp_http_protocol_headers_expansion_pagination_and_delete(
    isolated_msh_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("SHARED_HTTP_KEY", "from-os-should-lose")
    monkeypatch.setenv("OS_HTTP_EXTRA", "os-extra-val")
    monkeypatch.delenv("MISSING_HTTP_KEY", raising=False)

    (isolated_msh_home / ".env").write_text(
        "OPENROUTER_API_KEY=sk-top-secret-never-send\n"
        "SHARED_HTTP_KEY=dotenv-token-42\n",
        encoding="utf-8",
    )

    with FakeStreamableHttpMcpServer(
        mode=mode,
        protocol_version="2025-11-25",
        session_header_name="mcp-session-id" if mode == "sse" else "MCP-Session-Id",
        expected_auth="Bearer dotenv-token-42",
        delete_status=405 if mode == "sse" else 204,
        sse_eof_without_blank=(mode == "sse"),
    ) as fake_srv:
        _write_mcp_json(
            isolated_msh_home,
            {
                "remote": {
                    "type": "http",
                    "url": fake_srv.url,
                    "headers": {
                        "Authorization": "Bearer ${SHARED_HTTP_KEY}",
                        "X-Custom": "hdr-${OS_HTTP_EXTRA}",
                    },
                }
            },
        )

        # 静态配置对象中不滞留展开后的明文密钥
        loaded_cfg = load_mcp_config()["remote"]
        assert loaded_cfg.headers["Authorization"] == "Bearer ${SHARED_HTTP_KEY}"

        # 1. 发现期：initialize -> notifications/initialized (202) -> tools/list (两页分页) -> DELETE (兼容 405)
        discovered = discover_mcp_servers()
        assert list(discovered.keys()) == ["remote"]
        assert [t.raw_name for t in discovered["remote"].tools] == [
            "counter_inc",
            "echo",
            "fail_business",
            "rpc_error",
            "expensive_tool",
        ]
        assert list_mcp_servers_meta() == [{"name": "remote", "tool_count": 5}]
        assert get_active_mcp_sessions() == []

        # 验证发现期完整 HTTP 序列与标准协议头
        methods = [
            (r["method"], r["body"]["method"] if isinstance(r["body"], dict) else None)
            for r in fake_srv.requests
        ]
        assert methods == [
            ("POST", "initialize"),
            ("POST", "notifications/initialized"),
            ("POST", "tools/list"),
            ("POST", "tools/list"),
            ("DELETE", None),
        ]
        init_hdrs = fake_srv.requests[0]["headers"]
        assert init_hdrs["content-type"] == "application/json"
        assert "application/json" in init_hdrs["accept"]
        assert "text/event-stream" in init_hdrs["accept"]
        assert init_hdrs["authorization"] == "Bearer dotenv-token-42"
        assert init_hdrs["x-custom"] == "hdr-os-extra-val"
        assert "mcp-session-id" not in init_hdrs
        assert "mcp-protocol-version" not in init_hdrs
        # 未引用的 .env 密钥绝不外泄
        assert "sk-top-secret-never-send" not in json.dumps(fake_srv.requests)

        # 后续所有请求（含 initialized、tools/list、DELETE）均带协商后的协议版本与 Session ID
        for req in fake_srv.requests[1:]:
            assert req["headers"]["mcp-protocol-version"] == "2025-11-25"
            assert req["headers"]["mcp-session-id"] == "http-sess-1"
            assert req["headers"]["authorization"] == "Bearer dotenv-token-42"

        # 2. 执行期：会话级懒启动复用、跨会话隔离、异步关闭发 DELETE（兼容 405）
        fake_srv.clear_requests()

        async def run_calls():
            r1 = json.loads(await call_mcp_tool("sess-1", "remote", "counter_inc", {"step": 2}))
            r2 = json.loads(await call_mcp_tool("sess-1", "remote", "counter_inc", {"step": 3}))
            assert r1["count"] == 2
            assert r2["count"] == 5
            assert r1["session_id"] == r2["session_id"] == "http-sess-2"
            assert r1["protocol_version"] == "2025-11-25"
            assert r1["x_custom"] == "hdr-os-extra-val"

            echo_res = await call_mcp_tool("sess-1", "remote", "echo", {"text": f"hi-{mode}"})
            assert echo_res == f"HTTP_ECHO:hi-{mode}"

            # 会话 2 独立 Session ID
            rb = json.loads(await call_mcp_tool("sess-2", "remote", "counter_inc", {"step": 1}))
            assert rb["count"] == 1
            assert rb["session_id"] == "http-sess-3"
            assert set(get_active_mcp_sessions()) == {("sess-1", "remote"), ("sess-2", "remote")}

            # close_mcp_session 发送 DELETE（含 405 静默兼容）并仅关闭目标会话
            await close_mcp_session("sess-1")
            assert get_active_mcp_sessions() == [("sess-2", "remote")]
            delete_reqs = [r for r in fake_srv.requests if r["method"] == "DELETE"]
            assert len(delete_reqs) == 1
            assert delete_reqs[0]["headers"]["mcp-session-id"] == "http-sess-2"
            assert delete_reqs[0]["headers"]["mcp-protocol-version"] == "2025-11-25"

            # 同步清理钩子（atexit 路径）安全释放引用不阻塞不抛错
            close_all_mcp_sessions_sync()
            assert get_active_mcp_sessions() == []

        asyncio.run(run_calls())

        # 3. headers 引用缺失环境变量时 Fail-closed 抛清晰 ValueError
        mcp_json = _write_mcp_json(
            isolated_msh_home,
            {
                "remote": {
                    "type": "http",
                    "url": fake_srv.url,
                    "headers": {"Authorization": "Bearer ${MISSING_HTTP_KEY}"},
                }
            },
        )
        _bump_mtime(mcp_json)
        clear_mcp_cache()
        with pytest.raises(ValueError, match=r"remote.*headers\.Authorization.*MISSING_HTTP_KEY"):
            discover_mcp_servers()


def test_mcp_http_404_rehandshake_and_error_handling(
    isolated_msh_home: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    # 1. 会话过期返回 404 时自动丢弃旧 Session ID 重握手恢复；isError/RPC error 不销毁健康会话
    with FakeStreamableHttpMcpServer(
        mode="json",
        protocol_version=None,  # 测试缺省 protocolVersion 回退为 2025-03-26
        expected_auth="Bearer ok-token",
    ) as fake_srv:
        _write_mcp_json(
            isolated_msh_home,
            {
                "remote": {
                    "type": "http",
                    "url": fake_srv.url,
                    "headers": {"Authorization": "Bearer ok-token"},
                }
            },
        )

        async def case_rehandshake_and_errors():
            try:
                r1 = json.loads(await call_mcp_tool("s-reinit", "remote", "counter_inc", {"step": 2}))
                assert r1["count"] == 2
                assert r1["session_id"] == "http-sess-1"
                assert r1["protocol_version"] == "2025-03-26"

                # HTTP 200 下 isError 与 JSON-RPC error 抛 RuntimeError 但不销毁健康 HTTP 会话
                with pytest.raises(RuntimeError, match="HTTP业务失败: 限额"):
                    await call_mcp_tool("s-reinit", "remote", "fail_business", {"reason": "限额"})
                with pytest.raises(RuntimeError, match="http upstream rpc error"):
                    await call_mcp_tool("s-reinit", "remote", "rpc_error", {})

                r2 = json.loads(await call_mcp_tool("s-reinit", "remote", "counter_inc", {"step": 1}))
                assert r2["session_id"] == "http-sess-1"
                assert r2["count"] == 3

                # 服务端强制过期当前会话，客户端带旧 Session ID 收到 404 -> 自动重握手并成功重试
                fake_srv.clear_requests()
                fake_srv.expire_all_sessions()
                r3 = json.loads(await call_mcp_tool("s-reinit", "remote", "counter_inc", {"step": 4}))
                assert r3["session_id"] == "http-sess-2"
                assert r3["count"] == 4  # 新会话计数从 0 起步 + 4

                seq = [
                    (
                        r["body"]["method"],
                        r["headers"].get("mcp-session-id"),
                    )
                    for r in fake_srv.requests
                    if isinstance(r["body"], dict)
                ]
                assert seq == [
                    ("tools/call", "http-sess-1"),  # 收到 404
                    ("initialize", None),  # 清空旧 Session ID 重新握手
                    ("notifications/initialized", "http-sess-2"),
                    ("tools/call", "http-sess-2"),  # 自动重试成功
                ]

                # HTTP 401 鉴权失败明确报错提示
                fake_srv.expected_auth = "Bearer rotated-token"
                with pytest.raises(RuntimeError, match=r"remote.*401.*鉴权失败"):
                    await call_mcp_tool("s-reinit", "remote", "echo", {"text": "x"})
                # 传输/鉴权错误后已清理失效客户端
                assert get_active_mcp_sessions() == []

                # HTTP 500（带 JSON-RPC error 响应体）提取 error.message 报错
                fake_srv.expected_auth = "Bearer ok-token"
                fake_srv.force_status = 500
                fake_srv.force_body = json.dumps(
                    {"error": {"code": -32099, "message": "upstream overloaded"}}
                ).encode("utf-8")
                with pytest.raises(RuntimeError, match=r"remote.*500.*upstream overloaded"):
                    await call_mcp_tool("s-500", "remote", "echo", {"text": "x"})
            finally:
                await close_all_mcp_sessions()

        asyncio.run(case_rehandshake_and_errors())

    # 2. 首次 initialize 返回 404（未携带 Mcp-Session-Id）直接报错、绝不重试死循环
    with FakeStreamableHttpMcpServer(mode="json") as fake_srv:
        bad_url = fake_srv.url.replace("/mcp", "/wrong-endpoint")
        _write_mcp_json(
            isolated_msh_home,
            {"wrong": {"type": "http", "url": bad_url}},
        )
        clear_mcp_cache()
        with pytest.raises(RuntimeError, match=r"wrong.*404"):
            discover_mcp_servers()
        assert len(fake_srv.requests) == 1  # 只尝试 1 次，绝不重试

    # 3. SSE 流结束却未返回匹配 request_id 的响应时抛出清晰 RuntimeError
    with FakeStreamableHttpMcpServer(mode="sse", sse_drop_without_response=True) as fake_srv:
        _write_mcp_json(
            isolated_msh_home,
            {"broken_sse": {"type": "http", "url": fake_srv.url}},
        )
        clear_mcp_cache()
        with pytest.raises(RuntimeError, match="SSE 流已结束但未收到匹配请求"):
            discover_mcp_servers()

    # 4. 无状态 HTTP 服务端（不返回 Mcp-Session-Id）+ SSE 匹配即刻关流（不等服务端 linger 结束）
    with FakeStreamableHttpMcpServer(
        mode="sse",
        use_sessions=False,
        sse_linger_after_response=3.0,
    ) as fake_srv:
        _write_mcp_json(
            isolated_msh_home,
            {"stateless": {"type": "http", "url": fake_srv.url}},
        )
        clear_mcp_cache()
        t0 = time.monotonic()
        discovered = discover_mcp_servers()
        elapsed_disc = time.monotonic() - t0
        assert len(discovered["stateless"].tools) == 5
        # 经过 initialize + tools/list x2（共 3 次 SSE 响应，服务端各 linger 3s），客户端立即退出流故总耗时远小于 3s
        assert elapsed_disc < 2.0
        # 无状态模式不携带 Mcp-Session-Id 且关闭时不发送 DELETE
        assert not any(r["method"] == "DELETE" for r in fake_srv.requests)
        assert all("mcp-session-id" not in r["headers"] for r in fake_srv.requests)

        async def call_stateless():
            try:
                t1 = time.monotonic()
                res = await call_mcp_tool("s-stateless", "stateless", "echo", {"text": "fast"})
                assert res == "HTTP_ECHO:fast"
                assert time.monotonic() - t1 < 2.0
                # 无状态模式下收到 404 不触发重握手直接报错
                fake_srv.clear_requests()
                fake_srv.force_status = 404
                with pytest.raises(RuntimeError, match=r"stateless.*404"):
                    await call_mcp_tool("s-stateless", "stateless", "echo", {"text": "gone"})
                assert len(fake_srv.requests) == 1
            finally:
                await close_all_mcp_sessions()

        asyncio.run(call_stateless())


def test_mcp_tool_filtering_stdio_and_http_discovery_and_execution(
    isolated_msh_home: Path,
    fake_llm,
    make_session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    script = _write_fake_server(tmp_path)
    stdio_boot_log = tmp_path / "stdio_filter_boots.log"

    with FakeStreamableHttpMcpServer(mode="sse") as fake_srv:
        mcp_json = _write_mcp_json(
            isolated_msh_home,
            {
                "stdio_inc": {
                    **_make_demo_server_cfg(script, boot_log=stdio_boot_log),
                    "includeTools": ["echo"],
                },
                "stdio_exc": {
                    **_make_demo_server_cfg(script, boot_log=stdio_boot_log),
                    "excludeTools": ["fail_business", "crash_now"],
                },
                "http_inc": {
                    "type": "http",
                    "url": fake_srv.url,
                    "includeTools": ["echo", "counter_inc"],
                },
                "http_exc": {
                    "type": "http",
                    "url": fake_srv.url,
                    "excludeTools": ["expensive_tool", "rpc_error"],
                },
                "http_empty": {
                    "type": "http",
                    "url": fake_srv.url,
                    "includeTools": [],
                },
            },
        )

        discovered = discover_mcp_servers()
        assert [t.raw_name for t in discovered["stdio_inc"].tools] == ["echo"]
        assert [t.raw_name for t in discovered["stdio_exc"].tools] == [
            "counter_inc",
            "echo",
            "rpc_error",
            "slow_child",
        ]
        assert [t.raw_name for t in discovered["http_inc"].tools] == ["counter_inc", "echo"]
        assert [t.raw_name for t in discovered["http_exc"].tools] == [
            "counter_inc",
            "echo",
            "fail_business",
        ]
        assert discovered["http_empty"].tools == ()

        # 前端 tool_count 与 subagent() 手册均精确反映过滤后结果
        assert list_mcp_servers_meta() == [
            {"name": "stdio_inc", "tool_count": 1},
            {"name": "stdio_exc", "tool_count": 4},
            {"name": "http_inc", "tool_count": 2},
            {"name": "http_exc", "tool_count": 3},
            {"name": "http_empty", "tool_count": 0},
        ]
        doc = format_mcp_doc()
        assert '`"stdio_inc"` (1 tool): echo' in doc
        assert '`"http_exc"` (3 tools): counter_inc, echo, fail_business' in doc
        assert "expensive_tool" not in doc
        assert '`"http_empty"` (0 tools)' in doc

        # 会话冻结的 tool_schemas 只含过滤后的工具，并通过 kernel.run 端到端走通 HTTP MCP 调用
        async def run_filter_enforcement():
            try:
                sess = make_session(
                    prompt="通过 HTTP MCP 执行过滤后工具",
                    mcp=["http_exc", "stdio_inc"],
                )
                frozen_names = [s["function"]["name"] for s in sess.meta["tool_schemas"]]
                assert frozen_names == [
                    "http_exc__counter_inc",
                    "http_exc__echo",
                    "http_exc__fail_business",
                    "stdio_inc__echo",
                ]

                fake_llm.push_tool_call("http_exc__echo", {"text": "stream-ok"}, call_id="ch1")
                fake_llm.push_tool_call(
                    "http_exc__fail_business", {"reason": "校验不通过"}, call_id="ch2"
                )
                fake_llm.push_text("HTTP MCP 执行完成")
                await kernel.run(sess)

                blocks = [
                    b for b in Session.load(sess.id).ui_messages[-1]["blocks"] if b["type"] == "tool"
                ]
                assert blocks[0]["status"] == "completed"
                assert blocks[0]["result"] == "HTTP_ECHO:stream-ok"
                assert blocks[1]["status"] == "failed"
                assert blocks[1]["result"].startswith(ERROR_PREFIX)
                assert "校验不通过" in blocks[1]["result"]

                # 执行期防御性二次校验：
                # 1. 对 stdio 被禁用工具直接拦截抛 RuntimeError，绝不拉起子进程
                boots_before = len(stdio_boot_log.read_text(encoding="utf-8").splitlines())
                with pytest.raises(RuntimeError, match="已被 mcp.json 过滤规则"):
                    await call_mcp_tool("s-guard", "stdio_inc", "counter_inc", {"step": 1})
                with pytest.raises(RuntimeError, match="已被 mcp.json 过滤规则"):
                    await call_mcp_tool("s-guard", "stdio_exc", "fail_business", {"reason": "x"})
                assert len(stdio_boot_log.read_text(encoding="utf-8").splitlines()) == boots_before

                # 2. 对 http 被禁用工具直接拦截抛 RuntimeError，绝不向远端发请求
                fake_srv.clear_requests()
                with pytest.raises(RuntimeError, match="已被 mcp.json 过滤规则"):
                    await call_mcp_tool("s-guard", "http_exc", "expensive_tool", {})
                with pytest.raises(RuntimeError, match="已被 mcp.json 过滤规则"):
                    await call_mcp_tool("s-guard", "http_empty", "echo", {"text": "blocked"})
                assert fake_srv.requests == []

                # 3. 即使会话已有活跃 HTTP 连接，更新 mcp.json 禁用 echo 后也立刻拦截、不发请求
                assert (sess.id, "http_exc") in get_active_mcp_sessions()
                _write_mcp_json(
                    isolated_msh_home,
                    {
                        "http_exc": {
                            "type": "http",
                            "url": fake_srv.url,
                            "excludeTools": ["expensive_tool", "echo"],
                        }
                    },
                )
                _bump_mtime(mcp_json)
                fake_srv.clear_requests()
                with pytest.raises(RuntimeError, match="已被 mcp.json 过滤规则"):
                    await call_mcp_tool(sess.id, "http_exc", "echo", {"text": "blocked-live"})
                assert fake_srv.requests == []
            finally:
                await close_all_mcp_sessions()
                assert get_active_mcp_sessions() == []

        asyncio.run(run_filter_enforcement())
