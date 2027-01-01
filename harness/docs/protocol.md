# Harness Web UI 外壳与通信协议契约

本文档记录 Web UI 后端外壳 `harness/backend/src/ms_harness/webui.py` 的服务托管、内核事件挂载与前后端 WebSocket 通信协议。前端视图架构见 [前端架构与视图规范](./frontend.md)。

---

## 1. Web 外壳架构概览

### 1.1 单端口托管与内核事件挂载（`webui.py`）

`webui.py` 利用 `websockets` 库的 `process_request` 钩子，在同一个端口上同时提供 HTTP 静态资源服务和 WebSocket 实时双向通信。带 `Upgrade: websocket` 头的请求不限路径（前端使用 `/ws`，`/` 同样可用）。对于 WebSocket 升级请求，若携带 `Origin` 请求头，仅允许 hostname 为 `localhost`、`127.0.0.1` 或 `::1`（任意端口）的来源，其余外域 `Origin` 直接返回 `403 Forbidden` 拒绝握手（无 `Origin` 头的非浏览器客户端正常放行）。

后端不私有维护会话运行状态，而是统一调用 `kernel.is_busy` / `kernel.submit` / `kernel.continue_session` / `kernel.stop`，并在模块加载时通过 `kernel.add_listener()` 挂载广播回调，使人类对话与 `subagent` 派生的子会话在网页端拥有 100% 一致的实时体验：

- `on_running_change` ➔ 向所有在线连接广播 `running_state`；
- `on_update(session)` ➔ 向所有在线连接广播 `messages`（同步最新会话列表与消息块）；
- `on_queue_change(session_id, queue)` ➔ 广播 `queue_state`；
- `on_delta(session_id, block_type, delta, seq)` ➔ 向所有在线连接广播带单调序号 `seq` 的 `stream_delta`；
- `on_retry_change(session_id, retry, seq)` ➔ 广播 `retry_state`。

### 1.2 静态托管与访问边界

HTTP 请求路径先剥离 `?query` 再做百分号解码，所有响应统一携带 `X-Content-Type-Options: nosniff`。前端站点静态资源（`webdist/`）的 `Content-Type` 取自 `webui.py` 内的显式映射表（不依赖系统注册表）；会话附件（`/sessions/{session_id}/assets/{filename}`）则统一复用 `tools/media.py::detect_media()` 按文件二进制魔数精确判定 `Content-Type`：

| 路径 | 映射目标 | 规则 |
| --- | --- | --- |
| `/`、`/<file>` | 包内 `webdist/`（`harness/frontend` 的 `npm run build` 产物） | 越出目录或文件不存在回 `404`；`index.html` 未构建时，`/` 与 `/index.html` 回 `200` 构建引导页 |
| `/sessions/{session_id}/assets/{filename}` | 会话附件目录 | 唯一放行的会话内容。所有合法 UTF-8 文本附件（含 `.html` / `.svg` / `.js` / `.ts` / `.py` / `.md` 等）一律返回 `text/plain; charset=utf-8`（配合 `nosniff`，杜绝同源脚本执行且支持新标签页直接阅读源码）；已识别的五模态二进制媒体（5 种光栅图 `image/*`、`application/pdf`、主流 `audio/*` 与 `video/*`）返回精确 MIME 且**不施加 `Content-Security-Policy: sandbox`**（避免 Chromium 拦截内置 PDFium 阅读器与原生音视频播放器）；未知二进制兜底返回 `application/octet-stream` 并施加 `Content-Security-Policy: sandbox` 与 `Content-Disposition: attachment` |
| 其余 `/sessions/...` | 无 | `meta.json`、`api_messages.json`、`http_logs/`、`shell_outputs/` 等一律 `403`；目录穿越回 `403` 或 `404` |

---

## 2. 前后端 WebSocket 通信协议

### 2.1 收发入口约定

前后端统一通过封装函数隐藏 JSON 序列化细节，业务层直接读写原生 Python `dict` 或 TypeScript 对象。后端通过 `webui_clients` 集合维护在线连接，区分**单发**与**广播**：

| 端 | 所在文件 | 发送函数 | 接收函数 | 业务层数据类型 |
| --- | --- | --- | --- | --- |
| **后端 (Python)** | `harness/backend/src/ms_harness/webui.py` | `send_to_frontend(websocket, data)`（单发）<br>`broadcast_to_frontend(data)`（向 `webui_clients` 广播） | `receive_from_frontend(websocket)` | `dict` |
| **前端 (TS)** | `harness/frontend/src/ws.ts`（类型见 `protocol.ts`） | `createSocket(...).send(message)` | `onMessage(message)` 回调 | `ClientMessage` / `ServerMessage` |

### 2.2 命名规范与语义边界

所有消息均通过顶层 `"type"` 字段标识类型，字段名统一采用 **`snake_case`**，按方向与语义分为三类语法格式：

1. **动作请求（前端 ➔ 后端）**：**`<动词原形>_<目标名词>`**（如 `load_session`）。
2. **完成回执（后端 ➔ 前端，单发）**：**`<目标名词>_<动词过去分词>`**（如 `session_loaded`）。
3. **状态同步（后端 ➔ 前端，广播/单发）**：**`<状态名词>`**（如 `running_state`）。

核心目标名词严格区分静态存档与动态运行：
- **`session`（会话存档）**：指代持久化的会话档案与历史记录本身（`init_session`、`load_session`、`copy_session`、`rename_session`、`delete_session`、`rewind_session`）。
- **`chat`（问答运行）**：指代会话内部单轮对话的动态执行流（`submit_chat`、`stop_chat`、`continue_chat`、`withdraw_queued`）。

### 2.3 消息类型全量清单

#### 前端 ➔ 后端：动作请求

| `type` | 触发时机 | 附带字段（除 `type` 外） | 对应后端响应 |
| --- | --- | --- | --- |
| `init_session` | 点击左侧「+ 新建对话」重置界面 | 无 | `init_state` |
| `load_session` | 点击左侧历史会话，或断线重连恢复当前会话 | `session_id` | `session_loaded` |
| `copy_session` | 点击左侧会话菜单中的「复制」 | `session_id` | `session_copied` |
| `rename_session` | 点击左侧会话菜单中的「重命名」并确认新标题 | `session_id`, `title` | `session_renamed` |
| `delete_session` | 点击左侧会话菜单中的「删除」并确认 | `session_id` | 销毁该会话活跃 MCP 子进程/HTTP 会话并删除目录，广播 `session_deleted` |
| `rewind_session` | 点击用户消息旁的 `↩` 撤销此条及之后的对话 | `session_id`, `ui_index` | `session_rewound` |
| `submit_chat` | 发送消息（含文本或五模态附件），**运行中可用** | `session_id`, `content`, `files`（后端经 `save_asset_files()` 统一执行非空、`≤20 MiB`、魔数识别、图片完整性与 PDF 未加密且 `≤10` 页校验，失败回 `error` 且文案以 `附件无法解析: ` 开头供前端草稿回退）, `client_id`（可选，作为队列项 `id`）, `config`（仅新会话首条携带；`config.tools` 经 `validate_tool_names()` 仅校验 5 内置原语，`config.skills` 经 `validate_skill_names()` 仅校验全局可用技能，`config.mcp` 经 `validate_mcp_servers()` 仅校验 `mcp.json` 已注册 Server，非法/重复/未知一律回 `error`）, `title`（可选，仅新会话生效；留空用默认标题） | 新会话首条先回 `session_loaded`（目录无效回 `workspace_error`，配置校验失败回 `error`）；消息入队后广播 `queue_state`，空闲则启动并广播 `running_state`、`messages`、`stream_delta` |
| `withdraw_queued` | 撤回尚未被吸纳的排队消息 | `session_id`, `item_id` | `queue_withdrawn`（成功时另广播 `queue_state`） |
| `stop_chat` | 运行中点击 `⏹` 停止按钮 | `session_id` | 调用 `kernel.stop()`，触发 `messages` 与 `running_state` |
| `continue_chat` | 点击中断提示框的「继续执行 / 点击重试」 | `session_id` | 弹出末尾中断块（或在无中断但队列非空时）启动内核，触发 `running_state`、`messages`、`stream_delta`；停在 `handoff` 且空队列时返回 `error` 提示切换至接力新会话或发新消息追问 |
| `update_config` | 右侧边栏编辑当前会话配置后点击保存 | `session_id`, `config`（`config.tools` 仅校验 5 内置原语，`config.skills` 仅校验全局可用技能，`config.mcp` 仅校验 `mcp.json` 已注册 Server，非法/重复/未知一律回 `error`）, `title`（可选；也接受 `config.title`，顶层优先；传空串恢复默认标题，缺省不改） | `config_updated`（目录不存在回 `workspace_error`，配置校验失败回 `error`） |
| `open_app_dir` | 打开应用目录（`.env` / `config.yaml` / `mcp.json` 等所在处） | 无 | 无（系统资源管理器打开；失败回 `error`） |
| `reload_agents` | 浏览器窗口重新获得焦点（`focus` 事件） | 无 | 清理活跃 MCP 子进程/HTTP 会话与发现缓存，重读预设、可用 `skills` 与 MCP 列表并回 `agents_updated` |

**忙碌锁定**：`copy_session`、`rename_session`、`delete_session`、`update_config`、`rewind_session`、`continue_chat` 在目标 `kernel.is_busy()` 时一律回 `error`。

#### 后端 ➔ 前端：完成回执

`session_copied`、`session_renamed`、`session_deleted`、`session_rewound`、`config_updated` 广播给所有连接，其余单发给请求方。

| `type` | 发送时机 | 附带字段（除 `type` 外） |
| --- | --- | --- |
| `session_loaded` | `load_session` 读取完毕，或新会话首条 `submit_chat` 创建会话后 | `session_id`, `meta`, `messages`（UI 消息数组）, `total_cost`（`float`，持久化单会话累计花费）, `sessions`, `draft`（`{"thought": str, "text": str, "tool_calls"?: [{"index": int, "call_id": str, "name": str, "args_text": str}]} \| None`）, `draft_seq`（`int`）, `retry`（`{"attempt": int, "max_attempts": int} \| None`，正在自动重试时非空）, `queue`（待处理队列项数组）, `context_length`（`int \| None`，会话模型的上下文窗口）, `handoff_limit`（`int`，自动交接生效水位，`0` 表示关闭）, `pricing_cliff`（`int \| None`，长上下文涨价悬崖阈值） |
| `queue_withdrawn` | 处理 `withdraw_queued` 后 | `session_id`, `item_id`, `ok`（已消费或不存在为 `false`）, `item`（仅成功时，含原文与附件） |
| `session_copied` | `copy_session` 复制会话目录并生成新标题后 | `sessions` |
| `session_renamed` | `rename_session` 更新会话标题并落盘后 | `sessions` |
| `session_deleted` | `delete_session` 清理本地会话目录后 | `session_id`, `sessions` |
| `session_rewound` | `rewind_session` 截断双轨历史并落盘后（随后广播空 `queue_state`） | `session_id`, `messages`, `total_cost`（回溯不回退）, `content`（回填输入框的原文本）, `assets`（原附件）, `meta`, `sessions`；发给其他连接的副本中 `content` 为 `""`、`assets` 为 `[]` |
| `config_updated` | `update_config` 校验通过并保存配置后 | `session_id`, `meta`, `total_cost`, `sessions`, `context_length`, `handoff_limit`, `pricing_cliff` |
| `agents_updated` | `reload_agents` 清理活跃 MCP 子进程/HTTP 会话与发现缓存、重新读取 Agent 预设列表、可用技能清单与 MCP Server 元数据后 | `agents`, `skills`（`list[str]`，来自单一全局 `skills_dir` 的可用技能名列表，未配置或无技能时为 `[]`；发现异常时降级为 `[]` 并紧随一条 `request_type: "reload_agents"` 的 `error`）, `mcp_servers`（`[{"name": str, "tool_count": int}]`，未配置 `mcp.json` 时为 `[]`；配置或发现异常时降级为 `[]` 并紧随一条 `request_type: "reload_agents"` 的 `error`） |

#### 后端 ➔ 前端：状态同步

| `type` | 发送方式 | 发送时机 | 附带字段（除 `type` 外） |
| --- | --- | --- | --- |
| `init_state` | 单发 | WebSocket 连接刚建立时，或收到 `init_session` 时 | `agents`, `tools`（内置工具名列表 `BUILTIN_TOOLS`，5 原语）, `skills`（`list[str]`，来自全局 `skills_dir` 的可用技能名列表；发现异常时降级为 `[]` 并紧随一条 `request_type: "init_state"` 的 `error`）, `mcp_servers`（`[{"name": str, "tool_count": int}]`，来自 `MSH_HOME/mcp.json` 发现元数据；配置或发现异常时降级为 `[]` 并紧随一条 `request_type: "init_state"` 的 `error`）, `sessions`, `running_sessions`（忙碌会话）。`agents.yaml` 无法解析时 `agents` 为 `[]`，并紧随一条 `request_type: "reload_agents"` 的 `error` |
| `messages` | 广播 | 内核触发 `on_update`（会话首帧进入循环及每次 `save_messages()` 后） | `session_id`, `data`（UI 消息数组）, `total_cost`, `sessions`；另带 `draft`（结构同 `session_loaded.draft`，此时只剩尚未转正的工具调用，否则为 `null`），客户端以它替换本地草稿 |
| `context_length` | 广播 | 快照发出时模型目录尚未拉取：后台线程拉取成功后补发（非 OpenRouter、离线或窗口未知时不发） | `session_id`, `model`, `context_length`, `handoff_limit`, `pricing_cliff` |
| `queue_state` | 广播 | 队列入队、撤回、被吸纳时 | `session_id`, `queue`（全量，项结构见 kernel.md §3.3） |
| `stream_delta` | 广播 | 内核触发 `on_delta`（流式输出思考或正文增量时） | `session_id`, `block_type`（`"thought"` \| `"text"` \| `"tool_call"`）, `delta`, `seq`（单调递增序号 `int`）；`tool_call` 另带 `index`, `call_id`, `name`，`delta` 为参数 JSON 片段（60ms 合并） |
| `retry_state` | 广播 | LLM 请求进入自动重试、或重试状态结束时 | `session_id`, `retry`（同 `session_loaded.retry`；非空表示此前的流式草稿作废）, `seq`（已发出增量的最大序号） |
| `running_state` | 广播 | 内核触发 `on_running_change`（`running_tasks` 或 `sync_callers` 变化时） | `running_sessions`（忙碌会话） |
| `workspace_error` | 单发 | 新会话首条 `submit_chat` 或 `update_config` 校验工作区目录不存在时 | `message` |
| `error` | 单发 | 客户端请求被拒绝时（运行中操作、缺少参数、目标会话不存在等） | `request_type`, `message`；`load_session` 因会话不存在或存档损坏失败时另带 `session_id` |
