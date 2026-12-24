# Harness Web UI 外壳与前端视图契约

本文档记录 Harness Web UI 外壳（后端 `src/ms_toolbox/harness/webui.py` 与零构建前端 `src/ms_toolbox/harness/site/`）的服务托管与内核事件挂载机制、前后端 WebSocket 通信协议、四大区域 CSS/JS 隔离规范，以及消息流增量渲染机制。

---

## 1. Web 外壳架构概览

### 1.1 单端口托管与内核事件挂载（`webui.py`）

`webui.py` 利用 `websockets` 库的 `process_request` 钩子，在同一个端口上同时提供 HTTP 静态资源服务（映射 `site/` 前端文件与 `/sessions/{session_id}/assets/` 会话图片）和 WebSocket 实时双向通信。对于 WebSocket 升级请求，若携带 `Origin` 请求头，仅允许 hostname 为 `localhost`、`127.0.0.1` 或 `::1`（任意端口）的来源，其余外域 `Origin` 直接返回 `403 Forbidden` 拒绝握手（无 `Origin` 头的非浏览器客户端正常放行）。

后端不私有维护会话运行状态，而是统一调用 `kernel.is_running` / `kernel.submit` / `kernel.continue_session` / `kernel.stop`，并在模块加载时通过 `kernel.add_listener()` 挂载广播回调，使人类对话与 `subagent` 派生的子会话在网页端拥有 100% 一致的实时体验：

- `on_running_change` ➔ 向所有在线连接广播 `running_state`；
- `on_update(session)` ➔ 向所有在线连接广播 `messages`（同步最新会话列表与消息块）；
- `on_queue_change(session_id, queue)` ➔ 广播 `queue_state`；
- `on_delta(session_id, block_type, delta, seq)` ➔ 向所有在线连接广播带单调序号 `seq` 的 `stream_delta`。

### 1.2 零构建前端四大区域 1:1 映射（`site/`）

前端不引入任何打包器或第三方 UI 框架，直接按页面顶层业务区域将 HTML 顶层 ID、CSS 样式文件与原生 ES Module（`type="module"`）做 **1:1 同名拆分**：

| 区域职责 | `index.html` 顶层选择器 | 样式文件（`site/css/`） | 视图模块（`site/js/`） |
| --- | --- | --- | --- |
| **全局骨架与总控入口** | `body` / `.main-content` | `base.css` | `main.js` |
| **左边栏：对话管理** | `#left-sidebar` | `left-sidebar.css` | `left-sidebar.js` |
| **中间上部：消息展示流** | `#message-list` | `message-list.css` | `message-list.js` |
| **中间下部：输入与附件栏** | `#chat-box` | `chat-box.css` | `chat-box.js` |
| **右边栏：当前对话设置** | `#right-sidebar` | `right-sidebar.css` | `right-sidebar.js` |

> 注：第三方离线渲染库（`markdown-it`、`texmath`、`mathjax4`）独立存放于 `site/assets/` 下，由 `index.html` 通过 `<script defer>` 全局加载。

---

## 2. 前后端 WebSocket 通信协议

### 2.1 收发入口约定

前后端统一通过封装函数隐藏 JSON 序列化细节，业务层直接读写原生 Python `dict` 或 JavaScript `Object`。后端通过 `webui_clients` 集合维护在线连接，区分**单发**与**广播**：

| 端 | 所在文件 | 发送函数 | 接收函数 | 业务层数据类型 |
| --- | --- | --- | --- | --- |
| **后端 (Python)** | `src/ms_toolbox/harness/webui.py` | `send_to_frontend(websocket, data)`（单发）<br>`broadcast_to_frontend(data)`（向 `webui_clients` 广播） | `receive_from_frontend(websocket)` | `dict` |
| **前端 (JS)** | `src/ms_toolbox/harness/site/js/main.js` | `sendToBackend(data)` | `receiveFromBackend(event)` | `Object` |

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
| `delete_session` | 点击左侧会话菜单中的「删除」并确认 | `session_id` | `session_deleted` |
| `rewind_session` | 点击用户消息旁的 `↩` 撤销此条及之后的对话 | `session_id`, `ui_index` | `session_rewound` |
| `submit_chat` | 发送消息（含文本或图片附件），**运行中可用** | `session_id`, `content`, `files`, `client_id`（可选，作为队列项 `id`）, `config`（仅新会话首条携带） | 新会话首条先回 `session_loaded`（目录无效回 `workspace_error`）；消息入队后广播 `queue_state`，空闲则启动并广播 `running_state`、`messages`、`stream_delta` |
| `withdraw_queued` | 撤回尚未被吸纳的排队消息 | `session_id`, `item_id` | `queue_withdrawn`（成功时另广播 `queue_state`） |
| `stop_chat` | 运行中点击 `⏹` 停止按钮 | `session_id` | 调用 `kernel.stop()`，触发 `messages` 与 `running_state` |
| `continue_chat` | 点击中断提示框的「继续执行 / 点击重试」 | `session_id` | 弹出末尾中断块（或在无中断但队列非空时）启动内核，触发 `running_state`、`messages`、`stream_delta` |
| `update_config` | 右侧边栏编辑当前会话配置后点击保存 | `session_id`, `config` | `config_updated`（目录不存在回 `workspace_error`；若变更工作区或取消勾选 `bash` 且存在活跃容器则自动销毁容器） |
| `pick_dir` | 右侧边栏点击 `...` 选择工作区文件夹 | 无 | 选中目录后回 `dir_picked` |
| `open_settings` | 点击左侧底部 `⚙ 设置` 打开 `config.yaml` | 无 | 无（直接调用系统默认编辑器） |
| `open_agents` | 点击右侧 `agent` 栏 `⚙` 打开 `agents.yaml` | 无 | 无（直接调用系统默认编辑器） |
| `reload_agents` | 浏览器窗口重新获得焦点（`focus` 事件） | 无 | `agents_updated` |

#### 后端 ➔ 前端：完成回执（单发）

| `type` | 发送时机 | 附带字段（除 `type` 外） |
| --- | --- | --- |
| `session_loaded` | `load_session` 读取完毕，或新会话首条 `submit_chat` 创建会话后 | `session_id`, `meta`, `messages`（UI 消息数组）, `sessions`, `draft`（`{"thought": str, "text": str} \| None`）, `draft_seq`（`int`）, `queue`（待处理队列项数组） |
| `queue_withdrawn` | 处理 `withdraw_queued` 后 | `session_id`, `item_id`, `ok`（已消费或不存在为 `false`）, `item`（仅成功时，含原文与附件） |
| `session_copied` | `copy_session` 复制会话目录并生成新标题后 | `sessions` |
| `session_renamed` | `rename_session` 更新会话标题并落盘后 | `sessions` |
| `session_deleted` | `delete_session` 清理容器与本地会话目录后 | `session_id`, `sessions` |
| `session_rewound` | `rewind_session` 截断双轨历史并落盘后 | `session_id`, `messages`, `content`（回填输入框的原文本）, `sessions` |
| `config_updated` | `update_config` 校验通过并保存配置后 | `session_id`, `meta` |
| `dir_picked` | `pick_dir` 系统文件夹选择框返回有效路径后 | `path` |
| `agents_updated` | `reload_agents` 重新读取 Agent 预设列表后 | `agents` |

#### 后端 ➔ 前端：状态同步

| `type` | 发送方式 | 发送时机 | 附带字段（除 `type` 外） |
| --- | --- | --- | --- |
| `init_state` | 单发 | WebSocket 连接刚建立时，或收到 `init_session` 时 | `agents`, `tools`（内置工具名列表 `BUILTIN_TOOLS`）, `sessions`, `running_sessions` |
| `messages` | 广播 | 内核触发 `on_update`（会话首帧进入循环及每次 `save_messages()` 后） | `session_id`, `data`（UI 消息数组）, `sessions` |
| `queue_state` | 广播 | 队列入队、撤回、被吸纳时 | `session_id`, `queue`（全量，项结构见 kernel.md §3.3） |
| `stream_delta` | 广播 | 内核触发 `on_delta`（流式输出思考或正文增量时） | `session_id`, `block_type`（`"thought"` \| `"text"`）, `delta`, `seq`（单调递增序号 `int`） |
| `running_state` | 广播 | 内核触发 `on_running_change`（任务加入或退出 `running_tasks` 时） | `running_sessions` |
| `workspace_error` | 单发 | 新会话首条 `submit_chat` 或 `update_config` 校验工作区目录不存在时 | `message` |
| `error` | 单发 | 客户端请求被拒绝时（运行中操作、缺少参数、目标会话不存在等） | `request_type`, `message` |

---

## 3. CSS 样式分层与 JS 单向数据流

### 3.1 原生 CSS Nesting 作用域隔离

- **`base.css`**：仅存放三栏视口 Flex 骨架、左右侧边栏共用折叠样式（`.sidebar`）以及跨区域通用原子组件（`.icon-btn`、`.asset-item`、`[hidden]`）。
- **区域同名 CSS**：4 个区域样式文件的全部规则均包裹在各自唯一的顶层 ID 选择器内部（如 `#left-sidebar { ... }`），借助浏览器原生 CSS Nesting 避免跨区类名污染。

### 3.2 Coordinator 总控单向数据流（`main.js`）

- **模块边界禁令**：仅 `main.js` 持有 WebSocket 实例（`ws`）与核心共享状态（`currentSessionId`、`sessionList`、`runningSessions`）。4 个视图模块仅操作自身顶层容器内的 DOM，**严禁直接调用 WebSocket，也严禁视图模块之间相互 `import`**。
- **事件向上，数据向下**：各视图模块通过唯一的 `initXxx({ onAction... })` 将用户交互向上汇报给 `main.js`；`main.js` 收到后端消息后经防串台校验（`msg.session_id === currentSessionId`），单向调用子视图的 `renderXxx` / `updateXxx` / `setXxx` 更新界面。

---

## 4. `#message-list` 增量渲染与流式转正机制

为兼顾流式打字实时性、自由滚动阅读体验与数学公式排版性能，`message-list.js` 遵循以下四条 DOM 更新契约：

1. **顶置 System 卡片与 `+1` 索引偏移**：
   `ui_messages` 不包含 `system` 消息；`renderMessages(systemPrompt, messages, sessionId)` 固定将 `meta.system_prompt` 渲染为 `messageList` 的第 `0` 个子节点，因此容器 DOM 子节点数恒为 **`messages.length + 1`**。右侧边栏修改保存配置时，调用 `updateSystemMessage()` 仅原地替换第 `0` 个节点，不影响下方历史消息与 `<details>` 展开状态。
2. **全量重绘与增量同步分离**：
   - **`renderMessages()`（全量重置）**：仅在新建、加载或切换会话时调用，重建全部 DOM 并滚动到底部。
   - **`updateMessages()`（增量同步）**：在同一会话运行或回溯期间调用，仅裁剪多余尾部节点、追加新消息与新 `block`，**绝不重建已有消息 DOM**（配合 CSS `overflow-anchor: none` 保持滚动位置稳定）；同时自动清理非末尾历史消息中因“放弃继续、直接发新消息”而残留的旧 `.interrupt-box` 节点。
3. **流式草稿（`.is-streaming`）原地转正**：
   收到 `stream_delta` 期间，`appendStreamDelta()` 在末尾 `.message-blocks` 内维护带 `.is-streaming` 类的草稿节点并累加 `streamingTexts` 实时渲染；收到落盘后的 `messages` 快照时，`updateMessages()` 按序剥离 `.is-streaming` 将草稿**原地转正**，避免销毁重建闪烁。
4. **MathJax 异步排版清理与忙时合并**：
   覆盖或移除节点前先执行 `MathJax.typesetClear([el])`；`typesetMath(el)` 通过 `typesetting` 锁与 `nextTarget` 单槽位缓存合并高频流式帧，避免 Promise 队列堆积阻塞主线程。
