import atexit
import inspect
import os
import tempfile
from pathlib import Path

import pytest

# 在导入任何 ms_harness 模块前强制设定隔离的 MSH_HOME，
# 防止模块导入期（如 llm.py 读取 STREAM 配置）触碰宿主机真实用户配置目录。
_BOOTSTRAP_MSH_HOME = tempfile.TemporaryDirectory(prefix="msh_test_bootstrap_")
atexit.register(_BOOTSTRAP_MSH_HOME.cleanup)
os.environ["MSH_HOME"] = _BOOTSTRAP_MSH_HOME.name

from ms_harness import catalog, kernel, llm, retry  # noqa: E402
from ms_harness.config import get_harness_config  # noqa: E402
from ms_harness.session import Session  # noqa: E402
from ms_harness.tools.mcp import (  # noqa: E402
    clear_mcp_cache,
    close_all_mcp_sessions_sync,
)


class FakeLLM:
    """可编排多轮响应、流式增量与阻塞挂起的假 fetch_llm 替身。"""

    def __init__(self):
        self.queue: list = []
        self.requests: list[dict] = []

    @staticmethod
    def text_response(content: str, reasoning: str | None = None) -> dict:
        message: dict = {"role": "assistant", "content": content}
        if reasoning:
            message["reasoning"] = reasoning
        return {
            "id": "resp_test",
            "model": "test-model",
            "choices": [{
                "index": 0,
                "message": message,
                "finish_reason": "stop",
            }],
        }

    @staticmethod
    def tool_call_response(
        name: str,
        args: dict | str,
        call_id: str = "call_1",
        content: str | None = None,
    ) -> dict:
        import json

        args_str = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
        return {
            "id": "resp_tool",
            "model": "test-model",
            "choices": [{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": [{
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": args_str,
                        },
                    }],
                },
                "finish_reason": "tool_calls",
            }],
        }

    def push(self, *items) -> "FakeLLM":
        self.queue.extend(items)
        return self

    def push_text(self, content: str, reasoning: str | None = None) -> "FakeLLM":
        return self.push(self.text_response(content, reasoning=reasoning))

    def push_tool_call(
        self,
        name: str,
        args: dict | str,
        call_id: str = "call_1",
        content: str | None = None,
    ) -> "FakeLLM":
        return self.push(
            self.tool_call_response(name, args, call_id=call_id, content=content)
        )

    async def __call__(self, request_body: dict, on_delta=None) -> dict:
        self.requests.append(request_body)
        if not self.queue:
            raise AssertionError("FakeLLM 响应队列已空，未预置足够的轮次响应")

        item = self.queue.pop(0)
        if callable(item):
            result = item(request_body, on_delta)
            if inspect.isawaitable(result):
                return await result
            return result
        return item


@pytest.fixture(autouse=True)
def isolated_msh_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """每个测试用例独占临时 MSH_HOME，并重置内核运行态与模态缓存。"""
    msh_home = tmp_path / "msh_home"
    msh_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("MSH_HOME", str(msh_home))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    # 自动重试零等待
    monkeypatch.setattr(retry, "RETRY_DELAYS", (0.0, 0.0, 0.0))
    monkeypatch.setattr(retry, "RETRY_JITTER", 0.0)

    clear_mcp_cache()
    close_all_mcp_sessions_sync()

    orig_listeners = list(kernel._listeners)
    kernel._listeners.clear()
    kernel.running_tasks.clear()
    kernel._session_drafts.clear()
    kernel._session_seqs.clear()
    kernel._session_retries.clear()
    kernel._auto_wakes.clear()
    kernel.background_jobs.clear()
    kernel.sync_callers.clear()

    # 预先填充默认测试模型模态，避免测试期间向外网请求 OpenRouter /models
    catalog.MODEL_CONTEXT_LENGTHS.clear()
    catalog.MODEL_CATALOG_META.clear()
    catalog.ENDPOINT_META_CACHE.clear()
    catalog.PROVIDER_SLUGS.clear()
    catalog._providers_fetched = False
    catalog.MODEL_MODALITIES.clear()
    catalog.MODEL_MODALITIES["test-model"] = {"text", "image"}
    catalog.MODEL_MODALITIES["test-subagent"] = {"text", "image"}

    # 初始化隔离目录下的 config.yaml 与 .env，并为测试预设伪造 API Key
    get_harness_config()
    (msh_home / ".env").write_text("OPENROUTER_API_KEY=sk-test\n", encoding="utf-8")

    try:
        yield msh_home
    finally:
        close_all_mcp_sessions_sync()
        clear_mcp_cache()
        kernel._listeners[:] = orig_listeners
        kernel.running_tasks.clear()
        kernel._session_drafts.clear()
        kernel._session_seqs.clear()
        kernel._session_retries.clear()
        kernel.background_jobs.clear()
        kernel.sync_callers.clear()
        catalog.MODEL_MODALITIES.clear()
        catalog.MODEL_CONTEXT_LENGTHS.clear()
        catalog.MODEL_CATALOG_META.clear()
        catalog.ENDPOINT_META_CACHE.clear()
        catalog.PROVIDER_SLUGS.clear()
        catalog._providers_fetched = False


@pytest.fixture
def fake_llm(monkeypatch: pytest.MonkeyPatch) -> FakeLLM:
    """注入可编排的假 fetch_llm。"""
    stub = FakeLLM()
    monkeypatch.setattr(llm, "fetch_llm", stub)
    return stub


@pytest.fixture
def make_session(tmp_path: Path):
    """快速创建带独立工作区目录的测试 Session。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)

    def _factory(
        *,
        prompt: str | None = None,
        tools: list[str] | None = None,
        skills: list[str] | None = None,
        mcp: list[str] | None = None,
        model: str = "test-model",
        system_prompt: str = "You are a helpful test assistant.",
        title: str = "test-session",
    ) -> Session:
        session = Session.create(
            {
                "workspace_dir": str(workspace),
                "model": model,
                "provider": "",
                "effort": "",
                "tools": list(tools or []),
                "skills": list(skills or []),
                "mcp": list(mcp or []),
                "system_prompt": system_prompt,
            },
            title=title,
        )
        if prompt is not None:
            session.add_user_message(prompt)
        return session

    return _factory
