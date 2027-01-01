# Harness 会话存档与双轨消息契约

本文档记录 Harness 本地会话目录（`harness/backend/src/ms_harness/session.py`）的三件套文件布局（`meta.json`、`ui_messages.json`、`api_messages.json`）、双轨消息数据结构与上游协议兼容约定，以及基于 `rewind_to` 锚点的双轨同步回溯机制。

---

## 1. 会话目录与文件布局

所有会话（无论是人类在网页端创建的对话，还是 `subagent` 工具派生的子会话）一律平等、平铺保存在 `%LOCALAPPDATA%\ms-harness\sessions\`（即 `config.SESSIONS_DIR`，可通过环境变量 `MSH_HOME` 覆盖根目录）下，每个会话独占一个子目录，不维护任何父子引用字段：

### 1.1 `session_id` 命名与排序规范

会话目录名即 `session_id`，固定采用 **`{YYYYMMDD_HHMMSS}_{uuid4}`** 格式（例如 `20261117_205125_07f55bc3-...`）：

- `session.make_default_title()` 直接按该固定字符切片生成初始默认标题（如 `11-17 20:51 · 07f55bc3`）。
- `session.list_sessions()` 扫描所有包含 `meta.json` 的会话目录，仅读取轻量的 `meta.json` 获取标题，并按 `meta.json` 与 `ui_messages.json` 两者较大的最后修改时间（`st_mtime`）**从新到旧**排序返回。

- 单个目录读取失败（`meta.json` 损坏、缺少 `ui_messages.json` 等）时打印一行告警并跳过，不影响其他会话。

### 1.2 目录内文件职责

`meta.json`、`ui_messages.json`、`api_messages.json` 与 `http_logs/` 一律经 `_atomic_write_json()`（同目录临时文件 + `os.replace`）写入；两条消息轨之间不保证事务性。

| 路径 | 落盘方法 / 时机 | 说明 |
| --- | --- | --- |
| `meta.json` | `save_meta()`（创建、改名或更新配置时覆盖保存） | **会话元数据与配置**：平铺保存 `id`、`title`（新建时可自定义，留空用默认标题）与会话级模型/工具/环境参数 |
| `ui_messages.json` | `save_messages()`（每次消息或状态变更覆盖保存） | **前端渲染轨**：纯消息列表（`list[dict]`），供外壳界面展示思考、工具、正文与中断块 |
| `api_messages.json` | `save_messages()`（每次消息或状态变更覆盖保存） | **模型协议轨**：纯历史消息列表（`list[dict]`），供内核组装 `chat/completions` 请求 |
| `queue.json` | 由 `queue.py` 原子覆盖；队列为空时删除 | 尚未被模型吸纳的排队消息（见 kernel.md §3.3）；`copy` 的副本不继承，`delete` 随目录移除 |
| `assets/` | 首次上传、粘贴或拖入附件时创建 | 存放当前会话独立的多模态附件原文件（UTF-8 文本/代码、光栅图片、PDF、音视频），经 `save_asset_files()` 统一执行非空、`≤20 MiB`、魔数、图片完整性与 PDF 未加密且 `≤10` 页校验后重命名为 `{uuid4}{ext}`（二进制媒体采用魔数规范后缀，文本保留安全后缀或兜底 `.txt`），通过 HTTP `/sessions/{session_id}/assets/{filename}` 暴露访问 |
| `shell_outputs/` | `shell` 工具单次输出超过 `shell_max_output_chars`（默认 `50000`）触发截断时懒创建 | 按五位递增序号存放未截断的宿主机完整命令输出（如 `00001.txt`，UTF-8 无 BOM），并在截断提示中向模型返回该宿主机文件绝对路径（历史旧存档的 `pwsh_outputs/` 保留原样不迁移，可按原路径直接 `read`） |
| `http_logs/` | `save_http()`（每次收到大模型响应后按序写入） | 存放五位序号文件（如 `00001.json`），记录当次完整 `{"request": ..., "response": ...}` 原始流水 |
| `error.txt` | `save_error()`（前置校验、请求或解析响应报错时覆盖写入） | 保存最近一次异常的完整 Python 堆栈信息，便于排查报错现场 |

---

## 2. `meta.json` 结构契约

`meta.json` 作为单会话配置的唯一数据源，不引入任何嵌套层或父子关联字段：

```json
{
  "id": "20261117_205125_07f55bc3-...",
  "title": "11-17 20:51 · 07f55bc3",
  "effort": "high",
  "baseline_effort": "medium",
  "total_cost": 0.0128,
  "workspace_dir": "D:/path/to/project",
  "model": "google/gemini-4-carbon",
  "provider": "google-ai-studio/flex",
  "tools": ["read", "write", "edit", "shell", "subagent"],
  "skills": ["code-review"],
  "mcp": ["web"],
  "tool_schemas": [
    {"type": "function", "function": {"name": "read", "...": "..."}},
    {"type": "function", "function": {"name": "skill", "...": "..."}},
    {"type": "function", "function": {"name": "web__web_search", "...": "..."}}
  ],
  "system_prompt": "你是一位助手..."
}
```

- **`tools`、`skills`、`mcp` 与 `tool_schemas`（三层正交分家 + 会话级 Schema 冻结）**：三者严格按 **`tools` ➔ `skills` ➔ `mcp`** 顺序编排。`tools` 仅保存当前会话勾选的 5 个内置原语（经 `validate_tool_names()` 严格 Fail-closed 校验）；`skills` 保存当前会话启用的技能包目录名列表（默认 `[]`，旧存档缺省时无损加载为 `[]`，经 `validate_skill_names()` 严格 Fail-closed 校验，见 [skills.md](./skills.md)）；`mcp` 保存当前会话启用的 MCP Server 整组名称列表（默认 `[]`，旧存档缺省时无损加载为 `[]`，经 `validate_mcp_servers()` 严格 Fail-closed 校验，见 [mcp.md](./mcp.md)）。`Session.create()` 与 `Session.update_config()` 会在 `tools`、`skills` 或 `mcp` 变更时一次性按 `tools` ➔ `skills`（非空时生成 `skill` 专属 Schema）➔ `mcp`（过滤后的 `<server>__<tool>`）顺序合并编译并冻结为 `tool_schemas` 持久化写入 `meta.json`（保留键 `tool_schemas` 从外部调用入参过滤以防伪造；仅修改 `model` / `provider` / `effort` / `workspace_dir` / `system_prompt` 等非 `tools`/`skills`/`mcp` 字段时保持原冻结 `tool_schemas` 不变）。运行期 `Session.get_frozen_tools(modalities=...)` 直接复用冻结的 `(tool_schemas, tool_map)`（冻结键包含 `(tuple(tools), tuple(skills), tuple(mcp))`，`tool_map` 缓存键额外纳入 `workspace_dir`、`model_id` 与 `frozenset(modalities)`，而 `tool_schemas` 与模态完全解耦静态冻结），确保磁盘技能描述或外部 MCP Server 描述更新不会静默破坏当前进行中会话的请求前缀与 KV 缓存。**无损兼容历史旧存档**：磁盘上缺失 `tool_schemas`、`skills` 或 `mcp` 字段的历史旧会话在 `Session.load()` 时绝不改写磁盘，仅在内存中将缺失的 `skills` / `mcp` 视为 `[]` 并在首次执行 `get_frozen_tools()` 时按需编译冻结于内存实例。

- **`total_cost`（`float`，默认 `0.0`）**：单会话真实累计花费（美元），只增不减。新建会话与 `Session.copy()` 复制出的副本均重置为 `0.0`；加载旧会话且 `meta.json` 缺省该键（或为 `null`）时，自动从现存 `ui_messages` 的 `usage.cost` 求和初始化，一旦存在数值键则严格以 `meta.json` 为准。`rewind()` 仅截断双轨消息，**绝不减少或重置 `total_cost`**；`update_config()` 亦不会覆写它。每次请求收到 `response_body` 携带有效 `usage.cost` 时（含正常完成步、响应含 error 或工具参数 JSON 解析失败准备抛异常重试前）立即累加并落盘（防重复记账）；流式请求被用户停止（`CancelledError`）或半途断流未拿到末帧 `usage.cost`，但已捕获 `gen-...` ID 且指向 `openrouter.ai` 时，静默调用 `GET <openrouter_api_v1>/generation?id=<gen_id>`（短超时 4s）补回 `data.total_cost`。

其中思考强度统一采用 OpenRouter 7 档（`VALID_EFFORTS = ("max", "xhigh", "high", "medium", "low", "minimal", "none")`，新建默认 `DEFAULT_EFFORT = "medium"`，不再提供 `"default"` 选项），由两个平铺字符串字段协同维护：

- **`baseline_effort`**：会话创建时锁定的顶层思考强度基线，专供 `kernel.build_request()` 固定组装请求体顶层 `reasoning.effort`。`Session.create()` 收到 `None` / `""` / 历史遗留 `"default"` 时统一归一化为 `"medium"`（其余非法值直接抛 `ValueError`），写入 `meta["effort"] = meta["baseline_effort"] = effort`。仅当历史为空（`len(api_messages) == 0`）时改了 `effort` 再发首条消息才会刷新，其余情况**恒定不变**（`rewind` 同时把 `effort` 回滚到保留历史实际生效的值）。
- **`effort`**：右侧边栏当前保存的目标思考强度（专供前端表单回显，并在下一轮发送 `user` 消息时触发 `configuration_update`）。所有新建会话均持有具体 7 档基线，后续可随时在 7 档间切换；`update_config()` 拒绝不在 7 档内的非空值（含 `"default"`，抛 `ValueError`）。
- **历史旧存档无损只读兼容**：磁盘上已存在的历史旧会话若 `baseline_effort == ""`（或缺省），`Session.load()` 原样保留 `baseline_effort == ""` 与 `effort == ""`（绝不篡改磁盘存档）：`loop.py` 维持不注入 `reasoning` 字段以防击穿历史 KV 缓存；`session.update_config()` / `headless._validate_effort_lock()` / `subagent` 均对其维持不可变档保护；前端只读展示 `legacy / 未指定` 并永久禁用该下拉框。

> **设计动机：为什么本地需要多维护一个 `baseline_effort`，而不能只存一个 `effort`？**
> 1. **保存配置与发送消息存在时间差**：OpenRouter 严禁在 `messages` 中连续出现两条相邻的 `configuration_update`（直接返回 `400`）。因此用户在右侧边栏修改思考强度并点击 `✓` 保存时，不能立即写入 `api_messages`，必须先落盘暂存在 `meta.json` 中，等到真正发送下一条 `user` 消息时再延迟注入。
> 2. **顶层基线锁定与前端表单回显职责冲突**：前端加载或切换会话时仅读取 `meta.json` 与 `ui_messages.json`（不读取 `api_messages.json`）。若只存一个 `effort` 字段：更新它会导致下一轮请求体顶层 `reasoning.effort` 跟着改变而击穿历史 KV 缓存；不更新它则用户保存后一旦刷新或切换会话，右侧边栏下拉框就会丢失刚保存的档位并跳回初始值。因此拆分为 `baseline_effort`（锁死顶层协议基线，绝不随编辑改动）与 `effort`（记录表单当前档位，驱动下一轮变档），注意 `baseline_effort` 仅存在于本地存档中，不会出现在发往 OpenRouter 的请求字段名里。
> 3. **场外强改基线应急技巧**：对于不支持 `configuration_update` 的模型，若确需在已有历史中强行切换顶层思考强度（接受 KV 缓存失效），可直接手动编辑对应会话 `meta.json` 中的 `baseline_effort` 与 `effort` 为同一目标值后重新点击加载会话生效，无需重启 `msh`。

---

## 3. `ui_messages.json` 结构契约（前端渲染轨）

`ui_messages.json` 顶层直接为 JSON 数组（`list[dict]`）。注意：**数组内不存储 `system` 消息**（网页顶置的 System 卡片由前端直接读取 `meta.system_prompt` 独立渲染）。

### 3.1 消息角色结构

| `role` | 写入时机 | 字段结构 | 说明 |
| --- | --- | --- | --- |
| `user` | 每轮调用 `add_user_message()` 追加一条 | `role`, `content` (`str`), `rewind_to` (`int`), `assets` (`list[dict]`, 可选) | `rewind_to` 记录追加前 `api_messages` 的长度；若有附件，`assets` 元素为 `{"saved_name": str, "orig_name": str}` |
| `assistant` | 紧跟每条 `user` 消息一并初始化占位 | `role`, `blocks` (`list[dict]`), `usage` (`dict`, 可选，见 §3.3) | 单轮 Agent 多步循环产生的所有思考、工具调用、正文与中断状态均按序追加进同一个 `blocks` 数组 |

排队消息经 `add_queued_messages(items)` 写入：多条连续 `user` 消息后只接**一个** `assistant` 占位（末尾无任何 block 且无 `usage` 的旧占位会先移除）。这些条目额外带 `client_id`（队列项 `id`）；通知项另带 `kind: "subagent_notification"`、`child_session_id`、`child_title`（投递时的子会话标题快照，旧存档无此字段）、`status`，协议轨中仍是普通 `role: "user"` 文本。后台子会话完工通知即此类条目（`status` 为 `completed` / `handoff` / `max_steps` / `error` / `stopped`，`content` 为 `<subagent_notification …>` 报文，见 kernel.md §3.4）；父子归属只存内存，不写 `meta.json`。无法读取或损坏的附件在协议轨降级为 `[附件读取失败: <orig_name>]`。

### 3.2 `assistant.blocks` 四类内容块与中断接口契约

内核 `kernel.py` 写入与前端 `message-list.ts` 渲染严格对齐以下 4 种 `block.type`：

| `type` | 必填字段 | 可选字段 | 契约与渲染说明 |
| --- | --- | --- | --- |
| `thought` | `content` (`str`) | `seconds` (`int`) | 模型思考过程；流式模式下记录思考耗时秒数 `seconds`，非流式模式省略 |
| `text` | `content` (`str`) | 无 | 模型回复正文；Web UI 直接按 Markdown + MathJax 渲染，`subagent` 工具提取最后一个 `text` 块作为最终结论汇报 |
| `tool` | `call_id` (`str`), `name` (`str`), `args` (`dict`), `result` (`str`), `status` (`"running"` \| `"completed"` \| `"failed"` \| `"cancelled"`) | 无 | 工具执行前先落 `running` 块，完成后原地更新 `status` 与 `result` |
| `interrupt` | `reason` (`"max_steps"` \| `"stopped"` \| `"error"` \| `"handoff"`) | `detail` (`str`), `next_session_id` (`str`), `next_title` (`str`) | 仅可能出现在末尾 `assistant` 消息的最后一项，标记本轮循环暂停原因；`handoff` 附带静态创建的接力新会话 `next_session_id` 与 `next_title` |

围绕末尾 `interrupt` 块，`Session` 提供以下安全操作约定：

- **`get_interrupt() -> dict | None`**：检查末尾消息是否为 `assistant` 且最后一个 block 为 `type == "interrupt"`，是则返回该字典，否则返回 `None`。
- **`pop_interrupt() -> dict | None`**：仅在 `get_interrupt()` 非空时弹出末尾中断块并落盘（防止无按钮约束的 Subagent 或 CLI 误删正常正文块）。
- **放弃恢复自动清理**：`add_user_message()` 在追加新提问开头会自动调用一次 `pop_interrupt()`，收起上一轮未恢复而遗留的旧中断块。
- **静态预装接力首轮（`Session.seed_closed_turn` 与 `handoff.create_handoff_session`）**：自动交接时在存储层完整克隆原会话 `model`、`provider`、`tools`（拷贝）、`skills`（拷贝）、`mcp`（拷贝）、`workspace_dir`、`system_prompt`（正常 7 档会话将 `baseline_effort` 与 `effort` 一步对齐为原会话当前目标 `effort`；历史旧存档 `baseline_effort == ""` 则维持双 `""` 原样以免向旧模型突然注入 `reasoning`；默认标题生成新默认标题，自定义标题按 `"标题 (2)"` / `"标题 (3)"` 优雅递增无叠罗汉），通过 `extract_file_operations(source.api_messages, source.ui_messages)`（优先依据 `ui_messages` 结构化 `status == "completed"` 判定，缺失映射时回退共享常量）提取文件足迹，经 `seed_closed_turn()` 在双轨预装第 0 条 `user`（`rewind_to: 0`，含 `<handoff_context source_session_id="...">` 与文件足迹）与第 1 条闭合 `assistant` 确认文本并原子落盘，不自动启动运行。

### 3.3 `assistant.usage` 回合用量

每完成一步 LLM 请求且响应带 `usage` 时，内核经 `usage.accumulate_usage()` 增量更新，随本步内容块一起落盘广播。之后被停止或报错，已完成步骤的消耗保留；继续执行时在原值上累加。失败或被重试的请求不写入 `assistant.usage`，但若响应携带 `usage.cost`（或取消/断流后经 `/generation` 回填）仍会累加至 `meta.json` 的 `total_cost`。旧存档与尚无任何响应的回复没有此字段。回溯随消息一起删除 `assistant.usage`，但**不回退 `meta.json` 的 `total_cost`**。

| 字段 | 多步口径 |
| --- | --- |
| `steps` | 计入的步数 |
| `completion_tokens` / `total_tokens` / `reasoning_tokens` | 各步累加 |
| `cost`（美元） | 各步累加；上游从未给出时省略 |
| `prompt_tokens` / `cached_tokens` | 最新值 |
| `context_tokens` | 仅末步 `prompt_tokens + completion_tokens`，即当前上下文占用 |
| `model` / `provider` | 最新有效值；会话显式配置了 `meta.provider`（已 `allow_fallbacks: false` 硬锁）时优先保留配置代码参数（如 `google-ai-studio/flex`），留空自动路由时经 `catalog.resolve_provider_slug()` 将 OpenRouter 展示名映射为 API `slug`（如 `"Moonshot AI" -> "moonshotai"`，离线或未命中保留原值） |

子会话的用量记在子会话自己的消息里，不并入父会话。

---

## 4. `api_messages.json` 结构契约（模型协议轨）

`api_messages.json` 顶层直接为 `chat/completions` 历史消息数组（不含顶置 `system_prompt`；发请求时由 `kernel.py` 在内存中动态顶置 `meta.system_prompt`）。为屏蔽不同上游模型与网关的协议差异，写入时遵循以下五条约定：

1. **五模态用户附件编码与引用块拼装**（阈值与格式严格对标业界实证标准）：
   - **UTF-8 文本 / 代码附件**（参考 **Google Gemini CLI** `REF_CONTENT_HEADER` / `Content from @...` 模板）：与用户 `prompt` 合并进 `user_content` 首个 `text` 块，采用 `--- Content from referenced files ---` / `Content from @<orig_name> (path: <asset_abs_posix_path>):` / `--- End of content ---` 包裹；单文件超 `READ_MAX_CHARS = 50000` 字符时截断并附宿主机绝对路径提示 `read` 分页续读（`.ts` / `.svg` / `.html` 等均按文本处理，绝不误判）。
   - **光栅图片**（参考 **Anthropic Claude Vision / Claude Code**）：原字节落盘 `assets/`，送入协议轨时经 `encode_image_bytes()` 等比缩放至 `1568×1568` 框内编码为 WebP Base64 Data URL（`image_url`，`detail: "auto"`）。
   - **PDF 文档**（参考 **Anthropic Claude Code `Read`**）：入队校验未加密且 `≤10` 页（`>10` 页在 `save_asset_files()` 直接 Fail-closed 拒绝并引导放入工作区用 `read(path, pages="1-20")` 分页读取），以 OpenRouter 原生 `type: "file"`（`data:application/pdf;base64,...`）直传，不挂载任何 OCR 插件。
   - **音频与视频**（参考 **Google Gemini CLI & OpenCode** `20 MiB` 单文件硬上限 + 魔数识别零转码直传）：音频封装为 OpenRouter `type: "input_audio"`（纯 Base64 无 `data:` 前缀 + `format`）；视频封装为 `type: "video_url"`（`data:<mime>;base64,...`）。
   - **宿主机路径溯源**：每个二进制多媒体附件（图片 / PDF / 音频 / 视频）前均前置一条 `{"type": "text", "text": "[用户附件: <orig_name> | path: <asset_abs_posix_path>]"}`，便于主 Agent 或被委派的 `subagent` 按需用 `read` 访问原文件。
2. **思考签名原样回传（`reasoning_details`）**：当上游响应的 `message` 中包含 `reasoning_details`（如 Gemini `google-vertex/global` 渠道触发工具调用时附带的加密思考签名）时，原封不动存入该条 `assistant` 消息并在后续轮次带回，防止上游校验失败断流。
3. **工具返回值 JSON 对象包裹**：`role: "tool"` 消息的 `content` 统一包裹为 `json.dumps({"result": tool_result.result})`，避免以 `[` 或 `{` 开头的纯文本（如 `pyproject.toml`）被 OpenRouter / Gemini 协议转换器误当作 JSON 解析而截断丢失；`ui_messages` 中的 `tool.result` 则保留原始纯文本以保证阅读体验。
4. **工具多模态结果借道 `user` 消息**：主流接口不支持在 `role: "tool"` 中直接回传多媒体块；当一轮所有 `tool_calls` 闭合后，若工具产出了 `pending_user_content`（如 `read` 读取光栅图片、PDF、音频或视频），统一追加一条 `role: "user"` 消息携带这些多模态块供模型下一轮查看（若后续切换为不支持对应模态的模型，请求发送前由 `loop.py` 调用 `llm.strip_unsupported_modalities()` 在内存请求副本中动态替换为占位文本，不修改磁盘上的 `api_messages.json`）。
5. **思考强度中途变档延迟注入（`configuration_update`）**：OpenRouter 禁止出现连续两条相邻的 `configuration_update` 消息。因此保存配置（`update_config`）时仅更新 `meta.effort` 而不写消息轨；待真正调用 `add_user_message()` 发送下一条提问时，逆序扫描 `api_messages` 推导当前已生效的 `active_effort`（无记录则取 `baseline_effort`）。若目标 `effort` 发生变化：当 `api_messages` 为空时直接刷新 `meta.baseline_effort`；当 `api_messages` 非空时，在本轮 `user` 消息紧前面插入一条 `{"role": "system", "content": "", "configuration_update": {"reasoning": {"effort": "<target_effort>"}}}`（`ui_messages` 不展示该协议控制消息）。

---

## 5. 双轨对齐与对话回溯（`rewind`）

由于单轮多步工具调用会在 `api_messages` 中产生多组 `assistant` ➔ `tool`（及借道 `user`）消息、中途变档会插入协议轨专属的 `configuration_update` 消息，且 `interrupt` 块仅存于 `ui_messages` 中，`ui_messages` 与 `api_messages` 的数组长度**并非 1:1 对应**。

### `rewind_to` 锚点截断机制

1. **打锚点**：每次调用 `Session.add_user_message()`（`add_queued_messages()` 对每条消息同样逐条记录，回溯到任意一条都精确截断）（清理旧中断块之后、**按需插入本轮 `configuration_update` 与追加 `user` 消息之前**），将当前 `len(self.api_messages)` 记录到该条 UI `user` 消息的 `"rewind_to"` 字段中。
2. **双轨同步截断**：当触发 `Session.rewind(ui_index)` 时，读取目标 `user` 消息的 `rewind_to` 索引并同步切片落盘：
   - `self.ui_messages = self.ui_messages[:ui_index]`
   - `self.api_messages = self.api_messages[:rewind_to]`

3. **回滚思考强度**：`meta.effort` 设为保留的 `api_messages` 中最后一条 `configuration_update` 的值，没有则取 `baseline_effort`，并落盘 `meta.json`。

由此，该轮提问（连同其可能附带的 `configuration_update` 控制消息）及之后产生的所有模型回复、工具调用与多模态借道消息在两条轨道上被精确抹除，同时原提问的文本与 `assets` 返回前端回填至输入框。队列与后台归属的清理由 `kernel.rewind_session()` 负责（见 kernel.md §3.4）。
