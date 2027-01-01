# Harness 内核调度与执行循环契约

本文档记录 Harness 内核层（调度中枢 `harness/backend/src/ms_harness/kernel.py` 与单会话执行引擎 `loop.py`）在“LLM OS”同构分层中的职责边界、单会话指令周期、全局活跃进程表与取消信号穿透机制，以及面向各外壳层（Web UI / Subagent / 无头 CLI）的事件广播与中断恢复契约。

---

## 1. LLM OS 同构分层与职责边界

系统借鉴操作系统（Kernel & Shells）的设计隐喻，将职责划分为单向依赖的四层，所有会话（Session）在内核中均被视作 **100% 平等的独立进程**：

```text
                                      ┌─ Web UI (webui.py)     ：WebSocket 路由 ──➔ 浏览器 DOM / Markdown 实时渲染
                                      │
[存储层 Storage] ➔ [内核层 Kernel] ───┼─ Subagent (subagent.py)：参数分支路由   ──➔ 提纯最终结论文本汇报给主 Agent
  (session.py)       (kernel.py)      │
                                      └─ Headless (headless.py)：task.yaml 路由 ──➔ 纯净输出同构报文与退出码
                                         ▲                                          ▲
                                         └──────────── [外壳层 Shells] ─────────────┴────── [渲染层 Rendering]
```

1. **存储层（Storage，`session.py`）**：纯粹负责本地持久化与双轨消息维护（`meta.json` / `ui_messages.json` / `api_messages.json`）、附件落盘与 `http_logs/` 留痕，不感知运行态与网络通信。
2. **内核层（Kernel，`kernel.py` + `loop.py`）**：系统唯一运行中枢，内部按单向依赖拆为两层——`kernel.py` 集中维护全局活跃进程表 `running_tasks`、草稿/重试/监听器总线、队列唤醒与后台归属结算，对外提供统一启停原语；`loop.py` 纯粹负责单会话 ReAct 循环（绝不反向导入 `kernel`，经由 `LoopHooks` 回调与调度层交互）。两层均不感知 WebSocket 报文结构或具体终端 UI。
3. **外壳层（Shells，`webui.py` / `tools/subagent.py` / `headless.py`）**：平等的外部交互入口，接收人类、主 Agent 或自动化任务的指令并通过 `kernel` 调度会话执行。
4. **渲染层（Rendering）**：附着于各外壳内部，消费标准消息块与流式增量并转化为目标视图形态。

---

## 2. 单会话指令周期（`loop.py`：`build_request` & `run_agent_loop`）

### 2.1 运行期动态请求组装与单点前置校验（`build_request`）

磁盘不再持久化完整的 `request_body.json`，而是每次进入循环前由 `loop.build_request(session)`（`kernel.build_request` 薄导出）根据 `session.meta` 在内存中完成前置校验并动态拼装请求外壳、`tool_map` 与不可变模态能力集合 `modalities: frozenset[str]`：

- **模型存在性、多模态与定价悬崖目录缓存（`catalog.py`）**：调用 `catalog.get_model_modalities(model_id)` 查询 OpenRouter `/api/v1/models` 进程级模态缓存（缓存未命中时自动拉取刷新一次；若刷新后仍不存在该 `model_id` 则直接抛出 `ValueError` 拦截，非 `openrouter.ai` 渠道则默认视为支持 `{"text", "image"}`），据此得出 `modalities = frozenset(...)`（覆盖 `"text"` / `"image"` / `"file"` / `"audio"` / `"video"` 五模态）。同一次 `/api/v1/models` 拉取除 `MODEL_MODALITIES` 与 `MODEL_CONTEXT_LENGTHS`（正整数 `top_provider.context_length` 优先，否则 `context_length`）外，还同步填充进程级 `MODEL_CATALOG_META`：包含每 1M tokens 的结构化 `pricing`（`prompt` / `completion` / `input_cache_read` / `input_cache_write`）、长上下文涨价悬崖 `pricing_cliff_tokens`（仅扫描 `pricing.overrides` 中的正整数 `min_prompt_tokens` 并取最小值，忽略纯 `utc_start`/`utc_days` 分时覆写）与悬崖覆写价 `pricing_cliff_pricing`（缺省字段继承基础价），以及去噪精简后的 `description`（≤160 字符）。此外，`ENDPOINT_META_CACHE` 按 `(model_id, provider)` 进程级缓存 `/api/v1/models/{author}/{slug}/endpoints` 中匹配 `tag == provider` 的端点级定价与悬崖（5 秒短超时，网络异常 / 404 / 未命中时缓存 `None` 避免重复请求并静默回退顶层值）。对外提供两类接口：
  - **零 IO 只读查询（事件循环安全）**：`peek_model_modalities()`、`peek_context_length()`、`peek_model_meta()`、`peek_endpoint_meta()`、`peek_pricing_cliff(model_id, provider="")`（已缓存端点悬崖优先，否则回退顶层值）、`peek_effective_pricing(model_id, provider="")`；
  - **按需联网加载（阻塞，须放工作线程，失败静默降级不抛异常）**：`ensure_model_catalog()`、`load_context_length()`、`load_model_meta()`、`load_endpoint_meta()`、`load_effective_pricing()`。
- **会话级冻结工具组装（`session.get_frozen_tools`）**：调用 `session.get_frozen_tools(modalities=modalities)` 复用当前会话按 `tools` ➔ `skills` ➔ `mcp` 顺序冻结的 `(tool_schemas, tool_map)`（内置 5 原语经 `validate_tool_names()` 严格 Fail-closed 校验，技能包列表经 `validate_skill_names()` 严格 Fail-closed 校验，MCP Server 整组列表经 `validate_mcp_servers()` 严格 Fail-closed 校验；不再内置 `pwsh`/`bash` 旧名映射或静默忽略；`read`/`write`/`edit` 恒定注入 `HostFS` 并透传 `modalities`，非空 `skills` 通过 `create_skill_tool()` 挂载带执行期白名单硬拦截的同步只读 `skill` 闭包，MCP 工具注入异步 `call_mcp_tool` 闭包，`tool_map` 缓存键纳入 `(tuple(tools), tuple(skills), tuple(mcp))`、`workspace_dir`、`model_id` 与 `frozenset(modalities)`，而 `tool_schemas` 与模态完全解耦静态冻结）。新会话直接复用 `meta.json` 持久化的 `tool_schemas`，保护多轮运行期 KV 缓存；无 `tool_schemas` 字段的历史旧存档在首次运行时按需编译并冻结于内存实例，绝不改写磁盘存档。
- **KV 缓存与单一渠道锁定**：当请求目标为 OpenRouter 时，顶层自动注入 `session_id: session.id`；若配置了非空的 `provider`，固定生成 `"provider": {"order": [meta["provider"]], "allow_fallbacks": False}` 锁定单一上游渠道，防止跨供应商漂移导致 KV 缓存失效；此外，针对默认关闭隐式缓存的 Anthropic Claude 系列模型（`anthropic/` 或 `~anthropic/`），顶层额外自动注入 `"cache_control": {"type": "ephemeral"}`（默认 5 分钟 TTL 自动推进断点，不侵入通用 `api_messages`）。
- **顶层思考强度基线固定**：当请求目标为 OpenRouter 且 `meta["baseline_effort"]` 非空时，顶层固定注入 `"reasoning": {"effort": meta["baseline_effort"]}`（新建会话统一为 7 档，默认 `medium`；仅历史旧存档 `baseline_effort == ""` 时不携带 `reasoning` 字段）。后续轮次中途调整 `effort` 均在 `api_messages` 中通过 `configuration_update` 消息完成，绝不改动请求体顶层 `reasoning`，避免请求前缀变化导致历史 KV 缓存失效。
- **按需挂载 `system` 消息与五模态历史块动态降级**：`api_messages.json` 不存储顶置系统提示词；每步发请求前（含主循环与交接提纯步）先通过 `llm.strip_unsupported_modalities(session.api_messages, modalities)` 在**当次内存请求副本**中按需将当前模型不支持的多模态内容块替换为温和占位文本（`image_url` → `[图片已省略：当前模型不支持图像输入]`、`file` → `[PDF已省略：当前模型不支持文件输入]`、`input_audio` → `[音频已省略：当前模型不支持音频输入]`、`video_url` → `[视频已省略：当前模型不支持视频输入]`；绝不修改磁盘上的 `api_messages.json`，确保中途切换模型绝不报 `400` 且随时切回多模态模型时历史附件依然完好），再将 `{"role": "system", "content": session.meta["system_prompt"]}` 动态拼入 `messages[0]`。

### 2.2 核心执行循环（`run_agent_loop`）

单次循环受全局 `config.yaml` 中的 `max_steps` 控制（默认及留空均为 `0`，即不限制步数；设为正整数则限制单次循环上限）。进入主循环发送网络请求前，先读取 `max_steps` 并在工作线程中执行 `build_request(session)`（已纳入主 `CancelledError` 保护范围：若在拉取模态列表等前置校验阶段被手动停止，同样会对称写入 `{"type": "interrupt", "reason": "stopped"}` 并落盘广播）；若 `config.yaml` 损坏或模型名无效，直接写入 `error.txt` 并在 UI 轨追加 `{"type": "interrupt", "reason": "error", "detail": str(e)}` 提前返回（不浪费任何 API 请求）。通过前置校验后，每步严格遵循以下顺序：

请求超时（连接 15s、读取/有效非心跳数据帧间隔 180s——流式主协程对 `queue.get()` 施加 `asyncio.wait_for` 超时，防止上游持续发送 `: OPENROUTER PROCESSING` 等空心跳无限续命）或流式响应提前 EOF（未收到 `data: [DONE]`、无 `error` 且无 `finish_reason`）时 `fetch_llm()` 抛异常，半截回复不落盘，按下述异常流程按瞬态故障处理（见 §2.3）。无论是流式有效数据超时还是用户主动 `Stop` 取消，`_fetch_stream()` 的 `finally` 都会立即置位 `stop_event`（`iter_sse_chunks` 每行开头优先检查，早于空行与心跳过滤）并对底层响应执行 TCP `shutdown(SHUT_RDWR)` + `response.close()`，秒级释放上游 `in-flight` 连接与额度。

1. **原始流水先行落盘与记账**：调用 `fetch_llm()` 拿到响应后，第一时间执行 `session.save_http(request_body, response_body)` 写入 `http_logs/00001.json`，只要响应携带合法 `usage.cost` 即只增不减累加至 `session.total_cost`，避免后续验货报错导致丢失现场与真实账单。
2. **契约响应验货（`_validate_step_response`）**：验货不通过即清空流式草稿并抛异常，**绝不将空/坏回合写入 `api_messages` 或 `ui_messages`**。按顺序拦截：① 顶层 `error`（如 429 限流、401 鉴权失败）；② `choices` 缺失/为空或 `choices[0].error` / `finish_reason == "error"`（流式模式下 `StreamAssembler` 已透传 `choice.error`、`native_finish_reason` 与 `delta.refusal`）；③ 确定性不可重试异常（安全策略拦截 `content_filter` 或 `native_finish_reason` ∈ `SAFETY_FINISH_REASONS`、仅含 `refusal` 拒答、达到 `length` / `MAX_TOKENS` 且无有效正文与 `tool_calls`）；④ 可自愈内容级异常（`native_finish_reason` ∈ `{"MALFORMED_RESPONSE", "MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL"}`，即使带半截 `tool_calls` 也必须拦截重来；以及无 `tool_calls` 且 `content` 为空或纯空白的空回合）；⑤ 对所有 `tool_calls` 提前执行 `json.loads` 校验参数合法性。任一环节异常均写入 `error.txt`；不可重试、触发钱包熔断或自动重试耗尽时在 UI 轨末尾追加 `{"type": "interrupt", "reason": "error", "detail": ...}` 暂停循环。
   通过验货的响应随即经 `_record_assistant_step()` 写入 `api_messages`、经 `usage.accumulate_usage()` 更新 `ui_assistant["usage"]`（见 [session.md](./session.md) §3.3），且仅在 `msg["content"]` 去除空白后非空时向 `ui_assistant["blocks"]` 追加 `text` 块。
3. **同步 / 异步工具双模分发与生命周期原地更新**：遍历 `pending_tool_calls` 时先在 `ui_assistant["blocks"]` 追加 `{"type": "tool", "call_id": call_id, "name": func_name, "args": func_args, "result": "", "status": "running"}` 并立即落盘广播；随后校验 `func_name` 是否存在于 `tool_map`——若模型幻觉调用了不存在或未启用的工具名，不会触发 `KeyError` 崩溃，而是生成明确错误提示、原地更新该 `tool` 块为 `status="failed"` 并写入 `api_messages`（`role: "tool"`）使协议轨合法闭合让模型自纠；存在则通过 `inspect.iscoroutinefunction(tool_func)` 自动分流：
   - **`async def` 异步协程工具**（如 `subagent`、`shell`、MCP `<server>__<tool>` 闭包）：直接在事件循环中 `await tool_func(**func_args)`（遇到 `CancelledError` 时 MCP 闭包立即清理该会话对应 MCP 子进程树或 HTTP 连接）；
   - **普通 `def` 同步阻塞工具**（如文件读写、按需挂载的 `skill` 只读工具）：通过 `await asyncio.to_thread(tool_func, **func_args)` 放入工作线程执行，不阻塞主事件循环。
   - 工具正常返回时原地更新 `result`（统一存为纯 `str`）：返回值（或 `ToolResult.result`）是 `ToolError` 时记 `status="failed"`，否则记 `"completed"`；若工具内部抛出未捕获异常（仅捕获 `Exception`，绝不拦截 `asyncio.CancelledError`），内核一律将完整堆栈落盘 `error.txt` 并原地更新 `status="failed"`、作为 `role: "tool"` 闭合协议轨（绝不崩溃或中断会话）：
     - **外部扩展工具（MCP 工具，即不在 `_NATIVE_TOOL_NAMES` 中）**：统一格式化为 `错误：<ExceptionType>: <detail>`（若异常文本已以 `错误：` 开头则原样保留，空详情仅输出 `错误：<ExceptionType>`）；
     - **内核原生工具（`_NATIVE_TOOL_NAMES`，含 5 大内置原语及按需挂载的 `skill`）**：经 `_format_compact_traceback()` 裁剪关键栈帧（超 6 帧留前 2 后 4、上限 2400 字符），以 `UNCAUGHT_EXCEPTION_PREFIX`（`"[Harness 工具内部未捕获异常]"`）回传模型并附带弹性工程判断指引（参数错误修正重试；内部缺陷在不阻塞主线时可改用其他途径并在最终回复附带说明，仅主线受阻时中止并向调用方上报摘要）。
4. **流式思考计时与草稿序号（`seconds` / `draft` / `seq`）**：流式模式（`llm.STREAM=True`）下，从收到本轮第一个非空 `reasoning` 增量起计时（`time.monotonic()`），至收到第一个正文/工具调用增量或本轮 `fetch_llm` 返回时截止，记录 `max(1, round(elapsed))` 至 `thought.seconds`（非流式模式省略该字段）。同时为每个会话维护未落盘流式内存草稿 `draft`（`{"thought": "...", "text": "..."}`，生成工具调用时另含 `"tool_calls": [{"index", "call_id", "name", "args_text"}]`；无未落盘内容时为 `None`）与单调递增序号 `seq`；每次**下发**增量时推进 `seq` 并更新 `draft`（节流缓冲中的内容两者都不计，快照与增量因此不会重复）。思考与正文写入消息块前清出草稿；工具调用则逐个在其工具块写入 `ui_messages` 时移出，执行前面的工具期间，后面的调用仍留在草稿中。
   - **工具调用参数节流（`tool_stream.py`）**：`llm.py` 对每帧 `tool_calls` 回调 `on_delta("tool_call", {"index", "call_id", "name", "delta"})`（`call_id` / `name` 为累计值，`delta` 为本帧 `arguments` 片段）。每个 `index` 首次出现或 `call_id` / `name` 变化时立即下发，纯参数增量按 60ms 窗口合并；流结束或抛错前送出尾包，停止时直接取消定时器。同一请求的所有下发共用一把锁，保证按 `seq` 顺序发出。首个工具增量与思考、正文一样立即清除重试状态。
5. **自动会话交接（Auto-Handoff，`handoff.py` + `loop.py`）**：全系统 100% 硅碳同构、零 `is_subagent` 分支。进入主循环完成 `build_request()` 后（确保目录缓存已热），读取会话最新 `context_tokens` 为 `initial_ctx`，按 `compute_effective_handoff_limit(model, provider)` 计算生效水位 `min(handoff_tokens, int(cliff * 0.85), int(ctx_len * 0.80))`（`handoff_tokens <= 0` 时返回 `0` 关闭），并施加越线续聊防死循环棘轮：若 `initial_ctx >= base_limit`，本次循环动态刹车线上浮至 `initial_ctx + 64000`（若窗口已知则封顶 `max(initial_ctx + 8000, int(ctx_len * 0.92))`）。在两处协议闭合安全边界触发单次交接步：
   - **触发点 A（工具闭合落盘后、紧贴 `max_steps` 之前）**：若 `active_limit > 0` 且 `last_context_tokens + added_tool_chars // 3 >= active_limit`，立即执行单次交接步并 `break`。
   - **触发点 B（无 `tool_calls` 正常回复落盘后，边界 c）**：若 `active_limit > 0` 且 `last_context_tokens >= active_limit`，先落盘正常回复并禁止因后台 `notification` 自动续跑；若队列无待吸纳的 `user` 项，立即趁热缓存执行单次交接步并 `break`。
   - **100% Cache-Safe 单次交接步**：`request_base` 字节级不变（不改 `tools` / `system` / `reasoning` / `cache_control`，严禁加 `tool_choice`），向 `session.api_messages` 持久化追加结构化 `role: "user"` 交接提纯指令（不污染 `ui_messages`），仅发起唯一一次 `_request_step()`（绝不中途取消流）。若顽固模型仍返回 `tool_calls`，不执行工具、不重发请求，保留 `assistant_message`（含 `reasoning_details`）并为每个 `tool_call_id` 补写合成拒收 `role: "tool"` 消息（UI 记 `status="cancelled"`）。随后调用 `create_handoff_session()` 花费 `$0` 静态克隆配置，调用 `extract_file_operations(source.api_messages, source.ui_messages)`（优先依据 `ui_messages` 中工具块的结构化 `status == "completed"` 判定，缺失映射时回退共享常量）预装 `<handoff_context>` 与文件足迹（绝不自动启动），触发 `_notify_update(next_session)` 使外壳感知新会话诞生，最后在原会话末尾写入 `{"type": "interrupt", "reason": "handoff", "next_session_id": ..., "next_title": ...}` 落盘退出。
6. **步数上限中断**：本轮全部工具闭合落盘且未触发交接后，若 `max_steps > 0 and step >= max_steps`，追加 `{"type": "interrupt", "reason": "max_steps"}` 并退出循环。

### 2.3 瞬态故障自动重试与内容级有界自愈（`retry.py`）

上述“请求 → 落盘流水与记账 → 验货”由 `_request_step()` 完成。此阶段不写 `api_messages`、不执行工具，因此原样重发是幂等的（且可趁热命中上游 KV 缓存）。

| 分类 | 判定 |
| --- | --- |
| 网络/网关自动重试 | 连接重置 / 拒绝、`ChunkedEncodingError`、超时、流式提前断开（含半帧 JSON）；HTTP `408 / 429 / 500 / 502 / 503 / 504`；流内或 `choices[0]` 的 `error` 带上述数字码，无数字码时按错误类型与文案识别（overloaded、rate limit、timeout 等）；`finish_reason=error` 且无任何错误信息 |
| 内容级有界自愈（`MalformedResponseError`） | `choices` 缺失/为空；`native_finish_reason` ∈ `{"MALFORMED_RESPONSE", "MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL"}`（即使携带半截 `tool_calls` 也须拦截重来）；无 `tool_calls` 且 `content` 为空或纯空白（如 `"\n"`）的空回合（含 `finish_reason` 为 `"stop"`、空列表的 `"tool_calls"` 或 `None`） |
| 立即失败（0 次重试） | 其他 HTTP 状态（如 `400 / 401 / 402 / 403 / 404`，状态码优先于报文内 `code`）、证书校验失败、配置异常、`finish_reason == "content_filter"` 或 `native_finish_reason` ∈ `{"SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "IMAGE_SAFETY"}`、仅含 `refusal` 拒答、`finish_reason == "length"` / `native_finish_reason == "MAX_TOKENS"` 且无有效正文与 `tool_calls`、工具参数 JSON 非法、无法识别的错误 |

- **网络/网关重试预算**：首次请求之外最多重试 `MAX_RETRIES = 3` 次，等待 `RETRY_DELAYS = (2, 5, 10)` 秒加至多 0.5s 抖动；带 `Retry-After` 秒数时按其值（上限 30s），`429` 未带时放大 1.5 倍。
- **内容级有界自愈与长思考钱包熔断**：对 `MalformedResponseError` 最多自动重试 `MAX_MALFORMED_RETRIES = 2` 次（最多共尝试 3 次；与网络重试混合时单步总重试次数不超过 `max(MAX_RETRIES, MAX_MALFORMED_RETRIES)`）。**钱包熔断护栏**保证至少自动重试 1 次以趁热缓存救活偶发故障；若第 1 次重试后依然失败，且本步累计失败成本 `>= $0.20`（`MALFORMED_RETRY_COST_CAP`）或任一次失败输出 `completion_tokens > 1024`（`MALFORMED_LONG_COMPLETION_TOKENS`），则立即熔断不再发起第 2 次重试，抛出携带 `finish_reason` / `native_finish_reason` 与熔断摘要的异常写入 `interrupt(reason="error")`。
- 每次失败先清空流式草稿并覆盖写 `error.txt`；拿到了响应报文的失败也照常写入 `http_logs/` 与 `total_cost`。
- 退避用可取消的 `retry.sleep`（即 `asyncio.sleep`），Stop 立即生效并按常规记 `stopped`。
- 重试状态 `{"attempt", "max_attempts"}` 仅存内存（`kernel.get_retry()`），经 `on_retry_change(session_id, state, seq)` 广播；收到新一次请求的首个增量、请求成功、最终失败或停止时清为 `None`。只产出工具调用的响应没有增量，状态到响应结束才清除。

---

## 3. 全局进程托管与取消信号穿透

### 3.1 统一活跃进程表（`running_tasks`）

内核集中维护全局字典 `running_tasks: dict[str, asyncio.Task]`，对外提供 `is_running(session_id)` 与 `get_running_sessions()`。外壳层的锁定判定一律用**忙碌**口径：`is_busy(session_id)` / `get_busy_sessions()`（运行中，或在 `sync_callers` 中被同步等待）。无论是人类在 Web UI 发起的对话，还是 `subagent` 工具唤醒的对话，运行期间均登记在册：

- **天然防跨端并发踩踏**：阻止 Web UI 与 Subagent 同时向同一运行中会话发消息、改配置、重命名、回溯或删除。
- **零索引防环形死锁**：在 `A ➔ B ➔ A` 调用链中，`subagent` 通过 `kernel.is_ancestor()` 沿内存中的 `sync_callers` 与 `background_jobs` 两条链回溯，目标是自身或祖先即拒绝，杜绝自调用、循环死锁与归属成环（不向 `meta.json` 写父子字段）。

### 3.2 调度原语与 `CancelledError` 穿透 / 单独停止区分

| 函数 | 调用方式 | 适用外壳 | 行为说明 |
| --- | --- | --- | --- |
| `kernel.start(session)` | 同步调用（返回 `Task`） | `webui.py` | 创建后台协程任务立即登记入 `running_tasks` 并挂载 `add_done_callback` 兜底清理，非阻塞返回 |
| `await kernel.run(session)` | 异步 `await` | `subagent.py` / `headless.py` | 内部调用 `start(session)` 并等待会话彻底静默（含续跑与后台子任务汇总，见 §3.4）；若外层父任务被取消，自动将取消信号向下穿透给子任务 |
| `kernel.stop(session_id)` | 同步调用 | `webui.py` | 对 `running_tasks[session_id]` 调用 `task.cancel()` 发送取消信号；目标空闲但正被同步等待时，补记 `stopped` 中断并结束该等待（不取消其后台后代） |

取消信号的穿透与隔离遵循以下契约：

穿透仅沿**同步 `await`** 链传播；后台子会话（§3.4）是独立任务，停止父会话绝不取消它。

1. **首拍前即刻取消兜底**：当任务在首次调度进入 `runner()` 协程体前即被 `stop()` 取消时，`runner()` 内的 `finally` 不会执行；`start()` 注册的 `task.add_done_callback` 会兜底将任务从 `running_tasks` 移出，补齐 `stopped` 中断块落盘并异步调度 `on_update` 与 `on_running_change` 广播收敛状态。
2. **安全落盘后重抛**：`run_agent_loop` 在 `except asyncio.CancelledError:` 分支中，清空 `draft`，将本轮尚未执行的剩余 `pending_tool_calls` 补齐 `TOOL_STOPPED_RESULT`（`"工具执行已中止。"`）闭合消息（其中正在运行的工具块原地更新为 `status="cancelled"`，未启动的按需补记一次 `cancelled` 块，避免重复），追加 `{"type": "interrupt", "reason": "stopped"}` 并执行 `await save_and_update()` 落盘广播后，**必须执行 `raise` 重新向上抛出**。
3. **停止父会话（整链穿透关停）**：当人类对主会话 `A` 点击停止时，`Task(A)` 在 `kernel.run(session_B)` 的 `await task` 处捕获 `CancelledError`，发现子任务 `task_B` 尚未结束，主动执行 `task_B.cancel()` 并 `await task_B` 等待子会话安全落盘 `stopped`（多层嵌套时依次向下递归关停），最后向上 `raise` 使主会话 `A` 也安全落盘 `stopped`。
4. **仅单独停止子会话（局部隔离汇报）**：当人类在 Web UI 左侧边栏点开子会话 `B` 并单独点击停止（`kernel.stop(B)`）时，主会话 `Task(A)` 自身并未被取消（Python 3.12 `asyncio.current_task().cancelling() == 0`）。`subagent` 工具据此识别出仅子会话被单独终止，不再向主会话 `raise` 冒泡，而是正常向主 Agent 返回 `status: stopped` 的文本汇报。

---

### 3.3 会话统一队列与 Idle-Wake（`queue.py` + `kernel.py`）

**队列项**：`{id, kind: "user"|"notification", content, assets?, child_session_id?, child_title?, status?, created_at}`，持久化于 `sessions/<id>/queue.json`（空队列即删除文件），与运行中的 `Session` 实例互不争写。`id` 取前端 `client_id`，缺省生成 uuid；同 `id` 仍在排队时重复提交幂等。base64 附件 `files` 在入队时落盘到 `assets/`，队列只存 `{saved_name, orig_name}`。队列函数全部同步，仅在事件循环线程调用。

**入口**：`kernel.submit(session_id, item)`（同步入队 → 调度广播 → 按规则唤醒）、`kernel.withdraw(session_id, item_id)`（已消费返回 `None`）、`kernel.continue_session(session)`。

**安全边界**：只在以下三处吸纳，绝不插在 `assistant(tool_calls)` 与 `tool` 之间：

- (a) 任务启动、首次请求前（早于 `build_request`）；若没吸纳到任何项且会话无可续跑内容（例如排队项已被撤回），直接结束不发请求。
- (b) 本轮全部 `tool` 消息及借道 `user` 消息落盘后、下次请求前。
- (c) 模型无 `tool_calls` 本应结束时，队列非空则续跑。

每次全量取出（`user` 在前、`notification` 在后，同类保序），经 `Session.add_queued_messages()` 落盘后才清空队列。含 `user` 项时步数与自动唤醒计数清零；纯 `notification` 不清零步数：步数用尽时，(b) 记 `max_steps` 中断并保留队列，(c) 正常结束并交给收尾唤醒。

**唤醒规则**：

| 触发 | 行为 |
| --- | --- |
| `user` 入队且空闲 | 重置计数并启动（吸纳时清掉旧中断） |
| `notification` 入队且空闲 | 无中断且连续自动唤醒 `< MAX_AUTO_WAKES`（8）才启动，否则只排队 |
| 任务正常收尾且队列非空 | `runner` 的 `finally` 在无 `await` 的同步段内 pop 并复查：有 `user` 项直接启动，否则按 `notification` 规则 |
| 被 Stop / `error` / `max_steps` / `handoff` / 任务异常 | 队列原样保留，不自动唤醒 |
| `continue_session` | 弹出中断块，或无中断但队列非空时启动，并重置计数；停在 `handoff` 且队列为空时返回 `False`（不盲目弹中断发空请求） |

自动唤醒计数仅存内存。任务被取消时（含吸纳前被停止），末尾 assistant 一律补记 `stopped`。`kernel.start` 对运行中会话返回现有任务；`kernel.run` 会一直等到该会话彻底静默（含收尾续跑的新任务），续跑任务使用磁盘新实例，调用方须重新 `Session.load` 取结果。

### 3.4 后台子会话、归属与静默通知

**内存状态**（重启即丢失，可接受）：`background_jobs: {child_id: parent_id}`（待通知归属）、`sync_callers: {child_id: caller_id}`（同步等待链）。

| 原语 | 行为 |
| --- | --- |
| `launch_background(session, parent_id)` | 重置子会话唤醒计数、登记归属并 `start`，不 await |
| `register_background_job` / `release_background_job` | 登记、转移或撤销归属；原归属方若因此不再有未完子任务，一并结算 |
| `is_busy` / `is_ancestor` / `has_pending_jobs` | 供 `subagent` 做并发与防环校验（`is_busy` 同时用于外壳锁定） |
| `add_sync_caller` / `remove_sync_caller` | 维护同步等待链并广播 `on_running_change` |
| `rewind_session(session, ui_index)` | 回溯存档，清空队列并广播，通过 `subagent.parse_subagent_report_header()` 与 `BACKGROUND_DISPATCH_STATUSES` 移除父会话为本会话、但保留历史中已无 `async_launched` / `queued` 回执的后台归属（不结算） |

**静默结算**（`_settle_background_job`，全程无 `await`）。触发点：`runner` 收尾同步段（在队列续跑判定之后）、首拍前取消兜底、`notification` 入队但未能唤醒目标、归属被撤销或转移。

- 仍在运行（含刚被自身队列续跑）：不结算。
- 停在 `stopped` / `error` / `max_steps` / `handoff` 或任务异常退出（记 `error`）：立即结算。
- 正常完成但仍有未结算的后台子任务：暂不结算；后代完工通知唤醒它汇总后再结算。若通知因中断态或唤醒上限无法唤醒它，则按现状结算，避免悬空。

- 正常完成但队列非空（通常因达到 `MAX_AUTO_WAKES` 未消费）：协议层 `status` 维持五态封闭值 `max_steps`，在回执首行标注 `[队列中有待消费消息或子任务通知（连续自动唤醒已达上限），子会话尚未收尾]` 以区别于步数耗尽；`subagent` 空 `prompt` 续跑即可消费。
- 子会话被删除：不为它投递通知；父会话若因此结束且本应记 `completed`，改记 `stopped` 并说明结论未经汇总。

结算即移除归属，并 `submit(parent_id, {kind: "notification", child_session_id, child_title, status, content})`（`child_title` 为结算时子会话的标题），`content` 为 `<subagent_notification session_id="…" title="…" status="…">`（`title` 经 XML 属性转义）包裹的 `[系统自动投递的后台子会话状态通知]` 与正文结论。投递复用 §3.3：忙时安全边界吸纳、闲时 Idle-Wake、中断态只排队、连续自动唤醒上限 8。父会话已删除则丢弃；`clear_session_state` 同时清理相关归属。

**`kernel.run` 的静默语义**：任务结束后若会话无中断且仍有后台后代，旁观等待后代任务（不取消它们），直到它被唤醒汇总完毕。等待期间会话不在 `running_tasks` 中，但因处于 `sync_callers` 而对 `subagent` 视为忙碌。

---

## 4. 外壳事件广播与三端中断对称契约

### 4.1 监听器钩子（`kernel.add_listener`）

外壳层通过 `kernel.add_listener(on_running_change=..., on_update=..., on_delta=..., on_queue_change=..., on_retry_change=...)` 挂载异步回调，内核在各生命周期节点自动向所有外壳广播：

| 回调钩子 | 触发时机 | Web UI 消费效果示例 |
| --- | --- | --- |
| `on_running_change()` | 任务登记入 `running_tasks` 首拍，以及任务结束移出 `finally` 时 | 实时刷新左侧边栏运行指示灯与输入框/配置栏禁用态 |
| `on_update(session)` | 任务启动首帧（落盘用户提问后），以及每次 `save_messages()` 后 | 左侧边栏**立即浮现新创建的 Subagent 子会话**，并增量同步消息块 |
| `on_queue_change(session_id, queue)` | 入队、撤回、吸纳后 | 广播排队列表全量 |
| `on_retry_change(session_id, state, seq)` | 自动重试状态变化时（§2.3） | 丢弃半截流、提示正在重试 |
| `on_delta(session_id, block_type, delta, seq)` | `fetch_llm` 流式吐出增量时：`block_type` 为 `thought` / `text` 时 `delta` 是字符串，为 `tool_call` 时是 `{"index", "call_id", "name", "delta"}`（已节流） | 人类在左侧边栏点开任意运行中的主/子会话，即可实时观看流式打字输出，并通过 `seq` 与 `get_draft()` 去重对齐 |

### 4.2 三端 `interrupt` 中断状态对称消费矩阵

依托 `Session.get_interrupt()`、`Session.pop_interrupt()`（仅当末尾确为 `interrupt` 块时才安全弹出）以及 `Session.add_user_message()`（追加新消息前自动调用 `pop_interrupt()` 清理遗留中断块），所有外壳共享完全一致的状态转换逻辑：

| 场景 | Web UI（图形交互） | Subagent 工具（参数驱动） | 无头 CLI（`headless.py`） |
| --- | --- | --- | --- |
| **循环结束检查** | 末尾为 `interrupt` 时渲染提示框（`handoff` 展示接力新会话 `next_session_id` 跳转引导；其余展示「继续执行 / 点击重试」） | `get_interrupt()` 为 `None` 提取末尾 `text` 汇报；`handoff` 保留交接正文并附 `next_session_id` 接棒指引；其余返回对应 `status` 与续跑指引 | 复用 `format_subagent_result(Session.load(id))` 输出完全一致的两行头 + Markdown 正文（`status: error` 退出码 `1`，其余 `0`） |
| **原地恢复继续** | 点击按钮 ➔ `kernel.continue_session(session)`（`handoff` 且空队列时拒绝） | `session_id` 非空且 `prompt=""` ➔ `handoff` 幂等返回交接结果不启动；其余中断 `pop_interrupt()` 后启动；无中断直接返回结果 | `session_id` 非空且 `prompt` 为空 ➔ `_is_finished` 为真时幂等返回；其余 `pop_interrupt()` 后 `await kernel.run(session)` |
| **放弃恢复直接提问** | 输入框发新消息 ➔ `kernel.submit`（吸纳时自动清旧中断） | `session_id` 与 `prompt` 均非空 ➔ `add_user_message`（自动清旧中断）➔ `await kernel.run(session)` | `session_id` 与 `prompt` 均非空 ➔ `add_user_message`（自动清旧中断）➔ `await kernel.run(session)` |
