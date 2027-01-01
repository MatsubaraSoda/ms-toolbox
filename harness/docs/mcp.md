# Harness 外部 MCP (stdio & Streamable HTTP) 接入与配置契约

本文档定义 Harness 外部扩展通道 **MCP (Model Context Protocol)** 的唯二标准传输协议（**`stdio`** 与 **`Streamable HTTP`**）、`MSH_HOME/mcp.json` 严格白名单配置契约、`env` / `headers` 敏感凭据 `${VAR_NAME}` 展开机制、子工具静态过滤（`includeTools` / `excludeTools`）、传输引擎实现（`harness/backend/src/ms_harness/tools/mcp.py`）、双阶段生命周期以及全栈正交协作边界。

> 内核内置 5 大原语（`read` / `write` / `edit` / `shell` / `subagent`）及其 Google Docstring Schema 编译规则见 [内置工具与原语开发契约](./tools.md)；声明式纯文本知识包扩展见 [技能包（Scoped Skills）接入与配置契约](./skills.md)。

---

## 1. 正交分家原则与四处标准溯源

Harness 将**内核内置工具**、**技能包（Scoped Skills）**与**外部 MCP 工具**在配置、协议、持久化与 UI 上严格三层正交分家（统一顺序 **`tools` ➔ `skills` ➔ `mcp`**）：

- **`tools: list[str]`**：仅包含 5 个内核内置原语（`read`、`write`、`edit`、`shell`、`subagent`），经 `validate_tool_names()` 严格 Fail-closed 校验；
- **`skills: list[str]`**：按技能包目录名显式勾选（默认 `[]`），经 `validate_skill_names()` 严格 Fail-closed 校验；非空时按需动态合成只读 `skill` 工具 Schema 并冻结至 `meta.tool_schemas`（详见 [skills.md](./skills.md)）；
- **`mcp: list[str]`**：按 **MCP Server 整组名称**启停（例如 `["web", "openrouter"]`），经 `validate_mcp_servers()` 严格 Fail-closed 校验；启用某个 Server 后，其经静态过滤后暴露的工具以 `<server>__<tool>` 命名空间按序合并冻结至会话 `meta.json` 的 `tool_schemas` 中（保护多轮 KV Cache）。

在传输范围、配置结构、过滤字段与工具命名空间上，Harness 严守 Clean Cut（拒绝废弃的早期 `sse` 传输，不引入交互式浏览器 OAuth 弹窗），显式对齐四项社区/一线大厂标准，零私人约定：

1. **JSON 格式 + `mcpServers` 顶层键（社区标准）**：`config.yaml` / `agents.yaml` / `subagents.yaml` 为 Harness 自有配置，使用人类更易读写的 YAML；而 **`MSH_HOME/mcp.json` 特例采用 JSON 格式**，便于直接复用社区开源 MCP `mcpServers` 片段。
2. **`type: "http"` + `url` + `headers` 与 `${VAR_NAME}` 展开（对齐 Claude Code `.mcp.json`）**：`stdio` 的 `env` 与 `http` 的 `headers` 统一支持 `${VAR_NAME}` 占位符按名从 `MSH_HOME/.env` 或系统环境变量实时展开，确保 `config.yaml` 与 `mcp.json` 零明文密钥。
3. **`includeTools` / `excludeTools` 子工具静态过滤（对齐 Gemini CLI，并收紧为互斥二选一）**：在 `mcpServers.<name>` 条目内原生支持按原始工具名静态白名单/黑名单过滤（如屏蔽远程端点内的收费推理或副作用工具），同一 Server 下两者互斥，杜绝优先级歧义。
4. **`<server_name>__<raw_tool_name>` 双下划线无前缀命名空间（对齐 OpenAI Codex CLI）**：MCP 官方协议（`server/tools`）仅要求聚合多 Server 工具的客户端使用本地唯一 Server 标识做前缀消歧，并未写死分隔符；Harness 采用双下划线二段式命名，显式对齐 OpenAI Codex CLI 的双下划线分隔符（`MCP_TOOL_NAME_DELIMITER = "__"`）与去历史遗留 `mcp__` 前缀（`NonPrefixedMcpToolNames`）新一代规范——既避免了单下划线方案（如 `mcp_<server>_<tool>`）无法无损切分含 `_` Server 名的缺陷，又因内核原生工具（5 原语及按需挂载的 `skill` 均不含 `__`）与 `mcp` 已正交分家而省去冗余 `mcp__` 头，为上游大模型 API 对 `function.name` 的 64 字符严格上限留足安全余量。

---

## 2. `MSH_HOME/mcp.json` 配置、静态过滤与 `${VAR_NAME}` 展开规范

### 2.1 文件结构与严格字段白名单校验（`load_mcp_config()`）

- 文件路径固定为 `MSH_HOME/mcp.json`（默认 `%LOCALAPPDATA%\ms-harness\mcp.json`）。
- **文件不存在时**：默认无任何 MCP Server（返回空字典 `{}`，不自动生成干扰文件，前端自动隐藏 `mcp` 区块）。
- **文件存在时**：按 UTF-8 解析 JSON，执行严格 Fail-closed 校验（任一项不符立即抛出清晰 `ValueError`）：
  - 顶层必须为 JSON 对象，且仅允许 `{}` 或 `{"mcpServers": { ... }}`（拒绝未知顶层键）；
  - 每个 Server 名称必须为仅含字母、数字、下划线或连字符（`^[A-Za-z0-9_-]+$`）的非空标识，**禁止包含双下划线 `__` 或空白字符**（避免与 `<server>__<tool>` 分隔符冲突）；
  - **`type` 字段**：可选，省略时默认为 `"stdio"`；若显式传入，**仅允许 `"stdio"` 或 `"http"`**（传入 `"sse"`、别名或非字符串一律 Fail-closed 报错）；
  - **按传输类型的严格字段白名单**（杜绝拼写错误静默失效或跨类型混写）：
    - **`type == "stdio"`** 仅允许键集合 `{"type", "command", "args", "env", "cwd", "includeTools", "excludeTools"}`（出现 `url`/`headers` 或任何未知字段一律报错）：
      - `command`（必填，非空 `string`）：可执行命令名或绝对路径（Windows 侧启动前自动经 `shutil.which()` 解析 `.cmd`/`.exe`）；
      - `args`（可选，`string[]`）：命令行参数列表；
      - `env`（可选，`Record<string, string>`，非空字符串键）：附加注入给该子进程的环境变量字典；
      - `cwd`（可选，`string`）：子进程工作目录。
    - **`type == "http"`** 仅允许键集合 `{"type", "url", "headers", "includeTools", "excludeTools"}`（出现 `command`/`args`/`env`/`cwd` 或任何未知字段一律报错）：
      - `url`（必填，非空 `string`）：须以 `http://` 或 `https://` 开头，不含空白，且经 `urlsplit` 校验包含合法主机名与端口；
      - `headers`（可选，`Record<string, string>`，非空字符串键）：附加发送给远程 MCP 端点的自定义 HTTP 请求头（如 `Authorization`）。

### 2.2 子工具静态过滤（`includeTools` 与 `excludeTools`，`stdio` / `http` 通用）

- **类型与互斥校验**：
  - `includeTools` 与 `excludeTools` 均为可选 `string[]`，每个元素须为无首尾空白的非空字符串（拒绝 `None`、布尔、数字、空串或非列表）；
  - **互斥护栏**：同一 Server 配置下 **`includeTools` 与 `excludeTools` 不可同时出现**（即使为空数组），否则直接 Fail-closed 抛出 `ValueError`。
- **双阶段生效语义（`McpServerConfig.is_tool_allowed(raw_name)`）**：
  - **发现阶段（`discover_mcp_servers()`）**：拿到原始 `tools/list` 清单并校验重名后，若配置了 `includeTools` 则仅保留 `raw_name in includeTools` 的工具（`includeTools: []` 保留 0 个工具）；若配置了 `excludeTools` 则剔除 `raw_name in excludeTools` 的工具。前端数字胶囊 `tool_count`、`subagent()` 手册简表与冻结写入 `meta.json` 的 `tool_schemas` 自然只包含过滤后的工具。
  - **执行阶段（`call_mcp_tool()` 防御性二次校验）**：每次发起实际工具调用前，实时重新读取 `mcp.json` 并按当前 Server 的 `includeTools` / `excludeTools` 校验 `raw_name`；若被过滤禁用，立即抛出清晰 `RuntimeError`，**绝不启动子进程或向远端 HTTP 端点发送任何请求**（即使会话在配置变更前已冻结旧 Schema 或持有活跃连接）。

### 2.3 `env` / `headers` 的 `${VAR_NAME}` 展开与最小权限隔离（`_resolve_secret_mapping()`）

`stdio` 的 `server.env` 与 `http` 的 `server.headers` 共用同一展开器 `_resolve_secret_mapping()`：每次建立连接或发送 HTTP 请求前实时解析（静态配置对象 `McpServerConfig` 中不滞留明文密钥），仅对字典**字符串值**中匹配 `${VAR_NAME}`（`[A-Za-z_][A-Za-z0-9_]*`）的占位符执行展开：

1. **查找优先级**：
   - 优先从 `MSH_HOME/.env`（经 `python-dotenv` 的 `dotenv_values()` 读取）按名查找非空值；
   - 若 `.env` 未定义该键或值为空占位（如 `MY_KEY=`），回退读取进程环境变量 `os.environ.get(VAR_NAME)` 的非空值；
   - 若两处均未定义或为空，直接 **Fail-closed 抛出 `ValueError`**，明确指出出错的 Server 名、`env.<key>` 或 `headers.<key>`、缺失变量名与 `MSH_HOME/.env` 路径。
2. **最小权限隔离（绝不外泄其他 `.env` 密钥）**：
   - `stdio` 子进程仅获得 `{**os.environ, **resolved_server_env}`，`http` 请求仅携带显式声明并展开的 `headers`；
   - 未在当前 Server 配置中显式引用的 `MSH_HOME/.env` 密钥（特别是 `OPENROUTER_API_KEY`）**绝不会**注入子进程或随 HTTP 请求头外泄；
   - 对 `command` / `args` / `cwd` / `url` 不执行模板替换。

### 2.4 配置示例（含 `stdio` 与 OpenRouter `Streamable HTTP`）

**`MSH_HOME/.env`**：

```dotenv
OPENROUTER_API_KEY=sk-or-v1-xxx
TAVILY_API_KEY=tvly-xxx
```

**`MSH_HOME/mcp.json`**（同时展示 OpenRouter Code Mode Streamable HTTP 的 `includeTools` 白名单、免 Key 官方标准站的 `excludeTools` 黑名单，以及本地/社区 `stdio` MCP）：

```json
{
  "mcpServers": {
    "openrouter": {
      "type": "http",
      "url": "https://mcp.openrouter.ai/mcp",
      "headers": {
        "Authorization": "Bearer ${OPENROUTER_API_KEY}"
      },
      "includeTools": ["search-docs", "execute"]
    },
    "mcp-spec": {
      "type": "http",
      "url": "https://modelcontextprotocol.io/mcp",
      "excludeTools": ["submit_feedback"]
    },
    "web": {
      "command": "npx",
      "args": ["-y", "tavily-mcp@latest"],
      "env": {
        "TAVILY_API_KEY": "${TAVILY_API_KEY}"
      }
    },
    "local_chem": {
      "type": "stdio",
      "command": "python",
      "args": ["-u", "D:/my-mcp/chem_server.py"],
      "cwd": "D:/my-mcp",
      "includeTools": ["lookup_molecule", "calc_mass"]
    }
  }
}
```

---

## 3. 双标准传输引擎实现（`tools/mcp.py`）

两种传输均实现 MCP Tools 最小四步：`initialize`（`protocolVersion: "2025-03-26"`、`capabilities: {}`、`clientInfo: {"name": "ms-harness", "version": "0.1.0"}`）➔ `notifications/initialized` ➔ `tools/list`（自动循环跟进 `nextCursor` 并防 cursor 死循环）➔ `tools/call`，共享超时基线 `DISCOVERY_TIMEOUT = 15.0s` 与 `CALL_TIMEOUT = 60.0s`。

### 3.1 `stdio` 引擎（`McpStdioProcess`）

基于 Python 标准库（`subprocess` / `threading` / `json` / `asyncio`）实现 NDJSON over stdio：

- **无弹窗与进程组隔离**：复用 `tools/shell.py` 跨平台规范——Windows 传 `creationflags=subprocess.CREATE_NO_WINDOW`，Linux/POSIX 传 `start_new_session=True`；
- **`stdout` 杂音容错**：逐行解析 JSON，自动忽略部分 CLI 工具启动时误打到 `stdout` 的非 JSON 横幅杂音行，按 JSON-RPC `id` 精确路由响应；
- **`stderr` 持续排空与排障缓冲**：独立守护线程持续读取 `stderr` 防止管道写满死锁，保留最近 30 行环形缓冲，在握手超时、写入失败或进程崩溃时自动附带 `stderr` 尾部信息。

### 3.2 `Streamable HTTP` 引擎（`_McpHttpSyncClient` & `McpHttpClient`）

由 Harness Python 主进程直接通过 **`httpx`**（显式保持 **`trust_env=True`**，天然继承宿主机 Python 网络/代理环境）发起 HTTPS JSON-RPC 请求，零本地桥接子进程；发现阶段在工作线程中使用同步 `httpx.Client`（避免在已有事件循环线程中误调 `asyncio.run`），执行阶段使用异步 `httpx.AsyncClient`（绑定所属运行事件循环）。严格遵循 MCP 官方 `Streamable HTTP` 规范（兼容 `2025-03-26` / `2025-06-18` / `2025-11-25`）：

1. **单条消息 POST 与标准协议头**：
   - 每条 JSON-RPC request / notification 均单独向 `url` 发送 `HTTP POST`（UTF-8 单对象，无 batch 数组）；
   - 携带 `Content-Type: application/json`、`Accept: application/json, text/event-stream` 以及实时展开后的用户自定义 `headers`（保留协议头不允许被用户自定义键意外覆盖）；
   - `initialize` 协商完成后，后续所有请求（`notifications/initialized`、`tools/list`、`tools/call`、`DELETE`）均携带 `MCP-Protocol-Version: <negotiated>`（优先取 `result.protocolVersion`，缺省回退 `"2025-03-26"`）；
   - 大小写不敏感读取 `initialize` 响应头 `mcp-session-id`；若服务端返回了非空 `Mcp-Session-Id`，后续所有 POST 与 DELETE 请求均原样携带该头（无状态服务端不返回该头则不携带、关闭不发 DELETE）。
2. **Notification 响应**：`notifications/initialized` 返回 `202 Accepted` / `204 No Content`（或 `200` 空体）即视为成功；非 2xx 按 HTTP 错处理，`200` 体含 JSON-RPC `error` 抛 `RuntimeError`。
3. **Request 响应双模式解析**（按剥离 `; charset=...` 后的 `Content-Type` 主类型分流）：
   - **`application/json`**：解析单条 JSON-RPC 响应对象并校验 `id` 与结构；
   - **`text/event-stream`（流式 W3C SSE，`_SseEventParser`）**：经 `client.stream("POST", ...)` 增量逐行解析，忽略 `:` 心跳/注释行，跳过空 `data` 引导帧（`2025-11-25` priming event），合并同一帧多行 `data:`（`\n` 拼接），兼容 EOF 尾帧无空行，忽略服务端中间 notifications 及其他 `id` 请求；**一旦匹配到 `msg.get("id") == request_id` 且包含 `"result"` 或 `"error"` 键的响应，立即提取结果并退出 `stream` 上下文关闭连接**；若流结束仍未收到目标响应，抛出清晰 `RuntimeError`。
4. **会话失效 `HTTP 404` 自动重握手**：
   - 当请求**携带了非空 `Mcp-Session-Id`** 且收到 **`HTTP 404`** 时，自动清空旧 Session ID 与协议版本，重新执行 1 次完整握手（不带旧 `Mcp-Session-Id` 的 `initialize` + `notifications/initialized`）并重试该请求 1 次；
   - 若请求**未携带 `Mcp-Session-Id`**（如首次 `initialize` 或无状态端点）就收到 `404`，视为 Endpoint URL 错误直接抛 `RuntimeError`，绝不重试死循环。
5. **错误分级处理**：
   - HTTP 非 2xx（`401` / `403` / `400` / `404` / `5xx`）：读取有限长度（4 KiB）响应体摘要（若为 JSON-RPC error 提取 `error.message`），抛出包含 Server 名、状态码与排障提示的清晰 `RuntimeError`（如 `401` 明确提示检查 `headers` / `.env`），并回收失效会话；
   - HTTP 200 下 JSON-RPC `error` 或 `result.isError == true`：与 `stdio` 一致提取错误文本抛 `RuntimeError`，**保持健康 HTTP 会话不销毁**。

### 3.3 工具命名空间、Schema 映射与结果格式化

- **工具命名空间**：每个允许暴露的 MCP 工具注入 LLM `tool_schemas` 时统一映射为 **`<server_name>__<raw_tool_name>`**（例如 `openrouter` 下的 `search-docs` ➔ `openrouter__search-docs`）。该二段式双下划线约定满足 MCP 官方 `server/tools` 的多 Server 前缀消歧要求，并显式对齐 **OpenAI Codex CLI** 的 `MCP_TOOL_NAME_DELIMITER = "__"` 与 `NonPrefixedMcpToolNames` 规范：一方面结合 2.1 节禁止 Server 名含 `__` 的规则实现无损可逆切分（不受含 `_` Server 名干扰），另一方面借助内核原生工具（5 原语及按需挂载的 `skill`）均不含 `__` 的正交边界省去冗余 `mcp__` 前缀，为上游 API `function.name` 的 64 字符上限留足余量；
- **OpenAI Tool Schema**：
  ```python
  {
      "type": "function",
      "function": {
          "name": f"{server_name}__{raw_name}",
          "description": raw_description or "",
          "parameters": input_schema or {"type": "object", "properties": {}},
      },
  }
  ```
- **返回内容与错误处理**：
  - 若 JSON-RPC 返回 `error` 或 `result.isError == true`：提取错误文本抛出 `RuntimeError`（由 `loop.py` 统一捕获并格式化为 `错误：RuntimeError: ...`，标记 UI 块为 `status="failed"`，不打断会话循环）；
  - 正常返回时遍历 `result.content`：拼接所有 `type == "text"` 文本，并对 `image` / `audio` / `resource` 等其他块提供简明可读文本兜底（`[image: <mime>]`、`resource.text` 等）。

---

## 4. 双阶段生命周期（0 常驻资源 + 确定性清理）

无论是 `stdio` 子进程还是 `http` 远程会话，均严格区分为**发现阶段**与**执行阶段**：

1. **发现阶段（Catalog / UI / Schema 冻结，`discover_mcp_servers()`）**：
   - 基于 `mcp.json` 的 `(resolved_path, st_mtime_ns, st_size)` 文件指纹做进程级线程安全缓存；
   - 缓存未命中或收到 `reload_agents` 时通过线程池并发发现各 Server：
     - `stdio` 拿完清单后立即关闭 `stdin` 并终止发现子进程；
     - `http` 拿完清单后若持有 `Mcp-Session-Id`，尽力发送一次短超时（3s）**`HTTP DELETE`**（携带 `Mcp-Session-Id`、`MCP-Protocol-Version` 与展开后的 `headers`，**静默兼容 `405 Method Not Allowed` 及任何关闭期异常**）并关闭 `httpx.Client`；
   - 平时保持 **0 常驻后台进程 / 连接**。
2. **执行阶段（会话运行时池，`call_mcp_tool()`）**：
   - 按 `(session_id, server_name)` 懒启动并复用 `McpStdioProcess` 或 `McpHttpClient`（同一会话内保持有状态上下文，不同会话间完全隔离；同会话同 Server 串行加锁防交错）；
   - 业务错误（`isError` / JSON-RPC `error`）不销毁健康实例；若子进程崩溃、网络/HTTP 非 2xx 故障或传输超时，立即销毁失效实例，下次调用自动懒重建。
3. **五重确定性清理钩子**：
   - 单次 `tools/call` 遭遇 `asyncio.CancelledError`（如用户点击停止）或传输异常时，立即移除对应 `(session_id, server_name)` 实例（`stdio` 调用 `kill_process_tree(pid)` 杀净进程树，`http` 立即中断流并安全释放连接池）；
   - Web UI 删除会话（`delete_session`）时，调用 `await close_mcp_session(session_id)`；
   - Web UI 窗口切回触发 `reload_agents` 时，调用 `await close_all_mcp_sessions()` + `clear_mcp_cache()`；
   - `webui.py` 服务退出与 `headless.py` 无头任务结束的 `finally` 块中调用 `await close_all_mcp_sessions()`（对 `http` 尽力发 `DELETE` 兼容 `405` 并 `aclose()`，对 `stdio` 杀净进程树）；
   - 模块注册 `atexit.register(close_all_mcp_sessions_sync)` 兜底回收（`stdio` 杀净进程树，`http` 同步安全释放引用、绝不阻塞死锁）。

---

## 5. 全栈入口对齐速查

| 层次 | 文件 | MCP 契约 |
| --- | --- | --- |
| **存档层** | `session.py` | `meta.json` 持久化 `mcp: list[str]`（旧存档缺省归一化为 `[]`）；`Session.create` / `update_config` 按 `tools` ➔ `skills` ➔ 过滤后的 `mcp` 工具顺序合并静态冻结为 `meta.tool_schemas`；`handoff` 完整继承 `mcp` |
| **预设层** | `config.py` / `agents.yaml` | Agent 预设支持可选 `mcp: list[str]`（非列表抛 `RuntimeError`），前端点击导入预设时按 `Object.hasOwn` 局部覆盖勾选态 |
| **编排层** | `tools/subagent.py` | `subagent(..., mcp=...)` 支持按整组挂载 MCP Server；空参 `subagent()` 手册自动追加 `可用 mcp Servers` 简表（`- "<name>" (<N> tools): <tool1, ...>`，仅含过滤后工具） |
| **无头 CLI** | `headless.py` | `task.yaml` 白名单包含可选 `mcp: list[str]`（非法报 `exit 2`），任务结束 `finally` 确定性清理活跃 MCP 子进程与 HTTP 会话 |
| **通信协议** | `webui.py` / `protocol.ts` | `init_state` 与 `agents_updated` 下发 `mcp_servers: [{"name", "tool_count"}]`（`tool_count` 为静态过滤后数量）；`submit_chat`（新建）与 `update_config` 在 `config` 中携带 `mcp: string[]` |
| **前端视图** | `session-settings.ts` / `tool-block.ts` | `mcp_servers` 为空时隐藏；非空时在 `tools` 与 `skills` 下方渲染干净的 `mcp` 4 列同构卡片（左 Checkbox + Server 名，右圆角 `tool_count` 数字胶囊，无 Tooltip/折叠抽屉）；消息流中 `<server>__<tool>` 自动走通用扳手（`Wrench`）卡片分支 |
