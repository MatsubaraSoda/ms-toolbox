"""消息级用量汇总、provider 透传与模型上下文窗口下发"""
import asyncio
import json

import pytest
from websockets.asyncio.client import connect as ws_connect
from websockets.asyncio.server import serve as ws_serve

from ms_harness import catalog, kernel, llm, retry, webui
from ms_harness.session import Session
from ms_harness.usage import accumulate_usage


def _usage(prompt, completion, cost=None, cached=None, reasoning=None) -> dict:
    usage = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}
    if cost is not None:
        usage["cost"] = cost
    if cached is not None:
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
    if reasoning is not None:
        usage["completion_tokens_details"] = {"reasoning_tokens": reasoning}
    return usage


def _with_usage(response: dict, usage: dict, provider: str | None = None) -> dict:
    response["usage"] = usage
    if provider:
        response["provider"] = provider
    return response


# ---- StreamAssembler ----


def test_stream_assembler_keeps_provider():
    assembler = llm.StreamAssembler()
    assembler.feed({"id": "x", "model": "m", "provider": "Anthropic",
                    "choices": [{"delta": {"content": "hi"}}]})
    # 末帧可能只带 usage，不带 provider
    assembler.feed({"id": "x", "model": "m", "choices": [], "usage": _usage(1, 2)})
    result = assembler.build()
    assert result["provider"] == "Anthropic"
    assert result["usage"]["total_tokens"] == 3


def test_stream_assembler_without_provider_omits_field():
    assembler = llm.StreamAssembler()
    assembler.feed({"id": "x", "model": "m", "choices": [{"delta": {"content": "hi"}}]})
    assert "provider" not in assembler.build()


# ---- 汇总口径 ----


def test_accumulate_sums_cost_and_output_but_context_uses_last_step():
    first = accumulate_usage(None, {"model": "a", "provider": "P1",
                                    "usage": _usage(1000, 100, 0.001, 500, 40)})
    second = accumulate_usage(first, {"model": "b", "usage": _usage(1500, 200, 0.002, 900, 10)})
    assert second == {
        "steps": 2,
        "model": "b",
        "provider": "P1",
        "prompt_tokens": 1500,
        "completion_tokens": 300,
        "total_tokens": 2800,
        "context_tokens": 1700,
        "cost": pytest.approx(0.003),
        "cached_tokens": 900,
        "reasoning_tokens": 50,
    }


def test_accumulate_without_usage_or_cost():
    assert accumulate_usage(None, {"model": "a"}) is None
    previous = accumulate_usage(None, {"usage": _usage(10, 1)}, configured_provider="meta-provider")
    assert previous["provider"] == "meta-provider"
    assert "cost" not in previous and "cached_tokens" not in previous and "model" not in previous
    assert accumulate_usage(previous, {"model": "a"}) is previous


def test_accumulate_prefers_configured_provider_and_resolved_slug():
    locked = accumulate_usage(
        None,
        {"model": "google/gemini-4-carbon", "provider": "Google AI Studio", "usage": _usage(100, 20, 0.001)},
        configured_provider="google-ai-studio/flex",
        resolved_provider="google-ai-studio",
    )
    assert locked["provider"] == "google-ai-studio/flex"

    auto = accumulate_usage(
        None,
        {"model": "moonshotai/kimi-k2", "provider": "Moonshot AI", "usage": _usage(100, 20, 0.001)},
        configured_provider="",
        resolved_provider="moonshotai",
    )
    assert auto["provider"] == "moonshotai"


# ---- 内核 ----


def test_multi_step_turn_persists_usage_and_broadcasts(fake_llm, make_session, tmp_path):
    session = make_session(prompt="读一下", tools=["read"])
    (tmp_path / "workspace" / "a.txt").write_text("hello", encoding="utf-8")
    session.meta["provider"] = "meta-provider"
    fake_llm.push(
        _with_usage(fake_llm.tool_call_response("read", {"path": "a.txt"}), _usage(1000, 50, 0.001)),
        _with_usage(fake_llm.text_response("完成"), _usage(1200, 80, 0.002), "Upstream"),
    )
    seen = []

    async def on_update():
        seen.append(dict(session.ui_messages[-1].get("usage") or {}))

    asyncio.run(kernel.run_agent_loop(session, on_update=on_update))

    reloaded = Session.load(session.id)
    usage = reloaded.ui_messages[-1]["usage"]
    assert usage["steps"] == 2
    assert usage["completion_tokens"] == 130
    assert usage["total_tokens"] == 2330
    assert usage["context_tokens"] == 1280
    assert usage["cost"] == pytest.approx(0.003)
    # 显式配置了 provider（allow_fallbacks: false）时不被响应体品牌名覆盖
    assert usage["provider"] == "meta-provider"
    # 单会话持久 total_cost 仅累加一次且写入 meta.json
    assert reloaded.total_cost == pytest.approx(0.003)
    meta_on_disk = json.loads((reloaded.session_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta_on_disk["total_cost"] == pytest.approx(0.003)
    # 第一步（工具执行前）就已广播过增量用量
    assert any(item.get("steps") == 1 and item.get("provider") == "meta-provider" for item in seen)


def test_auto_routed_provider_resolves_slug_via_catalog(fake_llm, make_session, monkeypatch):
    calls = []

    class _ProvidersResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [
                {"name": "Moonshot AI", "slug": "moonshotai"},
                {"name": "Google AI Studio", "slug": "google-ai-studio"},
            ]}

    monkeypatch.setattr(catalog, "_uses_model_catalog", lambda: True)
    monkeypatch.setattr(catalog.requests, "get", lambda *a, **k: calls.append(a[0]) or _ProvidersResponse())

    session = make_session(prompt="你好")
    fake_llm.push(_with_usage(fake_llm.text_response("ok"), _usage(10, 5, 0.0005), "Moonshot AI"))
    asyncio.run(kernel.run_agent_loop(session))
    assert Session.load(session.id).ui_messages[-1]["usage"]["provider"] == "moonshotai"

    # 第二次命中进程级缓存，不再发 HTTP
    session2 = make_session(prompt="再来一次")
    fake_llm.push(_with_usage(fake_llm.text_response("ok"), _usage(10, 5, 0.0005), "Moonshot AI"))
    asyncio.run(kernel.run_agent_loop(session2))
    assert Session.load(session2.id).ui_messages[-1]["usage"]["provider"] == "moonshotai"
    assert calls == [catalog.OPENROUTER_PROVIDERS_URL]


def test_provider_slug_resolution_failure_falls_back_silently(monkeypatch):
    def offline(*args, **kwargs):
        raise catalog.requests.ConnectionError("offline")

    monkeypatch.setattr(catalog, "_uses_model_catalog", lambda: True)
    monkeypatch.setattr(catalog.requests, "get", offline)
    assert catalog.resolve_provider_slug("Moonshot AI") == "Moonshot AI"
    # 失败后也缓存状态，避免后续请求反复阻塞
    assert catalog.resolve_provider_slug("Moonshot AI") == "Moonshot AI"


def test_usage_of_completed_steps_survives_later_error(fake_llm, make_session):
    session = make_session(prompt="会出错", tools=["read"])
    fake_llm.push(
        _with_usage(fake_llm.tool_call_response("read", {"path": "nope"}), _usage(100, 10, 0.001)),
        {"error": {"code": 400, "message": "bad"}, "usage": _usage(120, 0, 0.0004)},
    )
    asyncio.run(kernel.run_agent_loop(session))

    reloaded = Session.load(session.id)
    last = reloaded.ui_messages[-1]
    assert last["blocks"][-1]["type"] == "interrupt"
    assert last["usage"]["steps"] == 1
    assert last["usage"]["context_tokens"] == 110
    # 报错响应中携带的 usage.cost 同样记入持久化 total_cost
    assert reloaded.total_cost == pytest.approx(0.0014)


def test_bad_tool_json_and_choice_error_still_record_cost(fake_llm, make_session):
    # 1) 工具参数 JSON 解析失败（确定性错误中止前）已记账
    session = make_session(prompt="解析失败", tools=["read"])
    bad_json_resp = _with_usage(
        fake_llm.tool_call_response("read", "{bad-json"),
        _usage(100, 20, 0.0015),
    )
    fake_llm.push(bad_json_resp)
    asyncio.run(kernel.run_agent_loop(session))
    assert Session.load(session.id).total_cost == pytest.approx(0.0015)

    # 2) choice finish_reason=error（瞬态错误重试）+ 随后成功步：两者均累加且不重复记账
    session2 = make_session(prompt="中途错误重试", tools=["read"])
    choice_error_resp = {
        "id": "gen-choice-err",
        "model": "test-model",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": None}, "finish_reason": "error"}],
        "usage": _usage(100, 5, 0.0007),
    }
    good_resp = _with_usage(fake_llm.text_response("ok"), _usage(100, 10, 0.002))
    fake_llm.push(choice_error_resp, good_resp)

    asyncio.run(kernel.run_agent_loop(session2))
    assert Session.load(session2.id).total_cost == pytest.approx(0.0027)


def test_rewind_keeps_total_cost_and_copy_resets_total_cost(fake_llm, make_session):
    session = make_session(prompt="第一轮")
    fake_llm.push(_with_usage(fake_llm.text_response("答一"), _usage(100, 10, 0.001)))
    asyncio.run(kernel.run_agent_loop(session))

    session = Session.load(session.id)
    session.add_user_message("第二轮")
    fake_llm.push(_with_usage(fake_llm.text_response("答二"), _usage(200, 20, 0.0025)))
    asyncio.run(kernel.run_agent_loop(session))

    reloaded = Session.load(session.id)
    assert reloaded.total_cost == pytest.approx(0.0035)

    # update_config 误传旧 total_cost 不得覆盖真实总账
    reloaded.update_config({**reloaded.meta, "total_cost": 0.0})
    assert Session.load(reloaded.id).total_cost == pytest.approx(0.0035)

    # copy 复制出的新会话 total_cost 必须重置为 0.0，绝不继承原账单
    copied_id = Session.copy(reloaded.id)
    copied = Session.load(copied_id)
    assert copied.total_cost == 0.0
    assert copied.meta["total_cost"] == 0.0
    assert any(m.get("usage", {}).get("cost") for m in copied.ui_messages if m["role"] == "assistant")

    # rewind 仅截断消息轨，绝不减少或重置 total_cost
    reloaded.rewind(2)
    after_rewind = Session.load(reloaded.id)
    assert len(after_rewind.ui_messages) == 2
    assert after_rewind.total_cost == pytest.approx(0.0035)


def test_legacy_session_without_total_cost_backfills_from_ui_messages(make_session):
    session = make_session(prompt="旧会话")
    session.ui_messages.append({
        "role": "assistant",
        "blocks": [{"type": "text", "content": "旧回复"}],
        "usage": _usage(100, 20, 0.0042),
    })
    session.ui_messages.append({"role": "user", "content": "追问", "rewind_to": 2})
    session.ui_messages.append({
        "role": "assistant",
        "blocks": [{"type": "text", "content": "再回复"}],
        "usage": _usage(150, 30, 0.0018),
    })
    session.save_messages()

    meta_path = session.session_dir / "meta.json"
    raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    raw_meta.pop("total_cost", None)
    meta_path.write_text(json.dumps(raw_meta, ensure_ascii=False), encoding="utf-8")

    legacy = Session.load(session.id)
    assert legacy.total_cost == pytest.approx(0.0060)

    # 一旦 meta.json 显式存在 total_cost（如 0.0 或 0.123），严格以 meta.json 为准
    raw_meta["total_cost"] = 0.0123
    meta_path.write_text(json.dumps(raw_meta, ensure_ascii=False), encoding="utf-8")
    explicit = Session.load(session.id)
    assert explicit.total_cost == pytest.approx(0.0123)


def test_generation_cost_backfill_on_cancel_and_disconnect(make_session, monkeypatch):
    monkeypatch.setattr(
        llm,
        "get_harness_config",
        lambda: {"url": "https://openrouter.ai/api/v1/chat/completions"},
    )
    monkeypatch.setattr(llm, "get_openrouter_api_key", lambda: "sk-test")
    get_calls = []

    class _GenResponse:
        ok = True

        def json(self):
            return {"data": {"id": "gen-abc123", "total_cost": 0.0077}}

    def fake_get(url, params=None, headers=None, timeout=None):
        get_calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        return _GenResponse()

    monkeypatch.setattr(llm.requests, "get", fake_get)

    # 1) 用户点 Stop（CancelledError）：已捕获 gen-... ID 且无 usage.cost -> 回填
    session = make_session(prompt="中途停止")

    async def cancel_fetch(request_body, on_delta=None):
        tracker = llm._current_generation.get()
        assert tracker is not None
        tracker["id"] = "gen-abc123"
        raise asyncio.CancelledError()

    monkeypatch.setattr(llm, "fetch_llm", cancel_fetch)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(kernel.run_agent_loop(session))

    assert Session.load(session.id).total_cost == pytest.approx(0.0077)
    assert get_calls == [{
        "url": "https://openrouter.ai/api/v1/generation",
        "params": {"id": "gen-abc123"},
        "headers": {"Authorization": "Bearer sk-test"},
        "timeout": 4,
    }]

    # 2) 流式半途断流（ConnectionError）且未拿到 usage.cost -> 回填
    session2 = make_session(prompt="断流")

    async def drop_fetch(request_body, on_delta=None):
        tracker = llm._current_generation.get()
        assert tracker is not None
        tracker["id"] = "gen-drop1"
        raise ConnectionError("stream dropped")

    monkeypatch.setattr(llm, "fetch_llm", drop_fetch)
    monkeypatch.setattr(retry, "MAX_RETRIES", 0)
    asyncio.run(kernel.run_agent_loop(session2))
    assert Session.load(session2.id).total_cost == pytest.approx(0.0077)

    # 3) 网络异常或非 openrouter.ai URL 静默返回 None，不抛出
    monkeypatch.setattr(
        llm.requests, "get", lambda *a, **k: (_ for _ in ()).throw(llm.requests.ConnectionError("net err"))
    )
    assert asyncio.run(llm.fetch_generation_cost("gen-fail")) is None

    monkeypatch.setattr(
        llm,
        "get_harness_config",
        lambda: {"url": "http://127.0.0.1:9999/v1/chat/completions"},
    )
    assert asyncio.run(llm.fetch_generation_cost("gen-local")) is None


# ---- 上下文窗口 ----


class _CatalogResponse:
    def raise_for_status(self):
        pass

    def json(self):
        return {"data": [
            {"id": "routed", "context_length": 1048576, "top_provider": {"context_length": 500000}},
            {"id": "alias", "context_length": 2000000, "top_provider": {"context_length": None}},
            {"id": "no-top", "context_length": 8000},
            {"id": "unknown-window", "context_length": 0, "top_provider": None},
        ]}


def test_context_length_priority_and_cache(monkeypatch):
    calls = []
    monkeypatch.setattr(catalog.requests, "get", lambda *a, **k: calls.append(1) or _CatalogResponse())
    assert catalog.peek_context_length("routed") is None
    assert catalog.context_length_pending("routed")

    assert catalog.load_context_length("routed") == 500000
    assert catalog.load_context_length("alias") == 2000000
    assert catalog.load_context_length("no-top") == 8000
    assert catalog.load_context_length("unknown-window") is None
    assert not catalog.context_length_pending("unknown-window")
    assert len(calls) == 1


def test_context_length_offline_or_foreign_url_is_none(monkeypatch):
    def offline(*args, **kwargs):
        raise catalog.requests.ConnectionError("offline")

    monkeypatch.setattr(catalog.requests, "get", offline)
    assert catalog.load_context_length("some/model") is None

    catalog.MODEL_CONTEXT_LENGTHS["m"] = 100
    monkeypatch.setattr(catalog, "get_harness_config", lambda: {"url": "http://127.0.0.1:1/v1"})
    assert catalog.peek_context_length("m") is None
    assert catalog.load_context_length("some/model") is None
    assert not catalog.context_length_pending("some/model")


async def _recv_type(ws, msg_type: str) -> dict:
    while True:
        message = json.loads(await asyncio.wait_for(ws.recv(), timeout=3))
        if message["type"] == msg_type:
            return message


def _with_ws(case):
    async def run():
        webui.webui_clients.clear()
        server = await ws_serve(webui.ws_handler, "127.0.0.1", 0, max_size=None)
        try:
            port = server.sockets[0].getsockname()[1]
            async with ws_connect(f"ws://127.0.0.1:{port}") as ws:
                await case(ws)
        finally:
            server.close()
            await server.wait_closed()
            webui.webui_clients.clear()

    asyncio.run(run())


def test_ws_snapshots_carry_context_length(make_session, tmp_path):
    session = make_session(prompt="一轮")
    session.add_cost(0.0123)
    catalog.MODEL_CONTEXT_LENGTHS["test-model"] = 200000
    catalog.MODEL_CONTEXT_LENGTHS["test-subagent"] = 64000

    async def case(ws):
        await ws.send(json.dumps({"type": "load_session", "session_id": session.id}))
        loaded = await _recv_type(ws, "session_loaded")
        assert loaded["context_length"] == 200000
        assert loaded["total_cost"] == pytest.approx(0.0123)

        config = {**session.meta, "model": "test-subagent"}
        config.pop("id")
        await ws.send(json.dumps({"type": "update_config", "session_id": session.id, "config": config}))
        updated = await _recv_type(ws, "config_updated")
        assert updated["context_length"] == 64000
        assert updated["total_cost"] == pytest.approx(0.0123)

        await ws.send(json.dumps({"type": "rewind_session", "session_id": session.id, "ui_index": 0}))
        rewound = await _recv_type(ws, "session_rewound")
        assert rewound["total_cost"] == pytest.approx(0.0123)

    _with_ws(case)


def test_ws_cold_cache_pushes_context_length_later(make_session, monkeypatch):
    session = make_session(model="routed")
    monkeypatch.setattr(catalog.requests, "get", lambda *a, **k: _CatalogResponse())

    async def case(ws):
        await ws.send(json.dumps({"type": "load_session", "session_id": session.id}))
        assert (await _recv_type(ws, "session_loaded"))["context_length"] is None
        pushed = await _recv_type(ws, "context_length")
        assert pushed == {
            "type": "context_length", "session_id": session.id,
            "model": "routed", "context_length": 500000,
            "handoff_limit": 256000, "pricing_cliff": None,
        }

    _with_ws(case)
