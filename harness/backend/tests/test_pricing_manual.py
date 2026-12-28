"""M8.5：OpenRouter 定价/涨价悬崖元数据缓存、端点折扣与 subagent 手册自动注入测试。"""

import asyncio
from pathlib import Path

import pytest

from ms_harness import catalog, config
from ms_harness.tools.subagent import create_subagent_tool


class _JsonResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise catalog.requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def _sample_models_payload() -> dict:
    return {
        "data": [
            {
                "id": "google/gemini-4-carbon",
                "context_length": 1048576,
                "top_provider": {"context_length": 1048576},
                "architecture": {"input_modalities": ["text", "image", "audio", "video", "file"]},
                "description": (
                    "Gemini 4 Carbon is Google's **flagship** multimodal model "
                    "([pricing docs](https://ai.google.dev/pricing)).\n\n"
                    "Second paragraph with extra benchmark details should be dropped."
                ),
                "pricing": {
                    "prompt": "0.000004",
                    "completion": "0.00002",
                    "input_cache_read": "0.0000002",
                },
            },
            {
                "id": "google/gemini-4-neon",
                "context_length": 1048576,
                "top_provider": {"context_length": 1048576},
                "architecture": {"input_modalities": ["text", "image", "audio", "video", "file"]},
                "description": "Gemini 4 Neon balances coding quality and speed across 1M context.",
                "pricing": {
                    "prompt": "0.000003",
                    "completion": "0.000015",
                    "input_cache_read": "0.00000015",
                },
            },
            {
                "id": "google/gemini-helium",
                "context_length": 1048576,
                "architecture": {"input_modalities": ["text", "image", "audio", "file"]},
                "description": (
                    "## Overview\n\n"
                    "Gemini Helium is the fast successor to Gemini 4 Hydrogen for high-throughput tasks."
                ),
                "pricing": {
                    "prompt": "0.0000015",
                    "completion": "0.0000075",
                    "input_cache_read": "0.000000075",
                },
            },
            {
                "id": "openai/gpt-6.3-astra",
                "context_length": 1050000,
                "top_provider": {"context_length": 1050000},
                "architecture": {"input_modalities": ["text", "image", "file"]},
                "description": "Flagship OpenAI reasoning model for deep engineering work.",
                "pricing": {
                    "prompt": "0.000008",
                    "completion": "0.00004",
                    "input_cache_read": "0.0000004",
                    "input_cache_write": "0.00001",
                    "overrides": [
                        {
                            "min_prompt_tokens": 272000,
                            "prompt": "0.000016",
                            "completion": "0.00006",
                            "input_cache_read": "0.0000008",
                            "input_cache_write": "0.00002",
                        }
                    ],
                },
            },
            {
                "id": "anthropic/claude-haiku-5.5",
                "context_length": 1000000,
                "architecture": {"input_modalities": ["text", "image", "file"]},
                "description": "Compact fast Claude model.",
                "pricing": {
                    "prompt": "0.0000001",
                    "completion": "0.0000005",
                    "input_cache_read": "0.00000001",
                    "input_cache_write": "0.000000125",
                    "overrides": [
                        {
                            "min_prompt_tokens": 100000,
                            "prompt": "0.0000005",
                            "completion": "0.0000025",
                            "input_cache_read": "0.00000005",
                            "input_cache_write": "0.000000625",
                        }
                    ],
                },
            },
            {
                "id": "deepseek/deepseek-v4.1-flash-1214",
                "context_length": 1048576,
                "architecture": {"input_modalities": ["text"]},
                "description": "High-efficiency text reasoning model.",
                "pricing": {
                    "prompt": "0.00000015",
                    "completion": "0.0000006",
                    "input_cache_read": "0.000000003",
                    "overrides": [
                        {
                            "utc_days": ["saturday", "sunday"],
                            "prompt": "0.00000015",
                            "completion": "0.0000006",
                        },
                        {
                            "utc_start": 100,
                            "utc_end": 400,
                            "utc_days": ["monday", "tuesday", "wednesday", "thursday", "friday"],
                            "prompt": "0.0000003",
                            "completion": "0.0000012",
                        },
                    ],
                },
            },
            {
                "id": "qwen/qwen3-coder-flash",
                "context_length": 1000000,
                "architecture": {"input_modalities": ["text"]},
                "description": "Multi-tier cliff test model.",
                "pricing": {
                    "prompt": "0.0000001",
                    "completion": "0.0000004",
                    "overrides": [
                        # 故意乱序且包含非法阈值与部分覆写，验证取最小正整数并继承未覆写字段
                        {"min_prompt_tokens": 0, "prompt": "0.9"},
                        {"min_prompt_tokens": True, "prompt": "0.9"},
                        {"min_prompt_tokens": 128000, "prompt": "0.0000004", "completion": "0.0000016"},
                        {"min_prompt_tokens": 32000, "prompt": "0.0000002"},
                    ],
                },
            },
            {
                "id": "openrouter/edge-pricing",
                "context_length": 200000,
                "architecture": {"input_modalities": ["text"]},
                "description": "",
                "pricing": {
                    "prompt": "-1",
                    "completion": "0",
                    "input_cache_read": "not-a-number",
                },
            },
        ]
    }


# ---------- 1. /api/v1/models 解析与缓存底座 ----------


def test_models_catalog_parses_pricing_cliffs_and_ignores_utc_overrides(monkeypatch):
    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _JsonResponse(_sample_models_payload())

    monkeypatch.setattr(catalog.requests, "get", fake_get)

    # 零 IO 读冷缓存
    assert catalog.peek_model_meta("google/gemini-4-carbon") is None
    assert catalog.peek_pricing_cliff("openai/gpt-6.3-astra") is None

    # 一次拉取同步填充所有模型的模态、窗口、定价、悬崖与简介
    assert catalog.ensure_model_catalog(["google/gemini-4-carbon"]) is True
    assert calls == [catalog.OPENROUTER_MODELS_URL]

    # 无悬崖模型（Gemini 4 Carbon）
    carbon = catalog.peek_model_meta("google/gemini-4-carbon")
    assert carbon is not None
    assert carbon["context_length"] == 1048576
    assert carbon["pricing"] == {
        "prompt": pytest.approx(4.0),
        "completion": pytest.approx(20.0),
        "input_cache_read": pytest.approx(0.2),
    }
    assert "input_cache_write" not in carbon["pricing"]
    assert carbon["pricing_cliff_tokens"] is None
    assert carbon["pricing_cliff_pricing"] is None
    assert catalog.peek_pricing_cliff("google/gemini-4-carbon") is None
    assert carbon["description"] == "Gemini 4 Carbon is Google's flagship multimodal model (pricing docs)."

    # 272K 悬崖模型（GPT-6.3 Astra）
    astra = catalog.peek_model_meta("openai/gpt-6.3-astra")
    assert astra["pricing"] == {
        "prompt": pytest.approx(8.0),
        "completion": pytest.approx(40.0),
        "input_cache_read": pytest.approx(0.4),
        "input_cache_write": pytest.approx(10.0),
    }
    assert astra["pricing_cliff_tokens"] == 272000
    assert astra["pricing_cliff_pricing"] == {
        "prompt": pytest.approx(16.0),
        "completion": pytest.approx(60.0),
        "input_cache_read": pytest.approx(0.8),
        "input_cache_write": pytest.approx(20.0),
    }
    assert catalog.peek_pricing_cliff("openai/gpt-6.3-astra") == 272000

    # 100K 悬崖模型（Claude Haiku 5.5）
    haiku = catalog.peek_model_meta("anthropic/claude-haiku-5.5")
    assert haiku["pricing_cliff_tokens"] == 100000
    assert haiku["pricing_cliff_pricing"]["prompt"] == pytest.approx(0.5)
    assert haiku["pricing_cliff_pricing"]["completion"] == pytest.approx(2.5)
    assert catalog.peek_pricing_cliff("anthropic/claude-haiku-5.5") == 100000

    # 纯 utc_start / utc_days 分时覆写（DeepSeek），绝不误判为长度悬崖
    ds = catalog.peek_model_meta("deepseek/deepseek-v4.1-flash-1214")
    assert ds["pricing"]["prompt"] == pytest.approx(0.15)
    assert ds["pricing"]["input_cache_read"] == pytest.approx(0.003)
    assert ds["pricing_cliff_tokens"] is None
    assert ds["pricing_cliff_pricing"] is None
    assert catalog.peek_pricing_cliff("deepseek/deepseek-v4.1-flash-1214") is None

    # 多级阶梯取最小正整数 32000，且未覆写字段继承基础价
    qwen = catalog.peek_model_meta("qwen/qwen3-coder-flash")
    assert qwen["pricing_cliff_tokens"] == 32000
    assert qwen["pricing_cliff_pricing"] == {
        "prompt": pytest.approx(0.2),
        "completion": pytest.approx(0.4),
    }

    # 动态定价 -1 排除，免费 0 保留
    edge = catalog.peek_model_meta("openrouter/edge-pricing")
    assert edge["pricing"] == {"completion": 0.0}

    # 标题段自动跳过
    helium = catalog.peek_model_meta("google/gemini-helium")
    assert helium["description"] == (
        "Gemini Helium is the fast successor to Gemini 4 Hydrogen for high-throughput tasks."
    )

    # 再次查询已有模型不重复拉取
    assert catalog.load_model_meta("openai/gpt-6.3-astra") == astra
    assert len(calls) == 1


def test_clean_description_strips_markdown_urls_and_truncates_cleanly():
    raw = (
        "Gemini v3.5 [Pro](https://ai.google.dev) handles complex codebases with **1M** context "
        "(https://example.com/raw). It offers native multimodal understanding for text, images, "
        "and audio. Extra long trailing marketing text that exceeds the 160 character budget "
        "should be cleanly omitted without breaking mid-word."
    )
    cleaned = catalog._clean_description(raw)
    assert len(cleaned) <= 160
    assert "https://" not in cleaned
    assert "**" not in cleaned
    assert cleaned.startswith("Gemini v3.5 Pro handles complex codebases")
    # 停在第二句完整句末
    assert cleaned.endswith("and audio.")

    # 无句号的超长句应按词边界截断并带省略号
    long_single = " ".join(["token"] * 50)
    truncated = catalog._clean_description(long_single)
    assert len(truncated) <= 160
    assert truncated.endswith("…")


# ---------- 2. /endpoints 精准定价、悬崖优先与失败缓存回退 ----------


def test_endpoint_meta_matches_flex_discount_and_caches_siblings(monkeypatch):
    calls: list[tuple[str, int | float | None]] = []

    def fake_get(url, timeout=None, **kwargs):
        calls.append((url, timeout))
        if url == catalog.OPENROUTER_MODELS_URL:
            return _JsonResponse(_sample_models_payload())
        if url == f"{catalog.OPENROUTER_MODELS_URL}/google/gemini-4-carbon/endpoints":
            return _JsonResponse({
                "data": {
                    "id": "google/gemini-4-carbon",
                    "endpoints": [
                        {
                            "tag": "google-ai-studio",
                            "context_length": 1048576,
                            "pricing": {
                                "prompt": "0.000004",
                                "completion": "0.00002",
                                "input_cache_read": "0.0000002",
                            },
                        },
                        {
                            "tag": "google-ai-studio/flex",
                            "context_length": 1048576,
                            "pricing": {
                                "prompt": "0.000002",
                                "completion": "0.00001",
                                "input_cache_read": "0.0000001",
                                "discount": 0,
                            },
                        },
                    ],
                }
            })
        raise AssertionError(f"未预期请求: {url}")

    monkeypatch.setattr(catalog.requests, "get", fake_get)

    effective = catalog.load_effective_pricing("google/gemini-4-carbon", "google-ai-studio/flex")
    assert effective is not None
    assert effective["from_endpoint"] is True
    assert effective["pricing"] == {
        "prompt": pytest.approx(2.0),
        "completion": pytest.approx(10.0),
        "input_cache_read": pytest.approx(0.1),
    }
    assert effective["pricing_cliff_tokens"] is None
    assert calls[1] == (
        f"{catalog.OPENROUTER_MODELS_URL}/google/gemini-4-carbon/endpoints",
        catalog.ENDPOINT_TIMEOUT,
    )

    # 同一模型另一端点已在同次响应中缓存，无需二次请求
    std = catalog.load_endpoint_meta("google/gemini-4-carbon", "google-ai-studio")
    assert std is not None and std["pricing"]["prompt"] == pytest.approx(4.0)
    assert len(calls) == 2


def test_endpoint_cliff_overrides_top_level_and_falls_back_when_absent(monkeypatch):
    catalog.MODEL_CATALOG_META["google/gemini-3.1-pro-preview"] = {
        "context_length": 1048576,
        "pricing": {"prompt": 2.0, "completion": 12.0},
        "pricing_cliff_tokens": 200000,
        "pricing_cliff_pricing": {"prompt": 4.0, "completion": 18.0},
        "description": "",
    }
    catalog.MODEL_MODALITIES["google/gemini-3.1-pro-preview"] = {"text", "image"}

    def fake_get(url, **kwargs):
        return _JsonResponse({
            "data": {
                "endpoints": [
                    {
                        "tag": "google-ai-studio/flex",
                        "context_length": 1048576,
                        "pricing": {
                            "prompt": "0.000001",
                            "completion": "0.000006",
                            "overrides": [
                                {
                                    "min_prompt_tokens": 150000,
                                    "prompt": "0.000002",
                                    "completion": "0.000009",
                                }
                            ],
                        },
                    },
                    {
                        "tag": "no-cliff-endpoint",
                        "context_length": 1048576,
                        "pricing": {
                            "prompt": "0.0000018",
                            "completion": "0.00001",
                        },
                    },
                ]
            }
        })

    monkeypatch.setattr(catalog.requests, "get", fake_get)

    # 未缓存端点前：回退顶层悬崖 200K
    assert catalog.peek_pricing_cliff("google/gemini-3.1-pro-preview", "google-ai-studio/flex") == 200000

    # 拉取端点后：优先取端点悬崖 150K 及其半价悬崖价
    catalog.load_endpoint_meta("google/gemini-3.1-pro-preview", "google-ai-studio/flex")
    assert catalog.peek_pricing_cliff("google/gemini-3.1-pro-preview", "google-ai-studio/flex") == 150000
    eff_flex = catalog.peek_effective_pricing("google/gemini-3.1-pro-preview", "google-ai-studio/flex")
    assert eff_flex["pricing"]["prompt"] == pytest.approx(1.0)
    assert eff_flex["pricing_cliff_tokens"] == 150000
    assert eff_flex["pricing_cliff_pricing"] == {
        "prompt": pytest.approx(2.0),
        "completion": pytest.approx(9.0),
    }

    # 端点本身无悬崖时：保留端点基础价，但悬崖回退顶层 200K
    assert catalog.peek_pricing_cliff("google/gemini-3.1-pro-preview", "no-cliff-endpoint") == 200000
    eff_other = catalog.peek_effective_pricing("google/gemini-3.1-pro-preview", "no-cliff-endpoint")
    assert eff_other["pricing"]["prompt"] == pytest.approx(1.8)
    assert eff_other["pricing_cliff_tokens"] == 200000


def test_endpoint_miss_and_network_failure_cache_none_and_fallback_to_model(monkeypatch):
    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        if url == catalog.OPENROUTER_MODELS_URL:
            return _JsonResponse(_sample_models_payload())
        if "gpt-6.3-astra" in url:
            # 命中 200 但不含目标 tag
            return _JsonResponse({"data": {"endpoints": [{"tag": "other-provider", "pricing": {}}]}})
        if "claude-haiku-5.5" in url:
            raise catalog.requests.ConnectionError("network down")
        return _JsonResponse({}, status_code=404)

    monkeypatch.setattr(catalog.requests, "get", fake_get)
    catalog.ensure_model_catalog(["openai/gpt-6.3-astra", "anthropic/claude-haiku-5.5", "google/gemini-helium"])

    # 1) 未命中 tag：返回 None，缓存 None 不重查，合并视图回退顶层价与 272K 悬崖
    assert catalog.load_endpoint_meta("openai/gpt-6.3-astra", "openai/flex") is None
    assert ("openai/gpt-6.3-astra", "openai/flex") in catalog.ENDPOINT_META_CACHE
    assert catalog.ENDPOINT_META_CACHE[("openai/gpt-6.3-astra", "openai/flex")] is None
    count_after_first = len(calls)
    assert catalog.load_endpoint_meta("openai/gpt-6.3-astra", "openai/flex") is None
    assert len(calls) == count_after_first

    eff_astra = catalog.peek_effective_pricing("openai/gpt-6.3-astra", "openai/flex")
    assert eff_astra["from_endpoint"] is False
    assert eff_astra["pricing"]["prompt"] == pytest.approx(8.0)
    assert eff_astra["pricing_cliff_tokens"] == 272000

    # 2) 网络异常：静默返回 None，缓存 None 不重查，回退顶层 100K 悬崖
    assert catalog.load_endpoint_meta("anthropic/claude-haiku-5.5", "anthropic") is None
    count_after_err = len(calls)
    assert catalog.load_endpoint_meta("anthropic/claude-haiku-5.5", "anthropic") is None
    assert len(calls) == count_after_err
    assert catalog.peek_pricing_cliff("anthropic/claude-haiku-5.5", "anthropic") == 100000

    # 3) HTTP 404：同样静默缓存 None 不重查
    assert catalog.load_endpoint_meta("google/gemini-helium", "google-ai-studio/flex") is None
    count_after_404 = len(calls)
    assert catalog.load_endpoint_meta("google/gemini-helium", "google-ai-studio/flex") is None
    assert len(calls) == count_after_404


def test_non_openrouter_channel_skips_catalog_and_endpoints(monkeypatch):
    called = []
    monkeypatch.setattr(catalog, "get_harness_config", lambda: {"url": "http://127.0.0.1:11434/v1/chat/completions"})
    monkeypatch.setattr(catalog.requests, "get", lambda *a, **k: called.append(a))

    assert catalog.ensure_model_catalog(["openai/gpt-6.3-astra"]) is False
    assert catalog.load_model_meta("openai/gpt-6.3-astra") is None
    assert catalog.load_endpoint_meta("openai/gpt-6.3-astra", "openai") is None
    assert catalog.load_effective_pricing("openai/gpt-6.3-astra", "openai") is None
    assert catalog.peek_pricing_cliff("openai/gpt-6.3-astra", "openai") is None
    assert catalog.peek_model_modalities("local-model") == {"text", "image"}
    assert called == []


# ---------- 3. config.py subagents.yaml note 加载 ----------


def test_get_subagents_supports_optional_note_with_backward_compat(isolated_msh_home: Path):
    (isolated_msh_home / "subagents.yaml").write_text(
        "- model: google/gemini-4-neon\n"
        "  provider: ' google-ai-studio/flex '\n"
        "  effort: max\n"
        "  note: '  主力编码与调研  '\n"
        "- model: openai/gpt-6.3-astra\n"
        "  provider: openai\n"
        "  effort: default\n"
        "- model: deepseek/deepseek-v4.1-flash-1214\n"
        "  effort: invalid-tier\n"
        "  note:\n",
        encoding="utf-8",
    )

    subagents = config.get_subagents()
    assert subagents["google/gemini-4-neon"] == {
        "model": "google/gemini-4-neon",
        "provider": "google-ai-studio/flex",
        "effort": "max",
        "note": "主力编码与调研",
    }
    assert subagents["openai/gpt-6.3-astra"]["effort"] == ""
    assert subagents["openai/gpt-6.3-astra"]["note"] == ""
    assert subagents["deepseek/deepseek-v4.1-flash-1214"]["effort"] == ""
    assert subagents["deepseek/deepseek-v4.1-flash-1214"]["note"] == ""


def test_get_agents_normalizes_legacy_effort_and_preserves_partial_presets(isolated_msh_home: Path):
    (isolated_msh_home / "agents.yaml").write_text(
        "- name: legacy-default\n"
        "  effort: default\n"
        "- name: legacy-empty\n"
        "  effort: ''\n"
        "- name: legacy-null\n"
        "  effort:\n"
        "- name: invalid-effort\n"
        "  effort: turbo\n"
        "- name: explicit-high\n"
        "  effort: ' high '\n"
        "- name: partial-no-effort\n"
        "  model: test-model\n",
        encoding="utf-8",
    )

    agents = {a["name"]: a for a in config.get_agents()}
    assert agents["legacy-default"]["effort"] == "medium"
    assert agents["legacy-empty"]["effort"] == "medium"
    assert agents["legacy-null"]["effort"] == "medium"
    assert agents["invalid-effort"]["effort"] == "medium"
    assert agents["explicit-high"]["effort"] == "high"
    assert "effort" not in agents["partial-no-effort"]


# ---------- 4. subagent() 无参手册渲染与离线降级 ----------


def test_subagent_manual_renders_pricing_cliff_provider_note_and_description(
    isolated_msh_home: Path, make_session, monkeypatch
):
    (isolated_msh_home / "subagents.yaml").write_text(
        "- model: google/gemini-4-neon\n"
        "  provider: google-ai-studio/flex\n"
        "  note: 编码主力，性价比极高\n"
        "- model: openai/gpt-6.3-astra\n"
        "  provider: openai\n"
        "- model: deepseek/deepseek-v4.1-flash-1214\n"
        "  provider: deepinfra/fp8\n"
        "  note: 纯文本批处理\n"
        "- model: google/gemini-helium\n"
        "  provider: missing-provider\n",
        encoding="utf-8",
    )

    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        if url == catalog.OPENROUTER_MODELS_URL:
            return _JsonResponse(_sample_models_payload())
        if "gemini-4-neon/endpoints" in url:
            return _JsonResponse({
                "data": {
                    "endpoints": [
                        {
                            "tag": "google-ai-studio/flex",
                            "context_length": 1048576,
                            "pricing": {
                                "prompt": "0.0000015",
                                "completion": "0.0000075",
                                "input_cache_read": "0.000000075",
                            },
                        }
                    ]
                }
            })
        if "gpt-6.3-astra/endpoints" in url:
            return _JsonResponse({
                "data": {
                    "endpoints": [
                        {
                            "tag": "openai",
                            "context_length": 1050000,
                            "pricing": {
                                "prompt": "0.000008",
                                "completion": "0.00004",
                                "input_cache_read": "0.0000004",
                                "input_cache_write": "0.00001",
                                "overrides": [
                                    {
                                        "min_prompt_tokens": 272000,
                                        "prompt": "0.000016",
                                        "completion": "0.00006",
                                    }
                                ],
                            },
                        }
                    ]
                }
            })
        if "deepseek-v4.1-flash-1214/endpoints" in url:
            return _JsonResponse({
                "data": {
                    "endpoints": [
                        {
                            "tag": "deepinfra/fp8",
                            "context_length": 1048576,
                            "pricing": {
                                "prompt": "0.000000098",
                                "completion": "0.000000294",
                                "input_cache_read": "0.0000000029",
                            },
                        }
                    ]
                }
            })
        if "gemini-helium/endpoints" in url:
            return _JsonResponse({"data": {"endpoints": []}})
        raise AssertionError(f"未预期请求: {url}")

    monkeypatch.setattr(catalog.requests, "get", fake_get)

    session = make_session()
    tool = create_subagent_tool(session.meta["workspace_dir"], session.id)
    manual = asyncio.run(tool())

    # 1) Flex 折扣价 + 上下文 + provider + 默认 effort + 自定义 note + 官方简介
    assert '`"google/gemini-4-neon"`' in manual
    assert "上下文: `1.05M`" in manual
    assert "provider: `google-ai-studio/flex`" in manual
    assert "默认 effort: `medium`" in manual
    assert "定价: In $1.50 / Out $7.50 / CacheRead $0.075 (/1M)" in manual
    assert "备注: 编码主力，性价比极高 | 简介: Gemini 4 Neon balances coding quality and speed across 1M context." in manual

    # 2) 272K 长上下文涨价悬崖警示
    assert '`"openai/gpt-6.3-astra"`' in manual
    assert "定价: In $8.00 / Out $40.00 / CacheRead $0.40 / CacheWrite $10.00 (/1M)（⚠️ >272K 涨至 In $16.00 / Out $60.00）" in manual
    assert "简介: Flagship OpenAI reasoning model for deep engineering work." in manual

    # 3) DeepSeek 纯文本警示 + 端点折扣价 + 无错误悬崖警示
    assert '`"deepseek/deepseek-v4.1-flash-1214"`' in manual
    assert "（纯文本模型，请勿委派看图任务）" in manual
    assert "provider: `deepinfra/fp8`" in manual
    assert "定价: In $0.098 / Out $0.294 / CacheRead $0.0029 (/1M)" in manual
    ds_line = manual.split('`"deepseek/deepseek-v4.1-flash-1214"`')[1].split('`"google/gemini-helium"`')[0]
    assert "⚠️" not in ds_line

    # 4) 端点未命中自动回退顶层定价 + 简介
    assert '`"google/gemini-helium"`' in manual
    assert "定价: In $1.50 / Out $7.50 / CacheRead $0.075 (/1M)" in manual
    assert "简介: Gemini Helium is the fast successor to Gemini 4 Hydrogen for high-throughput tasks." in manual

    # 二次调用手册完全命中进程级缓存，零额外 HTTP 请求
    call_count = len(calls)
    manual_again = asyncio.run(tool())
    assert manual_again == manual
    assert len(calls) == call_count


def test_subagent_manual_degrades_gracefully_when_offline(
    isolated_msh_home: Path, make_session, monkeypatch
):
    (isolated_msh_home / "subagents.yaml").write_text(
        "- model: google/gemini-helium\n"
        "  provider: google-ai-studio/flex\n"
        "  note: 离线也应展示备注\n"
        "- model: openai/gpt-6.3-astra\n",
        encoding="utf-8",
    )

    calls: list[str] = []

    def offline(url, **kwargs):
        calls.append(url)
        raise catalog.requests.ConnectionError("offline")

    monkeypatch.setattr(catalog.requests, "get", offline)

    session = make_session()
    tool = create_subagent_tool(session.meta["workspace_dir"], session.id)
    manual = asyncio.run(tool())

    # 仅尝试一次 /models，离线后不发多余 /endpoints 请求，不抛异常
    assert calls == [catalog.OPENROUTER_MODELS_URL]
    assert '`"google/gemini-helium"`' in manual
    assert "provider: `google-ai-studio/flex`" in manual
    assert "备注: 离线也应展示备注" in manual
    assert "目录暂不可用" in manual
    assert '`"openai/gpt-6.3-astra"`' in manual


def test_subagent_manual_handles_unknown_model_and_non_openrouter_url(
    isolated_msh_home: Path, make_session, monkeypatch
):
    (isolated_msh_home / "subagents.yaml").write_text(
        "- model: custom/typo-model\n"
        "  note: 自定义模型\n",
        encoding="utf-8",
    )

    # 1) OpenRouter 在线但未收录该模型
    monkeypatch.setattr(catalog.requests, "get", lambda *a, **k: _JsonResponse(_sample_models_payload()))
    session = make_session()
    tool = create_subagent_tool(session.meta["workspace_dir"], session.id)
    manual = asyncio.run(tool())
    assert '`"custom/typo-model"`' in manual
    assert "目录未收录该模型" in manual
    assert "备注: 自定义模型" in manual

    # 2) 非 OpenRouter 渠道：不拉目录也不误报离线
    monkeypatch.setattr(catalog, "get_harness_config", lambda: {"url": "http://127.0.0.1:8080/v1/chat/completions"})
    monkeypatch.setattr(catalog.requests, "get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应发请求")))
    manual_local = asyncio.run(tool())
    assert '`"custom/typo-model"`' in manual_local
    assert "支持模态: `text, image`" in manual_local
    assert "目录暂不可用" not in manual_local
    assert "目录未收录" not in manual_local
