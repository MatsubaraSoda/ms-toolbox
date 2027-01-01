"""M9：硅碳同构自动会话接力（Auto-Handoff）全链路单元测试。"""

import asyncio
import copy
import json
from pathlib import Path

import pytest
from websockets.asyncio.client import connect as ws_connect
from websockets.asyncio.server import serve as ws_serve

from ms_harness import catalog, config, handoff, kernel, llm, queue, webui
from ms_harness.session import Session, list_sessions, make_default_title
from ms_harness.tools.subagent import create_subagent_tool
from ms_harness.tools.utils import TOOL_STOPPED_RESULT, UNCAUGHT_EXCEPTION_PREFIX


def _usage(prompt: int, completion: int = 500, cost: float = 0.01) -> dict:
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "cost": cost,
    }


def _with_usage(resp: dict, prompt: int, completion: int = 500) -> dict:
    resp = copy.deepcopy(resp)
    resp["usage"] = _usage(prompt, completion)
    return resp


def _set_handoff_tokens(msh_home: Path, value) -> None:
    cfg_path = msh_home / "config.yaml"
    lines = [
        line
        for line in cfg_path.read_text(encoding="utf-8").splitlines()
        if not line.startswith("handoff_tokens:")
    ]
    lines.append(f"handoff_tokens: {value}")
    cfg_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------- 1. 配置解析与智能生效水位公式 ----------


def test_handoff_tokens_config_parsing_and_defaults(isolated_msh_home: Path):
    cfg = config.get_harness_config()
    assert cfg["handoff_tokens"] == 256000
    assert config.get_handoff_tokens() == 256000

    assert config.parse_handoff_tokens(None) == 256000
    assert config.parse_handoff_tokens("") == 256000
    assert config.parse_handoff_tokens("   ") == 256000
    assert config.parse_handoff_tokens(True) == 256000
    assert config.parse_handoff_tokens("not-a-number") == 256000
    assert config.parse_handoff_tokens([123]) == 256000
    assert config.parse_handoff_tokens(0) == 0
    assert config.parse_handoff_tokens(-50) == 0
    assert config.parse_handoff_tokens("0") == 0
    assert config.parse_handoff_tokens("180000") == 180000

    _set_handoff_tokens(isolated_msh_home, 0)
    assert config.get_handoff_tokens() == 0

    _set_handoff_tokens(isolated_msh_home, "invalid_value")
    assert config.get_handoff_tokens() == 256000


def test_effective_handoff_limit_formula_cliffs_windows_and_ratchet():
    # 1M 平价无悬崖模型 -> 默认 256K
    catalog.MODEL_CONTEXT_LENGTHS["google/gemini-4-neon"] = 1048576
    catalog.MODEL_CATALOG_META["google/gemini-4-neon"] = {
        "context_length": 1048576,
        "pricing": {},
        "pricing_cliff_tokens": None,
        "pricing_cliff_pricing": None,
        "description": "",
    }
    assert handoff.compute_effective_handoff_limit("google/gemini-4-neon") == 256000

    # 272K 涨价悬崖（GPT-6.3）-> 85% = 231,200
    catalog.MODEL_CONTEXT_LENGTHS["openai/gpt-6.3-astra"] = 1050000
    catalog.MODEL_CATALOG_META["openai/gpt-6.3-astra"] = {
        "context_length": 1050000,
        "pricing": {},
        "pricing_cliff_tokens": 272000,
        "pricing_cliff_pricing": None,
        "description": "",
    }
    assert handoff.compute_effective_handoff_limit("openai/gpt-6.3-astra") == 231200

    # 100K 涨价悬崖（Haiku 5.5）-> 85% = 85,000
    catalog.MODEL_CONTEXT_LENGTHS["anthropic/claude-haiku-5.5"] = 1000000
    catalog.MODEL_CATALOG_META["anthropic/claude-haiku-5.5"] = {
        "context_length": 1000000,
        "pricing": {},
        "pricing_cliff_tokens": 100000,
        "pricing_cliff_pricing": None,
        "description": "",
    }
    assert handoff.compute_effective_handoff_limit("anthropic/claude-haiku-5.5") == 85000

    # 端点级悬崖优先于顶层悬崖
    catalog.ENDPOINT_META_CACHE[("openai/gpt-6.3-astra", "special/flex")] = {
        "provider": "special/flex",
        "context_length": 1050000,
        "pricing": {},
        "pricing_cliff_tokens": 150000,
        "pricing_cliff_pricing": None,
    }
    assert (
        handoff.compute_effective_handoff_limit("openai/gpt-6.3-astra", "special/flex")
        == 127500
    )

    # 小窗口模型 80% 封顶（128K -> 102,400；64K -> 51,200）
    catalog.MODEL_CONTEXT_LENGTHS["small/128k"] = 128000
    assert handoff.compute_effective_handoff_limit("small/128k") == 102400
    catalog.MODEL_CONTEXT_LENGTHS["small/64k"] = 64000
    assert handoff.compute_effective_handoff_limit("small/64k") == 51200

    # 关闭（0）或用户显式更低上限
    assert handoff.compute_effective_handoff_limit("openai/gpt-6.3-astra", handoff_tokens=0) == 0
    assert handoff.compute_effective_handoff_limit("openai/gpt-6.3-astra", handoff_tokens=50000) == 50000

    # 极小窗口保护：下限为 1
    catalog.MODEL_CONTEXT_LENGTHS["tiny/1"] = 1
    assert handoff.compute_effective_handoff_limit("tiny/1") == 1

    # 越线棘轮计算
    assert handoff.compute_active_handoff_limit("google/gemini-4-neon", initial_ctx=100000) == 256000
    assert handoff.compute_active_handoff_limit("google/gemini-4-neon", initial_ctx=260000) == 324000
    # 小窗口 128K 上，92% = 117,760；initial_ctx=105,000 时 max(113000, 117760) = 117,760
    assert handoff.compute_active_handoff_limit("small/128k", initial_ctx=105000) == 117760
    # initial_ctx=115,000 时 max(123000, 117760) = 123,000，保证至少 +8K 缓冲
    assert handoff.compute_active_handoff_limit("small/128k", initial_ctx=115000) == 123000


# ---------- 2. 确定性文件足迹提取 + 静态克隆预装接力会话 ----------


def test_extract_file_operations_filters_cancelled_invalid_and_caps_at_40():
    api_messages = [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "read", "arguments": '{"path": "src/a.py"}'}},
                {"id": "c2", "type": "function", "function": {"name": "edit", "arguments": '{"path": "src/a.py", "old_str": "x", "new_str": "y"}'}},
                {"id": "c3", "type": "function", "function": {"name": "read", "arguments": '{"path": "src/b.py"}'}},
                {"id": "c4", "type": "function", "function": {"name": "write", "arguments": '{"path": "src/c.py", "content": "hi"}'}},
                # 重复读 b.py，应去重保序
                {"id": "c5", "type": "function", "function": {"name": "read", "arguments": '{"path": "src/b.py"}'}},
                # 被手动停止取消 -> 排除
                {"id": "c6", "type": "function", "function": {"name": "write", "arguments": '{"path": "src/cancelled.py", "content": "x"}'}},
                # 被自动交接拒收 -> 排除
                {"id": "c7", "type": "function", "function": {"name": "edit", "arguments": '{"path": "src/handoff_cancelled.py"}'}},
                # JSON 损坏 -> 排除
                {"id": "c8", "type": "function", "function": {"name": "write", "arguments": "{not-json"}},
                # 缺少对应 role="tool" 结果（未执行）-> 排除
                {"id": "c9", "type": "function", "function": {"name": "read", "arguments": '{"path": "src/unclosed.py"}'}},
                # 执行失败返回“错误：”-> 排除
                {"id": "c10", "type": "function", "function": {"name": "read", "arguments": '{"path": "src/missing.py"}'}},
                # 未捕获异常回执 -> 排除
                {"id": "c12", "type": "function", "function": {"name": "edit", "arguments": '{"path": "src/crash.py"}'}},
                # 其他工具 -> 忽略
                {"id": "c11", "type": "function", "function": {"name": "shell", "arguments": '{"path": "ignored.py"}'}},
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"result": "content"})},
        {"role": "tool", "tool_call_id": "c2", "content": json.dumps({"result": "文件 'src/a.py' 修改成功。"})},
        {"role": "tool", "tool_call_id": "c3", "content": json.dumps({"result": "content b"})},
        {"role": "tool", "tool_call_id": "c4", "content": json.dumps({"result": "文件 'src/c.py' 写入成功。"})},
        {"role": "tool", "tool_call_id": "c5", "content": json.dumps({"result": "content b"})},
        {"role": "tool", "tool_call_id": "c6", "content": json.dumps({"result": TOOL_STOPPED_RESULT})},
        {"role": "tool", "tool_call_id": "c7", "content": json.dumps({"result": handoff.HANDOFF_CANCELLED_TOOL_RESULT})},
        {"role": "tool", "tool_call_id": "c8", "content": json.dumps({"result": "ok"})},
        {"role": "tool", "tool_call_id": "c10", "content": json.dumps({"result": "错误：文件 'src/missing.py' 不存在。"})},
        {"role": "tool", "tool_call_id": "c12", "content": json.dumps({"result": f"{UNCAUGHT_EXCEPTION_PREFIX} 工具 'edit' 抛出 RuntimeError: boom"})},
        {"role": "tool", "tool_call_id": "c11", "content": json.dumps({"result": "ok"})},
    ]

    modified, read_only = handoff.extract_file_operations(api_messages)
    assert modified == ["src/a.py", "src/c.py"]
    assert read_only == ["src/b.py"]

    # 传入 ui_messages 时优先以结构化 status == "completed" 为准（完全忽略回执文本内容）
    ui_messages = [
        {
            "role": "assistant",
            "blocks": [
                {"type": "tool", "call_id": "c1", "name": "read", "status": "failed", "result": "ok"},
                {"type": "tool", "call_id": "c2", "name": "edit", "status": "completed", "result": "ok"},
                {"type": "tool", "call_id": "c3", "name": "read", "status": "cancelled", "result": "ok"},
                {"type": "tool", "call_id": "c4", "name": "write", "status": "running", "result": ""},
                {"type": "tool", "call_id": "c5", "name": "read", "status": "completed", "result": "ok"},
                {"type": "tool", "call_id": "c10", "name": "read", "status": "completed", "result": "错误：文件内容恰好以错误开头"},
            ],
        }
    ]
    ui_mod, ui_read = handoff.extract_file_operations(api_messages, ui_messages)
    assert ui_mod == ["src/a.py"]
    assert ui_read == ["src/b.py", "src/missing.py"]

    # 超过 40 条时各自保留最近 40 条
    many_calls = []
    many_tools = []
    for i in range(50):
        many_calls.append({
            "id": f"w{i}",
            "type": "function",
            "function": {"name": "write", "arguments": json.dumps({"path": f"mod_{i}.py"})},
        })
        many_tools.append({"role": "tool", "tool_call_id": f"w{i}", "content": '{"result": "ok"}'})
        many_calls.append({
            "id": f"r{i}",
            "type": "function",
            "function": {"name": "read", "arguments": json.dumps({"path": f"read_{i}.py"})},
        })
        many_tools.append({"role": "tool", "tool_call_id": f"r{i}", "content": '{"result": "ok"}'})

    mod40, read40 = handoff.extract_file_operations(
        [{"role": "assistant", "content": None, "tool_calls": many_calls}, *many_tools]
    )
    assert len(mod40) == 40
    assert len(read40) == 40
    assert mod40[0] == "mod_10.py" and mod40[-1] == "mod_49.py"
    assert read40[0] == "read_10.py" and read40[-1] == "read_49.py"


def test_create_handoff_session_clones_config_effort_titles_and_seeds_closed_turn(
    isolated_msh_home: Path, tmp_path: Path
):
    ws = tmp_path / "workspace"
    ws.mkdir()

    skills_root = tmp_path / "skills"
    for sk_name, sk_desc in (("alpha", "Alpha skill"), ("beta", "Beta skill")):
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

    # 1. 自定义标题递增 + 思考强度对齐 + skills 完整保序独立拷贝继承
    source = Session.create(
        {
            "workspace_dir": str(ws),
            "model": "test-model",
            "provider": "google-ai-studio/flex",
            "effort": "medium",
            "tools": ["read", "write"],
            "skills": ["beta", "alpha"],
            "system_prompt": "Keep clean code.",
        },
        title="重构内核",
    )
    source.update_config({"effort": "high"})
    assert source.meta["baseline_effort"] == "medium"
    assert source.meta["effort"] == "high"
    source.api_messages.extend([
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": "write", "arguments": '{"path": "a.py"}'}},
                {"id": "t2", "type": "function", "function": {"name": "read", "arguments": '{"path": "b.py"}'}},
            ],
        },
        {"role": "tool", "tool_call_id": "t1", "content": '{"result": "ok"}'},
        {"role": "tool", "tool_call_id": "t2", "content": '{"result": "ok"}'},
    ])
    source.save_messages()

    next1 = handoff.create_handoff_session(source, "## 1. 目标\n完成自动交接")
    assert next1.id != source.id
    assert next1.meta["title"] == "重构内核 (2)"
    assert next1.meta["model"] == "test-model"
    assert next1.meta["provider"] == "google-ai-studio/flex"
    assert next1.meta["workspace_dir"] == str(ws)
    assert next1.meta["system_prompt"] == "Keep clean code."
    assert next1.meta["tools"] == ["read", "write"]
    assert next1.meta["tools"] is not source.meta["tools"]
    assert next1.meta["skills"] == ["beta", "alpha"]
    assert next1.meta["skills"] is not source.meta["skills"]
    next1_keys = list(next1.meta.keys())
    assert next1_keys.index("tools") < next1_keys.index("skills") < next1_keys.index("mcp")
    assert [s["function"]["name"] for s in next1.meta["tool_schemas"]] == ["read", "write", "skill"]
    assert next1.meta["baseline_effort"] == "high"
    assert next1.meta["effort"] == "high"
    assert not kernel.is_running(next1.id)

    # 双轨闭合结构与落盘一致性
    reloaded = Session.load(next1.id)
    assert len(reloaded.ui_messages) == 2
    assert reloaded.ui_messages[0]["role"] == "user"
    assert reloaded.ui_messages[0]["rewind_to"] == 0
    ctx_text = reloaded.ui_messages[0]["content"]
    assert f'<handoff_context source_session_id="{source.id}">' in ctx_text
    assert "完成自动交接" in ctx_text
    assert "`a.py`" in ctx_text and "`b.py`" in ctx_text
    assert "工作区真实文件与代码为第一事实来源" in ctx_text
    assert reloaded.ui_messages[1] == {
        "role": "assistant",
        "blocks": [{"type": "text", "content": handoff.HANDOFF_ACK_TEXT}],
    }
    assert [m["role"] for m in reloaded.api_messages] == ["user", "assistant"]
    assert reloaded.api_messages[0]["content"] == [{"type": "text", "text": ctx_text}]
    assert reloaded.api_messages[1] == {"role": "assistant", "content": handoff.HANDOFF_ACK_TEXT}

    # 再次从 "重构内核 (2)" 接力 -> "重构内核 (3)"（绝无 "(2) (2)" 叠罗汉）
    next2 = handoff.create_handoff_session(next1, "第二棒交接")
    assert next2.meta["title"] == "重构内核 (3)"
    assert next2.meta["skills"] == ["beta", "alpha"]

    # 回到原 "重构内核" 再次接力 -> 跳过已有 (2)/(3)，得到 "重构内核 (4)"
    next3 = handoff.create_handoff_session(source, "分支交接")
    assert next3.meta["title"] == "重构内核 (4)"

    # 2. 原会话使用默认标题 + 新建默认 effort（"" -> "medium"）-> 新会话使用自身默认标题、双 "medium" 且 skills=[]
    default_source = Session.create(
        {
            "workspace_dir": str(ws),
            "model": "test-model",
            "provider": "",
            "effort": "",
            "tools": [],
            "system_prompt": "",
        },
        title="",
    )
    assert default_source.meta["title"] == make_default_title(default_source.id)
    assert default_source.meta["baseline_effort"] == "medium"
    assert default_source.meta["effort"] == "medium"
    default_next = handoff.create_handoff_session(default_source, "默认标题交接")
    assert default_next.meta["title"] == make_default_title(default_next.id)
    assert default_next.meta["baseline_effort"] == "medium"
    assert default_next.meta["effort"] == "medium"
    assert default_next.meta["skills"] == []

    # 3. 磁盘历史旧存档（baseline_effort == "" / 缺省 skills）-> 接力新会话维持双 "" 原样且 skills 归一 []
    legacy_id = "20250101_000000_legacy00-0000-0000-0000-000000000001"
    legacy_dir = default_source.session_dir.parent / legacy_id
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "meta.json").write_text(
        json.dumps(
            {
                "id": legacy_id,
                "title": "历史旧对话",
                "effort": "",
                "baseline_effort": "",
                "workspace_dir": str(ws),
                "model": "test-model",
                "provider": "",
                "tools": [],
                "system_prompt": "",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (legacy_dir / "ui_messages.json").write_text("[]", encoding="utf-8")
    (legacy_dir / "api_messages.json").write_text("[]", encoding="utf-8")
    legacy_source = Session.load(legacy_id)
    assert legacy_source.meta["baseline_effort"] == ""
    assert legacy_source.meta["effort"] == ""
    assert legacy_source.meta["skills"] == []
    legacy_next = handoff.create_handoff_session(legacy_source, "历史旧会话交接")
    assert legacy_next.meta["baseline_effort"] == ""
    assert legacy_next.meta["effort"] == ""
    assert legacy_next.meta["skills"] == []
    assert Session.load(legacy_next.id).meta["baseline_effort"] == ""
    assert Session.load(legacy_next.id).meta["effort"] == ""
    assert Session.load(legacy_next.id).meta["skills"] == []

    # 4. Clean Cut Fail-closed：源会话含旧 "skill" 工具项或非 list 的 skills 时，接力建会话必须显式报错
    legacy_bad_tools_id = "20250101_000000_legacy00-0000-0000-0000-000000000002"
    bad_tools_dir = default_source.session_dir.parent / legacy_bad_tools_id
    bad_tools_dir.mkdir(parents=True)
    (bad_tools_dir / "meta.json").write_text(
        json.dumps(
            {
                "id": legacy_bad_tools_id,
                "title": "旧skill工具",
                "effort": "medium",
                "baseline_effort": "medium",
                "workspace_dir": str(ws),
                "model": "test-model",
                "provider": "",
                "tools": ["read", "skill"],
                "system_prompt": "",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (bad_tools_dir / "ui_messages.json").write_text("[]", encoding="utf-8")
    (bad_tools_dir / "api_messages.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="skill"):
        handoff.create_handoff_session(Session.load(legacy_bad_tools_id), "不应静默迁移")

    bad_skills_id = "20250101_000000_legacy00-0000-0000-0000-000000000003"
    bad_skills_dir = default_source.session_dir.parent / bad_skills_id
    bad_skills_dir.mkdir(parents=True)
    (bad_skills_dir / "meta.json").write_text(
        json.dumps(
            {
                "id": bad_skills_id,
                "title": "非法skills类型",
                "effort": "medium",
                "baseline_effort": "medium",
                "workspace_dir": str(ws),
                "model": "test-model",
                "provider": "",
                "tools": ["read"],
                "skills": "alpha",
                "system_prompt": "",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (bad_skills_dir / "ui_messages.json").write_text("[]", encoding="utf-8")
    (bad_skills_dir / "api_messages.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="字符串列表"):
        handoff.create_handoff_session(Session.load(bad_skills_id), "不应拆字符串")


# ---------- 3. 内核点 A / 点 B 触发 + Cache-Safe 严格校验 ----------


def test_point_a_tool_loop_char_estimate_triggers_cache_safe_handoff(
    isolated_msh_home: Path, fake_llm, make_session, tmp_path: Path
):
    _set_handoff_tokens(isolated_msh_home, 10000)
    # 写一个 18,000 字符文件：工具结果估算 +6,000 tokens；第 1 步 usage 5,000 -> 5,000 + 6,000 >= 10,000
    (tmp_path / "workspace" / "big.txt").write_text("x" * 18000, encoding="utf-8")

    session = Session.create(
        {
            "workspace_dir": str(tmp_path / "workspace"),
            "model": "anthropic/claude-test",
            "provider": "anthropic",
            "effort": "high",
            "tools": ["read", "write"],
            "system_prompt": "Strict system prompt.",
        },
        title="大工具输出交接",
    )
    catalog.MODEL_MODALITIES["anthropic/claude-test"] = {"text", "image"}
    session.add_user_message("读一下大文件")

    fake_llm.push(
        _with_usage(fake_llm.tool_call_response("read", {"path": "big.txt"}, call_id="c_read"), 4500, 500),
        _with_usage(fake_llm.text_response("## 1. 目标与核心约束\n已读完 big.txt，下一棒请继续解析。", reasoning="整理交接中"), 11000, 300),
    )

    notified_sessions: list[str] = []

    async def on_update(s: Session):
        notified_sessions.append(s.id)

    kernel.add_listener(on_update=on_update)
    asyncio.run(kernel.run(session))

    assert len(fake_llm.requests) == 2
    req1, req2 = fake_llm.requests

    # 100% Cache-Safe 校验：除 messages 末尾追加外，所有缓存前缀字段字节级一致
    assert "tool_choice" not in req2
    for key in ("model", "session_id", "provider", "reasoning", "cache_control", "tools"):
        assert req2.get(key) == req1.get(key), f"字段 {key} 发生了缓存击穿变更"
    assert req2["messages"][0] == req1["messages"][0] == {
        "role": "system",
        "content": "Strict system prompt.",
    }
    assert req2["messages"][-1] == {
        "role": "user",
        "content": [{"type": "text", "text": handoff.HANDOFF_SUMMARY_PROMPT}],
    }

    # 原会话 UI 不产生伪造 user 气泡，且末尾写入 handoff 中断块
    saved = Session.load(session.id)
    assert [m["role"] for m in saved.ui_messages] == ["user", "assistant"]
    interrupt = saved.get_interrupt()
    assert interrupt is not None
    assert interrupt["reason"] == "handoff"
    next_id = interrupt["next_session_id"]
    assert interrupt["next_title"] == "大工具输出交接 (2)"

    # 外壳已收到新会话诞生通知
    assert next_id in notified_sessions

    # 接力新会话已静态落盘并包含交接正文 + 确定性提取的 big.txt
    next_session = Session.load(next_id)
    assert not kernel.is_running(next_id)
    assert next_session.meta["title"] == "大工具输出交接 (2)"
    assert next_session.meta["tools"] == ["read", "write"]
    assert "已读完 big.txt" in next_session.ui_messages[0]["content"]
    assert "`big.txt`" in next_session.ui_messages[0]["content"]
    assert [m["role"] for m in next_session.api_messages] == ["user", "assistant"]


def test_point_b_normal_reply_triggers_handoff_and_blocks_notification_auto_wake(
    isolated_msh_home: Path, fake_llm, make_session
):
    _set_handoff_tokens(isolated_msh_home, 10000)
    session = make_session(prompt="总结一下架构", title="点B测试")

    async def first_reply(_req, _on_delta):
        # 模拟在模型回复期间，有一条后台子任务完工通知入队
        queue.enqueue(session.id, {
            "kind": "notification",
            "child_session_id": "child_dummy",
            "status": "completed",
            "content": "<subagent_notification>后台结果</subagent_notification>",
        })
        return _with_usage(fake_llm.text_response("这是本轮正常回复。"), 9800, 400)

    fake_llm.push(
        first_reply,
        _with_usage(fake_llm.text_response("## 1. 目标与核心约束\n点B自动交接总结。"), 10500, 200),
    )

    asyncio.run(kernel.run(session))

    # 恰好 2 次请求：正常回复 + 单次交接步；绝不因后台 notification 自激续跑
    assert len(fake_llm.requests) == 2
    saved = Session.load(session.id)
    interrupt = saved.get_interrupt()
    assert interrupt is not None and interrupt["reason"] == "handoff"
    text_blocks = [b["content"] for b in saved.ui_messages[-1]["blocks"] if b["type"] == "text"]
    assert text_blocks == ["这是本轮正常回复。", "## 1. 目标与核心约束\n点B自动交接总结。"]
    # 通知未被超线旧会话自动吸纳
    assert len(queue.list_items(session.id)) == 1
    assert queue.list_items(session.id)[0]["kind"] == "notification"

    next_session = Session.load(interrupt["next_session_id"])
    assert "点B自动交接总结" in next_session.ui_messages[0]["content"]


def test_handoff_disabled_when_zero(isolated_msh_home: Path, fake_llm, make_session):
    _set_handoff_tokens(isolated_msh_home, 0)
    session = make_session(prompt="大上下文测试")
    fake_llm.push(_with_usage(fake_llm.text_response("正常结束"), 500000, 1000))

    asyncio.run(kernel.run(session))
    assert len(fake_llm.requests) == 1
    saved = Session.load(session.id)
    assert saved.get_interrupt() is None
    assert len(list_sessions()) == 1


# ---------- 4. 顽固模型在交接步仍返回 tool_calls 零额外请求安全闭合 ----------


def test_stubborn_model_tool_calls_during_handoff_closed_without_execution_or_retry(
    isolated_msh_home: Path, fake_llm, make_session, tmp_path: Path
):
    _set_handoff_tokens(isolated_msh_home, 10000)
    session = make_session(prompt="开始任务", tools=["write"], title="顽固模型测试")

    stubborn_resp = _with_usage(
        fake_llm.tool_call_response(
            "write",
            {"path": "should_not_exist.txt", "content": "boom"},
            call_id="call_stubborn_1",
            content="交接部分摘要",
        ),
        10500,
        200,
    )
    stubborn_resp["choices"][0]["message"]["reasoning_details"] = [
        {"type": "reasoning.encrypted", "data": "enc_sig_xyz"}
    ]

    fake_llm.push(
        _with_usage(fake_llm.text_response("第一轮完成"), 9800, 400),
        stubborn_resp,
    )

    asyncio.run(kernel.run(session))

    # 零额外请求：仅正常步 + 唯一交接步
    assert len(fake_llm.requests) == 2
    # 工具绝未执行
    assert not (tmp_path / "workspace" / "should_not_exist.txt").exists()

    saved = Session.load(session.id)
    interrupt = saved.get_interrupt()
    assert interrupt is not None and interrupt["reason"] == "handoff"

    # api_messages 保留 reasoning_details 并紧跟合法合成 role="tool" 拒收闭合消息
    assert saved.api_messages[-2]["role"] == "assistant"
    assert saved.api_messages[-2]["reasoning_details"] == [
        {"type": "reasoning.encrypted", "data": "enc_sig_xyz"}
    ]
    assert saved.api_messages[-1] == {
        "role": "tool",
        "tool_call_id": "call_stubborn_1",
        "content": json.dumps({"result": handoff.HANDOFF_CANCELLED_TOOL_RESULT}, ensure_ascii=False),
    }

    # UI 中记录 status="cancelled"
    tool_blocks = [b for b in saved.ui_messages[-1]["blocks"] if b["type"] == "tool"]
    assert len(tool_blocks) == 1
    assert tool_blocks[0]["status"] == "cancelled"
    assert tool_blocks[0]["result"] == handoff.HANDOFF_CANCELLED_TOOL_RESULT

    # 接力新会话不收录未执行的 should_not_exist.txt，且保留了摘要
    next_session = Session.load(interrupt["next_session_id"])
    ctx_text = next_session.ui_messages[0]["content"]
    assert "交接部分摘要" in ctx_text
    assert "should_not_exist.txt" not in ctx_text


def test_handoff_step_error_or_cancel_does_not_create_orphan_session(
    isolated_msh_home: Path, fake_llm, make_session
):
    _set_handoff_tokens(isolated_msh_home, 10000)

    # 1) 交接步上游报错 -> 记录 error 中断，不创建空壳接力会话
    s_err = make_session(prompt="会报错的交接", title="报错交接")
    fake_llm.push(
        _with_usage(fake_llm.text_response("正文完成"), 10500, 300),
        {"error": {"code": 400, "message": "upstream bad request"}},
    )
    asyncio.run(kernel.run(s_err))
    saved_err = Session.load(s_err.id)
    assert saved_err.get_interrupt()["reason"] == "error"
    assert len(list_sessions()) == 1

    # 2) 交接步中途被手动停止 -> 记录 stopped 中断，不创建半吊子接力会话
    s_stop = make_session(prompt="会被停止的交接", title="停止交接")
    entered = asyncio.Event()
    release = asyncio.Event()

    async def hanging_handoff(_req, _on_delta):
        entered.set()
        await release.wait()
        return _with_usage(fake_llm.text_response("不应到达"), 11000, 100)

    fake_llm.push(
        _with_usage(fake_llm.text_response("正文完成"), 10500, 300),
        hanging_handoff,
    )

    async def stop_case():
        task = kernel.start(s_stop)
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        kernel.stop(s_stop.id)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(stop_case())
    saved_stop = Session.load(s_stop.id)
    assert saved_stop.get_interrupt()["reason"] == "stopped"
    assert len(list_sessions()) == 2  # 仅 s_err 与 s_stop，无多余接力会话


def test_handoff_session_rewind_preserves_seeded_context(tmp_path: Path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    source = Session.create(
        {
            "workspace_dir": str(ws),
            "model": "test-model",
            "provider": "",
            "effort": "",
            "tools": [],
            "system_prompt": "",
        },
        title="回溯兼容",
    )
    next_session = handoff.create_handoff_session(source, "核心摘要")
    next_session.add_user_message("第一条新任务")
    assert next_session.ui_messages[2]["rewind_to"] == 2
    next_session.api_messages.append({"role": "assistant", "content": "完成"})
    next_session.ui_messages[3]["blocks"].append({"type": "text", "content": "完成"})
    next_session.save_messages()

    # 回溯到第 2 条 user（新会话第一条真实提问）：预装交接上下文完好保留
    content, assets = next_session.rewind(2)
    assert content == "第一条新任务" and assets == []
    assert len(next_session.ui_messages) == 2
    assert len(next_session.api_messages) == 2
    assert next_session.ui_messages[0]["rewind_to"] == 0
    assert "核心摘要" in next_session.ui_messages[0]["content"]


# ---------- 5. 越线续聊防死循环棘轮 + continue_session / 空 prompt 防呆 ----------


def test_over_limit_ratchet_allows_followup_and_guards_empty_continue(
    isolated_msh_home: Path, fake_llm, make_session
):
    _set_handoff_tokens(isolated_msh_home, 10000)
    session = make_session(prompt="首轮任务", title="棘轮测试")

    # 首轮：12,000 >= 10,000 -> 触发交接（交接后 last usage = 12,500）
    fake_llm.push(
        _with_usage(fake_llm.text_response("首轮回复"), 11500, 500),
        _with_usage(fake_llm.text_response("首轮交接总结"), 12200, 300),
    )
    asyncio.run(kernel.run(session))

    saved = Session.load(session.id)
    assert saved.get_interrupt()["reason"] == "handoff"
    count_after_first = len(list_sessions())
    assert count_after_first == 2

    # 1) 空队列调用 continue_session：直接返回 False，绝不弹中断也不发请求
    assert kernel.continue_session(saved) is False
    assert len(fake_llm.requests) == 2
    assert Session.load(session.id).get_interrupt()["reason"] == "handoff"

    # 2) 用户刻意在已超水位的旧会话继续追问：
    #    initial_ctx = 12,500 >= 10,000 -> 棘轮上浮至 12,500 + 64,000 = 76,500
    #    本轮返回 20,000 < 76,500 -> 正常放行，不触发二次分裂！
    fake_llm.push(_with_usage(fake_llm.text_response("补问回答 OK"), 19500, 500))

    async def followup():
        kernel.submit(session.id, {"kind": "user", "content": "补问一个细节"})
        await asyncio.wait_for(kernel.running_tasks[session.id], timeout=3.0)

    asyncio.run(followup())

    after_followup = Session.load(session.id)
    assert after_followup.get_interrupt() is None
    assert after_followup.ui_messages[-1]["blocks"][-1]["content"] == "补问回答 OK"
    assert len(list_sessions()) == count_after_first
    assert len(fake_llm.requests) == 3

    # 3) 再次在旧会话推进并冲过新棘轮线（20,000 + 64,000 = 84,000）-> 再次触发保护性交接！
    fake_llm.push(
        _with_usage(fake_llm.text_response("大回复"), 85000, 500),
        _with_usage(fake_llm.text_response("二次交接总结"), 86000, 300),
    )

    async def followup_over_ratchet():
        kernel.submit(session.id, {"kind": "user", "content": "再来一大段"})
        await asyncio.wait_for(kernel.running_tasks[session.id], timeout=3.0)

    asyncio.run(followup_over_ratchet())
    assert Session.load(session.id).get_interrupt()["reason"] == "handoff"
    assert len(list_sessions()) == count_after_first + 1


# ---------- 6. Subagent 同步与后台异步 handoff + 接力无缝续跑 ----------


def test_subagent_sync_handoff_idempotent_empty_resume_and_relay(
    isolated_msh_home: Path, fake_llm, make_session, tmp_path: Path
):
    _set_handoff_tokens(isolated_msh_home, 10000)
    (isolated_msh_home / "subagents.yaml").write_text(
        "- model: test-subagent\n", encoding="utf-8"
    )
    parent = make_session(prompt="父任务", tools=["subagent"])
    tool = create_subagent_tool(parent.meta["workspace_dir"], parent.id)

    # 手册应包含对 status: handoff 的说明
    manual = asyncio.run(tool())
    assert "status: handoff" in manual

    # 子会话第 1 步写文件触线 -> 第 2 步输出交接总结 -> 第 3 步父唤醒 next_session_id 完成任务
    fake_llm.push(
        _with_usage(
            fake_llm.tool_call_response("write", {"path": "step1.txt", "content": "done"}, call_id="c_w"),
            9900,
            200,
        ),
        _with_usage(fake_llm.text_response("## 进展\nstep1.txt 已落盘，请下一棒写 step2.txt。"), 10400, 200),
        _with_usage(fake_llm.text_response("step2.txt 全部搞定！"), 2000, 100),
    )

    async def case():
        res1 = await tool(
            prompt="执行第一步并汇总",
            model="test-subagent",
            tools=["write"],
            system_prompt="你是子工程师。",
            title="子工程任务",
        )
        assert not isinstance(res1, Exception)
        assert "status: handoff" in res1
        assert "step1.txt 已落盘，请下一棒写 step2.txt。" in res1

        lines = res1.splitlines()
        old_child_id = lines[0].removeprefix("session_id: ").strip()
        next_line = next(line for line in lines if line.startswith("next_session_id: "))
        next_child_id = next_line.removeprefix("next_session_id: ").strip()
        assert next_child_id and next_child_id != old_child_id
        assert f'subagent(session_id="{next_child_id}"' in res1

        # 空 prompt 调用已 handoff 的原会话：幂等返回，不发请求、不弹中断
        req_count = len(fake_llm.requests)
        res_idempotent = await tool(session_id=old_child_id, prompt="")
        assert res_idempotent == res1
        assert len(fake_llm.requests) == req_count
        assert Session.load(old_child_id).get_interrupt()["reason"] == "handoff"

        # 父会话直接唤醒接力新会话（无需重复传 model / tools / system_prompt）
        res2 = await tool(session_id=next_child_id, prompt="继续写 step2.txt")
        assert f"session_id: {next_child_id}" in res2
        assert "status: completed" in res2
        assert "step2.txt 全部搞定！" in res2

        # 核实发给新会话的请求携带了克隆的 system_prompt、tools 和预装的 <handoff_context>
        relay_req = fake_llm.requests[-1]
        assert relay_req["messages"][0] == {"role": "system", "content": "你是子工程师。"}
        assert any(t["function"]["name"] == "write" for t in relay_req["tools"])
        assert f'<handoff_context source_session_id="{old_child_id}">' in relay_req["messages"][1]["content"][0]["text"]
        assert "`step1.txt`" in relay_req["messages"][1]["content"][0]["text"]
        assert relay_req["messages"][2] == {"role": "assistant", "content": handoff.HANDOFF_ACK_TEXT}
        assert relay_req["messages"][3] == {
            "role": "user",
            "content": [{"type": "text", "text": "继续写 step2.txt"}],
        }

    asyncio.run(case())


def test_subagent_background_handoff_settles_and_notifies_parent(
    isolated_msh_home: Path, fake_llm, make_session, monkeypatch
):
    _set_handoff_tokens(isolated_msh_home, 10000)
    (isolated_msh_home / "subagents.yaml").write_text(
        "- model: test-subagent\n", encoding="utf-8"
    )
    parent = make_session(prompt="父调度任务", tools=["subagent"])

    # 按首条 user 消息内容路由：父会话 vs 后台子会话 vs 接力新会话
    child_steps = [
        _with_usage(fake_llm.text_response("后台分析到一半"), 10200, 300),
        _with_usage(fake_llm.text_response("后台子会话交接总结正文"), 10800, 200),
    ]
    parent_steps = [
        fake_llm.tool_call_response(
            "subagent",
            {"prompt": "后台长任务", "model": "test-subagent", "run_in_background": True},
            call_id="call_bg",
        ),
        fake_llm.text_response("已派发后台任务"),
        # 收到 <subagent_notification status="handoff"> 后自动唤醒汇总
        fake_llm.text_response("父会话已收到交接通知并准备接力"),
    ]

    async def routed_llm(body, on_delta=None):
        first_user = next(m for m in body["messages"] if m["role"] == "user")["content"][0]["text"]
        if first_user == "父调度任务":
            return parent_steps.pop(0)
        if first_user == "后台长任务":
            return child_steps.pop(0)
        raise AssertionError(f"未预期会话: {first_user!r}")

    monkeypatch.setattr(llm, "fetch_llm", routed_llm)

    async def case():
        kernel.start(parent)

        async def wait_quiet():
            while kernel.running_tasks or kernel.background_jobs:
                await asyncio.sleep(0.005)

        await asyncio.wait_for(wait_quiet(), timeout=3.0)

        saved_parent = Session.load(parent.id)
        notes = [
            m for m in saved_parent.ui_messages if m.get("kind") == "subagent_notification"
        ]
        assert len(notes) == 1
        note = notes[0]
        assert note["status"] == "handoff"
        assert 'status="handoff"' in note["content"]
        assert "next_session_id:" in note["content"]
        assert "后台子会话交接总结正文" in note["content"]
        assert saved_parent.ui_messages[-1]["blocks"][-1]["content"] == "父会话已收到交接通知并准备接力"

        # 确认原后台子会话静态生成的接力新会话确实在磁盘上就绪，且父会话可后台唤醒接棒完成任务
        child_id = note["child_session_id"]
        child_interrupt = Session.load(child_id).get_interrupt()
        assert child_interrupt["reason"] == "handoff"
        next_child_id = child_interrupt["next_session_id"]
        assert next_child_id in note["content"]
        assert Session.load(next_child_id).api_messages[0]["role"] == "user"

        # 父会话再以 run_in_background=True 唤醒接力新会话完成第二棒
        relay_steps = [_with_usage(fake_llm.text_response("后台接棒全部完成！"), 3000, 200)]
        parent_relay_steps = [
            fake_llm.tool_call_response(
                "subagent",
                {"session_id": next_child_id, "prompt": "继续收尾", "run_in_background": True},
                call_id="call_relay",
            ),
            fake_llm.text_response("已派发接力新会话"),
            fake_llm.text_response("全链路后台接棒成功"),
        ]

        async def relay_llm(body, on_delta=None):
            first_user = next(m for m in body["messages"] if m["role"] == "user")["content"][0]["text"]
            if first_user == "父调度任务":
                return parent_relay_steps.pop(0)
            if f'<handoff_context source_session_id="{child_id}">' in first_user:
                return relay_steps.pop(0)
            raise AssertionError(f"未预期会话: {first_user!r}")

        monkeypatch.setattr(llm, "fetch_llm", relay_llm)
        kernel.submit(parent.id, {"kind": "user", "content": "请唤醒接力会话继续"})
        await asyncio.wait_for(wait_quiet(), timeout=3.0)

        final_parent = Session.load(parent.id)
        final_notes = [
            m for m in final_parent.ui_messages if m.get("kind") == "subagent_notification"
        ]
        assert len(final_notes) == 2
        assert final_notes[1]["child_session_id"] == next_child_id
        assert final_notes[1]["status"] == "completed"
        assert "后台接棒全部完成！" in final_notes[1]["content"]
        assert final_parent.ui_messages[-1]["blocks"][-1]["content"] == "全链路后台接棒成功"

    asyncio.run(case())


# ---------- 7. WebUI 元数据透传与 continue_chat 防呆 ----------


def test_ws_emits_handoff_limit_pricing_cliff_and_rejects_continue_on_handoff(
    isolated_msh_home: Path, make_session, monkeypatch
):
    catalog.MODEL_MODALITIES["openai/gpt-6.3-astra"] = {"text", "image"}
    catalog.MODEL_CONTEXT_LENGTHS["openai/gpt-6.3-astra"] = 1050000
    catalog.MODEL_CATALOG_META["openai/gpt-6.3-astra"] = {
        "context_length": 1050000,
        "pricing": {},
        "pricing_cliff_tokens": 272000,
        "pricing_cliff_pricing": None,
        "description": "",
    }
    catalog.MODEL_MODALITIES["small/128k"] = {"text"}
    catalog.MODEL_CONTEXT_LENGTHS["small/128k"] = 128000

    session = make_session(model="openai/gpt-6.3-astra")
    session.ui_messages.append({
        "role": "assistant",
        "blocks": [{
            "type": "interrupt",
            "reason": "handoff",
            "next_session_id": "20261117_205125_next",
            "next_title": "test-session (2)",
        }],
    })
    session.save_messages()

    async def recv_type(ws, msg_type: str) -> dict:
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
            if msg.get("type") == msg_type:
                return msg

    async def case():
        webui.webui_clients.clear()
        server = await ws_serve(webui.ws_handler, "127.0.0.1", 0, max_size=None)
        try:
            port = server.sockets[0].getsockname()[1]
            async with ws_connect(f"ws://127.0.0.1:{port}") as ws:
                await recv_type(ws, "init_state")

                # 1) load_session 附带 handoff_limit (231,200) 与 pricing_cliff (272,000)
                await ws.send(json.dumps({"type": "load_session", "session_id": session.id}))
                loaded = await recv_type(ws, "session_loaded")
                assert loaded["context_length"] == 1050000
                assert loaded["handoff_limit"] == 231200
                assert loaded["pricing_cliff"] == 272000

                # 2) 对停在 handoff 的会话发 continue_chat：安全拒绝并返回 error，不弹中断
                await ws.send(json.dumps({"type": "continue_chat", "session_id": session.id}))
                err = await recv_type(ws, "error")
                assert err["request_type"] == "continue_chat"
                assert "交接" in err["message"]
                assert Session.load(session.id).get_interrupt()["reason"] == "handoff"

                # 3) update_config 切到小窗口模型：同步下发新 handoff_limit (102,400) 与 pricing_cliff (None)
                cfg = {**session.meta, "model": "small/128k"}
                cfg.pop("id")
                await ws.send(json.dumps({
                    "type": "update_config",
                    "session_id": session.id,
                    "config": cfg,
                }))
                updated = await recv_type(ws, "config_updated")
                assert updated["context_length"] == 128000
                assert updated["handoff_limit"] == 102400
                assert updated["pricing_cliff"] is None

                # 4) 冷缓存模型加载后，异步补发的 context_length 同样带精确 handoff_limit 与 pricing_cliff
                class _CliffCatalogResp:
                    def raise_for_status(self):
                        pass

                    def json(self):
                        return {
                            "data": [{
                                "id": "cold/cliff-model",
                                "context_length": 1000000,
                                "pricing": {
                                    "prompt": "0.000001",
                                    "overrides": [{"min_prompt_tokens": 200000, "prompt": "0.000002"}],
                                },
                            }]
                        }

                monkeypatch.setattr(catalog.requests, "get", lambda *a, **k: _CliffCatalogResp())
                cold_session = make_session(model="cold/cliff-model")
                await ws.send(json.dumps({"type": "load_session", "session_id": cold_session.id}))
                cold_loaded = await recv_type(ws, "session_loaded")
                assert cold_loaded["context_length"] is None
                assert cold_loaded["handoff_limit"] == 256000
                assert cold_loaded["pricing_cliff"] is None

                pushed = await recv_type(ws, "context_length")
                assert pushed == {
                    "type": "context_length",
                    "session_id": cold_session.id,
                    "model": "cold/cliff-model",
                    "context_length": 1000000,
                    "handoff_limit": 170000,
                    "pricing_cliff": 200000,
                }
        finally:
            server.close()
            await server.wait_closed()
            webui.webui_clients.clear()

    asyncio.run(case())
