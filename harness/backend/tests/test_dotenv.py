"""MSH_HOME/.env 敏感凭据隔离与 config.yaml 清理单元测试。"""

import asyncio
from pathlib import Path

import pytest

from ms_harness import config, llm


def test_default_config_and_env_template_creation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    fresh_home = tmp_path / "fresh_home"
    monkeypatch.setenv("MSH_HOME", str(fresh_home))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    assert config.ENV_FILE == fresh_home / ".env"
    assert config.MCP_JSON == fresh_home / "mcp.json"

    cfg = config.get_harness_config()
    assert "api_key" not in cfg
    assert "tools_dir" not in cfg
    assert cfg["port"] == 8000

    config_text = (fresh_home / "config.yaml").read_text(encoding="utf-8")
    assert "api_key" not in config_text
    assert "tools_dir" not in config_text

    env_file = fresh_home / ".env"
    assert env_file.is_file()
    assert env_file.read_text(encoding="utf-8") == "OPENROUTER_API_KEY=\n"
    assert config.get_openrouter_api_key() == ""

    # 已有 .env 绝不被后续 get_harness_config() 覆盖
    env_file.write_text('OPENROUTER_API_KEY="sk-kept-secret"\n', encoding="utf-8")
    config.get_harness_config()
    assert env_file.read_text(encoding="utf-8") == 'OPENROUTER_API_KEY="sk-kept-secret"\n'
    assert config.get_openrouter_api_key() == "sk-kept-secret"


def test_openrouter_api_key_priority_and_env_fallback(
    isolated_msh_home: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    env_file = isolated_msh_home / ".env"

    # 1. .env 非空时优先于进程环境变量
    env_file.write_text(
        "# comment line\nOPENROUTER_API_KEY = ' sk-from-dotenv '\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-from-process-env")
    assert config.get_openrouter_api_key() == "sk-from-dotenv"

    # 2. .env 中留空时回退进程环境变量
    env_file.write_text("OPENROUTER_API_KEY=\n", encoding="utf-8")
    assert config.get_openrouter_api_key() == "sk-from-process-env"

    # 3. .env 不存在时同样回退进程环境变量
    env_file.unlink()
    assert config.get_openrouter_api_key() == "sk-from-process-env"

    # 4. 两者皆无时返回空串
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert config.get_openrouter_api_key() == ""


def test_fetch_llm_requires_api_key_and_uses_dotenv_header(
    isolated_msh_home: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    env_file = isolated_msh_home / ".env"
    env_file.write_text("OPENROUTER_API_KEY=\n", encoding="utf-8")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(llm, "STREAM", False)

    # 缺失 key 时直接抛出明确异常，提示前往 MSH_HOME/.env 配置
    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY") as exc_info:
        asyncio.run(llm.fetch_llm({"model": "test-model", "messages": []}))
    assert str(env_file) in str(exc_info.value)

    # 配置 .env 后携带正确的 Bearer 请求头
    env_file.write_text("OPENROUTER_API_KEY=sk-live-dotenv\n", encoding="utf-8")
    captured: dict = {}

    class _FakeResp:
        ok = True

        def json(self):
            return {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}

    def _fake_post(url, json=None, headers=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        return _FakeResp()

    monkeypatch.setattr(llm.requests, "post", _fake_post)
    resp = asyncio.run(llm.fetch_llm({"model": "test-model", "messages": []}))
    assert resp["choices"][0]["message"]["content"] == "ok"
    assert captured["headers"]["Authorization"] == "Bearer sk-live-dotenv"


def test_fetch_generation_cost_skips_safely_when_api_key_missing(
    isolated_msh_home: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    (isolated_msh_home / ".env").write_text("OPENROUTER_API_KEY=\n", encoding="utf-8")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    called = []
    monkeypatch.setattr(llm.requests, "get", lambda *a, **k: called.append(1))
    assert asyncio.run(llm.fetch_generation_cost("gen-123456")) is None
    assert called == []
