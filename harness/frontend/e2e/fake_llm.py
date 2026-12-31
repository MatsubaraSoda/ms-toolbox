"""E2E 用的离线假 LLM：OpenAI 兼容 SSE，按最新 user 消息中的关键词回放剧本（仅标准库）。

启动后向 stdout 打印监听端口。关键词：
  [showcase]   思考 → read 工具 → 代码块与公式总结
  [math] [markdown] [overflow]   回放 fixtures/<name>.md
  [tool]       调用 shell（耗时 2 秒，用于观察 running → completed）
  [slow:NAME]  吐出半截正文后阻塞，直到 POST /control/release?name=NAME
  [wait:NAME]  首个增量前阻塞（模拟弹性队列排队），放行后按其余关键词继续
  [bg]         后台派生 subagent；子会话 [child] 阻塞在闸门 child
  [fail]       首次请求返回确定性错误（400，不自动重试），手动重试成功
  [recover]    调用 read；工具返回后依次经过闸门 recover1（首字前）、recover2（半截后断流）、
               recover3（自动重试的请求首字前）
  [exhaust]    始终返回 502，自动重试耗尽
  [dollar]     shell 命令含 $ 且非零退出（工具块 failed）
  [stream:NAME] 分片生成三个工具调用（write、shell、read），依次停在闸门 NAME_head（仅 id / name）、
               NAME_path（path 写到一半）、NAME_body（content 写到一半）
  [ctx:NN]     可叠加：本次请求的上下文占用为窗口的 NN%

每个完整响应都带 provider 与 usage（含 cost、cached_tokens、reasoning_tokens）：默认输入 12000
（工具返回后 13000）、输出 400、花费 $0.0032；模型目录给出的窗口为 200000。
"""

import json
import re
import sys
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

FIXTURES = Path(__file__).parent / "fixtures"
CONTEXT_LENGTH = 200_000
PROVIDER = "FakeProvider"
IS_WIN = sys.platform == "win32"


def usage_of(prompt: str, after_tool: bool, messages: list[dict] | None = None) -> dict:
    completion = 400
    source = prompt
    is_handoff = prompt.startswith("[系统提示：上下文水位自动交接（Auto-Handoff）]")
    if is_handoff and messages:
        for msg in reversed(messages):
            if msg.get("role") == "user":
                txt = text_of(msg)
                if re.search(r"\[(tokens|ctx):\d+\]", txt):
                    source = txt
                    break

    tokens_match = re.search(r"\[tokens:(\d+)\]", source)
    level = re.search(r"\[ctx:(\d+)\]", source)
    if tokens_match:
        prompt_tokens = max(0, int(tokens_match[1]) - completion)
    elif level:
        prompt_tokens = CONTEXT_LENGTH * int(level[1]) // 100 - completion
    else:
        prompt_tokens = 13_000 if after_tool else 12_000
    if is_handoff and (tokens_match or level):
        prompt_tokens += 500
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion,
        "total_tokens": prompt_tokens + completion,
        "cost": 0.0032,
        "prompt_tokens_details": {"cached_tokens": 8000},
        "completion_tokens_details": {"reasoning_tokens": 100},
    }

GATES: defaultdict[str, threading.Event] = defaultdict(threading.Event)
REQUESTS: list[dict] = []
FAILED_ONCE: set[str] = set()
RECOVER_CALLS: list[None] = []

SHOWCASE_ANSWER = r"""## 读取结果

工作区的 `notes.txt` 记录了本次验收目标。归一化的高斯积分如下：

$$
\int_{-\infty}^{+\infty} e^{-x^2}\,dx = \sqrt{\pi}
$$

行内公式 $e^{i\pi} + 1 = 0$ 与化学式 $\ce{2H2 + O2 -> 2H2O}$ 也应正确排版。

```python
def normalize(values: list[float]) -> list[float]:
    total = sum(values)  # 避免除零
    return [v / total for v in values] if total else values
```

| 模块 | 状态 | 耗时 |
| :--- | :---: | ---: |
| 内核 | 通过 | 12 ms |
| 前端 | 通过 | 8 ms |
"""


def text_of(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if p.get("type") == "text")
    return content or ""


def latest_user_batch(messages: list[dict]) -> list[str]:
    """最后一条不带 tool_calls 的 assistant 之后的全部 user 文本（即本轮吸纳的消息）"""
    batch: list[str] = []
    for message in reversed(messages):
        if message["role"] == "assistant" and not message.get("tool_calls"):
            break
        if message["role"] == "user":
            batch.insert(0, text_of(message))
    return batch


def pieces(text: str, size: int = 24):
    for start in range(0, len(text), size):
        yield text[start : start + size]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, data, status: int = 200):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/control/requests":
            return self._json(REQUESTS)
        if self.path == "/api/v1/providers":
            return self._json({"data": [
                {"name": "Moonshot AI", "slug": "moonshotai"},
            ]})
        if self.path == "/api/v1/models":
            return self._json({"data": [
                *[
                    {
                        "id": mid,
                        "architecture": {"input_modalities": ["text", "image", "file", "audio", "video"]},
                        # 标称上限大于实际上游窗口：应以 top_provider 为准
                        "context_length": 1_000_000,
                        "top_provider": {"context_length": CONTEXT_LENGTH},
                    }
                    for mid in ("test/mock-model", "test/sub-model")
                ],
                {
                    "id": "test/text-only-model",
                    "architecture": {"input_modalities": ["text"]},
                    "context_length": CONTEXT_LENGTH,
                    "top_provider": {"context_length": CONTEXT_LENGTH},
                },
                {
                    "id": "test/cliff-model",
                    "architecture": {"input_modalities": ["text", "image"]},
                    "context_length": 1_000_000,
                    "top_provider": {"context_length": 1_000_000},
                    "pricing": {
                        "prompt": "0.0000025",
                        "completion": "0.000015",
                        "overrides": [
                            {
                                "min_prompt_tokens": 272_000,
                                "prompt": "0.000005",
                                "completion": "0.0000225",
                            }
                        ],
                    },
                },
            ]})
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        url = urlsplit(self.path)
        if url.path == "/control/release":
            GATES[parse_qs(url.query)["name"][0]].set()
            return self._json({"ok": True})
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        REQUESTS.append(body)
        self._model = body.get("model") or "test/mock-model"
        try:
            self._complete(body["messages"])
        except (BrokenPipeError, ConnectionError):
            pass  # 用户点击停止后客户端断开

    # ---- SSE ----

    def _send(self, delta: dict, finish: str | None = None):
        self._chunk({"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})

    def _chunk(self, data: dict):
        model = getattr(self, "_model", "test/mock-model")
        chunk = {"id": "fake", "model": model, "provider": PROVIDER, **data}
        self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode())
        self.wfile.flush()

    def _stream(self, field: str, text: str):
        for piece in pieces(text):
            self._send({field: piece})
            time.sleep(0.004)

    def _wait(self, gate: str):
        deadline = time.monotonic() + 60
        while not GATES[gate].wait(0.1) and time.monotonic() < deadline:
            self.wfile.write(b": keep-alive\n\n")
            self.wfile.flush()

    def _tool_call(self, call_id: str, name: str, args: dict, index: int = 0):
        self._send({"tool_calls": [{
            "index": index, "id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
        }]})

    def _call_delta(self, index: int, arguments: str, call_id: str = "", name: str = ""):
        call = {"index": index, "function": {"arguments": arguments}}
        if call_id:
            call.update(id=call_id, type="function")
            call["function"]["name"] = name
        self._send({"tool_calls": [call]})

    def _stream_args(self, index: int, text: str):
        for piece in pieces(text, 12):
            self._call_delta(index, piece)
            time.sleep(0.004)

    def _streamed_tool_calls(self, gate: str):
        """按真实上游的分片形态下发：首帧只有 id / name，参数逐片到达"""
        lines = ["# 流式写入报告", "", '示例配置：{"path": "fake.txt"}', ""]
        lines += [f"- 第 {i} 项：工具参数在生成期间实时上屏。" for i in range(1, 81)]
        write = json.dumps({"path": "docs/stream-report.md", "content": "\n".join(lines)}, ensure_ascii=False)
        head = write.index("report")
        middle = write.index("第 64 项")

        self._call_delta(0, "", "call_s_write", "write")
        self._wait(f"{gate}_head")
        self._stream_args(0, write[:head])
        self._wait(f"{gate}_path")
        self._stream_args(0, write[head:middle])
        self._wait(f"{gate}_body")
        self._stream_args(0, write[middle:])
        stream_shell_cmd = (
            "Start-Sleep -Seconds 3; Write-Output second-done"
            if IS_WIN
            else "sleep 3; echo second-done"
        )
        for index, call_id, name, args in (
            (1, "call_s_shell", "shell", {"command": stream_shell_cmd}),
            (2, "call_s_read", "read", {"path": "notes.txt"}),
        ):
            self._call_delta(index, "", call_id, name)
            self._stream_args(index, json.dumps(args, ensure_ascii=False))

    def _complete(self, messages: list[dict]):
        batch = latest_user_batch(messages)
        prompt = "\n".join(batch)
        after_tool = messages[-1]["role"] == "tool"

        if "[fail]" in prompt and prompt not in FAILED_ONCE:
            FAILED_ONCE.add(prompt)
            return self._json({"error": {"code": 400, "message": "模拟的参数错误"}}, 400)
        if "[exhaust]" in prompt:
            return self._json({"error": {"code": 502, "message": "模拟的上游故障"}}, 502)

        recover = 0
        if "[recover]" in prompt and after_tool:
            RECOVER_CALLS.append(None)
            recover = len(RECOVER_CALLS)
            # 响应头之前阻塞：客户端看到的是“请求已发出、尚无任何输出”
            GATES["recover1" if recover == 1 else "recover3"].wait(60)

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.end_headers()
        finish = "stop"
        queued = re.search(r"\[wait:(\w+)\]", prompt)
        if queued and not after_tool:
            self._wait(queued[1])
        slow = re.search(r"\[slow:(\w+)\]", prompt)
        fixture = re.search(r"\[(math|markdown|overflow)\]", prompt)

        if prompt.startswith("[系统提示：上下文水位自动交接（Auto-Handoff）]"):
            self._stream(
                "content",
                "## 1. 目标与核心约束\n"
                "- 完成 M9 同构自动交接前后端验收与界面视觉自审。\n\n"
                "## 2. 进展状态\n"
                "- **已完成（Done）**：已核实上下文水位线、涨价悬崖提示与交接提纯链路。\n"
                "- **进行中（In Progress）**：等待切换至接力新会话推进后续步骤。\n\n"
                "## 3. 下一步具体行动\n"
                "- 点击下方接力跳转按钮进入新会话继续执行。"
            )
        elif "[recover]" in prompt:
            if not after_tool:
                self._tool_call("call_recover", "read", {"path": "notes.txt"})
                finish = "tool_calls"
            elif recover == 1:
                self._stream("content", "残缺的半截结论，")
                self._wait("recover2")
                return  # 不发结束标志直接断开
            else:
                self._stream("content", "重试后的完整结论。")
        elif prompt.startswith("<subagent_notification"):
            if 'status="handoff"' in prompt:
                self._stream("content", "已收到后台子会话的自动交接通知，后续可在其接力新会话中继续。")
            else:
                self._stream("content", "已收到后台子会话的结论：**缓存命中率提升到 93%**，我已并入汇总。")
        elif "[child-handoff]" in prompt:
            self._stream("content", "后台子会话已完成阶段调研，上下文即将达到自动交接水位。")
        elif "[bg-handoff]" in prompt:
            if after_tool:
                self._stream("content", "后台交接子任务已派出，等待状态通知。")
            else:
                self._tool_call("call_bg_handoff", "subagent", {
                    "prompt": "[child-handoff] [ctx:85] 后台大上下文调研",
                    "title": "交接子调研员",
                    "model": "test/sub-model",
                    "run_in_background": True,
                })
                finish = "tool_calls"
        elif "[child]" in prompt:
            self._stream("content", "子会话进行中…")
            self._wait("child")
            self._stream("content", "\n\n调研结论：缓存命中率提升到 93%。")
        elif "[bg]" in prompt:
            if after_tool:
                self._stream("content", "后台任务已派出，完成后我会收到通知。")
            else:
                self._tool_call("call_bg", "subagent", {
                    "prompt": "[child] 调研缓存命中率", "title": "后台调研员",
                    "model": "test/sub-model", "run_in_background": True,
                })
                finish = "tool_calls"
        elif "[showcase]" in prompt:
            if after_tool:
                self._stream("content", SHOWCASE_ANSWER)
            else:
                self._stream("reasoning", "用户想要一次综合展示。我先读取工作区里的 `notes.txt`，再给出**代码与公式**总结。")
                time.sleep(0.6)
                self._tool_call("call_read", "read", {"path": "notes.txt"})
                finish = "tool_calls"
        elif stream := re.search(r"\[stream:(\w+)\]", prompt):
            if after_tool:
                self._stream("content", "三个步骤全部完成。")
            else:
                self._streamed_tool_calls(stream[1])
                finish = "tool_calls"
        elif "[mcp]" in prompt:
            if after_tool:
                self._stream("content", "MCP 工具调用与异常兜底均已完成。")
            else:
                self._tool_call("call_mcp_ok", "web__web_search", {"query": "agentskills"}, index=0)
                self._tool_call("call_mcp_err", "web__web_fail", {"reason": "上游限流"}, index=1)
                finish = "tool_calls"
        elif "[dollar]" in prompt:
            if after_tool:
                self._stream("content", "命令失败了。")
            else:
                dollar_cmd = (
                    '$env:E2E_HOME = "$PWD/tmp"; exit 3'
                    if IS_WIN
                    else 'E2E_HOME="$PWD/tmp"; echo "$E2E_HOME"; exit 3'
                )
                self._tool_call("call_dollar", "shell", {"command": dollar_cmd})
                finish = "tool_calls"
        elif "[tool]" in prompt:
            if after_tool:
                self._stream("content", "命令执行完毕。")
            else:
                tool_cmd = (
                    "Start-Sleep -Seconds 2; Write-Output e2e-tool-done"
                    if IS_WIN
                    else "sleep 2; echo e2e-tool-done"
                )
                self._tool_call("call_shell", "shell", {"command": tool_cmd})
                finish = "tool_calls"
        elif slow:
            self._stream("reasoning", "慢速任务开始分析。")
            self._stream("content", f"半截回复开头（{slow[1]}），")
            self._wait(slow[1])
            self._stream("content", "收尾完成。")
        elif fixture:
            self._stream("reasoning", "回放固定样例。")
            self._stream("content", (FIXTURES / f"{fixture[1]}.md").read_text(encoding="utf-8"))
        else:
            self._stream("content", "已处理：" + "；".join(batch))

        self._send({}, finish)
        # 与 OpenRouter 一致：用量在末帧单独下发
        self._chunk({"choices": [], "usage": usage_of(prompt, after_tool, messages)})
        self.wfile.write(b"data: [DONE]\n\n")


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    print(server.server_address[1], flush=True)
    server.serve_forever()
