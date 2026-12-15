# Harness (msh)

一个用于学习与实践大模型 Agent 原理的轻量级本地 Web UI Harness Toy。当前基于 OpenRouter 驱动，支持多会话并发管理、流式思考与正文展示，以及工作区文件读写、容器与宿主机命令执行、联网检索、多模态生图/看图与 Subagent 子会话委派等工具调用。

## 快速启动

```bash
# 使用 config.yaml 中的默认端口（8000）启动
msh

# 临时指定其他端口启动
msh --port 8080
```

启动后在浏览器访问终端输出的本地地址（默认 `http://localhost:8000`）即可打开交互界面。

## 配置说明

首次运行时，程序会在用户配置目录的 `harness/` 子目录（Windows 下为 `%LOCALAPPDATA%\ms-toolbox\harness\`）自动生成配置文件与会话目录：

- **`config.yaml`**：全局服务与环境配置（可点击网页左侧边栏底部的 `⚙ 设置` 按钮打开）。
- **`agents.yaml`**：自定义多套 Agent 预设与局部覆盖配置块（可点击右侧边栏 `agent` 栏的 `⚙` 按钮打开，切回浏览器窗口自动刷新下拉选项；新建对话时自动填入列表第 1 项）。
- **`subagents.yaml`**：自定义 `subagent` 工具可用的模型挡位映射（`msh` 启动时读取一次并固定工具描述，修改后重启 `msh` 生效）。
- **`sessions/`**：所有历史对话的持久化数据目录。

`harness/config.yaml` 配置项如下：

```yaml
port: 8000                                # 默认监听端口（可通过命令行 --port 覆盖）
max_steps: 5                              # 单次最大循环步数（留空默认 5，设为 0 则无限循环）
stream: true                              # 是否启用流式输出（启动时读取一次，留空默认 true；设为 false 则等待完整响应后一次性渲染）
docker_image: nikolaik/python-nodejs:python3.12-nodejs26  # Docker 沙箱容器镜像
skills_dir: D:/path/to/skills             # 全局 Skills 目录（可选，启动容器时读写挂载至 /skills）
api_key: sk-or-v1-xxx                     # API Key
url: https://openrouter.ai/api/v1/chat/completions
web_provider: tavily                      # 联网工具提供商（目前支持 tavily）
web_api_key: tvly-xxx                     # 联网工具 API Key（启用 web 时需填写）
```

`harness/agents.yaml` 支持配置完整默认 Agent（放在第 1 项作为新建对话初始值）与局部参数覆盖积木（点击 `↓` 导入时仅覆盖条目中声明的键，显式留空则置空，未声明的键保持当前表单不变）：

```yaml
- name: 编程老师
  effort: medium                          # 思考强度（可选 default / max / xhigh / high / medium / low / minimal / none；留空或 default 则不传顶层 reasoning）
  workspace_dir: D:/path/to/your/project  # 工作区目录（可在网页修改或弹窗选择）
  model: google/gemini-4-carbon           # 模型名称
  provider: google-ai-studio/flex         # 锁定单一上游渠道以保证 KV 缓存命中（非空时固定写入单元素 order 且 allow_fallbacks: false）
  tools:                                  # 勾选的工具组（可选 base / bash / powershell / web / image / subagent）
    - base
  system_prompt: '你是一位教授基础编程知识的老师...'

- name: 【模型】deepseek-v4.1-flash-1017
  model: deepseek/deepseek-v4.1-flash-1017
  provider: deepinfra/fp8/flex
```

`harness/subagents.yaml` 采用一致的列表格式配置子会话模型挡位（`name` 与 `model` 必填，`provider` 与 `effort` 可选）：

```yaml
- name: low
  model: deepseek/deepseek-v4.1-flash-1017
  provider: deepinfra/fp8/flex

- name: high
  model: google/gemini-4-hydrogen
  provider: google-ai-studio/flex
  effort: high
```

## 主要特性

- **多会话并发与同构 Subagent 委派**：所有会话均由内核全局活跃进程表统一托管，支持模块化 Agent 预设（`agents.yaml`）、自定义子会话模型挡位（`subagents.yaml`）与会话复制、重命名、删除；主 Agent 可调用 `subagent` 工具创建或唤醒独立会话执行调查与验证（仅将最终结论带回主对话），派生的子会话实时浮现在左侧边栏，支持随时点开围观流式推理或人工无缝接管。
- **流式输出、思考强度切换与富文本渲染**：支持模型思考链（`reasoning`）与正文的 SSE 实时流式输出（可通过 `stream` 配置切换），支持配置思考强度（`effort`）顶层基线并通过 `configuration_update` 在不破坏前缀 KV 缓存的前提下中途变档；内置本地 `markdown-it` 与 `MathJax 4`，支持折叠查看思考过程与分类工具调用详情，支持离线渲染 LaTeX 数学公式。
- **多模态图片交互（输入 / 生图 / 看图）**：支持选择本地图片或直接从剪贴板粘贴截图发送（自动压缩编码并落盘至当前会话 `assets/` 目录回显），同时内置生图预览与按需读取图片供模型查看的多模态工具链。
- **三件套存档与完整留痕**：所有会话平铺保存在 `harness/sessions/{时间戳}_{uuid}/` 下，分离维护配置元数据 `meta.json`、前端展示轨 `ui_messages.json` 与模型协议轨 `api_messages.json`，并按五位序号落盘每次原始请求与响应流水 `http_logs/00001.json`、按需懒落盘超长命令输出 `powershell_outputs/00001.txt` 及异常堆栈 `error.txt`。
- **对话控制（停止 / 继续 / 回溯）**：运行期间点击 `⏹` 随时中断（支持父会话取消信号沿 Subagent 调用链自动穿透关停，也支持单独停止某个子会话），遇到手动停止、达到最大步数（`max_steps`）或请求报错时支持一键继续/重试；每轮 `user` 消息通过 `rewind_to` 锚点精确关联双轨历史，支持点击 `↩` 一键回溯截断并将原文本回填输入框。
- **工作区与容器沙箱**：文件操作工具严格限制在当前会话的 `workspace_dir` 内，自动拦截越界路径访问并返回相对路径提示；命令行工具运行在按会话隔离的 `--rm` Docker 容器（`msh-{session_id}`）中（挂载当前工作区至 `/workspace`，若配置了全局 `skills_dir` 则额外读写挂载至 `/skills`），执行命令前按需检查容器存活状态并自动自愈重拉，在会话删除、工作区变更或服务退出时自动清理。

## 内置工具

右侧边栏支持按会话按需勾选以下工具组：

| 工具组 | 工具名 | 说明 |
| --- | --- | --- |
| `base` | `list_files` | 列出工作区指定目录下的文件树结构（遵循 `.gitignore` 忽略规则） |
| `base` | `read_file` | 读取指定文件的完整文本内容 |
| `base` | `write_file` | 创建新文件或覆盖写入完整文件内容 |
| `base` | `edit_file` | 通过精确匹配 `old_str` 并替换为 `new_str` 对文件做局部修改 |
| `bash` | `bash` | 在挂载当前工作区（及可选全局 `skills_dir` 至 `/skills`）的 Docker 容器（镜像由 `docker_image` 配置）中执行 Bash 命令（首次调用自动启动容器，支持自定义超时时间与后台常驻运行） |
| `powershell` | `powershell` | 在当前工作区所在的 Windows 宿主机上执行 PowerShell 7（`pwsh`）命令（支持自定义超时时间、超时自动终止整棵子进程树，超长输出按需落盘供回读） |
| `web` | `web_search` | 在互联网上搜索关键词，返回相关网页的标题、链接与摘要（JSON 数组格式） |
| `web` | `web_fetch` | 提取指定 URL 网页的正文内容（Markdown 格式） |
| `image` | `generate_image` | 调用生图模型生成图片并落盘至当前会话 `assets/`，在前端直接展开预览 |
| `image` | `view_image` | 按需读取会话 `assets/` 或工作区内的图片，借道 `user` 消息回传给 Agent 查看 |
| `subagent` | `subagent` | 创建或唤醒独立会话执行子任务（支持新建会话、多轮追问与中断续跑，共享工作区目录），仅提纯最终结论汇报回当前对话 |

> 环境前提：启用 `bash` 需本机安装并运行 Docker，并在配置中填写 `docker_image`（例如 `nikolaik/python-nodejs:python3.12-nodejs26`），首次使用前建议先执行 `docker pull <镜像名>` 预拉取镜像，避免首次调用工具时因下载镜像导致超时；启用 `powershell` 需在 Windows 宿主机安装 PowerShell 7（确保 `pwsh` 已加入系统 `PATH`）。

## 源码导读

模块位于 [`src/ms_toolbox/harness/`](../src/ms_toolbox/harness/)，按“存储层 ➔ 内核层 ➔ 外壳与工具层”清晰解耦：

- **`config.py`（配置、Agent 预设与 Subagent 挡位加载）**
  管理 `harness/` 子目录下的 `config.yaml`、`agents.yaml`、`subagents.yaml` 与 `sessions/`。
- **`main.py`（极简命令行入口）**
  解析 `--port` 命令行参数并按需启动 `webui.start_webui(port)`。
- **`kernel.py`（核心 Agent 循环与全局调度中枢）**
  系统唯一运行中枢（详细调度原语、取消穿透与状态广播见 [内核调度与执行循环契约](./harness/kernel.md)）。集中维护活跃会话表 `running_tasks`（防并发踩踏与环形死锁），通过 `build_request()` 动态组装请求外壳，并通过 `run_agent_loop()` 驱动最直观的 ReAct 循环（请求大模型 ➔ 落盘 `http_logs/` ➔ 同步 `to_thread` 或异步 `await` 执行工具 ➔ 步数与中断控制），同时通过事件钩子向外壳层广播最新状态。
- **`webui.py`（单端口 HTTP + WebSocket 服务与 Web 外壳）**
  利用 `websockets` 的 `process_request` 钩子在单端口上同时托管 `site/` 静态资源、`sessions/` 会话图片与 WebSocket 通信（详细协议与视图架构见 [Web UI 外壳与前端视图契约](./harness/webui.md)）；挂载 `kernel` 监听器向在线浏览器实时广播运行状态、消息快照与流式增量。
- **`llm.py`（大模型 HTTP 通信与 SSE 流式组装）**
  向上游屏蔽流式与非流式接口差异，对外统一提供 `fetch_llm(request_body, on_delta)`。开启 `stream: true` 时，`iter_sse_chunks()` 逐行剥离 SSE 协议壳，一边通过 `on_delta` 实时向上转发思考与正文增量，一边由 `StreamAssembler` 重新拼回与非流式结构完全一致的 `response_body`。
- **`session.py`（纯同步会话存档管理）**
  不依赖异步事件循环与网络通信，纯粹负责本地 `sessions/{session_id}/` 下三件套存档与双轨状态维护（见 [会话存档与双轨消息契约](./harness/session.md)）：包括会话创建、读取、复制、重命名与删除、配置同步、附件落盘、原始流水与错误留痕、安全中断块读写（`get_interrupt` / `pop_interrupt`），以及基于 `rewind_to` 锚点的双轨回溯截断。
- **`tools/`（自动 Schema 解析与同步/异步工具实现）**
  （工具签名规范、`ToolResult` 返回值契约与接入清单见 [工具开发与接入契约](./harness/tools.md)）
  - `__init__.py`：`build_tools()` 按勾选的工具组组装 Schema 与 `tool_map`，并提供 `format_tool_groups_doc()` 单一数据源动态生成工具组摘要。
  - `utils.py`：提供统一封装返回值的 `ToolResult`，以及基于 `docstring_parser` 解析 Google 风格 Docstring 自动生成 JSON Schema 的 `function_to_tool()`。
  - `base.py`：实现 4 个基础文件操作函数，通过 `resolve_workspace_path` 校验工作区边界并统一使用相对路径反馈。
  - `bash.py`：按会话管理 `msh-{session_id}` Docker 容器的启动、命令执行（含超长输出首尾截断保护）与销毁。
  - `powershell.py`：在当前工作区所在的 Windows 宿主机上执行 PowerShell 7 命令（含中文编码兼容、输出流合并、超长输出按需落盘与超时子进程树清理）。
  - `web.py`：封装底层提供商（当前支持 Tavily）暴露 `web_search` 与 `web_fetch` 工具。
  - `image.py`：通过模型挡位映射调用生图接口落盘至 `assets/`，并提供支持双路径查找的 `view_image` 看图工具。
  - `subagent.py`：异步协程工具，基于真实 `session_id` 寻址并通过 `await kernel.run(session)` 驱动子会话，将最终结论或中断状态以类 HTTP 报文格式回传调用方。
- **`site/`（零构建模块化原生前端）**
  无任何打包构建步骤，按四大区域 1:1 拆分 HTML 顶层 ID、原生嵌套 CSS 与 ES Modules：由总控 `main.js` 集中维护 WebSocket 连接与会话状态，单向调度 `left-sidebar.js`、`message-list.js`、`chat-box.js`、`right-sidebar.js` 完成增量 DOM 渲染与交互响应。

## 架构契约文档

针对各层边界的数据结构与扩展规范，`docs/harness/` 目录下提供了四份专项契约文档供迭代开发时查阅：

| 文档 | 核心内容 |
| --- | --- |
| **[内核调度与执行循环契约](./harness/kernel.md)** | LLM OS 四层边界、`build_request` 与 `run_agent_loop` 循环、`running_tasks` 并发与取消穿透、`add_listener` 广播及三端 `interrupt` 对称矩阵 |
| **[会话存档与双轨消息契约](./harness/session.md)** | `sessions/` 三件套（`meta` / `ui_messages` / `api_messages`）结构、四类内容块、上游协议兼容写入约定及 `rewind_to` 双轨锚点回溯 |
| **[工具开发与接入契约](./harness/tools.md)** | 同步/异步双模工具签名、Google Docstring 自动 Schema 解析、`ToolResult` 三字段契约、`bash` / `powershell` 命令执行规范、`subagent` 报文规范及新增工具组接入清单 |
| **[Web UI 外壳与前端视图契约](./harness/webui.md)** | `webui.py` 单端口托管与内核挂载、WebSocket 三类消息协议、原生 CSS 嵌套隔离、Coordinator 单向数据流及 `#message-list` 增量流式渲染 |
