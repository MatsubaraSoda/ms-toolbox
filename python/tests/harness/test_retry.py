"""LLM 请求瞬态故障自动重试：分级、半截流清零、退避与停止。"""

import asyncio
import json

import pytest
import requests
from websockets.asyncio.client import connect as ws_connect

from ms_toolbox.harness import kernel, llm, retry, webui
from ms_toolbox.harness.session import Session

from test_protocol import _recv_until, _register_webui_listeners, _start_ws_server


class _Response:
    """requests 响应替身：lines 中的异常实例会在读到时抛出"""

    encoding = None

    def __init__(self, lines=(), status=200, body=None, headers=None):
        self.lines, self.status_code, self.body = lines, status, body
        self.ok = status < 400
        self.headers = headers or {}
        self.text = "<html>bad gateway</html>"

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def json(self):
        if self.body is None:
            raise ValueError("not json")
        return self.body

    def iter_lines(self, decode_unicode=True):
        for line in self.lines:
            if isinstance(line, Exception):
                raise line
            yield line


def _line(delta: dict, finish: str | None = None) -> str:
    return "data: " + json.dumps({"choices": [{"delta": delta, "finish_reason": finish}]})


def _ok(text: str = "完整回答") -> _Response:
    return _Response([_line({"content": text}, "stop"), "data: [DONE]"])


@pytest.fixture
def upstream(monkeypatch):
    """按顺序回放响应（或抛异常）的假 requests.post，并记录退避时长"""
    script, sent, delays = [], [], []

    def post(url, **kwargs):
        sent.append(kwargs["json"])
        item = script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(llm, "STREAM", True)
    monkeypatch.setattr(llm.requests, "post", post)
    monkeypatch.setattr(retry, "sleep", sleep)
    monkeypatch.setattr(retry, "RETRY_DELAYS", (2.0, 5.0, 10.0))

    class Upstream:
        pass

    fake = Upstream()
    fake.script, fake.sent, fake.delays = script, sent, delays
    return fake


def _run(make_session) -> tuple[Session, list]:
    events = []

    async def on_retry(_sid, state, _seq):
        events.append(state and state["attempt"])

    async def case():
        session = make_session(prompt="hi")
        kernel.add_listener(on_retry_change=on_retry)
        await kernel.run(session)
        assert kernel.get_retry(session.id) is None
        assert kernel.get_draft(session.id)[0] is None
        return Session.load(session.id)

    return asyncio.run(case()), events


@pytest.mark.parametrize("failure", [
    _Response([_line({"reasoning": "半截想"}), _line({"content": "半截"})]),
    _Response([_line({"content": "半截"}), requests.exceptions.ChunkedEncodingError("cut")]),
    _Response([_line({"content": "半截"}), ConnectionResetError(10054, "reset")]),
    _Response([_line({"content": "半截"}), 'data: {"choices": [']),
    _Response([_line({"content": "半截"}), 'data: {"error": {"code": 502, "message": "upstream"}}']),
    _Response([_line({"content": "半截"}), 'data: {"error": {"message": "Provider overloaded"}}']),
    _Response([_line({"content": "半截"}), _line({}, "error"), "data: [DONE]"]),
    requests.exceptions.ConnectionError("refused"),
    requests.exceptions.ReadTimeout("slow"),
    _Response(status=502),
    _Response(status=429, body={"error": {"code": 429, "message": "slow down"}}),
    _Response(status=503, body={"detail": "unavailable"}),
], ids=[
    "no-done", "chunked", "reset", "cut-frame", "stream-502", "stream-overloaded", "finish-error",
    "connect", "timeout", "http-502-html", "http-429", "http-503",
])
def test_transient_failure_is_retried_without_leftovers(upstream, make_session, failure):
    upstream.script.extend([failure, _ok()])
    session, events = _run(make_session)

    assert session.ui_messages[-1]["blocks"] == [{"type": "text", "content": "完整回答"}]
    assert [m["role"] for m in session.api_messages] == ["user", "assistant"]
    assert session.api_messages[-1]["content"] == "完整回答"
    assert upstream.sent[0] == upstream.sent[1]
    assert events == [1, None]
    assert len(upstream.delays) == 1


@pytest.mark.parametrize("failure", [
    *[_Response(status=code, body={"error": {"code": code, "message": f"拒绝 {code}"}})
      for code in (400, 401, 402, 403, 404)],
    # HTTP 状态码优先于报文内的 code
    _Response(status=400, body={"error": {"code": 502, "message": "拒绝"}}),
    _Response(['data: {"error": {"code": 401, "message": "拒绝"}}']),
    _Response(['data: {"error": {"message": "拒绝: invalid model"}}']),
    requests.exceptions.InvalidURL("拒绝"),
    requests.exceptions.SSLError("拒绝 CERTIFICATE_VERIFY_FAILED"),
])
def test_deterministic_failure_is_not_retried(upstream, make_session, failure):
    upstream.script.append(failure)
    session, events = _run(make_session)

    (block,) = session.ui_messages[-1]["blocks"]
    assert block["reason"] == "error" and "拒绝" in block["detail"]
    assert len(upstream.sent) == 1 and upstream.delays == [] and events == []


def test_exhausted_retries_end_in_error_interrupt(upstream, make_session):
    upstream.script.extend(_Response(status=502) for _ in range(4))
    session, events = _run(make_session)

    (block,) = session.ui_messages[-1]["blocks"]
    assert block["reason"] == "error" and "502" in block["detail"]
    assert len(upstream.sent) == 4
    assert events == [1, 2, 3, None]
    for delay, base in zip(upstream.delays, (2.0, 5.0, 10.0), strict=True):
        assert base <= delay <= base + retry.RETRY_JITTER


def test_retry_delay_honours_retry_after_and_rate_limit(upstream, make_session):
    def limited(headers):
        return _Response(status=429, body={"error": {"message": "x"}}, headers=headers)

    upstream.script.extend([limited({"Retry-After": "7"}), limited({"Retry-After": "600"}), limited({}), _ok()])
    _run(make_session)

    assert upstream.delays[:2] == [7.0, retry.MAX_RETRY_AFTER]
    assert upstream.delays[2] >= 10.0 * retry.RATE_LIMIT_FACTOR


def test_non_stream_http_error_is_classified(upstream, make_session, monkeypatch):
    monkeypatch.setattr(llm, "STREAM", False)
    upstream.script.extend([
        _Response(status=504),
        _Response(body={"choices": [{"message": {"role": "assistant", "content": "好"}}]}),
    ])
    session, events = _run(make_session)
    assert session.api_messages[-1]["content"] == "好" and events == [1, None]


def test_stop_during_backoff_and_reload_shows_retry_state(monkeypatch, fake_llm, make_session):
    """退避中刷新能拿到重试状态；点停止立即取消并写 stopped"""

    def boom(_req, _on_delta):
        raise ConnectionResetError(10054, "reset")

    monkeypatch.setattr(retry, "RETRY_DELAYS", (60.0, 60.0, 60.0))

    async def case():
        _register_webui_listeners()
        webui.webui_clients.clear()
        server, ws_url = await _start_ws_server()
        try:
            session = make_session(prompt="hi")
            async with ws_connect(ws_url) as ws:
                await asyncio.wait_for(ws.recv(), timeout=2.0)
                fake_llm.push(boom)
                task = kernel.start(session)
                event, _ = await _recv_until(ws, lambda m: m.get("type") == "retry_state")
                assert event["retry"] == {"attempt": 1, "max_attempts": 3}

                await ws.send(json.dumps({"type": "load_session", "session_id": session.id}))
                loaded, _ = await _recv_until(ws, lambda m: m.get("type") == "session_loaded")
                assert loaded["retry"] == event["retry"] and loaded["draft"] is None

                await ws.send(json.dumps({"type": "stop_chat", "session_id": session.id}))
                cleared, _ = await _recv_until(ws, lambda m: m.get("type") == "retry_state")
                assert cleared["retry"] is None
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=1.0)

            assert Session.load(session.id).get_interrupt()["reason"] == "stopped"
            assert kernel.get_retry(session.id) is None
            assert len(fake_llm.requests) == 1
        finally:
            server.close()
            await server.wait_closed()
            webui.webui_clients.clear()

    asyncio.run(case())
