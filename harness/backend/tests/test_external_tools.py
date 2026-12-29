import asyncio
import json
import os
from pathlib import Path
import time

import pytest
import websockets

from ms_harness import catalog, config, kernel, loop, main, webui
from ms_harness.config import get_sessions_dir
from ms_harness.session import Session
from ms_harness.tools import (
    BUILTIN_TOOLS,
    clear_external_tools_cache,
    format_tools_doc,
    get_external_tools,
    list_external_tools_meta,
    validate_tool_names,
)
from ms_harness.tools.subagent import create_subagent_tool
from ms_harness.tools.utils import ERROR_PREFIX, ToolError


def _set_tools_dir(isolated_msh_home: Path, value: str | Path) -> None:
    config_path = isolated_msh_home / "config.yaml"
    text = config_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    rendered = f"tools_dir: {value}" if str(value) else 'tools_dir: ""'
    found = False
    updated = []
    for line in lines:
        if line.startswith("tools_dir:"):
            updated.append(rendered)
            found = True
        else:
            updated.append(line)
    if not found:
        updated.append(rendered)
    config_path.write_text("\n".join(updated) + "\n", encoding="utf-8")


def _bump_mtime(path: Path) -> None:
    st = path.stat()
    new_ns = max(st.st_mtime_ns + 2_000_000_000, time.time_ns() + 2_000_000_000)
    os.utime(path, ns=(new_ns, new_ns))


def _write_sample_tools_dir(tools_root: Path) -> Path:
    tools_root.mkdir(parents=True, exist_ok=True)

    # 1. 包目录（含包内相对导入）
    pkg_dir = tools_root / "alpha_pkg"
    pkg_dir.mkdir()
    (pkg_dir / "helper.py").write_text(
        'PREFIX = "REL_V1"\n\ndef wrap(val: str) -> str:\n    return f"{PREFIX}:{val}"\n',
        encoding="utf-8",
    )
    (pkg_dir / "__init__.py").write_text(
        '''from .helper import wrap

def ext_lookup(query: str) -> str:
    """按关键字检索外部词条。

    Args:
        query (str): 检索关键字。
    """
    return wrap(query)


async def ext_async_fetch(target: str) -> str:
    """异步拉取外部目标内容。

    Args:
        target (str): 目标标识符。
    """
    return f"ASYNC:{target}"


TOOLS = [ext_lookup, ext_async_fetch]
''',
        encoding="utf-8",
    )

    # 2. 顶层单文件模块
    (tools_root / "zeta_single.py").write_text(
        '''def ext_ping() -> str:
    """检查外部单文件工具连通性。"""
    return "PONG"


TOOLS = (ext_ping,)
''',
        encoding="utf-8",
    )

    # 3. 应被忽略的隐藏目录、下划线文件与无 __init__.py 目录
    (tools_root / ".hidden_pkg").mkdir()
    (tools_root / ".hidden_pkg" / "__init__.py").write_text(
        "raise RuntimeError('should not load hidden')\n", encoding="utf-8"
    )
    (tools_root / "_internal.py").write_text(
        "raise RuntimeError('should not load underscore')\n", encoding="utf-8"
    )
    (tools_root / "not_a_pkg").mkdir()
    (tools_root / "not_a_pkg" / "x.py").write_text("x = 1\n", encoding="utf-8")
    return tools_root


def test_default_config_includes_tools_dir(isolated_msh_home: Path):
    cfg = config.get_harness_config()
    assert "tools_dir" in cfg
    assert cfg["tools_dir"] == ""


def test_external_tools_discovery_relative_import_order_and_mtime_hot_reload(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    clear_external_tools_cache()
    # 未配置与不存在目录均返回空
    assert get_external_tools() == {}
    _set_tools_dir(isolated_msh_home, tmp_path / "missing_dir")
    assert get_external_tools() == {}

    tools_root = _write_sample_tools_dir(tmp_path / "ext_tools")
    _set_tools_dir(isolated_msh_home, tools_root)

    first = get_external_tools()
    assert list(first.keys()) == ["ext_lookup", "ext_async_fetch", "ext_ping"]
    assert first["ext_lookup"].func("hello") == "REL_V1:hello"
    assert first["ext_ping"].func() == "PONG"
    assert asyncio.run(first["ext_async_fetch"].func("doc1")) == "ASYNC:doc1"

    # mtime 未变更时命中热缓存，复用同一函数对象
    second = get_external_tools()
    assert second["ext_lookup"].func is first["ext_lookup"].func

    # 修改包内子模块 helper.py 并刷新 mtime 后自动热重载
    helper_file = tools_root / "alpha_pkg" / "helper.py"
    helper_file.write_text(
        'PREFIX = "REL_V2"\n\ndef wrap(val: str) -> str:\n    return f"{PREFIX}:{val}"\n',
        encoding="utf-8",
    )
    _bump_mtime(helper_file)

    reloaded = get_external_tools()
    assert reloaded["ext_lookup"].func is not first["ext_lookup"].func
    assert reloaded["ext_lookup"].func("hello") == "REL_V2:hello"

    # 元数据清单保持字典序与简洁描述
    assert list_external_tools_meta() == [
        {"name": "ext_lookup", "description": "按关键字检索外部词条"},
        {"name": "ext_async_fetch", "description": "异步拉取外部目标内容"},
        {"name": "ext_ping", "description": "检查外部单文件工具连通性"},
    ]


@pytest.mark.parametrize(
    ("case_name", "files", "match"),
    [
        (
            "missing_TOOLS",
            {"bad.py": 'def f():\n    """ok"""\n    return "x"\n'},
            "TOOLS",
        ),
        (
            "invalid_TOOLS_type",
            {"bad.py": 'def f():\n    """ok"""\n    return "x"\nTOOLS = {"f": f}\n'},
            "list 或 tuple",
        ),
        (
            "override_builtin",
            {"bad.py": 'def read(path: str):\n    """覆盖内置\n\n    Args:\n        path (str): p\n    """\nTOOLS = [read]\n'},
            "不得覆盖同名内置工具",
        ),
        (
            "duplicate_external_name",
            {
                "a.py": 'def dup():\n    """工具 A"""\n    return "a"\nTOOLS = [dup]\n',
                "b.py": 'def dup():\n    """工具 B"""\n    return "b"\nTOOLS = [dup]\n',
            },
            "重名冲突",
        ),
        (
            "missing_docstring",
            {"bad.py": "def nodoc():\n    return 'x'\nTOOLS = [nodoc]\n"},
            "Docstring",
        ),
        (
            "bad_param_type_schema",
            {
                "bad.py": 'def bad_type(x):\n    """坏类型\n\n    Args:\n        x (CustomObj): bad\n    """\nTOOLS = [bad_type]\n'
            },
            "Schema 生成失败",
        ),
        (
            "missing_param_in_docstring",
            {
                "bad.py": 'def missing_arg(x: str):\n    """漏写参数说明。"""\n    return x\nTOOLS = [missing_arg]\n'
            },
            "缺少参数说明",
        ),
    ],
)
def test_external_tools_validation_errors(
    isolated_msh_home: Path,
    tmp_path: Path,
    case_name: str,
    files: dict[str, str],
    match: str,
):
    clear_external_tools_cache()
    tools_root = tmp_path / case_name
    tools_root.mkdir()
    for rel, content in files.items():
        p = tools_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    _set_tools_dir(isolated_msh_home, tools_root)

    with pytest.raises(ValueError, match=match):
        get_external_tools()


def test_session_schema_freeze_and_legacy_archive_compat(
    isolated_msh_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    clear_external_tools_cache()
    tools_root = _write_sample_tools_dir(tmp_path / "ext_tools")
    _set_tools_dir(isolated_msh_home, tools_root)

    ws = tmp_path / "ws"
    ws.mkdir()
    catalog.MODEL_MODALITIES["test-model"] = {"text", "image"}

    # 1. 创建会话时冻结 Schema 并持久化进 meta.json
    session = Session.create({
        "workspace_dir": str(ws),
        "model": "test-model",
        "provider": "",
        "effort": "medium",
        "tools": ["read", "ext_lookup"],
        "system_prompt": "",
    })
    assert [s["function"]["name"] for s in session.meta["tool_schemas"]] == ["read", "ext_lookup"]
    original_desc = session.meta["tool_schemas"][1]["function"]["description"]
    assert "按关键字检索外部词条" in original_desc

    # 2. 即使随后修改外部工具 Docstring，已创建会话的 build_request 仍返回冻结的 Schema
    init_file = tools_root / "alpha_pkg" / "__init__.py"
    init_file.write_text(
        init_file.read_text(encoding="utf-8").replace("按关键字检索外部词条", "修改后的新描述"),
        encoding="utf-8",
    )
    _bump_mtime(init_file)

    reloaded = Session.load(session.id)

    # 验证 build_request 不再重复调用 function_to_tool 编译 Docstring
    import ms_harness.tools as tools_pkg

    def _forbid_recompile(*args, **kwargs):
        raise AssertionError("冻结会话的 build_request 不应重新解析 Docstring")

    with monkeypatch.context() as mp:
        mp.setattr(tools_pkg, "function_to_tool", _forbid_recompile)

        body, tool_map, _ = loop.build_request(reloaded)
        assert [t["function"]["name"] for t in body["tools"]] == ["read", "ext_lookup"]
        assert body["tools"][1]["function"]["description"] == original_desc
        assert "ext_lookup" in tool_map

        # 3. 仅修改 system_prompt（未改 tools）时保留原冻结 Schema；修改 tools 时重新冻结
        reloaded.update_config({"system_prompt": "新提示词", "tools": ["read", "ext_lookup"]})
        assert reloaded.meta["tool_schemas"][1]["function"]["description"] == original_desc

    reloaded.update_config({"tools": ["ext_lookup"]})
    assert [s["function"]["name"] for s in reloaded.meta["tool_schemas"]] == ["ext_lookup"]
    assert "修改后的新描述" in reloaded.meta["tool_schemas"][0]["function"]["description"]

    # 4. 历史无 tool_schemas 的旧存档：load 不报错，首次 build_request 内存冻结且不改写磁盘
    legacy_id = "20250101_000000_legacy00-0000-0000-0000-000000000099"
    legacy_dir = get_sessions_dir() / legacy_id
    legacy_dir.mkdir(parents=True)
    raw_legacy_meta = {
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
    (legacy_dir / "meta.json").write_text(json.dumps(raw_legacy_meta), encoding="utf-8")
    (legacy_dir / "ui_messages.json").write_text("[]", encoding="utf-8")
    (legacy_dir / "api_messages.json").write_text("[]", encoding="utf-8")

    legacy_sess = Session.load(legacy_id)
    assert legacy_sess.tool_schemas is None
    body1, _, _ = loop.build_request(legacy_sess)
    assert [t["function"]["name"] for t in body1["tools"]] == ["read"]
    assert legacy_sess.tool_schemas is not None
    # 第二次 build_request 直接复用内存冻结，不重编译且不篡改旧磁盘 meta.json
    monkeypatch.setattr(tools_pkg, "function_to_tool", _forbid_recompile)
    body2, _, _ = loop.build_request(legacy_sess)
    assert body2["tools"] == body1["tools"]
    assert "tool_schemas" not in json.loads((legacy_dir / "meta.json").read_text(encoding="utf-8"))


def test_loop_catches_external_tool_exceptions_and_preserves_cancellation(
    fake_llm,
    make_session,
    isolated_msh_home: Path,
    tmp_path: Path,
):
    clear_external_tools_cache()
    tools_root = tmp_path / "ext_exc_tools"
    tools_root.mkdir()
    (tools_root / "boom.py").write_text(
        '''import asyncio

def sync_boom(reason: str) -> str:
    """同步抛出异常的外部工具。

    Args:
        reason (str): 失败原因。
    """
    raise RuntimeError(f"同步失败: {reason}")


async def async_boom(code: int) -> str:
    """异步抛出异常的外部工具。

    Args:
        code (int): 错误码。
    """
    await asyncio.sleep(0)
    raise ValueError(f"非法状态码 {code}")


async def slow_ext(seconds: float) -> str:
    """耗时异步外部工具（用于验证 CancelledError 穿透）。

    Args:
        seconds (float): 等待秒数。
    """
    await asyncio.sleep(seconds)
    return "done"


TOOLS = [sync_boom, async_boom, slow_ext]
''',
        encoding="utf-8",
    )
    _set_tools_dir(isolated_msh_home, tools_root)

    async def run_exc_case():
        fake_llm.push_tool_call("sync_boom", {"reason": "密钥缺失"}, call_id="c_sync")
        fake_llm.push_tool_call("async_boom", {"code": 401}, call_id="c_async")
        fake_llm.push_text("已收到两次外部工具报错并妥善收尾")

        session = make_session(
            prompt="测试外部工具异常",
            tools=["sync_boom", "async_boom"],
        )
        await kernel.run(session)

        reloaded = Session.load(session.id)
        tool_blocks = [
            b for b in reloaded.ui_messages[-1]["blocks"] if b["type"] == "tool"
        ]
        assert len(tool_blocks) == 2
        assert tool_blocks[0]["status"] == "failed"
        assert tool_blocks[0]["result"].startswith(ERROR_PREFIX)
        assert "密钥缺失" in tool_blocks[0]["result"]
        assert tool_blocks[1]["status"] == "failed"
        assert tool_blocks[1]["result"].startswith(ERROR_PREFIX)
        assert "401" in tool_blocks[1]["result"]

        # 协议轨 role=tool 同样写入错误文本，且循环未炸毁
        tool_msgs = [m for m in reloaded.api_messages if m.get("role") == "tool"]
        assert len(tool_msgs) == 2
        assert json.loads(tool_msgs[0]["content"])["result"] == tool_blocks[0]["result"]
        assert json.loads(tool_msgs[1]["content"])["result"] == tool_blocks[1]["result"]
        assert any(
            b["type"] == "text" and "妥善收尾" in b["content"]
            for b in reloaded.ui_messages[-1]["blocks"]
        )

    asyncio.run(run_exc_case())

    async def run_cancel_case():
        fake_llm.push_tool_call("slow_ext", {"seconds": 10.0}, call_id="c_slow")
        session = make_session(prompt="测试外部工具取消", tools=["slow_ext"])
        task = kernel.start(session)
        # 等到工具进入 running 态后发取消信号
        for _ in range(100):
            blocks = session.ui_messages[-1]["blocks"]
            if any(b.get("type") == "tool" and b.get("status") == "running" for b in blocks):
                break
            await asyncio.sleep(0.02)
        kernel.stop(session.id)
        try:
            await task
        except asyncio.CancelledError:
            pass

        reloaded = Session.load(session.id)
        assert reloaded.get_interrupt() == {"type": "interrupt", "reason": "stopped"}
        slow_block = next(b for b in reloaded.ui_messages[-1]["blocks"] if b["type"] == "tool")
        assert slow_block["status"] == "cancelled"

    asyncio.run(run_cancel_case())


def test_subagent_manual_and_headless_support_external_tools_and_fail_closed(
    isolated_msh_home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    clear_external_tools_cache()
    tools_root = _write_sample_tools_dir(tmp_path / "ext_tools")
    _set_tools_dir(isolated_msh_home, tools_root)

    # 1. subagent() 手册在内置 6 工具下方紧凑列出外部工具（一行一工具）
    sub = create_subagent_tool(str(tmp_path))
    manual = asyncio.run(sub())
    assert "外部工具（来自 tools_dir，按需显式加入 tools 列表启用）：" in manual
    assert '- "ext_lookup": 按关键字检索外部词条' in manual
    assert '- "ext_async_fetch": 异步拉取外部目标内容' in manual
    assert '- "ext_ping": 检查外部单文件工具连通性' in manual
    # Clean Cut：docstring 中不再提 pwsh/bash 映射
    assert "pwsh" not in (sub.__doc__ or "")
    assert "bash" not in (sub.__doc__ or "")

    # 2. headless 对未知/重复/废弃工具名 Fail-closed 返回退出码 2
    for bad_yaml in [
        "model: m\nprompt: hi\ntools: [pwsh]\n",
        "model: m\nprompt: hi\ntools: [read, read]\n",
        "model: m\nprompt: hi\ntools: [ghost_tool]\n",
        "model: m\nprompt: hi\ntools: [123]\n",
    ]:
        p = tmp_path / "bad_task.yaml"
        p.write_text(bad_yaml, encoding="utf-8")
        with pytest.raises(SystemExit) as exc:
            main.run(["--task", str(p)])
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert err.startswith(ERROR_PREFIX)


def test_webui_protocol_external_tools_and_strict_tool_validation(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    clear_external_tools_cache()
    tools_root = _write_sample_tools_dir(tmp_path / "ext_tools")
    _set_tools_dir(isolated_msh_home, tools_root)
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir()

    async def recv_until(ws, target_type: str):
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            if msg.get("type") == target_type:
                return msg

    async def run_case():
        async with websockets.asyncio.server.serve(
            webui.ws_handler, "127.0.0.1", 0, process_request=webui.serve_site
        ) as server:
            port = server.sockets[0].getsockname()[1]
            async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
                init = await recv_until(ws, "init_state")
                assert init["tools"] == list(BUILTIN_TOOLS)
                assert init["external_tools"] == [
                    {"name": "ext_lookup", "description": "按关键字检索外部词条"},
                    {"name": "ext_async_fetch", "description": "异步拉取外部目标内容"},
                    {"name": "ext_ping", "description": "检查外部单文件工具连通性"},
                ]

                # submit_chat 传废弃/未知/重复工具名一律 Fail-closed 返回 error
                for bad_tools in [["pwsh"], ["read", "read"], ["no_such_tool"]]:
                    await ws.send(json.dumps({
                        "type": "submit_chat",
                        "session_id": None,
                        "content": "hello",
                        "client_id": "c1",
                        "config": {
                            "workspace_dir": str(ws_dir),
                            "model": "test/model",
                            "provider": "",
                            "effort": "medium",
                            "tools": bad_tools,
                            "system_prompt": "",
                        },
                    }))
                    err = await recv_until(ws, "error")
                    assert err["request_type"] == "submit_chat"

                # 先创建一个合法会话，再测试 update_config 接受外部工具并拒绝未知工具
                sess = Session.create({
                    "workspace_dir": str(ws_dir),
                    "model": "test/model",
                    "provider": "",
                    "effort": "medium",
                    "tools": ["read"],
                    "system_prompt": "",
                })
                await ws.send(json.dumps({
                    "type": "update_config",
                    "session_id": sess.id,
                    "config": {
                        "workspace_dir": str(ws_dir),
                        "model": "test/model",
                        "provider": "",
                        "effort": "medium",
                        "tools": ["read", "ext_lookup"],
                        "system_prompt": "",
                    },
                }))
                updated = await recv_until(ws, "config_updated")
                assert updated["meta"]["tools"] == ["read", "ext_lookup"]
                assert [s["function"]["name"] for s in updated["meta"]["tool_schemas"]] == [
                    "read",
                    "ext_lookup",
                ]

                await ws.send(json.dumps({
                    "type": "update_config",
                    "session_id": sess.id,
                    "config": {
                        "workspace_dir": str(ws_dir),
                        "model": "test/model",
                        "provider": "",
                        "effort": "medium",
                        "tools": ["pwsh"],
                        "system_prompt": "",
                    },
                }))
                upd_err = await recv_until(ws, "error")
                assert upd_err["request_type"] == "update_config"
                assert "pwsh" in upd_err["message"]
                # 磁盘未被污染
                assert Session.load(sess.id).meta["tools"] == ["read", "ext_lookup"]

                # reload_agents 同步下发最新 external_tools
                await ws.send(json.dumps({"type": "reload_agents"}))
                reloaded_msg = await recv_until(ws, "agents_updated")
                assert [t["name"] for t in reloaded_msg["external_tools"]] == [
                    "ext_lookup",
                    "ext_async_fetch",
                    "ext_ping",
                ]

    asyncio.run(run_case())
