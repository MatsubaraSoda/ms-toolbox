# Harness Web UI

`harness/frontend` 是独立的 Vite + TypeScript 前端（原生 DOM、Tailwind CSS v4、Lucide），经 WebSocket 连接 Python 后端（`ms_harness`）。

## 运行与检查

先启动后端（`msh`，端口 8000），再在 `harness/frontend` 下执行：

```sh
npm ci
npm run dev                    # /ws 与 /sessions 代理到 127.0.0.1:8000
npm run typecheck
npm run build
npx playwright test e2e/unit   # 纯 Node，不需要浏览器与后端
npx playwright test            # 含浏览器 E2E，需先 npm run build，并装有 uv 与 pwsh（Windows）或 bash（Linux）
```

`npm run build` 直接产出到 `harness/backend/src/ms_harness/webdist/`（不入库），由 `msh` 在同一端口托管并随 wheel 分发；本地从源码打包或使用 `msh` 前需先执行前端构建。

`e2e/app.spec.ts` 是常规全场景验收（关闭自动交接），`e2e/handoff.spec.ts` 是 M9 自动交接与水位圆环全链路验收，`e2e/skills.spec.ts` 是 M5 Scoped Skills 隐藏态、`tools ➔ skills ➔ mcp` 顺序、4 列无数字胶囊开关、预设联动、Schema 冻结、`skill` 专属卡片与老存档兼容验收，`e2e/mcp.spec.ts` 是 M3 标准 `MCP (stdio)` 4 列整组开关、数字胶囊、预设联动、`.env` `${VAR_NAME}` 展开、`<server>__<tool>` 通用扳手卡片与配置更新验收，`e2e/multimodal.spec.ts` 是 M2 五模态统一矩形附件卡片、静态托管 MIME/CSP、`>10` 页 PDF 拦截、`composer.root` 拖拽高亮、回溯恢复与纯文本模型降级验收：`harness.ts` 建临时 `MSH_HOME`（写入 `.env` 的 `OPENROUTER_API_KEY=sk-e2e` 与按需写入 `mcp.json`，支持 `mcpServers` / `envVars` / `agentsYaml` 选项）并在空闲端口启动真实后端，模型请求指向 `fake_llm.py`（按消息中的关键词回放剧本，全程离线，内置五模态 `test/mock-model` / `test/sub-model` 与纯文本 `test/text-only-model`）。后端经 `msh_stub.py` 启动，仅把模型目录指向假 LLM，以便离线获得 `input_modalities`、`context_length`、`handoff_limit` 与 `pricing_cliff`。截图输出到仓库根的 `tmp/e2e-screenshots/`。

## 单向数据流

```text
ws.ts ──ServerMessage──▶ store.ts (reducer) ──State──▶ main.ts render() ──▶ 视图模块
  ▲                          ▲ adapter.ts                                     │
  └──ClientMessage────────── main.ts 动作 ◀───────────────回调─────────────────┘
```

| 文件 | 职责 |
| --- | --- |
| `protocol.ts` | C→S / S→C 消息与存档结构类型，协议的唯一前端定义 |
| `ws.ts` | 连接 `/ws`、指数退避重连、连接态通知；不缓存未发出的消息 |
| `store.ts` | 纯 reducer、结构共享、订阅；按 `session_id` 归属状态 |
| `agent-preset.ts` | 预设局部覆盖、纯保序去重 `normalizeTools`、默认内置工具清单 |
| `adapter.ts` | 存档消息 + 流式草稿 → 视图 `Message[]`，含旧存档兼容 |
| `main.ts` | 路由、动作发送、一次性回执、State → 视图 |
| `shell.ts` / `sessions.ts` / `session-settings.ts` / `composer.ts` | 视图；不碰 WebSocket 与 store，互不 import |
| `file-badge.ts` | 附件后缀徽章提取纯函数 `formatFileBadge()`（供 `composer.ts` 与 `user-bubble.ts` 共用） |
| `select.ts` | 自定义下拉框（替代原生 `<select>`） |
| `auto-scroll.ts` | 消息区贴底跟随 |
| `usage.ts` | 用量格式化与上下文占用派生（纯函数） |
| `context-ring.ts` | Composer 内的上下文圆环与浮层 |
| `messages/assistant-footer.ts` | 回复底栏：复制按钮与用量 |
| `messages/system-prompt-card.ts` / `session-title.ts` | 置顶 System Prompt 卡片；跨会话标题引用 |
| `messages/*`、`markdown.ts` | 消息渲染 |

## 状态约定

- **未知事件**：reducer 忽略不认识的消息类型，服务端升级后仍开着的旧页面不会崩溃。
- **结构共享**：`message-list.ts` 按引用复用 DOM。`share()` 让内容未变的消息与块沿用旧引用，从而保留折叠展开状态。不要原地修改 State。
- **流式去重**：`session_loaded` 给出 `draft` + `draft_seq`；`stream_delta.seq <= seq` 丢弃。`messages` 快照清空草稿但保留 `seq`。未加载会话的增量忽略。
- **自动重试**：`retry_state.retry` 非空时丢弃半截草稿并把 `seq` 推进到事件携带值；是否在重试完全以后端事件与 `session_loaded.retry` 为准。
- **重连**：`init_state` 将各会话的草稿、序号与重试状态归零（服务端可能已重启）并重算视图消息，丢弃会话已不存在的孤儿待确认项，`main.ts` 随即对当前会话发 `load_session`。
- **路由**：仅 `#draft` 与 `#session/<id>`；加载不存在的会话回到 `#draft`（按 `error.session_id` 匹配当前会话，迟到的旧回执不影响）。切换、首次载入、从设置页返回或发送后 `pin()` 贴底并跟随（同时重置记录的滚动位置，避免异步 `scroll` 事件被误判为上滚）；用户上滚或点开折叠块后暂停，滚回底部恢复。内容与视口高度变化由 `ResizeObserver` 补滚。

## 视图约定

- 视图消息与 `ui_messages` 下标一一对应。`AssistantMessage.complete` 为「非运行或非末条，且末块非 `interrupt`」，为真且合并正文去除空白后非空时显示复制回复按钮。
- 回复底栏（`[data-assistant-footer]`）在本条不再生成中（`streaming` 为假）时挂载：左侧复制按钮，右侧仅展示 `{model} ({provider})`（缺项省略，悬浮显示 token 明细，不再拼接 token 数与 `$` 花费尾巴）。中断的回复只显示模型/Provider；旧存档没有 `usage` 或为空则不显示。
- 上下文圆环取最新一条带 `usage.context_tokens` 的回复；当 `handoff_limit > 0`（开启自动交接）时，进度条与预警水位对齐 `handoff_limit`（80% 起琥珀色、100% 起红色，同时保留总窗口 75%/90% 护栏），浮层展示 `交接水位`、`总上下文窗口` 与 `涨价悬崖`（`pricing_cliff` 非空时，如 `>272.0k`）及本会话累计花费（优先读取后端 `meta.json` 持久化的 `total_cost`，包含 `copy` 重置的 `0`，回溯后保持真实总账不回退；旧服务端未下发时回退消息求和）；关闭自动交接（`handoff_limit === 0`）时按 `context_length`（75%/90%）计色。`#draft`、窗口与交接水位均未知、或有回复内容却无任何用量记录（旧存档）时隐藏；空会话显示 0%。
- 末尾 `interrupt` 块按 `reason` 分流：`stopped` / `max_steps` / `error` 提供「继续执行 / 重试」按钮调用 `continue_chat`；`handoff` 渲染温和青蓝色跳转卡片（含接力目标标题，经 `session-title.ts` 原地同步改名，缺省回退显示 `next_session_id`），提供「前往新会话继续 →」按钮直接切入 `load_session(next_session_id)`，不渲染继续/重试按钮，且原会话输入框保持开放可继续追问。
- `ThoughtBlock.streaming` 仅实时生成时为 `true`；没有 `seconds` 的已完成思考显示「已思考」。
- 旧存档工具块缺 `status` 按 `completed`（结果为手动停止文案时按 `cancelled`）；会话未运行而块仍为 `running` 按 `cancelled`。
- 草稿合成为末条助手消息尾部的临时 `thought` / `text` / `tool`（`status: "streaming"`）块。
- **工具调用流式上屏**：`stream_delta{block_type:"tool_call"}` 按 `index` 累积到 `draft.tool_calls`；`messages.draft` 带回尚未转正的调用。工具名一到即出现默认折叠的卡片，标题为扫光的生成期文案（`getDraftingLabel`），摘要由 `messages/partial-json.ts` 从未闭合的 JSON 中提取顶层字段（从不 `JSON.parse`）；展开后参数区显示原文与末尾光标，结果区显示「等待参数生成完毕…」。
- **原地复用**：同一 `call_id` 从 `streaming` 到终态由 `updateToolBlock` 更新同一个 `<details>`。仅状态变化且用户未操作过时改写 `open`（只有 `running` 默认展开）；参数区滚动位置保留（新内容不够高时由浏览器收紧）。
- 用户气泡用 Markdown 渲染并保留单换行（`breaks`），复制与回溯仍取原始源码；**所有附件（图片、PDF、音视频、文本代码）零分支统一渲染为紧凑矩形卡片**（彻底移除 `<img>` 缩略图特例）：在文字气泡上方横向自动折行排列，每张卡片为 `<a href={asset.url} target="_blank" rel="noopener noreferrer" data-user-asset>`（等宽大写后缀徽章 `formatFileBadge()` + 单行省略号截断原始文件名），点击即调用浏览器原生能力查看/播放；纯附件无文字时不建空文字气泡、不显示文字复制按钮，保留回溯按钮。
- 用户气泡与 System Prompt 关闭公式解析（`math: false`），裸 `$` 变量原样显示；回复与思考块支持 LaTeX。
- 工具块仅 `running` 默认展开；`failed` 折叠显示红色标题。
- **`skill` 工具块**（按会话 `skills` 动态挂载，消息流仍保留专属渲染）使用 `Puzzle` 图标、`查阅技能` 动词及 `正在准备查阅技能` 生成期文案，摘要优先展示 `name`，当同时传入 `path` 时展示 `name · path`（空参或纯空白时回退为空串，不显示残缺字符）。
- **非内置工具块（MCP `<server>__<tool>` 等）**统一走通用扳手（`Wrench`）图标分支（`data-icon="external"`，严禁硬编码特定外部工具名），状态文案分别为 `正在准备调用 <name>` / `正在调用 <name>` / `已调用 <name>` / `调用 <name> 失败` / `已取消调用 <name>`；摘要由 `formatGenericArgsSummary()`（单字符串参数直出其值，其余按 `key=value` 紧凑拼接并 120 字符截断）或流式阶段 `extractFirstPartialStringField()` 自动提取。
- `subagent` 工具块按参数与返回报文头细分动词；已知子会话 ID 时显示其标题与「查看子会话」按钮。标题由 `session-title.ts` 标记，会话改名后原地刷新，通知卡片同此（回退 `child_title`、短 ID）。
- `meta.system_prompt` 非空时在消息流顶部显示折叠卡片，独立于消息行容器，不影响 `ui_index`；首次展开才渲染正文。
- 运行中且末条回复在等模型时（`isAwaitingModel`：没有 `streaming` / `running` 工具块、没有正在吐字的块、末块非 `interrupt`），在其底部显示「等待响应…」（`messages/waiting-hint.ts`），覆盖首字前与工具执行完毕后；自动重试中改为「网络波动，正在自动重试 (n/3)…」。重试耗尽后走常规错误中断面板。
- 排版时节点未挂载（停留在设置页时到达）则暂存，切回消息视图由 `typesetDeferredMath()` 补排。
- 公式只在 `typesetMath()` 指定的 Markdown 容器内排版；`index.html` 设 `startup.typeset: false` 禁止 MathJax 扫描整页。
- 表格包在 `.table-scroll` 中：单元格不从词中折断，放不下时局部横向滚动。
- 流式正文只做 Markdown 渲染，定稿后经 `typesetMath()` 排版；移除节点前调用 `clearMath()`。
- 排版回归样例在 `e2e/fixtures/*.md`。

## 对话运行链路

- **草稿**（`drafts.ts` + store）：按 `#draft` / `sessionId` 在内存中隔离文本与待发附件；服务端快照、增量从不改写。输入框待发附件统一渲染为与气泡同款的紧凑矩形卡片 `[data-draft-file]`（`[大写后缀徽章 + 文件名 + ✕]`，无 `<img>` 缩略图）。输入框永不 `disabled`，运行中发送即入队，并可 `stop_chat`。
- **发送键**：`Enter` 发送，`Shift+Enter` 换行；输入法组字中的回车忽略。
- **全格式附件、拖拽热区与防误跳**：`<input type="file" multiple>` 无 `accept` 限制，支持选择、剪贴板粘贴（无命名截图兜底 `image.png`，纯文本粘贴正常放行）或拖入任意支持格式文件，以 `files: [{name, data_url}]` 提交。前端快速前置校验拦截空文件（`"附件不能为空文件"`）与超大文件（`> 20 MiB`，`"附件大小不能超过 20MB"`，阈值同源对齐 Google Gemini CLI / OpenCode `20 MiB` 上限）；其余文件交由后端权威魔数识别、图片完整性及 PDF `≤10` 页（对齐 Anthropic Claude Code `Read`）校验，被拒时经 `rejectSubmit`（匹配 `"附件"`）自动退回草稿并 Toast 具体原因。拖拽热区严格锁定在 `composer.root`（悬停激活 `data-dragover="true"` 边框高亮环，移出或放下即复位，绝不耦合设置页等其他视图）；`window` 层对含 `Files` 的 `dragover` / `drop` 执行被动 `preventDefault()` 防止热区外松手导致浏览器导航离开当前页。
- **待确认发送**：`pending` 保留至 `client_id` 出现在队列或 `messages`。`error{request_type:"submit_chat"}` 退回草稿；断线后以重连快照对账，未见到则退回。`#draft` 在新建回执（`session_loaded`）后才清空。
- **排队托盘**（`queue-tray.ts`）：`withdraw_queued{session_id,item_id}`，撤回内容与附件追加回草稿。附件读回完成前按发送，会等齐后再提交；读取失败则保留草稿。
- **继续 / 回溯**：`continue_chat{session_id}`；`rewind_session{session_id,ui_index}`（`ui_index` 为 user 条目下标，两段式确认，运行中禁用），回执携带 `content`、`assets` 与回滚后的 `meta`；只有发起标签页收到非空的 `content` / `assets` 并追加回草稿，旁观标签页仅同步历史。连接未就绪时所有操作直接拒绝，不缓存重发。
- **后台通知**：`kind:"subagent_notification"` 由 adapter 剥离外壳，渲染为 `notification-card.ts`（支持 `completed` / `handoff`（「已交接」青蓝徽章）/ `max_steps` / `stopped` / `error` 状态徽章），可跳转子会话。
- **错误**：`error` / `workspace_error` 以 `toast.ts` 提示。

## 会话管理与设置

- **运行指示灯**：`running_sessions` 中的会话（含后台子会话）在侧栏显示脉冲圆点。
- **更多菜单**：`copy_session` / `rename_session{title}` / `delete_session`；运行中禁用复制、改名与删除。`session_copied` 只带列表，`findCopiedSession` 按「原标题 (n)」认出副本并切入；删除当前会话回到 `#draft`。
- **应用目录**：左下角按钮发 `open_app_dir`，由后端在资源管理器打开数据根目录（`.env`、`config.yaml`、`mcp.json`、`agents.yaml` 等均在此）。E2E 须拦截该消息，避免弹出真实窗口。
- **设置面板布局**：除面板标题外，整个设置面板仅有唯一一条水平分割线，用于划分上方「纯会话壳元数据（`title` / `agent`，不进入请求 Payload、不影响 KV 缓存与 Agent 上下文认知）」与下方「影响请求 Payload / KV 缓存前缀或 Agent 运行环境认知的参数（`model` · `provider` · `effort`、`workspace_dir`、`tools`、`skills`、`mcp`、`system_prompt`）」，下方各参数区块之间严禁再添加分割线。多列按面板宽度（容器查询 `@lg`）切换。
- **标题**：`#draft` 的标题单独存于 `newTitle`，非空时作为 `submit_chat.title`，建会话后清空；已有会话保存时 `update_config.title` 恒带上（空串恢复默认标题）。`session_renamed` / `config_updated` 经 `withSessions()` 同步 `meta.title`；仅标题变化不打断正在进行的编辑。
- **下拉框**：`popover="auto"` 菜单位于 top layer；焦点留在触发按钮（`role="combobox"`），方向键 / Home / End / Enter / Space / Escape 可用，页面滚动、缩放或离开设置页时收起；菜单高度收敛到视口可用空间。表单字段仅在值变化时回写，不打断光标与输入法。
- **内置工具、Skills 与 MCP 三层正交开关区（`tools` ➔ `skills` ➔ `mcp`）**：
  - `tools` 区块仅包含 5 个内置原语（来自 `init_state.tools`，缺省用 `DEFAULT_TOOLS`）；`normalizeTools()` 已做 Clean Cut 仅执行保序去重，`setSelectedTools()` 自动过滤不在当前 `availableTools` 中的项以无损兼容历史老会话 `meta.tools` 中遗留的 `"skill"`（消息流卡片仍保留 `skill` 专属渲染与历史 `pwsh`/`bash` 条目以只读兼容展示）。
  - `skills` 区块（`[data-skills-section]`）当后端下发非空 `skills`（`init_state` / `agents_updated`）时，在 `tools` 与 `mcp` 之间渲染干净的 `skills` 小标题与 4 列同构圆角卡片（`label[data-skill]`，与 `tools` 卡片同高同边框同圆角），左侧同款复选框 + 技能包名称，**无数字胶囊**；**严禁**添加自定义悬停 Tooltip 浮层、折叠抽屉或副标题文案。勾选状态存入独立的 `config.skills: string[]` 数组提交；`skills` 为空时整个区块隐藏不占额外空间。
  - `mcp` 区块（`[data-mcp-section]`）当后端下发非空 `mcp_servers`（`init_state` / `agents_updated`）时，在 `tools` 与 `skills` 下方渲染干净的 `mcp` 小标题与 4 列同构圆角卡片（`label[data-mcp-server]`，与 `tools` 卡片同高同边框同圆角），左侧同款复选框 + Server 名称，右侧极简圆角数字胶囊（`[data-mcp-tool-count]`，设 `aria-hidden="true"` 保持 checkbox 无障碍名称纯粹）显示 `tool_count`；**严禁**添加自定义悬停 Tooltip 浮层、折叠抽屉或右侧副标题文案。勾选状态存入独立的 `config.mcp: string[]` 数组提交；`mcp_servers` 为空时整个区块隐藏不占额外空间。
- **思考强度（`effort`）与历史旧存档兼容**：新建对话与正常 7 档会话下，下拉框仅展示 OpenRouter 7 档（`max` / `xhigh` / `high` / `medium` / `low` / `minimal` / `none`，新建默认 `medium`），编辑态可自由切档；打开磁盘历史旧存档（`baseline_effort === ""`）时，下拉框只读回显 `legacy / 未指定` 并永久禁用，保存其他字段不篡改双空 `effort`。
- **预设**（`agent-preset.ts`）：点「导入预设」才生效，仅覆盖条目中声明的键（`Object.hasOwn`，含可选 `skills` / `mcp` 列表），从不改 `title`，遵守历史旧存档 `baseline_effort === ""` 锁定且不写入空串 `effort`。窗口 `focus` 时发 `reload_agents`，刷新预设下拉、`skills` 与 `mcp_servers` 清单不改动表单。
- **草稿配置**：`newConfig` 为 `null` 时跟随 `agents[0]`，修改后保存在内存，随首条 `submit_chat` 提交，建会话后清空。
- **保存**：空闲时解锁编辑，`update_config` 成功（`config_updated`）后锁定；运行中强制锁定并放弃未保存编辑。
- **目录与错误**：`workspace_dir` 手动填写；`workspace_error` 显示在字段下并保留编辑态。它与 `session_copied` 不带来源，store 以 `saving` / `copying` 记录发起方。

协议细节见 [HTTP + WebSocket 通信协议契约](./protocol.md)与[双轨消息契约](./session.md)。
