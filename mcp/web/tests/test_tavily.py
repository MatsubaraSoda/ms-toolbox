from __future__ import annotations

import threading
import time
import unittest
from unittest.mock import Mock, patch

import requests

from web_mcp import tavily


def _http_response(status_code: int, payload: dict | None = None, headers: dict | None = None) -> Mock:
    resp = Mock()
    resp.status_code = status_code
    resp.json.return_value = payload if payload is not None else {}
    resp.headers = headers or {}
    return resp


class TavilyKeyParsingTests(unittest.TestCase):
    def test_parse_halfwidth_comma_strip_dedupe(self):
        raw = " tvly-1 , tvly-2,,tvly-1, ,tvly-3 "
        self.assertEqual(tavily.parse_api_keys(raw), ["tvly-1", "tvly-2", "tvly-3"])

    def test_fullwidth_comma_is_not_a_separator(self):
        # 用户明确只用半角逗号；全角逗号原样保留在字符串里（不私自按全角切分）
        self.assertEqual(tavily.parse_api_keys("k1，k2"), ["k1，k2"])

    def test_empty_raw(self):
        self.assertEqual(tavily.parse_api_keys(""), [])
        self.assertEqual(tavily.parse_api_keys(" , , "), [])


class TavilyFallbackTests(unittest.TestCase):
    def setUp(self):
        # 关闭真实限流等待，测试速度与安全并发交给专门的限流测试
        patcher = patch.object(tavily, "_acquire_tavily_slot", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_random_choice_called_with_full_pool_on_first_try(self):
        raw_keys = "k1,k2,k3"
        seen_pools = []

        def fake_choice(pool):
            seen_pools.append(list(pool))
            return pool[-1]  # 第一次故意挑最后一个

        ok_resp = _http_response(200, {"results": [{"title": "T", "url": "u", "content": "s"}]})
        with (
            patch.object(tavily.random, "choice", side_effect=fake_choice),
            patch.object(tavily.requests, "post", return_value=ok_resp) as post,
        ):
            result = tavily.search("hello", raw_keys)

        self.assertEqual(seen_pools, [["k1", "k2", "k3"]])
        self.assertEqual(result, [{"title": "T", "url": "u", "snippet": "s"}])
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer k3")

    def test_432_and_433_switch_key_and_never_repeat_within_same_call(self):
        # random.choice 每次挑“当前剩余池”的第 0 个，验证已失败 Key 确实从本轮候选移除
        calls_bearers = []

        def fake_post(url, json=None, headers=None, timeout=None):
            bearer = headers["Authorization"]
            calls_bearers.append(bearer)
            if bearer in ("Bearer k1", "Bearer k2"):
                status = 432 if bearer == "Bearer k1" else 433
                return _http_response(status, {"detail": {"error": "quota exceeded"}})
            return _http_response(200, {"results": [{"title": "ok", "url": "u", "content": "s"}]})

        with (
            patch.object(tavily.random, "choice", side_effect=lambda pool: pool[0]),
            patch.object(tavily.requests, "post", side_effect=fake_post) as post,
        ):
            result = tavily.search("q", "k1,k2,k3,k4")

        self.assertEqual(calls_bearers, ["Bearer k1", "Bearer k2", "Bearer k3"])
        self.assertEqual(post.call_count, 3)  # k4 无需再试
        self.assertEqual(result[0]["title"], "ok")

    def test_non_quota_errors_do_not_switch_key(self):
        for status in (400, 401, 422, 429, 434, 500):
            with self.subTest(status=status):
                err_resp = _http_response(
                    status, {"detail": {"error": f"upstream err {status}"}}, {"Retry-After": "2"} if status == 429 else {}
                )
                with (
                    patch.object(tavily.random, "choice", side_effect=lambda pool: pool[0]),
                    patch.object(tavily.requests, "post", return_value=err_resp) as post,
                ):
                    with self.assertRaises(tavily.TavilyAPIError) as ctx:
                        tavily.search("q", "k1,k2,k3")
                self.assertEqual(ctx.exception.status_code, status)
                self.assertEqual(post.call_count, 1, f"HTTP {status} 不应触发换 Key 重试")

    def test_network_exception_does_not_switch_key(self):
        with patch.object(tavily.requests, "post", side_effect=requests.Timeout("timeout")) as post:
            with self.assertRaises(requests.Timeout):
                tavily.search("q", "k1,k2")
        self.assertEqual(post.call_count, 1)

    def test_all_keys_quota_exhausted_stops_after_each_key_tried_once(self):
        quota_resp = _http_response(432, {"detail": {"error": "plan limit exceeded"}})
        with (
            patch.object(tavily.random, "choice", side_effect=lambda pool: pool[0]),
            patch.object(tavily.requests, "post", return_value=quota_resp) as post,
        ):
            with self.assertRaises(tavily.TavilyAPIError) as ctx:
                tavily.search("q", "k1,k2,k3")
        self.assertEqual(post.call_count, 3)
        self.assertIn("额度均不可用", str(ctx.exception))
        self.assertNotIn("deepseek", str(ctx.exception).lower())

    def test_no_cross_request_memory_no_disk_state(self):
        # 第一次调用 k1 返回 432 后换 k2 成功；第二次全新调用 k1 仍可被重新抽中（不记仇）
        err_432 = _http_response(432, {"detail": {"error": "plan limit"}})
        ok_resp = _http_response(200, {"results": [{"title": "ok", "url": "u", "content": "s"}]})

        # 用两次独立的 requests.post mock 模拟两个互不共享状态的调用
        with patch.object(tavily.random, "choice", side_effect=lambda pool: pool[0]):
            with patch.object(tavily.requests, "post", side_effect=[err_432, ok_resp]) as p1:
                tavily.search("first", "k1,k2")
                self.assertEqual(p1.call_count, 2)

            # 第二次调用没有任何 432 返回给 k1，说明它仍参与候选且可成功
            with patch.object(tavily.requests, "post", return_value=ok_resp) as p2:
                out = tavily.search("second", "k1,k2")
                self.assertEqual(p2.call_count, 1)
                self.assertEqual(p2.call_args.kwargs["headers"]["Authorization"], "Bearer k1")
                self.assertEqual(out[0]["title"], "ok")

    def test_fetch_uses_same_fallback_logic_and_business_empty_not_switched(self):
        quota_resp = _http_response(433, {"detail": {"error": "paygo limit"}})
        ok_resp = _http_response(200, {"results": [{"raw_content": "# Markdown"}]})
        with patch.object(tavily.random, "choice", side_effect=lambda pool: pool[0]):
            with patch.object(tavily.requests, "post", side_effect=[quota_resp, ok_resp]) as post:
                text = tavily.fetch("https://example.com", "k1,k2")
        self.assertEqual(text, "# Markdown")
        self.assertEqual(post.call_count, 2)

        # HTTP 200 但目标网页抓取为空：属于业务失败，不换 Key
        empty_biz = _http_response(200, {"results": [], "failed_results": [{"error": "page blocked"}]})
        with patch.object(tavily.requests, "post", return_value=empty_biz) as post:
            with self.assertRaises(RuntimeError) as ctx:
                tavily.fetch("https://example.com", "k1,k2")
        self.assertEqual(str(ctx.exception), "page blocked")
        self.assertEqual(post.call_count, 1)


class TavilyRateLimitTests(unittest.TestCase):
    def test_sequential_requests_respect_interval_with_fake_clock(self):
        fake_now = [100.0]
        sleeps = []
        post_times = []

        def fake_monotonic():
            return fake_now[0]

        def fake_sleep(seconds):
            sleeps.append(seconds)
            fake_now[0] += seconds

        def fake_post(*args, **kwargs):
            post_times.append(fake_now[0])
            return _http_response(200, {"results": [{"raw_content": "ok"}]})

        with (
            patch.object(tavily, "_last_request_monotonic", None),
            patch.object(tavily, "RATE_LIMIT_INTERVAL_SECONDS", 1.0),
            patch.object(tavily.time, "monotonic", side_effect=fake_monotonic),
            patch.object(tavily.time, "sleep", side_effect=fake_sleep),
            patch.object(tavily.requests, "post", side_effect=fake_post),
        ):
            # 直接模拟 3 次连续调用（含 fallback 重试也走 _post）
            tavily._post(tavily.SEARCH_URL, {}, "k1")
            tavily._post(tavily.SEARCH_URL, {}, "k2")
            tavily._post(tavily.SEARCH_URL, {}, "k3")

        self.assertEqual(post_times, [100.0, 101.0, 102.0])
        self.assertEqual(sleeps, [1.0, 1.0])

    def test_retry_after_432_also_goes_through_rate_limit_gate(self):
        fake_now = [50.0]
        post_times = []

        def fake_monotonic():
            return fake_now[0]

        def fake_sleep(seconds):
            fake_now[0] += seconds

        def fake_post(url, json=None, headers=None, timeout=None):
            post_times.append(fake_now[0])
            if headers["Authorization"] == "Bearer k1":
                return _http_response(432, {"detail": {"error": "limit"}})
            return _http_response(200, {"results": [{"title": "t", "url": "u", "content": "c"}]})

        with (
            patch.object(tavily, "_last_request_monotonic", None),
            patch.object(tavily, "RATE_LIMIT_INTERVAL_SECONDS", 1.0),
            patch.object(tavily.time, "monotonic", side_effect=fake_monotonic),
            patch.object(tavily.time, "sleep", side_effect=fake_sleep),
            patch.object(tavily.requests, "post", side_effect=fake_post),
            patch.object(tavily.random, "choice", side_effect=lambda pool: pool[0]),
        ):
            out = tavily.search("q", "k1,k2")

        self.assertEqual(out[0]["title"], "t")
        self.assertEqual(post_times, [50.0, 51.0])  # 重试也隔了 1 秒

    def test_concurrent_threads_are_serialized_by_gate(self):
        # 真实短间隔 0.05s 模拟并发，验证锁与排队在真实多线程下有效
        interval = 0.05
        times = []
        lock = threading.Lock()

        def fake_post(*args, **kwargs):
            with lock:
                times.append(time.monotonic())
            return _http_response(200, {"results": [{"raw_content": "ok"}]})

        threads = []
        with (
            patch.object(tavily, "_last_request_monotonic", None),
            patch.object(tavily, "RATE_LIMIT_INTERVAL_SECONDS", interval),
            patch.object(tavily.requests, "post", side_effect=fake_post),
        ):
            def worker():
                tavily._post(tavily.SEARCH_URL, {}, "k1")

            for _ in range(5):
                t = threading.Thread(target=worker)
                threads.append(t)
                t.start()
            for t in threads:
                t.join(timeout=5)

        times.sort()
        self.assertEqual(len(times), 5)
        for prev, cur in zip(times, times[1:]):
            self.assertGreaterEqual(cur - prev, interval * 0.8)  # 留出时钟调度误差余量


class TavilyOfficialErrorCopyTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(tavily, "_acquire_tavily_slot", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_429_uses_official_copy_retry_after_and_never_switches_key(self):
        resp = _http_response(
            429,
            {"detail": {"error": tavily.OFFICIAL_ERROR_EXAMPLES[429]}},
            {"Retry-After": "60"},
        )
        with patch.object(tavily.requests, "post", return_value=resp) as post:
            with self.assertRaises(tavily.TavilyAPIError) as ctx:
                tavily.search("q", "k1,k2,k3")

        msg = str(ctx.exception)
        self.assertEqual(post.call_count, 1)
        self.assertTrue(msg.startswith(f"{tavily.SEARCH_ERROR_DESCRIPTIONS[429]}（HTTP 429）"))
        self.assertIn("Retry-After: 60", msg)
        self.assertIn(tavily.OFFICIAL_RETRY_AFTER_DESCRIPTION, msg)
        self.assertIn(tavily.OFFICIAL_429_RETRY_GUIDANCE, msg)

    def test_432_uses_official_description_and_runtime_detail_without_template_brackets(self):
        runtime_detail = "This request exceeds your plan's set usage limit. Please upgrade your plan or contact support@tavily.com"
        resp = _http_response(432, {"detail": {"error": runtime_detail}})
        with patch.object(tavily.requests, "post", return_value=resp):
            with self.assertRaises(tavily.TavilyAPIError) as ctx:
                tavily.search("q", "tvly-one")
        msg = str(ctx.exception)
        self.assertIn(tavily.SEARCH_ERROR_DESCRIPTIONS[432], msg)
        self.assertIn(f"上游返回：{runtime_detail}", msg)
        self.assertNotIn("<432 Custom Forbidden Error", msg)

    def test_433_without_runtime_detail_labels_official_example_explicitly(self):
        resp = _http_response(433, {})
        with patch.object(tavily.requests, "post", return_value=resp):
            with self.assertRaises(tavily.TavilyAPIError) as ctx:
                tavily.fetch("https://example.com", "tvly-one")
        self.assertIn(f"官方文档示例：{tavily.OFFICIAL_ERROR_EXAMPLES[433]}", str(ctx.exception))

    def test_extract_400_uses_extract_table_not_search_table(self):
        resp = _http_response(400, {"detail": {"error": "Max 20 URLs are allowed."}})
        with patch.object(tavily.requests, "post", return_value=resp):
            with self.assertRaises(tavily.TavilyAPIError) as ctx:
                tavily.fetch("https://example.com", "tvly-one")
        msg = str(ctx.exception)
        self.assertIn(tavily.EXTRACT_ERROR_DESCRIPTIONS[400], msg)
        self.assertNotIn(tavily.SEARCH_ERROR_DESCRIPTIONS[400], msg)

    def test_unlisted_status_custom_fallback_does_not_flood_non_json_body(self):
        resp = Mock(status_code=418)
        resp.json.side_effect = ValueError("not json")
        resp.headers = {}
        with patch.object(tavily.requests, "post", return_value=resp):
            with self.assertRaises(tavily.TavilyAPIError) as ctx:
                tavily.search("q", "tvly-one")
        msg = str(ctx.exception)
        self.assertIn("HTTP 418", msg)
        self.assertIn("未在 Tavily 官方错误码表中列出", msg)

    def test_exhausted_pool_message_and_logs_never_leak_key_material(self):
        resp = _http_response(432, {"detail": {"error": "plan limit"}})
        with patch.object(tavily.requests, "post", return_value=resp):
            with self.assertLogs("web_mcp.tavily", level="WARNING") as logs:
                with self.assertRaises(tavily.TavilyAPIError) as ctx:
                    tavily.search("q", "tvly-secret-AAA,tvly-secret-BBB")

        all_text = str(ctx.exception) + "\n" + "\n".join(logs.output)
        self.assertIn("当前额度均不可用", str(ctx.exception))
        self.assertIn("未切换到其他服务商", str(ctx.exception))
        self.assertIn(tavily.SEARCH_ERROR_DESCRIPTIONS[432], str(ctx.exception))
        self.assertNotIn("tvly-secret", all_text)
        self.assertNotIn("secret-AAA", all_text)

    def test_server_converts_tavily_error_to_clean_tool_error(self):
        import asyncio
        import os
        from mcp.server.mcpserver.exceptions import ToolError
        from web_mcp import server

        resp = _http_response(401, {"detail": {"error": tavily.OFFICIAL_ERROR_EXAMPLES[401]}})
        with (
            patch.dict(os.environ, {"PROVIDER": "tavily", "TAVILY_API_KEY": "tvly-one,tvly-two"}, clear=True),
            patch.object(tavily.requests, "post", return_value=resp),
        ):
            with self.assertRaises(ToolError) as ctx:
                asyncio.run(server.mcp.call_tool("web_search", {"query": "hello"}))

        text = str(ctx.exception)
        self.assertTrue(text.startswith("Error executing tool web_search: "))
        self.assertIn(tavily.SEARCH_ERROR_DESCRIPTIONS[401], text)
        self.assertNotIn("暂时失败", text)
        self.assertNotIn("tvly-one", text)


if __name__ == "__main__":
    unittest.main()
