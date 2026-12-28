"""LLM 请求瞬态故障自动重试：分级、半截流清零、退避与停止。"""

import asyncio
import json

import pytest
import requests
from websockets.asyncio.client import connect as ws_connect

from ms_harness import kernel, llm, retry, webui
from ms_harness.session import Session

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


# ---------- 响应验货、流式字段透传与空回复/畸形响应有界自愈 ----------


def _sse_choice(
    delta: dict | None = None,
    *,
    finish: str | None = None,
    native_finish: str | None = None,
    error=None,
    usage: dict | None = None,
) -> str:
    choice: dict = {"index": 0, "delta": delta or {}, "finish_reason": finish}
    if native_finish is not None:
        choice["native_finish_reason"] = native_finish
    if error is not None:
        choice["error"] = error
    payload: dict = {"id": "gen-stream-1", "model": "test-model", "choices": [choice]}
    if usage is not None:
        payload["usage"] = usage
    return "data: " + json.dumps(payload, ensure_ascii=False)


def test_stream_assembler_preserves_choice_error_native_finish_and_refusal():
    # 1) native_finish_reason + refusal 分片拼接
    asm = llm.StreamAssembler()
    asm.feed({
        "id": "gen-1",
        "model": "test-model",
        "choices": [{"index": 0, "delta": {"refusal": "无法回答"}, "finish_reason": None}],
    })
    asm.feed({
        "id": "gen-1",
        "model": "test-model",
        "choices": [{
            "index": 0,
            "delta": {"refusal": "该敏感请求。"},
            "finish_reason": "stop",
            "native_finish_reason": "SAFETY",
        }],
    })
    built = asm.build()
    choice = built["choices"][0]
    assert choice["message"]["refusal"] == "无法回答该敏感请求。"
    assert choice["finish_reason"] == "stop"
    assert choice["native_finish_reason"] == "SAFETY"
    assert "error" not in choice

    # 2) choice.error 保留并在流式中断检测中不被误报为无结束标志断流
    asm_err = llm.StreamAssembler()
    asm_err.feed({
        "id": "gen-2",
        "model": "test-model",
        "choices": [{
            "index": 0,
            "delta": {"content": "半截"},
            "error": {"code": 502, "message": "provider mid-stream boom"},
            "finish_reason": "error",
            "native_finish_reason": "MALFORMED_RESPONSE",
        }],
    })
    built_err = asm_err.build()
    err_choice = built_err["choices"][0]
    assert err_choice["error"] == {"code": 502, "message": "provider mid-stream boom"}
    assert err_choice["native_finish_reason"] == "MALFORMED_RESPONSE"


def test_stream_choice_error_is_classified_via_assembler(upstream, make_session):
    # 流式 choice.error(502) 自动重试成功
    upstream.script.extend([
        _Response([
            _sse_choice({"content": "半截"}),
            _sse_choice(error={"code": 502, "message": "mid-stream 502"}),
        ]),
        _ok("流式恢复成功"),
    ])
    session, events = _run(make_session)
    assert session.ui_messages[-1]["blocks"] == [{"type": "text", "content": "流式恢复成功"}]
    assert events == [1, None]

    # 流式 choice.error(400) 零重试直接报错
    upstream.script.append(
        _Response([
            _sse_choice(error={"code": 400, "message": "bad choice request"}),
        ])
    )
    session_bad, events_bad = _run(make_session)
    (block,) = session_bad.ui_messages[-1]["blocks"]
    assert block["reason"] == "error" and "bad choice request" in block["detail"]
    assert events_bad == []


@pytest.mark.parametrize(
    "bad_response",
    [
        # 复现 Session 62bb2883：长思考 + 仅 "\n" + finish_reason="stop"
        _Response([
            _sse_choice({"reasoning": "深度思考中…"}),
            _sse_choice({"content": "\n"}, finish="stop"),
            "data: [DONE]",
        ]),
        # OpenRouter 透传 Google MALFORMED_RESPONSE 并映射为 finish_reason="stop"
        _Response([
            _sse_choice({"reasoning": "思考完成"}),
            _sse_choice({"content": "\n"}, finish="stop", native_finish="MALFORMED_RESPONSE"),
            "data: [DONE]",
        ]),
        # finish_reason="tool_calls" 但实际工具列表为空且无正文
        _Response([
            _sse_choice({}, finish="tool_calls"),
            "data: [DONE]",
        ]),
        # 仅 [DONE] 且 finish_reason=None 无有效输出
        _Response([
            _sse_choice({"content": "   \t  "}, finish=None),
            "data: [DONE]",
        ]),
    ],
    ids=["newline-stop", "malformed-response", "empty-tool-calls", "whitespace-no-finish"],
)
def test_empty_or_malformed_turn_auto_retries_cleanly_without_polluting_history(
    upstream, make_session, bad_response
):
    retry_states = []

    async def on_retry(_sid, state, _seq):
        retry_states.append(dict(state) if state else None)

    async def case():
        session = make_session(prompt="分析架构")
        kernel.add_listener(on_retry_change=on_retry)
        upstream.script.extend([bad_response, _ok("恢复后的完整正文")])
        await kernel.run(session)
        assert kernel.get_retry(session.id) is None
        assert kernel.get_draft(session.id)[0] is None
        return Session.load(session.id)

    saved = asyncio.run(case())
    assert saved.get_interrupt() is None
    assert saved.ui_messages[-1]["blocks"] == [{"type": "text", "content": "恢复后的完整正文"}]
    # 绝不向 api_messages 写入脏空回合
    assert [m["role"] for m in saved.api_messages] == ["user", "assistant"]
    assert saved.api_messages[-1]["content"] == "恢复后的完整正文"
    assert len(upstream.sent) == 2
    assert upstream.sent[0] == upstream.sent[1]
    assert retry_states == [{"attempt": 1, "max_attempts": retry.MAX_MALFORMED_RETRIES}, None]


def test_malformed_function_call_with_partial_tool_calls_is_retried_not_executed(
    upstream, make_session, tmp_path
):
    """即使带了半截（甚至合法 JSON 的）tool_calls，命中原生畸形结束码也绝不执行而直接重来。"""
    bad_tool_stream = _Response([
        _sse_choice({
            "tool_calls": [{
                "index": 0,
                "id": "call_bad",
                "type": "function",
                "function": {
                    "name": "write",
                    "arguments": '{"path": "should_not_exist.txt", "content": "dirty"}',
                },
            }],
        }),
        _sse_choice({}, finish="stop", native_finish="MALFORMED_FUNCTION_CALL"),
        "data: [DONE]",
    ])
    upstream.script.extend([bad_tool_stream, _ok("重新生成安全回答")])

    async def case():
        session = make_session(prompt="写文件", tools=["write"])
        await kernel.run(session)
        return Session.load(session.id)

    saved = asyncio.run(case())
    assert not (tmp_path / "workspace" / "should_not_exist.txt").exists()
    assert saved.get_interrupt() is None
    assert saved.ui_messages[-1]["blocks"] == [{"type": "text", "content": "重新生成安全回答"}]
    assert [m["role"] for m in saved.api_messages] == ["user", "assistant"]
    assert len(upstream.sent) == 2


def test_low_cost_empty_responses_retry_up_to_two_times(upstream, make_session):
    def cheap_empty():
        return _Response([
            _sse_choice(
                {"content": "\n"},
                finish="stop",
                native_finish="MALFORMED_RESPONSE",
                usage={"prompt_tokens": 1000, "completion_tokens": 12, "total_tokens": 1012, "cost": 0.005},
            ),
            "data: [DONE]",
        ])

    # 连续 2 次低成本空回复 + 第 3 次成功 -> 最多重试 2 次成功自愈
    # （每次尝试收到流式 "\n" 增量时会短暂撤掉重试提示，验货失败后清草稿再进入下一次重试）
    upstream.script.extend([cheap_empty(), cheap_empty(), _ok("第三次终于成功")])
    saved, events = _run(make_session)
    assert saved.get_interrupt() is None
    assert saved.ui_messages[-1]["blocks"] == [{"type": "text", "content": "第三次终于成功"}]
    assert events == [1, None, 2, None]
    assert len(upstream.sent) == 3

    # 连续 3 次低成本空回复 -> 耗尽 2 次重试后写入 error 中断，且不污染 api_messages
    upstream.sent.clear()
    upstream.script.extend([cheap_empty(), cheap_empty(), cheap_empty()])
    saved_fail, events_fail = _run(make_session)
    (block,) = saved_fail.ui_messages[-1]["blocks"]
    assert block["type"] == "interrupt" and block["reason"] == "error"
    assert "MALFORMED_RESPONSE" in block["detail"]
    assert [m["role"] for m in saved_fail.api_messages] == ["user"]
    assert events_fail == [1, None, 2, None]
    assert len(upstream.sent) == 3
    assert saved_fail.total_cost == pytest.approx(0.015)


@pytest.mark.parametrize(
    ("usage_1", "usage_2", "expected_cost"),
    [
        # 累计失败成本 >= $0.20 熔断（复现 Session 62bb2883 成本量级）
        (
            {"prompt_tokens": 63301, "completion_tokens": 500, "total_tokens": 63801, "cost": 0.111},
            {"prompt_tokens": 63301, "completion_tokens": 500, "total_tokens": 63801, "cost": 0.095},
            0.206,
        ),
        # 单次失败 completion_tokens > 1024 熔断（即使未上报 cost 字段）
        (
            {"prompt_tokens": 63301, "completion_tokens": 8698, "total_tokens": 71999},
            {"prompt_tokens": 63301, "completion_tokens": 8698, "total_tokens": 71999},
            0.0,
        ),
    ],
    ids=["cost-cap-breaker", "long-thinking-tokens-breaker"],
)
def test_long_thinking_empty_response_triggers_circuit_breaker_after_one_retry(
    upstream, make_session, usage_1, usage_2, expected_cost
):
    """长思考/高成本空回复保证至少自动重试 1 次；重试后仍空则熔断，不再发起第 2 次重试。"""
    def empty_turn(usage: dict):
        return _Response([
            _sse_choice({"reasoning": "长思考…"}),
            _sse_choice({"content": "\n"}, finish="stop", native_finish="MALFORMED_RESPONSE", usage=usage),
            "data: [DONE]",
        ])

    # 故意多放一个 _ok() 在队列里，验证熔断后绝不会发出第 3 次请求
    upstream.script.extend([empty_turn(usage_1), empty_turn(usage_2), _ok("不应被请求")])
    saved, events = _run(make_session)

    (block,) = saved.ui_messages[-1]["blocks"]
    assert block["type"] == "interrupt" and block["reason"] == "error"
    assert "finish_reason='stop'" in block["detail"]
    assert "native_finish_reason='MALFORMED_RESPONSE'" in block["detail"]
    assert "熔断" in block["detail"]
    # 保证只发了 2 次（首试 + 1 次重试），且未污染 api_messages
    assert len(upstream.sent) == 2
    assert events == [1, None]
    assert [m["role"] for m in saved.api_messages] == ["user"]
    assert saved.total_cost == pytest.approx(expected_cost)
    # 留下的 _ok() 未被消费
    assert len(upstream.script) == 1


@pytest.mark.parametrize(
    ("resp", "expected_substr"),
    [
        (
            _Response([_sse_choice({}, finish="content_filter"), "data: [DONE]"]),
            "content_filter",
        ),
        (
            _Response([_sse_choice({"content": "被截断"}, finish="stop", native_finish="SAFETY"), "data: [DONE]"]),
            "SAFETY",
        ),
        (
            _Response([_sse_choice({}, finish="stop", native_finish="PROHIBITED_CONTENT"), "data: [DONE]"]),
            "PROHIBITED_CONTENT",
        ),
        (
            _Response([_sse_choice({"refusal": "抱歉，该内容超出安全边界"}, finish="stop"), "data: [DONE]"]),
            "抱歉，该内容超出安全边界",
        ),
        (
            _Response([
                _sse_choice({"reasoning": "思考用光了全部额度"}),
                _sse_choice({"content": "\n"}, finish="length"),
                "data: [DONE]",
            ]),
            "Token 上限",
        ),
        (
            _Response([_sse_choice({}, finish="stop", native_finish="MAX_TOKENS"), "data: [DONE]"]),
            "MAX_TOKENS",
        ),
    ],
    ids=["content_filter", "safety", "prohibited", "refusal", "empty-length", "empty-max-tokens"],
)
def test_non_retryable_finish_reasons_and_refusal_fail_immediately(
    upstream, make_session, resp, expected_substr
):
    upstream.script.extend([resp, _ok("不应被请求")])
    saved, events = _run(make_session)

    (block,) = saved.ui_messages[-1]["blocks"]
    assert block["type"] == "interrupt" and block["reason"] == "error"
    assert expected_substr in block["detail"]
    assert len(upstream.sent) == 1
    assert upstream.delays == []
    assert events == []
    assert [m["role"] for m in saved.api_messages] == ["user"]


def test_tool_calls_with_whitespace_content_passes_without_blank_ui_text_block(
    fake_llm, make_session, tmp_path
):
    """合法 tool_calls 伴随 content='\\n' 正常放行执行工具，且不向 UI 塞空白 text 块。"""
    (tmp_path / "workspace" / "hello.txt").write_text("hi-file", encoding="utf-8")
    fake_llm.push_tool_call("read", {"path": "hello.txt"}, call_id="c_ws", content="\n  \n")
    fake_llm.push_text("已读取完成。")

    session = make_session(prompt="读取文件", tools=["read"])
    asyncio.run(kernel.run(session))

    saved = Session.load(session.id)
    assert saved.get_interrupt() is None
    blocks = saved.ui_messages[-1]["blocks"]
    # 仅有 tool 块与最终非空 text 块，绝无空白 text 块
    assert [b["type"] for b in blocks] == ["tool", "text"]
    assert blocks[0]["status"] == "completed"
    assert blocks[1]["content"] == "已读取完成。"


def test_subagent_extract_last_text_ignores_whitespace_only_blocks(make_session):
    from ms_harness.tools.subagent import _extract_last_text, describe_result

    session = make_session(prompt="子任务")
    session.ui_messages[-1]["blocks"].append({"type": "text", "content": "\n  \t "})
    assert _extract_last_text(session) == ""
    status, body = describe_result(session)
    assert status == "completed" and "未输出正文内容" in body

    # 若前面存在有效正文、末尾误留纯空白块，应提取有效正文而非空白
    session.ui_messages[-1]["blocks"].insert(0, {"type": "text", "content": "真实有效结论"})
    assert _extract_last_text(session) == "真实有效结论"
