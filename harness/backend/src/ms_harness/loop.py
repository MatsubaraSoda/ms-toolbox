"""单会话 ReAct 执行引擎：前置请求组装、重试步进、工具调用闭环与自动交接。

本模块严格单向向下依赖，绝不导入 kernel；与全局草稿、重试、队列广播及新会话通知的交互
全部经由轻量回调钩子 LoopHooks 注入。
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import functools
import inspect
import json
import math
import time
import traceback

from ms_harness import catalog, llm, queue, retry
from ms_harness.config import get_harness_config
from ms_harness.handoff import (
    HANDOFF_CANCELLED_TOOL_RESULT,
    HANDOFF_SUMMARY_PROMPT,
    compute_active_handoff_limit,
    create_handoff_session,
    get_session_context_tokens,
)
from ms_harness.session import Session
from ms_harness.tool_stream import ToolCallThrottle
from ms_harness.tools import BUILTIN_TOOLS
from ms_harness.tools.utils import (
    ERROR_PREFIX,
    TOOL_STOPPED_RESULT,
    UNCAUGHT_EXCEPTION_PREFIX,
    ToolError,
    ToolResult,
)
from ms_harness.usage import accumulate_usage

TOOL_MULTIMODAL_HEADER = "[工具加载的多模态附件]"
_COMPACT_TB_MAX_FRAMES = 6
_COMPACT_TB_MAX_CHARS = 2400
# 内核原生工具集：5 个全局内置原语 + 会话级动态挂载的 skill 工具（区别于外部 MCP <server>__<tool>）
_NATIVE_TOOL_NAMES = frozenset((*BUILTIN_TOOLS, "skill"))


def _format_compact_traceback(exc: BaseException) -> str:
    tb_exc = traceback.TracebackException.from_exception(exc)
    frames = list(tb_exc.stack)
    if len(frames) > 1 and frames[0].filename == __file__:
        frames = frames[1:]

    if len(frames) > _COMPACT_TB_MAX_FRAMES:
        omitted = len(frames) - _COMPACT_TB_MAX_FRAMES
        head = traceback.StackSummary.from_list(frames[:2]).format()
        tail = traceback.StackSummary.from_list(frames[-4:]).format()
        frame_lines = [*head, f"  ... [已省略中间 {omitted} 层栈帧] ...\n", *tail]
    else:
        frame_lines = traceback.StackSummary.from_list(frames).format()

    text = "".join(["Traceback (most recent call last):\n", *frame_lines, *tb_exc.format_exception_only()]).strip()
    if len(text) > _COMPACT_TB_MAX_CHARS:
        half = (_COMPACT_TB_MAX_CHARS - 40) // 2
        text = f"{text[:half]}\n... [已省略超长异常文本] ...\n{text[-half:]}"
    return text


@dataclass
class LoopHooks:
    """单会话执行循环与全局调度中枢之间的轻量回调集合（默认无副作用）。"""

    record_delta: Callable[[str, str | dict], int] | None = None
    clear_draft: Callable[[], None] | None = None
    keep_draft_tool_calls: Callable[[bool], None] | None = None
    promote_draft_tool: Callable[[dict], None] | None = None
    set_retry: Callable[[dict[str, int] | None], Awaitable[None]] | None = None
    on_queue_change: Callable[[], Awaitable[None]] | None = None
    on_user_drained: Callable[[], None] | None = None
    on_session_created: Callable[[Session], Awaitable[None]] | None = None


def _accepts_positional_args(fn, count: int) -> bool:
    params = inspect.signature(fn).parameters.values()
    positional = [
        p for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
    return has_varargs or len(positional) >= count


def _is_resumable(session: Session) -> bool:
    """未吸纳到任何队列项时，判断是否仍有可请求的内容（排队项可能在启动前已被撤回）"""
    if not session.api_messages or not session.ui_messages:
        return False
    if session.ui_messages[-1]["role"] != "assistant" or session.get_interrupt() is not None:
        return False
    last = session.api_messages[-1]
    return last["role"] != "assistant" or bool(last.get("tool_calls"))


def build_request(session: Session) -> tuple[dict, dict, frozenset[str]]:
    """根据当前会话 meta 配置，校验模型模态能力并复用会话冻结的 Tool Schema 与工具映射表"""
    meta = session.meta
    model_id = meta["model"]
    modalities = frozenset(catalog.get_model_modalities(model_id))

    body = {"model": model_id}

    if "openrouter.ai" in get_harness_config()["url"]:
        body["session_id"] = session.id
        if meta["provider"]:
            body["provider"] = {
                "order": [meta["provider"]],
                "allow_fallbacks": False,
            }
        baseline_effort = meta.get("baseline_effort", "")
        if baseline_effort:
            body["reasoning"] = {"effort": baseline_effort}
        # Anthropic Claude 显式缓存特别处理：
        # 与 OpenAI / Gemini 默认自动开启隐式缓存不同，Claude 全系列（含 Anthropic 官方、Google Vertex、
        # Bedrock、Azure 等渠道）默认关闭缓存，必须显式声明 cache_control 才会写入并复用前缀 KV 缓存。
        # OpenRouter 支持专门针对 Claude 模型（含 ~anthropic/ 动态别名）在请求体顶层注入 cache_control，
        # 由网关自动将断点打在末尾可缓存块上并随多轮对话推进（默认 5 分钟 TTL，不污染通用 api_messages）。
        if model_id.lstrip("~").startswith("anthropic/"):
            body["cache_control"] = {"type": "ephemeral"}

    tools, tool_map = session.get_frozen_tools(modalities=modalities)
    if tools:
        body["tools"] = tools

    return body, tool_map, modalities


def _extract_usage_cost(response_body: dict) -> float | None:
    """提取响应体中合法的 usage.cost 数值；缺失或非有限数值返回 None"""
    usage = response_body.get("usage") if isinstance(response_body, dict) else None
    if not isinstance(usage, dict):
        return None
    cost = usage.get("cost")
    if isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost):
        return float(cost)
    return None


def _extract_completion_tokens(response_body: dict) -> int:
    """提取响应体中合法的 usage.completion_tokens 整数；缺失或非法返回 0"""
    usage = response_body.get("usage") if isinstance(response_body, dict) else None
    if not isinstance(usage, dict):
        return 0
    tokens = usage.get("completion_tokens")
    if isinstance(tokens, int) and not isinstance(tokens, bool) and tokens > 0:
        return tokens
    return 0


def _format_finish_info(finish_reason, native_finish_reason) -> str:
    parts = [f"finish_reason={finish_reason!r}"]
    if native_finish_reason is not None:
        parts.append(f"native_finish_reason={native_finish_reason!r}")
    return ", ".join(parts)


def _truncate_summary(text: str, limit: int = 240) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _validate_step_response(
    response_body: dict,
    step_cost: float | None,
) -> tuple[dict, list[dict]]:
    """对已落盘并记账的单步响应执行契约验货，返回 (msg, parsed_args_list)。"""
    # 1. 拦截最外层错误（如 429 限流、401 鉴权失败等）
    if "error" in response_body and response_body["error"] is not None:
        raise retry.upstream_error(response_body["error"])

    failed_cost = step_cost if step_cost is not None and step_cost > 0 else 0.0
    completion_tokens = _extract_completion_tokens(response_body)

    choices = response_body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise retry.MalformedResponseError(
            "上游响应缺少有效的 choices 数据",
            cost=failed_cost,
            completion_tokens=completion_tokens,
        )

    # 2. 拦截生成中途错误（如上游 502 断流，错误藏在 choices[0] 里）
    choice = choices[0]
    if choice.get("error") is not None or choice.get("finish_reason") == "error":
        raise retry.upstream_error(
            choice.get("error"), "上游生成中途异常中断", transient_if_unknown=True
        )

    msg = choice.get("message") or {}
    finish_reason = choice.get("finish_reason")
    native_finish_reason = choice.get("native_finish_reason")
    native_upper = (
        native_finish_reason.strip().upper()
        if isinstance(native_finish_reason, str)
        else ""
    )
    raw_content = msg.get("content")
    content_text = raw_content.strip() if isinstance(raw_content, str) else ""
    raw_refusal = msg.get("refusal")
    refusal_text = raw_refusal.strip() if isinstance(raw_refusal, str) else ""
    tool_calls = msg.get("tool_calls") or []
    finish_info = _format_finish_info(finish_reason, native_finish_reason)

    # A1. 确定性不可重试：安全 / 内容策略拦截
    if finish_reason == "content_filter" or native_upper in retry.SAFETY_FINISH_REASONS:
        detail = f"模型输出被上游安全或内容策略拦截（{finish_info}）"
        if refusal_text:
            detail += f"：{_truncate_summary(refusal_text)}"
        raise retry.UpstreamError(detail, transient=False)

    # B2. 可自愈内容级异常：原生畸形结束码（即使带半截 tool_calls 也必须拦截重来）
    if native_upper in retry.MALFORMED_NATIVE_FINISH_REASONS:
        raise retry.MalformedResponseError(
            f"上游返回畸形响应（{finish_info}）",
            finish_reason=finish_reason,
            native_finish_reason=native_finish_reason,
            cost=failed_cost,
            completion_tokens=completion_tokens,
        )

    # A2. 确定性不可重试：模型拒答且无有效正文与工具调用
    if refusal_text and not content_text and not tool_calls:
        raise retry.UpstreamError(
            f"模型拒绝回答（{finish_info}）：{_truncate_summary(refusal_text)}",
            transient=False,
        )

    # A3. 确定性不可重试：输出达到 Token 上限且未产出有效正文与工具调用
    if (
        (finish_reason == "length" or native_upper == "MAX_TOKENS")
        and not content_text
        and not tool_calls
    ):
        raise retry.UpstreamError(
            f"模型输出达到 Token 上限且未产出有效正文（{finish_info}）",
            transient=False,
        )

    # B3. 可自愈内容级异常：纯空白无工具空回合
    if not tool_calls and not content_text:
        raise retry.MalformedResponseError(
            f"模型未输出有效正文或工具调用（{finish_info}）",
            finish_reason=finish_reason,
            native_finish_reason=native_finish_reason,
            cost=failed_cost,
            completion_tokens=completion_tokens,
        )

    # 3. 提前解析所有工具参数，防止半截坏 JSON 混入后续的 api_messages 和 UI
    parsed_args_list = [
        json.loads(tc["function"]["arguments"])
        for tc in tool_calls
    ]
    return msg, parsed_args_list


async def _backfill_generation_cost(session: Session, tracker: dict) -> float | None:
    """流式取消或中途断流未拿到 usage.cost 时，凭 gen-... ID 兜底补查 OpenRouter 真实账单"""
    if tracker.get("cost_recorded"):
        return None
    gen_id = tracker.get("id") or ""
    if not gen_id.startswith("gen-"):
        return None
    cost = await llm.fetch_generation_cost(gen_id)
    if cost is not None:
        tracker["cost_recorded"] = True
        session.add_cost(cost)
    return cost


async def _resolve_step_provider(
    session: Session, response_body: dict
) -> tuple[str, str]:
    """返回 (configured_provider, resolved_provider_slug)。

    显式配置了 provider（allow_fallbacks: false 硬锁）时直接使用配置代码参数；
    留空自动路由时，将 OpenRouter 响应体中的品牌展示名映射为 API slug。
    """
    configured = (session.meta.get("provider") or "").strip()
    if configured:
        return configured, ""
    raw_provider = (response_body.get("provider") or "").strip()
    if not raw_provider:
        return "", ""
    slug = await asyncio.to_thread(catalog.resolve_provider_slug, raw_provider)
    return "", slug


def _record_assistant_step(
    session: Session,
    ui_assistant: dict,
    msg: dict,
    response_body: dict,
    thought_seconds: int | None,
    configured_provider: str | None = None,
    resolved_provider: str = "",
) -> tuple[dict, dict | None]:
    """将单步验货通过的 assistant 响应写入协议轨、累计用量并追加 UI 思考/正文块。

    返回 (assistant_message, usage)。
    注：total_cost 的持久化累加已在 _request_step 收到响应时完成，此处不再重复累加。
    """
    assistant_message = {
        "role": "assistant",
        "content": msg.get("content"),
    }
    if msg.get("tool_calls"):
        assistant_message["tool_calls"] = msg["tool_calls"]
    # 思考模型的防篡改签名回传要求（Anthropic Claude 全渠道 & Google Gemini 的 google-vertex 渠道）：
    # 当开启思考的模型发起工具调用（tool_calls）时，响应的 reasoning_details 中会附带加密思考签名
    # （例如 Claude 挂在 reasoning.text 上的 signature 字段，或 Gemini 独立的 reasoning.encrypted 块）。
    # google-ai-studio/flex 对此校验较宽松，但 Anthropic Claude（含官方与 Vertex 等所有渠道）以及
    # Gemini 的 google-vertex/global 渠道均强制要求下一轮回传消息历史时必须原封不动带回完整
    # reasoning_details，否则上游会因签名缺失或校验失败而报错拒收（400 Invalid signature）甚至断开连接。
    if msg.get("reasoning_details"):
        assistant_message["reasoning_details"] = msg["reasoning_details"]

    session.api_messages.append(assistant_message)

    # 随本步的块一起落盘广播；之后被中断或报错也保留已产生的消耗
    if configured_provider is None:
        configured_provider = session.meta.get("provider", "")
    usage = accumulate_usage(
        ui_assistant.get("usage"),
        response_body,
        configured_provider=configured_provider,
        resolved_provider=resolved_provider,
    )
    if usage:
        ui_assistant["usage"] = usage

    if msg.get("reasoning"):
        thought_block = {
            "type": "thought",
            "content": msg["reasoning"],
        }
        if llm.STREAM and thought_seconds is not None:
            thought_block["seconds"] = thought_seconds
        ui_assistant["blocks"].append(thought_block)

    if isinstance(msg.get("content"), str) and msg["content"].strip():
        ui_assistant["blocks"].append({
            "type": "text",
            "content": msg["content"],
        })

    return assistant_message, usage


async def _request_step(
    session: Session,
    request_body: dict,
    on_delta=None,
    hooks: LoopHooks | None = None,
    gen_tracker: dict | None = None,
) -> tuple[dict, list[dict], int | None, dict]:
    """发起一步模型请求并验货，瞬态故障按指数退避自动重试。

    返回 (assistant message, 已解析的工具参数, 思考秒数, response_body)；确定性错误或重试耗尽时抛出最后一次异常。
    此阶段不写协议轨、不执行工具，重发同一请求是幂等的；但只要响应携带 usage.cost 均立即累加至 session.total_cost。
    """
    hooks = hooks or LoopHooks()
    on_delta_takes_seq = _accepts_positional_args(on_delta, 3) if on_delta else False
    attempt = 0
    malformed_attempt = 0
    malformed_failed_cost = 0.0
    malformed_max_completion_tokens = 0

    async def set_retry(state: dict[str, int] | None):
        if hooks.set_retry:
            await hooks.set_retry(state)

    while True:
        thought_start: float | None = None
        thought_end: float | None = None
        stream_lock = asyncio.Lock()
        tracker = gen_tracker if gen_tracker is not None else {}
        tracker.clear()
        tracker["id"] = ""
        tracker["cost_recorded"] = False
        gen_token = llm.track_generation(tracker)

        # 草稿与序号只在下发时推进：快照里的 draft 恰好对应 draft_seq，节流缓冲中的内容不会重复
        async def publish(block_type: str, delta: str | dict):
            seq = hooks.record_delta(block_type, delta) if hooks.record_delta else 0

            if on_delta:
                if on_delta_takes_seq:
                    await on_delta(block_type, delta, seq)
                else:
                    await on_delta(block_type, delta)

        tool_throttle = ToolCallThrottle(functools.partial(publish, "tool_call"), stream_lock)

        async def wrapped_on_delta(block_type: str, delta: str | dict):
            nonlocal thought_start, thought_end
            if not delta:
                return
            if llm.STREAM:
                if block_type == "thought" and thought_start is None:
                    thought_start = time.monotonic()
                elif block_type != "thought" and thought_start is not None and thought_end is None:
                    thought_end = time.monotonic()

            # 重试后重新收到有效流：撤掉重试提示
            await set_retry(None)
            if block_type == "tool_call":
                await tool_throttle.feed(delta)
            else:
                async with stream_lock:
                    await publish(block_type, delta)

        try:
            response_body = await llm.fetch_llm(request_body, on_delta=wrapped_on_delta)
            await tool_throttle.flush()
            stream_thought_seconds = response_body.pop("_thought_seconds", None)
            if thought_start is not None and thought_end is None:
                thought_end = time.monotonic()

            # 拿到响应后第一时间落盘，防止后续解析字段报错导致丢失现场
            session.save_http(request_body, response_body)

            # 只要响应携带有效 usage.cost，无论后续是否含 error 或验货失败，立即只增不减记账
            step_cost = _extract_usage_cost(response_body)
            if step_cost is not None:
                tracker["cost_recorded"] = True
                session.add_cost(step_cost)
            elif not tracker.get("id") and isinstance(response_body.get("id"), str):
                tracker["id"] = response_body["id"]

            msg, parsed_args_list = _validate_step_response(response_body, step_cost)
        except Exception as e:
            await tool_throttle.flush()
            # 半途断流/超时/报错且未拿到 usage.cost 时，凭已捕获 gen-... ID 静默兜底回填
            backfilled_cost = await _backfill_generation_cost(session, tracker)
            # 半截流草稿作废（前端收到重试状态时同步丢弃）
            if hooks.clear_draft:
                hooks.clear_draft()
            err = traceback.format_exc()
            print(err)
            session.save_error(err)

            if isinstance(e, retry.MalformedResponseError):
                attempt_cost = e.cost + (
                    backfilled_cost
                    if backfilled_cost is not None and backfilled_cost > 0
                    else 0.0
                )
                malformed_failed_cost += attempt_cost
                malformed_max_completion_tokens = max(
                    malformed_max_completion_tokens, e.completion_tokens
                )
                # 钱包熔断护栏：保证至少自动重试 1 次；若第 1 次重试后依然失败，
                # 且累计失败成本 >= $0.20 或单次失败 completion_tokens > 1024，则停止继续重试
                circuit_broken = (
                    malformed_attempt >= 1
                    and (
                        malformed_failed_cost >= retry.MALFORMED_RETRY_COST_CAP
                        or malformed_max_completion_tokens > retry.MALFORMED_LONG_COMPLETION_TOKENS
                    )
                )
                total_retries = attempt + malformed_attempt
                total_cap = max(retry.MAX_RETRIES, retry.MAX_MALFORMED_RETRIES)
                if (
                    malformed_attempt >= retry.MAX_MALFORMED_RETRIES
                    or circuit_broken
                    or total_retries >= total_cap
                ):
                    await set_retry(None)
                    if circuit_broken and malformed_attempt < retry.MAX_MALFORMED_RETRIES:
                        budget_notes = []
                        if malformed_failed_cost > 0:
                            budget_notes.append(f"累计失败成本 ${malformed_failed_cost:.4f}")
                        if malformed_max_completion_tokens > retry.MALFORMED_LONG_COMPLETION_TOKENS:
                            budget_notes.append(f"单次输出 {malformed_max_completion_tokens} tokens")
                        suffix = f"（已自动重试 {malformed_attempt} 次，触发成本熔断：{'，'.join(budget_notes)}）"
                        raise retry.MalformedResponseError(
                            f"{e}{suffix}",
                            finish_reason=e.finish_reason,
                            native_finish_reason=e.native_finish_reason,
                            cost=malformed_failed_cost,
                            completion_tokens=malformed_max_completion_tokens,
                        ) from e
                    raise
                malformed_attempt += 1
                await set_retry({
                    "attempt": malformed_attempt,
                    "max_attempts": retry.MAX_MALFORMED_RETRIES,
                })
                await retry.sleep(retry.retry_delay(malformed_attempt, e))
                continue

            total_retries = attempt + malformed_attempt
            if (
                attempt >= retry.MAX_RETRIES
                or total_retries >= max(retry.MAX_RETRIES, retry.MAX_MALFORMED_RETRIES)
                or not retry.is_transient(e)
            ):
                await set_retry(None)
                raise
            attempt += 1
            await set_retry({"attempt": attempt, "max_attempts": retry.MAX_RETRIES})
            await retry.sleep(retry.retry_delay(attempt, e))
            continue
        finally:
            llm.reset_generation(gen_token)
            tool_throttle.close()

        # 正常返回后清空在途 ID，防止后续执行工具期间点 Stop 误查已完成步骤的 generation
        tracker["id"] = ""
        tracker["cost_recorded"] = True
        await set_retry(None)
        seconds = stream_thought_seconds
        if seconds is None and thought_start is not None and thought_end is not None:
            seconds = max(1, round(thought_end - thought_start))
        return msg, parsed_args_list, seconds, response_body


async def _perform_handoff_step(
    session: Session,
    ui_assistant: dict,
    request_base: dict,
    modalities: set[str] | frozenset[str],
    on_delta=None,
    hooks: LoopHooks | None = None,
    gen_tracker: dict | None = None,
):
    """执行 100% Cache-Safe 单次交接提纯步并静态创建接力新会话。

    铁律：
    - request_base 字节级不变（不改 tools / system / reasoning / cache_control，绝不加 tool_choice）；
    - 向 api_messages 持久化追加一条冷静结构化的 role="user" 提纯指令（不污染 ui_messages）；
    - 仅发起唯一一次 _request_step，绝不中途取消流；
    - 若顽固模型仍返回 tool_calls，不执行工具、不重发请求，保留 assistant_message（含 reasoning_details）
      并为每个 tool_call_id 补写合成 role="tool" 拒收消息（UI 记 status="cancelled"）合法闭合协议轨；
    - 静态创建接力新会话、通知外壳新会话诞生，并在原会话末尾追加 handoff 中断块。
    """
    hooks = hooks or LoopHooks()
    session.api_messages.append({
        "role": "user",
        "content": [{"type": "text", "text": HANDOFF_SUMMARY_PROMPT}],
    })
    session.save_messages()

    api_messages = llm.strip_unsupported_modalities(session.api_messages, modalities)
    request_body = {
        **request_base,
        "messages": [
            {"role": "system", "content": session.meta["system_prompt"]},
            *api_messages,
        ],
    }

    try:
        msg, parsed_args_list, thought_seconds, response_body = await _request_step(
            session, request_body, on_delta, hooks, gen_tracker=gen_tracker
        )
    except Exception as e:
        ui_assistant["blocks"].append({
            "type": "interrupt",
            "reason": "error",
            "detail": str(e),
        })
        return

    configured_provider, resolved_provider = await _resolve_step_provider(
        session, response_body
    )
    assistant_message, _ = _record_assistant_step(
        session,
        ui_assistant,
        msg,
        response_body,
        thought_seconds,
        configured_provider=configured_provider,
        resolved_provider=resolved_provider,
    )
    summary_text = (msg.get("content") or "").strip()

    if hooks.clear_draft:
        hooks.clear_draft()

    # 顽固模型在交接步仍返回 tool_calls：不执行工具、不重发请求，合成拒收消息合法闭合协议轨
    if "tool_calls" in assistant_message:
        for tool_call, func_args in zip(assistant_message["tool_calls"], parsed_args_list):
            call_id = tool_call["id"]
            session.api_messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps(
                    {"result": HANDOFF_CANCELLED_TOOL_RESULT}, ensure_ascii=False
                ),
            })
            ui_assistant["blocks"].append({
                "type": "tool",
                "call_id": call_id,
                "name": tool_call["function"]["name"],
                "args": func_args,
                "result": HANDOFF_CANCELLED_TOOL_RESULT,
                "status": "cancelled",
            })

    if not summary_text:
        prior_texts = [
            b["content"].strip()
            for b in ui_assistant["blocks"]
            if b.get("type") == "text"
            and isinstance(b.get("content"), str)
            and b["content"].strip()
        ]
        summary_text = prior_texts[-1] if prior_texts else ""

    next_session = create_handoff_session(session, summary_text)
    if hooks.on_session_created:
        await hooks.on_session_created(next_session)

    ui_assistant["blocks"].append({
        "type": "interrupt",
        "reason": "handoff",
        "next_session_id": next_session.id,
        "next_title": next_session.meta["title"],
    })


async def run_agent_loop(
    session: Session,
    on_delta=None,
    on_update=None,
    hooks: LoopHooks | None = None,
):
    hooks = hooks or LoopHooks()
    ui_assistant: dict | None = None
    pending_tool_calls: list[tuple[dict, dict]] = []
    pending_user_content: list[dict] = []
    active_tool_block: dict | None = None
    active_gen_tracker: dict = {"id": "", "cost_recorded": False}

    async def save_and_update():
        session.save_messages()
        if on_update:
            await on_update()

    step = 0

    async def drain_queue() -> bool:
        """安全边界吸纳队列。只能在协议轨没有悬空 tool_calls 时调用"""
        nonlocal ui_assistant, step

        def commit(items: list[dict]):
            nonlocal ui_assistant
            ui_assistant = session.add_queued_messages(items)

        items = queue.drain(session.id, commit)
        if not items:
            return False
        if any(item["kind"] == "user" for item in items):
            step = 0
            if hooks.on_user_drained:
                hooks.on_user_drained()
        if hooks.on_queue_change:
            await hooks.on_queue_change()
        if on_update:
            await on_update()
        return True

    try:
        # 边界 (a)：首次请求前吸纳（早于 build_request，因吸纳可能刷新 meta.baseline_effort）
        if not await drain_queue():
            if not _is_resumable(session):
                return
            ui_assistant = session.ui_messages[-1]

        # 进入主循环与发送网络请求前先校验模型与工具表（如 OpenRouter 模型名存在性）；
        # 校验不通过则直接记录 error 中断并提前返回，不浪费 API 请求
        try:
            raw_steps = get_harness_config().get("max_steps")
            max_steps = 0 if raw_steps in (None, "") else int(raw_steps)
            request_base, tool_map, modalities = await asyncio.to_thread(build_request, session)
        except Exception as e:
            err = traceback.format_exc()
            print(err)
            session.save_error(err)
            ui_assistant["blocks"].append({
                "type": "interrupt",
                "reason": "error",
                "detail": str(e),
            })
            await save_and_update()
            return

        # build_request 已确保 OpenRouter 目录缓存就绪：据此计算本次循环的生效交接水位（含越线棘轮）
        initial_ctx = get_session_context_tokens(session)
        last_context_tokens = initial_ctx
        active_limit = compute_active_handoff_limit(
            session.meta.get("model", ""),
            session.meta.get("provider", ""),
            initial_ctx=initial_ctx,
        )

        while True:
            step += 1
            api_messages = llm.strip_unsupported_modalities(session.api_messages, modalities)
            request_body = {
                **request_base,
                "messages": [
                    {"role": "system", "content": session.meta["system_prompt"]},
                    *api_messages,
                ],
            }

            try:
                msg, parsed_args_list, thought_seconds, response_body = await _request_step(
                    session, request_body, on_delta, hooks, gen_tracker=active_gen_tracker
                )
            except Exception as e:
                # reason="error": 不可重试的上游报错、自动重试耗尽或工具参数 JSON 解析失败
                ui_assistant["blocks"].append({
                    "type": "interrupt",
                    "reason": "error",
                    "detail": str(e),
                })
                break

            configured_provider, resolved_provider = await _resolve_step_provider(
                session, response_body
            )
            assistant_message, usage = _record_assistant_step(
                session,
                ui_assistant,
                msg,
                response_body,
                thought_seconds,
                configured_provider=configured_provider,
                resolved_provider=resolved_provider,
            )
            if "tool_calls" in assistant_message:
                pending_tool_calls = list(zip(assistant_message["tool_calls"], parsed_args_list))
            if usage:
                last_context_tokens = usage["context_tokens"]

            # 思考与正文已进消息块；待执行的工具调用留在草稿里，逐个转正时再移除
            if hooks.keep_draft_tool_calls:
                hooks.keep_draft_tool_calls("tool_calls" in assistant_message)

            if "tool_calls" not in assistant_message:
                # 触发点 B（边界 c）：正常回复已达到水位时，禁止因后台 notification 自动续跑；
                # 队列无待吸纳的 user 消息则立即趁热缓存执行单次交接步并退出循环
                if active_limit > 0 and last_context_tokens >= active_limit:
                    await save_and_update()
                    if queue.has_user_item(session.id) and await drain_queue():
                        continue
                    await _perform_handoff_step(
                        session,
                        ui_assistant,
                        request_base,
                        modalities,
                        on_delta,
                        hooks,
                        gen_tracker=active_gen_tracker,
                    )
                    break
                # 边界 (c)：本应结束时队列非空则续跑；仅剩通知且步数用尽时交给收尾唤醒
                within_limit = max_steps <= 0 or step < max_steps
                if (within_limit or queue.has_user_item(session.id)) and await drain_queue():
                    continue
                break

            await save_and_update()
            added_tool_chars = 0

            while pending_tool_calls:
                tool_call, func_args = pending_tool_calls[0]
                call_id = tool_call["id"]
                func_name = tool_call["function"]["name"]

                tool_block = {
                    "type": "tool",
                    "call_id": call_id,
                    "name": func_name,
                    "args": func_args,
                    "result": "",
                    "status": "running",
                }
                ui_assistant["blocks"].append(tool_block)
                active_tool_block = tool_block
                if hooks.promote_draft_tool:
                    hooks.promote_draft_tool(tool_call)
                await save_and_update()

                tool_func = tool_map.get(func_name)
                if tool_func is None:
                    available = ", ".join(tool_map.keys()) or "无"
                    tool_result = ToolResult(
                        f"{ERROR_PREFIX}工具 '{func_name}' 不存在或未在当前会话中启用（当前已启用：{available}）。"
                    )
                    tool_status = "failed"
                else:
                    try:
                        if inspect.iscoroutinefunction(tool_func):
                            tool_result = await tool_func(**func_args)
                        else:
                            tool_result = await asyncio.to_thread(tool_func, **func_args)
                        raw = tool_result.result if isinstance(tool_result, ToolResult) else tool_result
                        tool_status = "failed" if isinstance(raw, ToolError) else "completed"
                    except Exception as e:
                        full_tb = traceback.format_exc()
                        session.save_error(full_tb)
                        if func_name not in _NATIVE_TOOL_NAMES:
                            detail = str(e).strip()
                            if detail.startswith(ERROR_PREFIX):
                                tool_result = detail
                            elif detail:
                                tool_result = f"{ERROR_PREFIX}{type(e).__name__}: {detail}"
                            else:
                                tool_result = f"{ERROR_PREFIX}{type(e).__name__}"
                        else:
                            compact_tb = _format_compact_traceback(e)
                            tool_result = (
                                f"{UNCAUGHT_EXCEPTION_PREFIX} 工具 '{func_name}' 抛出 {type(e).__name__}:\n"
                                f"{compact_tb}\n\n"
                                "处理指引：若属调用参数名、类型或格式有误，请修正参数后重试（切勿原样重复调用）；"
                                "若属工具内部实现缺陷，在不阻塞当前主线任务时可改用其他可行途径继续完成工作并在最终回复中附带说明该异常，"
                                "仅当主线任务受阻无法推进时中止并向调用方上报异常摘要。"
                            )
                        tool_status = "failed"

                if not isinstance(tool_result, ToolResult):
                    tool_result = ToolResult(str(tool_result))
                tool_result.result = str(tool_result.result)

                tool_block["result"] = tool_result.result
                tool_block["status"] = tool_status
                active_tool_block = None

                pending_tool_calls.pop(0)
                pending_user_content.extend(tool_result.pending_user_content)

                # 避免 OpenRouter 协议转换器误解析纯文本内容：
                # Gemini 原生接口强制要求工具返回值必须是 JSON 对象（字典）。当直接传入纯字符串且恰好以
                # "[" 或 "{" 开头（例如读取首行为 [project] 的 pyproject.toml）时，OpenRouter 会误将其
                # 当作 JSON 数组/对象强行解析，导致文件内容残缺丢失。
                # 因此在发给模型时统一包裹为合法的 JSON 对象字符串（同时对 OpenAI/Claude 等模型也完全兼容），
                # 而下方的 ui_assistant 则继续保留原始纯文本以保证前端阅读体验。
                tool_content = json.dumps({"result": tool_result.result}, ensure_ascii=False)
                added_tool_chars += len(tool_content)
                session.api_messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": tool_content,
                })

                # 所有 tool 消息闭合后，若本轮有工具请求借道传递多模态内容，统一追加一条 user 消息
                if not pending_tool_calls and pending_user_content:
                    session.api_messages.append({
                        "role": "user",
                        "content": [
                            {"type": "text", "text": TOOL_MULTIMODAL_HEADER},
                            *pending_user_content,
                        ],
                    })
                    pending_user_content.clear()

                await save_and_update()

            # 触发点 A：本轮工具已全部闭合落盘，计入新增工具输出字符估算，优先保护钱包与上下文质量
            effective_ctx = last_context_tokens + added_tool_chars // 3
            if active_limit > 0 and effective_ctx >= active_limit:
                await _perform_handoff_step(
                    session,
                    ui_assistant,
                    request_base,
                    modalities,
                    on_delta,
                    hooks,
                    gen_tracker=active_gen_tracker,
                )
                break

            if max_steps > 0 and step >= max_steps and not queue.has_user_item(session.id):
                # reason="max_steps": 本轮工具已执行完毕，但连续循环步数达到 max_steps 上限
                ui_assistant["blocks"].append({
                    "type": "interrupt",
                    "reason": "max_steps",
                })
                break

            # 边界 (b)：本轮 tool 消息（及借道 user 消息）已全部落盘
            await drain_queue()

    except asyncio.CancelledError:
        await _backfill_generation_cost(session, active_gen_tracker)
        if hooks.clear_draft:
            hooks.clear_draft()
        if hooks.set_retry:
            await hooks.set_retry(None)
        stop_msg = TOOL_STOPPED_RESULT
        for tool_call, func_args in pending_tool_calls:
            call_id = tool_call["id"]
            session.api_messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps({"result": stop_msg}, ensure_ascii=False),
            })
            if active_tool_block is not None and active_tool_block.get("call_id") == call_id:
                active_tool_block["result"] = stop_msg
                active_tool_block["status"] = "cancelled"
                active_tool_block = None
            else:
                ui_assistant["blocks"].append({
                    "type": "tool",
                    "call_id": call_id,
                    "name": tool_call["function"]["name"],
                    "args": func_args,
                    "result": stop_msg,
                    "status": "cancelled",
                })

        if pending_user_content:
            session.api_messages.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": TOOL_MULTIMODAL_HEADER},
                    *pending_user_content,
                ],
            })

        # reason="stopped": 用户手动点击停止按钮取消了正在运行的请求或工具任务
        ui_assistant["blocks"].append({
            "type": "interrupt",
            "reason": "stopped",
        })
        await save_and_update()
        raise

    await save_and_update()
