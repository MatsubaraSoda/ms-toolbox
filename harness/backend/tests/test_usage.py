"""消息级用量汇总、provider 透传与模型上下文窗口下发"""
import asyncio
import json

import pytest
from websockets.asyncio.client import connect as ws_connect
from websockets.asyncio.server import serve as ws_serve

from ms_harness import catalog, kernel, llm, webui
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
    previous = accumulate_usage(None, {"usage": _usage(10, 1)}, fallback_provider="meta-provider")
    assert previous["provider"] == "meta-provider"
    assert "cost" not in previous and "cached_tokens" not in previous and "model" not in previous
    assert accumulate_usage(previous, {"model": "a"}) is previous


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

    usage = Session.load(session.id).ui_messages[-1]["usage"]
    assert usage["steps"] == 2
    assert usage["completion_tokens"] == 130
    assert usage["total_tokens"] == 2330
    assert usage["context_tokens"] == 1280
    assert usage["cost"] == pytest.approx(0.003)
    assert usage["provider"] == "Upstream"
    # 第一步（工具执行前）就已广播过增量用量
    assert any(item.get("steps") == 1 and item.get("provider") == "meta-provider" for item in seen)


def test_usage_of_completed_steps_survives_later_error(fake_llm, make_session):
    session = make_session(prompt="会出错", tools=["read"])
    fake_llm.push(
        _with_usage(fake_llm.tool_call_response("read", {"path": "nope"}), _usage(100, 10, 0.001)),
        {"error": {"code": 400, "message": "bad"}},
    )
    asyncio.run(kernel.run_agent_loop(session))

    last = Session.load(session.id).ui_messages[-1]
    assert last["blocks"][-1]["type"] == "interrupt"
    assert last["usage"]["steps"] == 1
    assert last["usage"]["context_tokens"] == 110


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
    session = make_session()
    catalog.MODEL_CONTEXT_LENGTHS["test-model"] = 200000
    catalog.MODEL_CONTEXT_LENGTHS["test-subagent"] = 64000

    async def case(ws):
        await ws.send(json.dumps({"type": "load_session", "session_id": session.id}))
        assert (await _recv_type(ws, "session_loaded"))["context_length"] == 200000

        config = {**session.meta, "model": "test-subagent"}
        config.pop("id")
        await ws.send(json.dumps({"type": "update_config", "session_id": session.id, "config": config}))
        assert (await _recv_type(ws, "config_updated"))["context_length"] == 64000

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
