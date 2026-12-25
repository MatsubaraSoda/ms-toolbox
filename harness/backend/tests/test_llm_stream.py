"""流式 SSE 传输层的可靠性与资源回收单元测试。

覆盖：
1. 纯心跳注释（`: OPENROUTER PROCESSING`）无法无限续命骗过有效数据超时，且抛出的 TimeoutError 可自动重试；
2. 取消（Stop）或超时退出时立即物理关闭底层响应与 TCP 套接字，且后台线程不刷屏报错；
3. `iter_sse_chunks` 在处理空行和 `:` 心跳前优先检查 `stop_event`；
4. 响应头返回前即已取消的竞态窗口仍能立即关闭迟到的 `response`。
"""

import asyncio
import socket
import threading
import time

import pytest

from ms_harness import llm, retry


def test_iter_sse_chunks_checks_stop_event_before_heartbeat_continue():
    stop_event = threading.Event()
    consumed = 0

    def endless_heartbeats():
        nonlocal consumed
        for i in range(100):
            consumed += 1
            if i == 2:
                stop_event.set()
            yield ": OPENROUTER PROCESSING"

    chunks = list(llm.iter_sse_chunks(endless_heartbeats(), {}, stop_event))
    assert chunks == []
    # 在第 3 次（i=2）置位 stop_event 后，该行开头检查前已产出，下一拍前立即退出；绝不会跑完 100 行
    assert consumed <= 4


def test_heartbeat_only_stream_times_out_and_closes_response(monkeypatch):
    monkeypatch.setattr(llm, "LLM_TIMEOUT", (5, 0.15))

    close_called = threading.Event()
    reader_exited = threading.Event()
    heartbeats_sent = 0

    class HeartbeatResponse:
        ok = True
        encoding = "utf-8"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

        def close(self):
            close_called.set()

        def iter_lines(self, decode_unicode=True):
            nonlocal heartbeats_sent
            try:
                while not close_called.is_set():
                    heartbeats_sent += 1
                    yield ": OPENROUTER PROCESSING"
                    yield ""
                    close_called.wait(0.02)
            finally:
                reader_exited.set()

    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: HeartbeatResponse())

    t0 = time.monotonic()
    with pytest.raises(TimeoutError) as exc_info:
        asyncio.run(llm._fetch_stream("http://fake.local/v1", {}, {}))
    elapsed = time.monotonic() - t0

    err = exc_info.value
    assert retry.is_transient(err) is True
    assert "超时" in str(err)
    assert 0.10 <= elapsed < 1.0
    assert heartbeats_sent >= 2
    assert close_called.is_set()
    assert reader_exited.wait(timeout=1.0)


def test_cancel_blocking_stream_closes_response_immediately(monkeypatch):
    entered_iter = threading.Event()
    close_called = threading.Event()
    reader_exited = threading.Event()

    class BlockingResponse:
        ok = True
        encoding = "utf-8"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

        def close(self):
            close_called.set()

        def iter_lines(self, decode_unicode=True):
            entered_iter.set()
            try:
                # 模拟阻塞在底层 socket.recv() 上，直到 close() 唤醒
                close_called.wait(timeout=5.0)
                if close_called.is_set():
                    raise OSError("socket closed")
                yield "data: [DONE]"
            finally:
                reader_exited.set()

    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: BlockingResponse())

    async def case():
        task = asyncio.create_task(llm._fetch_stream("http://fake.local/v1", {}, {}))
        while not entered_iter.is_set():
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1.0)
        assert close_called.is_set()

    asyncio.run(case())
    assert reader_exited.wait(timeout=1.0)


def test_cancel_before_response_headers_closes_late_response(monkeypatch):
    entered_post = threading.Event()
    release_post = threading.Event()
    close_called = threading.Event()
    iter_called = False

    class LateResponse:
        ok = True
        encoding = "utf-8"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

        def close(self):
            close_called.set()

        def iter_lines(self, decode_unicode=True):
            nonlocal iter_called
            iter_called = True
            yield "data: [DONE]"

    def slow_post(*args, **kwargs):
        entered_post.set()
        release_post.wait(timeout=5.0)
        return LateResponse()

    monkeypatch.setattr(llm.requests, "post", slow_post)

    async def case():
        task = asyncio.create_task(llm._fetch_stream("http://fake.local/v1", {}, {}))
        while not entered_post.is_set():
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1.0)
        release_post.set()

    asyncio.run(case())
    assert close_called.wait(timeout=1.0)
    assert iter_called is False


def test_real_tcp_stream_timeout_and_cancel_immediately_close_peer_socket(monkeypatch):
    """验证真实本地 TCP 套接字上，心跳超时与主动取消均会立刻向对端发送 FIN 释放连接。"""

    def start_heartbeat_server(send_interval: float = 0.03):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        header_sent = threading.Event()
        peer_closed = threading.Event()
        stop_srv = threading.Event()

        def serve():
            try:
                srv.settimeout(3.0)
                conn, _ = srv.accept()
                conn.settimeout(0.05)
                try:
                    conn.recv(4096)
                except socket.timeout:
                    pass
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: text/event-stream\r\n"
                    b"Transfer-Encoding: chunked\r\n\r\n"
                )
                body = b": OPENROUTER PROCESSING\n\n"
                chunk = f"{len(body):x}\r\n".encode() + body + b"\r\n"
                conn.sendall(chunk)
                header_sent.set()

                # 持续发心跳并探测对端是否已断开（recv 返回 b"" 或抛连接重置）
                while not stop_srv.is_set():
                    try:
                        data = conn.recv(64)
                        if data == b"":
                            peer_closed.set()
                            break
                    except socket.timeout:
                        pass
                    except OSError:
                        peer_closed.set()
                        break
                    try:
                        conn.sendall(chunk)
                    except OSError:
                        peer_closed.set()
                        break
                    stop_srv.wait(send_interval)
                conn.close()
            finally:
                srv.close()

        threading.Thread(target=serve, daemon=True).start()
        return port, header_sent, peer_closed, stop_srv

    # 1) 真实套接字纯心跳超时：应准时抛 TimeoutError 且对端立即感知断连
    monkeypatch.setattr(llm, "LLM_TIMEOUT", (5, 0.18))
    port1, _hdr1, peer_closed1, stop1 = start_heartbeat_server()
    try:
        with pytest.raises(TimeoutError) as exc_info:
            asyncio.run(llm._fetch_stream(f"http://127.0.0.1:{port1}/stream", {}, {}))
        assert retry.is_transient(exc_info.value) is True
        assert peer_closed1.wait(timeout=1.0)
    finally:
        stop1.set()

    # 2) 真实套接字长超时下中途 cancel()：服务端不发新字节仅阻塞在 recv，客户端取消后对端立即感知 FIN
    monkeypatch.setattr(llm, "LLM_TIMEOUT", (5, 30))
    port2, hdr2, peer_closed2, stop2 = start_heartbeat_server(send_interval=0.05)
    try:
        async def cancel_case():
            task = asyncio.create_task(
                llm._fetch_stream(f"http://127.0.0.1:{port2}/stream", {}, {})
            )
            while not hdr2.is_set():
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.02)
            t0 = time.monotonic()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=1.0)
            assert time.monotonic() - t0 < 0.5

        asyncio.run(cancel_case())
        assert peer_closed2.wait(timeout=1.0)
    finally:
        stop2.set()

    # 3) 真实套接字对端彻底假死（既不发数据也不读不回 FIN）：cancel() 依然毫秒级退出，绝不卡死事件循环
    monkeypatch.setattr(llm, "LLM_TIMEOUT", (5, 30))
    port3, hdr3, _peer_closed3, stop3 = start_heartbeat_server(send_interval=5.0)
    try:
        async def cancel_frozen_peer_case():
            task = asyncio.create_task(
                llm._fetch_stream(f"http://127.0.0.1:{port3}/stream", {}, {})
            )
            while not hdr3.is_set():
                await asyncio.sleep(0.01)
            # 等服务端过完首轮 recv(0.05) 进入 5 秒深度沉睡
            await asyncio.sleep(0.08)
            t0 = time.monotonic()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=1.0)
            assert time.monotonic() - t0 < 0.5

        asyncio.run(cancel_frozen_peer_case())
    finally:
        stop3.set()
