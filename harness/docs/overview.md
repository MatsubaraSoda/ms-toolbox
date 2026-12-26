# Harness (msh)

一个用于学习与实践大模型 Agent 原理的轻量级本地 Web UI Harness Toy。当前基于 OpenRouter 驱动，支持多会话并发管理、流式思考与正文展示，以及环境自适应的文件读写改、宿主机与隔离容器双轨命令执行、联网检索与抓取、多模态图片读取与 Subagent 子会话跨环境委派等核心原语调用。

## 快速启动

```bash
# 使用 config.yaml 中的默认端口（8000）启动
msh

# 临时指定其他端口启动
msh --port 8080
```

启动后在浏览器访问终端输出的本地地址（默认 `http://localhost:8000`）即可打开交互界面。

## 配置说明

首次运行时，程序会在用户配置目录（Windows 下为 `%LOCALAPPDATA%\ms-harness\`，可通过环境变量 `MSH_HOME` 覆盖该根目录）下直接平铺生成配置文件与会话目录：

- **`config.yaml`**：全局服务与环境配置。仅当文件不存在或为空时写入默认模板；非空文件解析失败会直接报错，绝不用默认值覆盖（避免丢失 `api_key`）。
- **`agents.yaml`**：自定义多套 Agent 预设与局部覆盖配置块（切回浏览器窗口自动刷新下拉选项；新建对话时自动填入列表第 1 项）。
- **`subagents.yaml`**：自定义 `subagent` 工具可用的子会话模型列表（按需动态读取，修改后无需重启 `msh` 即时生效）。
- **`sessions/`**：所有历史对话的持久化数据目录。

以上文件均位于同一应用目录，Web 端通过 `open_app_dir` 请求在系统资源管理器中打开该目录后自行编辑。

`config.yaml` 配置项如下：

```yaml
port: 8000                                # 默认监听端口（可通过命令行 --port 覆盖）
max_steps: 5                              # 单次最大循环步数（留空默认 5，设为 0 则无限循环）
handoff_tokens: 256000                    # 自动上下文交接水位基线（默认 256000，设为 0 关闭；遇 OpenRouter 涨价悬崖按 85%、小窗口按 80% 自动收紧）
stream: true                              # 是否启用流式输出（启动时读取一次，留空默认 true；设为 false 则等待完整响应后一次性渲染）
shell_max_output_chars: 50000             # Shell 类工具（pwsh / bash）单次返回的最大字符数（留空默认 50000）
docker_image: msh-image                   # Docker 沙箱容器镜像（如自定义镜像或 nikolaik/python-nodejs:python3.12-nodejs26）
skills_dir: D:/path/to/skills             # 单一全局 Skills 目录（可选，供 skill 工具扫描加载；bash 容器同时读写挂载至 /skills）
api_key: sk-or-v1-xxx                     # API Key
url: https://openrouter.ai/api/v1/chat/completions
web_provider: tavily                      # 联网工具提供商（目前支持 tavily）
web_api_key: tvly-xxx                     # 联网工具 API Key（启用 web_search / web_fetch 时需填写）
```

`agents.yaml` 支持配置完整默认 Agent（放在第 1 项作为新建对话初始值）与局部参数覆盖积木（点击 `↓` 导入时仅覆盖条目中声明的键，显式留空则置空，未声明的键保持当前表单不变）：

```yaml
- name: 编程老师
  effort: medium                          # 思考强度（可选 default / max / xhigh / high / medium / low / minimal / none；留空或 default 则不传顶层 reasoning）
  workspace_dir: D:/path/to/your/project  # 工作区目录（可在网页修改）
  model: google/gemini-4-carbon           # 模型名称
  provider: google-ai-studio/flex         # 锁定单一上游渠道以保证 KV 缓存命中（非空时固定写入单元素 order 且 allow_fallbacks: false）
  tools:                                  # 勾选的独立内置工具（pwsh 与 bash 二选一互斥）
    - read
    - write
    - edit
    - pwsh
  system_prompt: '你是一位教授基础编程知识的老师...'

- name: 【模型】deepseek-v4.1-flash-1017
  model: deepseek/deepseek-v4.1-flash-1017
  provider: deepinfra/fp8/flex
```

`subagents.yaml` 直接以 OpenRouter 标准 `model` 名称作为唯一主键配置可用子会话模型（`model` 必填，`provider`、`effort` 与 `note` 可选；`note` 会与实时定价、涨价悬崖及官方简介一并展示在 `subagent()` 手册中）：

```yaml
- model: deepseek/deepseek-v4.1-flash-1017
  provider: deepinfra/fp8/flex
  note: 高性价比纯文本批处理

- model: google/gemini-4-hydrogen
  provider: google-ai-studio/flex
  effort: high
```

## 主要特性

- **极简扁平内置工具架构与双轨环境跟随**：全面取消工具组概念，内置独立一等原语（当前过渡期含 `web_search` / `web_fetch` 共 9 个：`read`、`write`、`edit`、`pwsh`、`bash`、`web_search`、`web_fetch`、`subagent`、`skill`），未来新增垂直能力一律通过 **`skill`** 插件插槽扩展。同一会话最多启用一种终端工具（Windows 宿主机 `pwsh` 与 Linux 隔离容器 `bash` 互斥）；文件系统三原语 `read` / `write` / `edit` 不设人为路径栅栏，自动跟随当前会话是否启用 `bash` 切换至容器内部（`ContainerFS`）或宿主机（`HostFS`）。
- **多会话并发、空参懒加载手册与跨环境 Subagent 编排**：所有会话均由内核全局活跃进程表统一托管；`subagent` 工具采用极简纯静态常驻 Schema（100% 保护主会话 KV 缓存），支持前台同步与后台异步（`run_in_background=True`，完工自动通知、停止父会话不受影响）两种模式，首次调用可通过空参 `subagent()` 动态获取完整使用手册（自动标注各可用模型支持的多模态能力、终端互斥规则与跨环境工作区相对路径交接规范）。主会话与子会话可各自运行在不同的终端环境中，派生的子会话实时浮现在左侧边栏，支持随时点开围观流式推理或人工无缝接管。
- **流式输出、思考强度切换与富文本渲染**：支持模型思考链（`reasoning`）与正文的 SSE 实时流式输出（可通过 `stream` 配置切换），支持配置思考强度（`effort`）顶层基线并通过 `configuration_update` 在不破坏前缀 KV 缓存的前提下中途变档；内置本地 `markdown-it` 与 `MathJax 4`，支持折叠查看思考过程与工具调用详情，支持离线渲染 LaTeX 数学公式。
- **多模态图片读取与双层降级保护**：支持选择本地图片、剪贴板粘贴截图，以及通过 `read` 工具按文件头二进制魔数直接读取 PNG / JPEG / GIF / WEBP / BMP 光栅图片（纯内存等比缩放至 `1568x1568` WebP 回传）；同时基于 OpenRouter `/api/v1/models` 缓存精确识别当前模型模态能力，对纯文本模型提供双层保护（`read` 工具内温和提示省略画面 + 请求发送前内存副本动态替换历史图片块），确保会话中途切换纯文本模型绝不触发 `400` 报错，切回视觉模型时历史图片依然完好。
- **三件套存档与双环境完整留痕**：所有会话平铺保存在 `sessions/{时间戳}_{uuid}/` 下，分离维护配置元数据 `meta.json`、前端展示轨 `ui_messages.json` 与模型协议轨 `api_messages.json`，并按五位序号落盘原始请求与响应流水 `http_logs/00001.json`、按运行环境隔离懒落盘超长命令输出 `pwsh_outputs/00001.txt` 与 `bash_outputs/00001.txt`（容器 `/tmp/bash_outputs/` 双侧同步）及异常堆栈 `error.txt`。
- **对话控制与容器生命周期自愈**：运行期间点击 `⏹` 随时中断（父会话取消信号沿前台同步 Subagent 调用链自动穿透关停，后台子会话不受影响，也支持单独停止某个子会话），遇到手动停止、达到最大步数（`max_steps`）或请求报错时支持一键继续/重试；每轮 `user` 消息通过 `rewind_to` 锚点支持点击 `↩` 一键双轨回溯截断。按会话隔离的 `--rm` Docker 容器（`msh-{session_id}`）按需拉起自愈，并在取消勾选 `bash`、工作区变更、会话删除或服务退出时自动回收销毁。

## 内置工具

右侧边栏与 `agents.yaml` / `subagent` 支持按会话逐一独立勾选以下 9 个内置原语（其中 `pwsh` 与 `bash` 二选一互斥）：

| 工具名 | 作用域 / 环境 | 说明 |
| --- | --- | --- |
| `read` | 跟随会话终端（`HostFS` / `ContainerFS`） | 读取指定文件的内容：支持 UTF-8 纯文本（带 `offset`/`limit` 按行分页，单次上限 2000 行 / 50000 字符，SVG 始终作为纯文本读取）与 5 种二进制光栅图片（按魔数识别后纯内存压缩回传，纯文本模型自动温和降级） |
| `write` | 跟随会话终端（`HostFS` / `ContainerFS`） | 创建纯文本新文件或全量覆盖现有文件（自动创建缺失父目录，统一使用 UTF-8 编码与 LF 换行） |
| `edit` | 跟随会话终端（`HostFS` / `ContainerFS`） | 通过精确查找 `old_str`（要求唯一命中 1 次）并替换为 `new_str` 对纯文本文件进行局部修改，自动嗅探并保留原文件 CRLF / LF 换行风格 |
| `pwsh` | Windows 宿主机（与 `bash` 互斥） | 在当前工作区所在的 Windows 宿主机上执行 PowerShell 7（`pwsh`）命令（通过 `MSH_CMD` 环境变量传参突破 32KB 限制、透传退出码、超时自动强杀整棵子进程树，超长输出落盘至 `pwsh_outputs/`） |
| `bash` | Linux Docker 容器（与 `pwsh` 互斥） | 在挂载当前工作区至 `/workspace`（及可选 `skills_dir` 至 `/skills`）的会话专属容器 `msh-{session_id}` 中执行 Bash 命令（环境变量传参、支持后台常驻运行，超长输出双侧同步落盘至 `bash_outputs/` 与容器 `/tmp/bash_outputs/`） |
| `web_search` | 宿主进程（与终端环境无关） | 在互联网上搜索关键词，返回相关网页的标题、链接与摘要（JSON 数组格式） |
| `web_fetch` | 宿主进程（与终端环境无关） | 读取并提取指定 URL 网页的正文内容（Markdown 格式） |
| `subagent` | 独立子会话编排 | 创建或唤醒独立子会话执行子任务（支持纯空参 `subagent()` 懒加载完整手册、新建会话、多轮追问与中断续跑、后台异步运行与只读状态查询；子会话可独立选择自身运行环境并通过共享工作区相对路径交接文件），仅提纯最终结论带回当前对话 |
| `skill` | 宿主进程（单一全局 `skills_dir`） | 发现并加载外部技能扩展包（两跳渐进自省：空参列出已安装技能清单，带参返回目标 `SKILL.md` 全文与正斜杠 `skill_dir` 绝对路径，兼容目录软链接 / Windows Junction，固定静态范畴描述保护 Prompt Cache） |

> 环境前提：启用 `bash` 需本机安装并运行 Docker，并在 `config.yaml` 中填写 `docker_image`，首次使用前建议先构建或 `docker pull` 预拉取镜像，避免首次调用工具时因下载镜像导致超时；启用 `pwsh` 需在 Windows 宿主机安装 PowerShell 7（确保 `pwsh` 已加入系统 `PATH`）。

## 源码导读

后端模块位于 [`harness/backend/src/ms_harness/`](../backend/src/ms_harness/)（包名 `ms-harness`，模块名 `ms_harness`），按“存储层 ➔ 内核层 ➔ 外壳与工具层”清晰解耦：

- **`config.py`（配置、Agent 预设与 Subagent 模型表加载）**
  管理数据根目录（默认 `ms-harness`）下的 `config.yaml`（含 `get_shell_max_output_chars()` 与 `get_handoff_tokens()`）、`agents.yaml`、`subagents.yaml`（直接以 `model` 为键动态读取）与 `sessions/`，并提供 `open_harness_dir()`。YAML 读写线程安全（`RLock` + 每次新建 `YAML()` 实例），回写采用临时文件原子替换。
- **`handoff.py`（硅碳同构自动会话接力核心）**
  实现智能生效水位计算（`compute_effective_handoff_limit`：结合 `handoff_tokens`、`catalog.peek_pricing_cliff` 的 `85%` 与 `catalog.peek_context_length` 的 `80%`）、越线续聊防死循环棘轮（`compute_active_handoff_limit`）、确定性 `read`/`write`/`edit` 文件足迹提取（`extract_file_operations`），以及花费 `$0` 静态克隆预装首轮闭合交接上下文的 `create_handoff_session()`。
- **`main.py`（极简命令行入口）**
  解析 `--port` 命令行参数并按需启动 `webui.start_webui(port)`。
- **`kernel.py`（全局多会话调度中枢）**
  系统唯一运行中枢（详细调度原语、取消穿透与状态广播见 [内核调度与执行循环契约](./kernel.md)）。集中维护全局活跃进程表 `running_tasks`、流式草稿/序号、重试状态、监听器总线、队列唤醒、后台子会话归属结算与 `start`/`stop`/`run` 取消穿透，并通过 `LoopHooks` 驱动 `loop.py`（薄导出 `build_request` 与 `run_agent_loop`）。
- **`loop.py`（单会话 ReAct 执行引擎）**
  单向向下依赖、绝不反向导入 `kernel`。实现前置模态/互斥校验与请求壳组装 `build_request()`、瞬态重试步进 `_request_step()`、响应落盘 `_record_assistant_step()`、Cache-Safe 自动交接 `_perform_handoff_step()` 与主循环 `run_agent_loop()`，经由轻量回调钩子 `LoopHooks` 与全局调度层解耦交互。
- **`queue.py`（会话统一持久化队列）**
  读写 `sessions/{session_id}/queue.json`，承接运行中提交的用户消息与后台通知；安全边界吸纳与 Idle-Wake 规则见 [内核调度契约](./kernel.md) §3.3。
- **`retry.py`（瞬态故障分级与退避参数）**
  区分可重试瞬态错误（网络断连、超时、HTTP 408/429/5xx 等）与确定性失败，提供 `UpstreamError`、`is_transient()` 与指数退避 `retry_delay()`。
- **`tool_stream.py`（工具调用参数流式节流器）**
  提供 `ToolCallThrottle`，对流式 `tool_calls` 参数增量按 60ms 窗口合并并在首见/名称变化/流结束前立即刷出，与 `stream_lock` 协同保证 `seq` 严格有序。
- **`webui.py`（单端口 HTTP + WebSocket 服务与 Web 外壳）**
  利用 `websockets` 的 `process_request` 钩子在单端口上同时托管 `webdist/` 前端构建产物、`sessions/{id}/assets/` 会话附件与 WebSocket 通信（详见 [HTTP + WebSocket 通信协议契约](./protocol.md)）；在更新会话配置移除 `bash`、变更工作区或删除会话时自动触发容器回收。
- **`usage.py`（回合用量汇总）**
  纯函数 `accumulate_usage()`，把单步 LLM 响应累加进 assistant 消息的 `usage`（口径见 [会话存档与双轨消息契约](./session.md) §3.3）。
- **`catalog.py`（OpenRouter 模型目录与定价/涨价悬崖元数据缓存）**
  零循环依赖，进程级缓存 OpenRouter `/api/v1/models`（输入模态、上下文窗口、每 1M 定价、长上下文涨价悬崖与去噪简介）及 `/endpoints` 端点级折扣与悬崖，对外区分零 IO 只读 `peek_*` 与按需联网加载 `ensure_model_catalog` / `load_*` / `get_model_modalities`。
- **`llm.py`（大模型 HTTP / SSE 传输层与流式组装）**
  向上游屏蔽流式与非流式接口差异，对外统一提供 `fetch_llm(request_body, on_delta)`（流式时经 `StreamAssembler` 拼装响应并回调思考、正文与工具调用增量；连接超时 15s、有效数据帧超时 180s——空行与 `: OPENROUTER PROCESSING` 心跳不重置超时；主动取消或超时退出时在 `iter_sse_chunks` 与 `finally` 立即对底层套接字执行 `shutdown(SHUT_RDWR)` + `response.close()` 释放上游连接；提前断开且无结束标志时抛 `ConnectionError`）与历史图片内存降级函数 `strip_unsupported_images()`。
- **`session.py`（纯同步会话存档管理）**
  不依赖异步事件循环与网络通信，纯粹负责本地 `sessions/{session_id}/` 下三件套存档与双轨状态维护（见 [会话存档与双轨消息契约](./session.md)）：包括会话增删改查、配置同步、附件落盘、`pwsh_outputs/` 与 `bash_outputs/` 路径管理、原始流水与错误留痕、安全中断块读写及 `rewind_to` 双轨回溯截断。
- **`tools/`（自动 Schema 解析与内置工具实现）**
  （工具签名规范、`ToolResult` 返回值契约与各原语实现边界见 [工具开发与接入契约](./tools.md)）
  - `__init__.py`：定义 `BUILTIN_TOOLS`（扁平内置工具）与 `SHELL_TOOLS`（互斥终端），在 `build_tools()` 单一入口完成未知旧名忽略、终端互斥校验及 `ContainerFS` / `HostFS` 自动注入，并提供 `format_tools_doc()` 动态提取工具首句简述。
  - `utils.py`：提供双字段 `ToolResult`、业务失败标记 `ToolError`、纯内存 Pillow WebP 压缩编码 `encode_image_bytes()`、超长输出序号落盘 `save_full_output()` 以及基于 Google Docstring 自动生成 JSON Schema 的 `function_to_tool()`。
  - `fs.py`：实现无路径栅栏的可插拔文件系统后端 `HostFS` 与 `ContainerFS`、二进制文件头魔数识图与防呆拦截，以及 `read`、`write`、`edit` 文件三原语。
  - `pwsh.py`：通过 `MSH_CMD` 环境变量传参 + `stdin=DEVNULL` 在 Windows 宿主机执行 PowerShell 7 命令（含退出码透传、UTF-8/GBK 编码兼容、输出流合并、超长输出落盘 `pwsh_outputs/`、超时与手动停止时进程树强杀）。
  - `bash.py`：通过 `docker exec -e MSH_CMD` 管理并调用 `msh-{session_id}` 隔离容器执行 Bash 命令（含输出流合并、后台子 Shell 运行、手动停止时清理容器内命令进程、宿主机 `bash_outputs/` 与容器 `/tmp/bash_outputs/` 双侧同步落盘及容器生命周期销毁）。
  - `web.py`：封装底层提供商（当前支持 Tavily）暴露独立的 `web_search` 与 `web_fetch` 工具。
  - `skill.py`：内置插件插槽工具，从单一全局 `skills_dir`（`_get_skill_roots`）实时扫描 `<dir_name>/SKILL.md`（兼容目录软链接 / Windows Junction），提供空参清单自省与带参全文加载（含路径穿越拦截与正斜杠 `skill_dir` 返回）。
  - `subagent.py`：异步协程工具，支持空参 `subagent()` 懒加载动态完整手册，基于真实 `session_id` 寻址前台通过 `await kernel.run(session)`、后台通过 `kernel.launch_background()` 驱动子会话，采用第一人称沟通提示并以类 HTTP 报文回传最终结论或中断状态。
- **`harness/frontend/`（前端源码，Vite + TypeScript + Tailwind CSS v4）**
  位于 [`harness/frontend/`](../frontend/)，在该目录执行 `npm ci && npm run build` 后产出到 `harness/backend/src/ms_harness/webdist/`（不入库，随 wheel 分发），由 `webui.py` 托管；从源码运行 `msh` 前需先构建一次。视图架构见 [前端架构与视图规范](./frontend.md)。

## 架构契约文档

针对各层边界的数据结构与扩展规范，`harness/docs/` 目录下提供了五份专项契约文档供迭代开发时查阅：

| 文档 | 核心内容 |
| --- | --- |
| **[内核调度与执行循环契约](./kernel.md)** | LLM OS 四层边界、`build_request` 前置模态/互斥校验、纯文本模型内存图像降级、`run_agent_loop` 循环、`running_tasks` 取消穿透与三端 `interrupt` 对称矩阵 |
| **[会话存档与双轨消息契约](./session.md)** | `sessions/` 三件套（`meta` / `ui_messages` / `api_messages`）与双环境输出目录结构、四类内容块、上游协议兼容写入约定及 `rewind_to` 双轨锚点回溯 |
| **[工具开发与接入契约](./tools.md)** | 8 工具扁平封顶原则、Google Docstring 自动 Schema 解析、`ToolResult` 双字段契约、`HostFS`/`ContainerFS` 文件三原语、`pwsh`/`bash` 环境变量传参与落盘规范及 `subagent` 懒加载手册契约 |
| **[HTTP + WebSocket 通信协议契约](./protocol.md)** | `webui.py` 单端口托管与内核挂载、静态资源与会话附件访问边界、WebSocket 三类消息协议 |
| **[前端架构与视图规范](./frontend.md)** | `harness/frontend` 单向数据流、状态约定、消息流与设置面板视图规范、E2E 离线验收体系 |
