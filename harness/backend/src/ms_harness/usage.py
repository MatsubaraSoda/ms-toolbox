"""回合用量汇总：把单步 LLM 响应累加进 assistant 消息的 usage 字段（纯函数，不做 IO）。

口径：花费与输出 / 总量 / 思考 Token 按步累加；上下文占用只取最后一步
（前置步骤的 prompt 已包含在末步 prompt 中，累加会严重虚高）。
"""


def _number(value) -> int | float:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def accumulate_usage(
    previous: dict | None,
    response_body: dict,
    configured_provider: str = "",
    resolved_provider: str = "",
) -> dict | None:
    """返回并入本步后的新 usage；响应不带 usage 时原样返回 previous。

    provider 优先级：会话显式配置的精确代码参数（configured_provider，已 allow_fallbacks: false 硬锁）
    > 外部解析后的 slug（resolved_provider）> response_body["provider"] > previous["provider"]。
    """
    step = response_body.get("usage")
    if not isinstance(step, dict) or not step:
        return previous
    total = previous or {}

    prompt = int(_number(step.get("prompt_tokens")))
    completion = int(_number(step.get("completion_tokens")))
    prompt_details = step.get("prompt_tokens_details") or {}
    completion_details = step.get("completion_tokens_details") or {}

    result = {
        "steps": total.get("steps", 0) + 1,
        "prompt_tokens": prompt,
        "completion_tokens": total.get("completion_tokens", 0) + completion,
        "total_tokens": total.get("total_tokens", 0)
        + int(_number(step.get("total_tokens")) or prompt + completion),
        "context_tokens": prompt + completion,
    }

    model = response_body.get("model") or total.get("model")
    if model:
        result["model"] = model
    provider = (
        (configured_provider or "").strip()
        or (resolved_provider or "").strip()
        or (response_body.get("provider") or "").strip()
        or total.get("provider")
    )
    if provider:
        result["provider"] = provider

    # 花费缺失与 0 含义不同：从未给出时整个字段省略
    if step.get("cost") is not None or "cost" in total:
        result["cost"] = total.get("cost", 0) + _number(step.get("cost"))

    cached = prompt_details.get("cached_tokens")
    if cached is not None:
        result["cached_tokens"] = int(_number(cached))
    reasoning = completion_details.get("reasoning_tokens")
    if reasoning is not None or "reasoning_tokens" in total:
        result["reasoning_tokens"] = total.get("reasoning_tokens", 0) + int(_number(reasoning))

    return result
