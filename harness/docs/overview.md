# Harness (msh)

一个用于学习与实践大模型 Agent 原理的轻量级本地 Web UI Harness Toy。当前基于 OpenRouter 驱动，支持多会话并发管理、流式思考与正文展示，以及宿主机文件读写改、本地统一终端命令执行（Windows PowerShell 7 / Linux Bash）、五模态感知与附件直传（文本代码 / 光栅图片 / PDF / 音频 / 视频）、外部技能扩展与 Subagent 子会话编排等核心原语调用。

## 快速启动

```bash
# 查看命令行帮助、退出码说明与完整 task.yaml 模板（不启动 Web 服务）
msh

# 使用 config.yaml 中的默认端口（8000）启动 Web UI
msh --webui

# 临时指定其他端口启动 Web UI（亦兼容旧版 msh --port 8080）
msh --webui 8080

# 无头模式执行 YAML 任务（仅向 stdout 输出与 subagent 同构的标准报文）
msh --task task.yaml
```

启动 Web UI 后在浏览器访问终端输出的本地地址（默认 `http://localhost:8000`）即可打开交互界面；无头模式详细契约见 [无头 CLI 契约](./headless.md)。

## 配置说明

首次运行时，程序会在用户配置目录（Windows 下为 `%LOCALAPPDATA%\ms-harness\`，可通过环境变量 `MSH_HOME` 覆盖该根目录）下直接平铺生成配置文件与会话目录：

- **`.env`**：敏感凭据隔离文件（首次运行自动创建 `OPENROUTER_API_KEY=` 模板，绝不覆盖已有内容）。统一存放 `OPENROUTER_API_KEY` 以及供 `mcp.json` 按名引用的外部 API Key，确保 `config.yaml` 与 `mcp.json` 零明文密钥。
- **`config.yaml`**：全局服务与非敏感环境配置。仅当文件不存在或为空时写入默认模板；非空文件解析失败会直接报错，绝不用默认值覆盖。
- **`mcp.json`**（可选）：标准 `MCP (stdio & Streamable HTTP)` 外部工具清单。**为对齐社区 MCP `mcpServers` 生态标准特例采用 JSON 格式**，支持唯二官方标准传输（`stdio` 与 `type: "http"`）、`env` / `headers` 的 `${VAR_NAME}` 按名展开（对齐 Claude Code `.mcp.json`，从 `.env` 或系统环境变量实时载入，未引用密钥零泄露）与 `includeTools` / `excludeTools` 互斥子工具静态过滤（对齐 Gemini CLI）；详见 [外部 MCP (stdio & Streamable HTTP) 接入与配置契约](./mcp.md)。
- **`agents.yaml`**：自定义多套 Agent 预设与局部覆盖配置块（支持可选 `mcp` 列表；切回浏览器窗口自动刷新下拉选项与 MCP 列表；新建对话时自动填入列表第 1 项）。
- **`subagents.yaml`**：自定义 `subagent` 工具可用的子会话模型列表（按需动态读取，修改后无需重启 `msh` 即时生效）。
- **`sessions/`**：所有历史对话的持久化数据目录。

以上文件均位于同一应用目录，Web 端通过 `open_app_dir` 请求在系统资源管理器中打开该目录后自行编辑。

`.env` 与 `config.yaml` 配置项如下：

```dotenv
# MSH_HOME/.env（敏感凭据集中存放；未设置时 OPENROUTER_API_KEY 允许回退系统环境变量）
OPENROUTER_API_KEY=sk-or-v1-xxx
# TAVILY_API_KEY=tvly-xxx   # 供 mcp.json 中的 "${TAVILY_API_KEY}" 按名引用
```

```yaml
port: 8000                                # 默认监听端口（可通过命令行 --webui / --port 覆盖）
max_steps: 0                              # 单次最大循环步数（留空默认 0，即不限步数；设为正整数限制单次循环上限）
handoff_tokens: 256000                    # 自动上下文交接水位基线（默认 256000，设为 0 关闭；遇 OpenRouter 涨价悬崖按 85%、小窗口按 80% 自动收紧）
stream: true                              # 是否启用流式输出（启动时读取一次，留空默认 true；设为 false 则等待完整响应后一次性渲染）
shell_max_output_chars: 50000             # `shell` 工具单次返回的最大字符数（留空默认 50000）
skills_dir: D:/path/to/skills             # 单一全局 Skills 目录（可选，供 sessions 按 skills 列表只读挂载）
url: https://openrouter.ai/api/v1/chat/completions
```

> 注：历史版本 `config.yaml` 中残留的旧字段（如 `api_key`、`tools_dir`）已不再读取，请将密钥迁移至 `MSH_HOME/.env`，外部工具迁移至 `MSH_HOME/mcp.json`。

`agents.yaml` 支持配置完整默认 Agent（放在第 1 项作为新建对话初始值）与局部参数覆盖积木（点击 `↓` 导入时仅覆盖条目中声明的键，显式留空则置空，未声明的键保持当前表单不变）：

```yaml
- name: 编程老师
  effort: medium                          # 思考强度（OpenRouter 7 档：max / xhigh / high / medium / low / minimal / none；留空或旧版 default 平滑归一为 medium）
  workspace_dir: D:/path/to/your/project  # 工作区目录（可在网页修改）
  model: google/gemini-4-carbon           # 模型名称
  provider: google-ai-studio/flex         # 锁定单一上游渠道以保证 KV 缓存命中（非空时固定写入单元素 order 且 allow_fallbacks: false）
  tools:                                  # 勾选的独立内置工具（仅五原语：read / write / edit / shell / subagent）
    - read
    - write
    - edit
    - shell
  skills:                                 # 可选：会话级启用的技能包目录名列表（来自 skills_dir，默认空）
    - code-review
  mcp:                                    # 可选：按整组名称启用的 MCP Server 列表（须在 mcp.json 中定义）
    - web
  system_prompt: '你是一位教授基础编程知识的老师...'

- name: 【模型】deepseek-v4.1-flash-1017
  model: deepseek/deepseek-v4.1-flash-1017
  provider: deepinfra/fp8/flex
```

`subagents.yaml` 直接以 OpenRouter 标准 `model` 名称作为唯一主键配置可用子会话模型（`model` 必填，`provider`、`effort` 与 `note` 可选；`effort` 支持 7 档，缺省/空串/旧版 `default` 时新建子会话采用默认 `medium`；`note` 与默认 `effort` 会随实时定价、涨价悬崖及官方简介一并展示在 `subagent()` 手册中）：

```yaml
- model: deepseek/deepseek-v4.1-flash-1017
  provider: deepinfra/fp8/flex
  note: 高性价比纯文本批处理

- model: google/gemini-4-hydrogen
  provider: google-ai-studio/flex
  effort: high
```

## 主要特性

- **极简扁平 5 原语微内核与三层正交能力架构（`tools` ➔ `skills` ➔ `mcp`）**：全面取消工具组与内核内置容器耦合，内置 5 个独立一等原语（`read`、`write`、`edit`、`shell`、`subagent`）。垂直扩展按形态走两条零侵入 Opt-in 正交通道：声明式知识与工作流通过遵循 `agentskills.io` 开放标准的 **`skills: list[str]`** 按技能包名称勾选，非空时编译期按需挂载只读 `skill` 工具（零代码执行入口，不依赖 `read`/`shell`，静态冻结入 `meta.tool_schemas`，详见 [skills.md](./skills.md)）；外部动态工具通过社区标准 **`MCP (stdio & Streamable HTTP)`**（`MSH_HOME/mcp.json`）按整组 Server 开关挂载（支持 `includeTools` / `excludeTools` 子工具过滤与 `env` / `headers` `${VAR_NAME}` 展开，平时 0 常驻后台进程/连接、会话内懒启动有状态复用，详见 [mcp.md](./mcp.md)）。文件系统三原语 `read` / `write` / `edit` 恒定基于宿主机 `HostFS`（不设人为路径栅栏）；终端原语 `shell` 按运行平台自动绑定 Windows PowerShell 7 或 Linux Bash。
- **多会话并发、空参懒加载手册与 Subagent 编排**：所有会话均由内核全局活跃进程表统一托管；`subagent` 工具采用极简纯静态常驻 Schema（100% 保护主会话 KV 缓存），支持前台同步与后台异步（`run_in_background=True`，完工自动通知、停止父会话不受影响）两种模式，首次调用可通过空参 `subagent()` 动态获取完整使用手册（自动标注各可用模型支持的多模态能力、本地环境规则与工作区相对路径交接规范）。派生的子会话实时浮现在左侧边栏，支持随时点开围观流式推理或人工无缝接管。
- **流式输出、思考强度切换与富文本渲染**：支持模型思考链（`reasoning`）与正文的 SSE 实时流式输出（可通过 `stream` 配置切换），支持配置思考强度（`effort`）顶层基线并通过 `configuration_update` 在不破坏前缀 KV 缓存的前提下中途变档；内置本地 `markdown-it` 与 `MathJax 4`，支持折叠查看思考过程与工具调用详情，支持离线渲染 LaTeX 数学公式。
- **五模态感知网关、统一附件卡片与双层降级保护**：支持选择、剪贴板粘贴或向输入框拖入全格式附件，以及通过 `read` 工具按二进制魔数统一感知 UTF-8 文本/代码、5 种光栅图片（对标 **Anthropic Claude Vision / Claude Code** 缩至 `1568×1568` WebP）、PDF（对标 **Anthropic Claude Code `Read`** 的 `≤10` 页直读 / `>10` 页强制 `pages` 单次 `≤20` 页无损切片）与主流音视频（对标 **Google Gemini CLI & OpenCode** 的 `20 MiB` 单文件上限 + 零转码原字节 Base64 直传，文本附件采用 Gemini CLI 引用块模板）；Web UI 将所有附件零分支统一渲染为紧凑矩形卡片（点击新标签页原生查看/播放）；同时基于 OpenRouter `/api/v1/models` 缓存精确识别模型五模态能力，提供双层降级保护（`read` 温和省略 + 请求发送前 `strip_unsupported_modalities()` 内存副本动态替换），中途切换模型绝不触发 `400` 报错，切回多模态模型时历史附件完好。
- **三件套存档与完整留痕**：所有会话平铺保存在 `sessions/{时间戳}_{uuid}/` 下，分离维护配置元数据 `meta.json`、前端展示轨 `ui_messages.json` 与模型协议轨 `api_messages.json`，并按五位序号落盘原始请求与响应流水 `http_logs/00001.json`、懒落盘超长命令输出 `shell_outputs/00001.txt` 及异常堆栈 `error.txt`。
- **对话控制与中断恢复**：运行期间点击 `⏹` 随时中断（父会话取消信号沿前台同步 Subagent 调用链自动穿透关停，后台子会话不受影响，也支持单独停止某个子会话），遇到手动停止、达到最大步数（`max_steps`）或请求报错时支持一键继续/重试；每轮 `user` 消息通过 `rewind_to` 锚点支持点击 `↩` 一键双轨回溯截断。

## 内置工具

设置面板与 `agents.yaml` / `subagent` / `msh --task` 支持按会话逐一独立勾选以下 5 个内置原语（`tools`，经 `validate_tool_names()` 严格 Fail-closed 校验）；声明式技能包通过独立正交参数 `skills` 按名称勾选（非空时动态挂载只读 `skill` 工具，见 [skills.md](./skills.md)）；外部 MCP Server 则通过独立正交参数 `mcp` 按整组启停（见 [mcp.md](./mcp.md)）：

| 工具名 | 作用域 / 环境 | 说明 |
| --- | --- | --- |
| `read` | 宿主机 `HostFS`（跟随 `workspace_dir`） | 五模态文件读取网关（单文件统一上限 `20 MiB`）：支持 UTF-8 纯文本（`offset`/`limit` 分页，单次上限 2000 行 / 50000 字符，SVG 与 `.ts` 按纯文本读取）、5 种光栅图片（`1568×1568` WebP）、PDF（`≤10` 页直读、`>10` 页传 `pages` 单次 `≤20` 页无损切片）及主流音视频（魔数识别零转码 Base64 直传），不支持的模态自动温和省略 |
| `write` | 宿主机 `HostFS`（跟随 `workspace_dir`） | 创建纯文本新文件或全量覆盖现有文件（自动创建缺失父目录，统一使用 UTF-8 编码与 LF 换行） |
| `edit` | 宿主机 `HostFS`（跟随 `workspace_dir`） | 通过精确查找 `old_str`（要求唯一命中 1 次）并替换为 `new_str` 对纯文本文件进行局部修改，自动嗅探并保留原文件 CRLF / LF 换行风格 |
| `shell` | 宿主机本地终端（Windows PowerShell 7 / Linux Bash） | 在当前工作区根目录执行本地命令（启动时按 `sys.platform` 静态绑定执行器与 Docstring；通过 `MSH_CMD` 环境变量传参 + `stdin=DEVNULL`，透传退出码，超长输出落盘 `shell_outputs/`，超时或停止时终止整棵子进程树 / 进程组） |
| `subagent` | 独立子会话编排 | 创建或唤醒独立子会话执行子任务（支持纯空参 `subagent()` 懒加载完整手册、新建会话、多轮追问与中断续跑、后台异步运行与只读状态查询），仅提纯最终结论带回当前对话 |

> 环境前提：启用 `shell` 时，Windows 宿主机需安装 PowerShell 7（确保 `pwsh` 已加入系统 `PATH`），Linux 宿主机需提供 `bash`；Harness 内核不再依赖 Docker。

## 源码导读

后端模块位于 [`harness/backend/src/ms_harness/`](../backend/src/ms_harness/)（包名 `ms-harness`，模块名 `ms_harness`），按“存储层 ➔ 内核层 ➔ 外壳与工具层”清晰解耦：

- **`config.py`（配置、`.env` 凭据、Agent 预设与 Subagent 模型表加载）**
  管理数据根目录（默认 `ms-harness`）下的 `.env`（经 `python-dotenv` 提供 `get_openrouter_api_key()` 与 `ENV_FILE`）、`config.yaml`（含 `skills_dir`、`get_shell_max_output_chars()` 与 `get_handoff_tokens()`）、`mcp.json` 路径（`MCP_JSON`）、`agents.yaml`（含可选 `skills` 与 `mcp`）、`subagents.yaml`（直接以 `model` 为键动态读取）与 `sessions/`，并提供 `open_harness_dir()`。YAML 读写线程安全（`RLock` + 每次新建 `YAML()` 实例），回写采用临时文件原子替换。
- **`handoff.py`（硅碳同构自动会话接力核心）**
  实现智能生效水位计算（`compute_effective_handoff_limit`：结合 `handoff_tokens`、`catalog.peek_pricing_cliff` 的 `85%` 与 `catalog.peek_context_length` 的 `80%`）、越线续聊防死循环棘轮（`compute_active_handoff_limit`）、确定性 `read`/`write`/`edit` 文件足迹提取（`extract_file_operations`），以及花费 `$0` 静态克隆预装首轮闭合交接上下文的 `create_handoff_session()`。
- **`main.py`（极简命令行入口）**
  解析 `--webui [PORT]`、`--port <PORT>`（兼容保留）与 `--task <task.yaml>` 命令行参数；无参空敲或 `-h/--help` 直接打印自解释帮助与 `task.yaml` 标准模板（不启动 Web 服务），按需分发至 `webui.start_webui(port)` 或 `headless.run_task_file(path)`。
- **`headless.py`（同构无头 CLI 任务执行器）**
  与 `tools/subagent.py` 完全同构（直接复用报文格式化、头部解析、会话查找、完结判定与预检函数）。使用 `ruamel.yaml` 严格校验 `task.yaml` 12 键白名单、OpenRouter 7 档 `effort`（新建默认 `medium`）、`tools` / `skills` / `mcp` 与 `workspace_dir`，在屏蔽内部日志输出的前提下驱动 `kernel.run(session)`，仅向 `stdout` 输出唯一一份标准报文并映射 `0/1/2` 退出码（契约见 [无头 CLI 契约](./headless.md)）。
- **`kernel.py`（全局多会话调度中枢）**
  系统唯一运行中枢（详细调度原语、取消穿透与状态广播见 [内核调度与执行循环契约](./kernel.md)）。集中维护全局活跃进程表 `running_tasks`、流式草稿/序号、重试状态、监听器总线、队列唤醒、后台子会话归属结算与 `start`/`stop`/`run` 取消穿透，并通过 `LoopHooks` 驱动 `loop.py`（薄导出 `build_request` 与 `run_agent_loop`）。
- **`loop.py`（单会话 ReAct 执行引擎）**
  单向向下依赖、绝不反向导入 `kernel`。实现前置模态校验与请求壳组装 `build_request()`、瞬态重试步进 `_request_step()`、响应落盘 `_record_assistant_step()`、Cache-Safe 自动交接 `_perform_handoff_step()` 与主循环 `run_agent_loop()`，经由轻量回调钩子 `LoopHooks` 与全局调度层解耦交互。
- **`queue.py`（会话统一持久化队列）**
  读写 `sessions/{session_id}/queue.json`，承接运行中提交的用户消息与后台通知；安全边界吸纳与 Idle-Wake 规则见 [内核调度契约](./kernel.md) §3.3。
- **`retry.py`（瞬态故障分级、畸形响应自愈与退避参数）**
  区分网络/网关瞬态错误（连接断连、超时、HTTP 408/429/5xx 等）、内容级有界自愈异常（`MalformedResponseError`、安全拦截与原生畸形结束码集合、钱包熔断阈值）与确定性失败，提供 `UpstreamError`、`MalformedResponseError`、`is_transient()` 与指数退避 `retry_delay()`。
- **`tool_stream.py`（工具调用参数流式节流器）**
  提供 `ToolCallThrottle`，对流式 `tool_calls` 参数增量按 60ms 窗口合并并在首见/名称变化/流结束前立即刷出，与 `stream_lock` 协同保证 `seq` 严格有序。
- **`webui.py`（单端口 HTTP + WebSocket 服务与 Web 外壳）**
  利用 `websockets` 的 `process_request` 钩子在单端口上同时托管 `webdist/` 前端构建产物、`sessions/{id}/assets/` 会话附件与 WebSocket 通信（详见 [HTTP + WebSocket 通信协议契约](./protocol.md)）。
- **`usage.py`（回合用量汇总）**
  纯函数 `accumulate_usage()`，把单步 LLM 响应累加进 assistant 消息的 `usage`（口径见 [会话存档与双轨消息契约](./session.md) §3.3）。
- **`catalog.py`（OpenRouter 模型目录与定价/涨价悬崖元数据缓存）**
  零循环依赖，进程级缓存 OpenRouter `/api/v1/models`（输入模态、上下文窗口、每 1M 定价、长上下文涨价悬崖与去噪简介）及 `/endpoints` 端点级折扣与悬崖，对外区分零 IO 只读 `peek_*` 与按需联网加载 `ensure_model_catalog` / `load_*` / `get_model_modalities`。
- **`llm.py`（大模型 HTTP / SSE 传输层与流式组装）**
  向上游屏蔽流式与非流式接口差异，对外统一提供 `fetch_llm(request_body, on_delta)`（流式时经 `StreamAssembler` 拼装响应、透传 `choice.error` / `native_finish_reason` / `delta.refusal` 并回调思考、正文与工具调用增量；连接超时 15s、有效数据帧超时 180s——空行与 `: OPENROUTER PROCESSING` 心跳不重置超时；主动取消或超时退出时在 `iter_sse_chunks` 与 `finally` 立即对底层套接字执行 `shutdown(SHUT_RDWR)` + `response.close()` 释放上游连接；提前断开且无结束标志或错误时抛 `ConnectionError`）与历史多模态块内存降级函数 `strip_unsupported_modalities()`。
- **`session.py`（纯同步会话存档管理）**
  不依赖异步事件循环与网络通信，纯粹负责本地 `sessions/{session_id}/` 下三件套存档与双轨状态维护（见 [会话存档与双轨消息契约](./session.md)）：包括会话增删改查、配置同步、附件落盘、`shell_outputs/` 路径管理、原始流水与错误留痕、安全中断块读写及 `rewind_to` 双轨回溯截断。
- **`tools/`（自动 Schema 解析、5 大内置原语、Scoped Skills 与标准 MCP 引擎）**
  （内置 5 原语签名与 `ToolResult` 契约见 [tools.md](./tools.md)；Scoped Skills 契约见 [skills.md](./skills.md)；MCP 外部扩展契约见 [mcp.md](./mcp.md)）
  - `__init__.py`：定义 `BUILTIN_TOOLS`（5 原语），按 `tools` ➔ `skills` ➔ `mcp` 顺序统一提供三层正交 Fail-closed 校验 `validate_tool_names()`（5 内置原语）、`validate_skill_names()`（全局可用技能）与 `validate_mcp_servers()`（`mcp.json` 注册 Server），以及 `build_tool_schemas()`、`build_tool_map()`、`build_tools()`、`format_tools_doc()`、`format_skills_doc()`、`format_mcp_doc()`。
  - `mcp.py`：标准 MCP（`stdio` 纯标准库 + `Streamable HTTP` `httpx` `trust_env=True`）客户端引擎，严格字段白名单校验 `MSH_HOME/mcp.json`（支持 `includeTools` / `excludeTools` 互斥过滤及执行期二次校验），按 Claude Code `.mcp.json` 规范实时展开 `env` / `headers` 中的 `${VAR_NAME}`（优先 `MSH_HOME/.env`，回退 `os.environ`，零越权泄露），支持 `application/json` & W3C SSE 双模式响应、404 会话过期自动重握手与关闭期 `HTTP DELETE`（兼容 `405`），实现发现期 0 常驻进程/连接 + 执行期 `(session_id, server_name)` 懒启动复用与全链路确定性清理。
  - `utils.py`：提供双字段 `ToolResult`、业务失败标记 `ToolError`、纯内存 Pillow WebP 压缩编码 `encode_image_bytes()`、超长输出序号落盘 `save_full_output()` 以及基于 Google Docstring 自动生成 JSON Schema 的 `function_to_tool()`。
  - `media.py`：单一同源五模态媒体识别、校验与编码模块（统一被 `tools/fs.py`、`session.py` 与 `webui.py` 复用）：封装 `20 MiB` 体积硬守卫、五模态二进制魔数识别、`pypdf` PDF 页数检查与无损 `pages` 分页切片、光栅图 WebP 缩放编码以及 OpenRouter `file` / `input_audio` / `video_url` 协议块构造。
  - `fs.py`：实现无路径栅栏的宿主机文件系统后端 `HostFS` 与 `read`（五模态感知网关）、`write`、`edit` 文件三原语。
  - `shell.py`：跨平台本地终端工具，按 `sys.platform` 静态绑定 Windows PowerShell 7 (`pwsh`) 或 Linux Bash (`bash`) 执行器与静态 Docstring；通过 `MSH_CMD` 环境变量传参 + `stdin=DEVNULL` 执行命令（含退出码透传、UTF-8/GBK 编码兼容、输出流合并、超长输出落盘 `shell_outputs/`、超时与手动停止时进程树 / 进程组强杀）。
  - `skill.py`：遵循 `agentskills.io` 开放标准的 Scoped Skills 引擎（零执行入口，不依赖 `read`/`shell`），从单一全局 `skills_dir` 实时扫描 `<dir_name>/SKILL.md`（兼容目录软链接 / Windows Junction），提供 `discover_skills()`、`validate_skill_names()`、`build_skill_schema()`（将已启用技能目录内嵌 `description` 并用 `enum` 锁定 `name`）、`format_skills_doc()` 与带执行期白名单二次硬拦截的 `create_skill_tool()`（按白名单只读 `SKILL.md` 及 `scripts/` / `references/` / `assets/` 下非隐藏 UTF-8 纯文本）。
  - `subagent.py`：异步协程工具，支持空参 `subagent()` 懒加载动态完整手册，基于真实 `session_id` 寻址前台通过 `await kernel.run(session)`、后台通过 `kernel.launch_background()` 驱动子会话，以调用方中立文案与类 HTTP 报文回传最终结论或中断状态。
- **`harness/frontend/`（前端源码，Vite + TypeScript + Tailwind CSS v4）**
  位于 [`harness/frontend/`](../frontend/)，在该目录执行 `npm ci && npm run build` 后产出到 `harness/backend/src/ms_harness/webdist/`（不入库，随 wheel 分发），由 `webui.py` 托管；从源码运行 `msh` 前需先构建一次。视图架构见 [前端架构与视图规范](./frontend.md)。

## 架构契约文档

针对各层边界的数据结构与扩展规范，`harness/docs/` 目录下提供了八份专项契约文档供迭代开发时查阅：

| 文档 | 核心内容 |
| --- | --- |
| **[内核调度与执行循环契约](./kernel.md)** | LLM OS 四层边界、`build_request` 前置五模态校验、内存多模态动态降级、`run_agent_loop` 循环、`running_tasks` 取消穿透与三端 `interrupt` 对称矩阵 |
| **[会话存档与双轨消息契约](./session.md)** | `sessions/` 三件套（`meta` / `ui_messages` / `api_messages`）与 `shell_outputs/` 输出目录结构、四类内容块、上游协议兼容写入约定及 `rewind_to` 双轨锚点回溯 |
| **[内置工具与原语开发契约](./tools.md)** | 5 大内置原语扁平架构、Google Docstring 自动 Schema 解析、`ToolResult` 双字段契约与 `subagent` 懒加载手册契约 |
| **[技能包（Scoped Skills）接入与配置契约](./skills.md)** | `tools` ➔ `skills` ➔ `mcp` 正交定位、`agentskills.io` 对齐取舍、单一全局 `skills_dir` 发现校验、动态 Schema 静态冻结与执行期只读安全契约 |
| **[外部 MCP (stdio & Streamable HTTP) 接入与配置契约](./mcp.md)** | `MSH_HOME/mcp.json` 双标准传输与 `${VAR_NAME}` 展开、`includeTools`/`excludeTools` 子工具过滤、`<server>__<tool>` 命名空间与双阶段生命周期 |
| **[HTTP + WebSocket 通信协议契约](./protocol.md)** | `webui.py` 单端口托管与内核挂载、静态资源与会话附件访问边界、WebSocket 三类消息协议 |
| **[无头 CLI 契约](./headless.md)** | `msh --webui` / `msh --task` 入口用法、`task.yaml` 12 键白名单校验、与 `subagent` 同构的四分支 + `status_only` 路由、纯净输出与 `0/1/2` 退出码 |
| **[前端架构与视图规范](./frontend.md)** | `harness/frontend` 单向数据流、状态约定、消息流与设置面板（含 `tools` / `skills` / `mcp` 4 列开关）视图规范、E2E 离线验收体系 |
