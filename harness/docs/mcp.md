# Harness 外部 MCP (stdio) 接入与配置契约

本文档定义 Harness 外部扩展通道 **MCP (Model Context Protocol, stdio)** 的配置文件规范、敏感凭据 `${VAR_NAME}` 展开机制、纯标准库 JSON-RPC 2.0 传输引擎（`harness/backend/src/ms_harness/tools/mcp.py`）、双阶段进程生命周期以及与全栈各层的正交协作边界。

> 内核内置 6 大原语（`read` / `write` / `edit` / `shell` / `subagent` / `skill`）及其 Google Docstring Schema 编译规则见 [工具开发与接入契约](./tools.md)。

---

## 1. 正交分家原则与两处标准溯源

Harness 将**内核内置工具**与**外部 MCP 工具**在配置、协议、持久化与 UI 上严格正交分家：

- **`tools: list[str]`**：仅包含 6 个内核内置原语（`read`、`write`、`edit`、`shell`、`subagent`、`skill`），经 `validate_tool_names()` 严格 Fail-closed 校验；
- **`mcp: list[str]`**：按 **MCP Server 整组名称**启停（例如 `["web", "sqlite"]`），经 `validate_mcp_servers()` 严格 Fail-closed 校验；启用某个 Server 后，其暴露的全部工具以 `<server>__<tool>` 命名空间一次性合并冻结至会话 `meta.json` 的 `tool_schemas` 中（保护多轮 KV Cache）。

在配置设计与密钥管理上，Harness 显式对齐两项社区事实标准：

1. **为什么 `MSH_HOME/mcp.json` 是目录下唯一的 JSON 配置文件（而非 YAML）？**
   `config.yaml` / `agents.yaml` / `subagents.yaml` 均为 Harness 自有配置，使用人类更易读写的 YAML；而 **`MSH_HOME/mcp.json` 为对齐社区 MCP `mcpServers` 生态标准特例采用 JSON 格式**，方便用户直接复制粘贴开源 MCP 仓库（Anthropic / MCP Registry / Claude Desktop / Cursor / Windsurf 等）提供的 `mcpServers` JSON 配置片段，零格式转换负担。
2. **为什么支持 `"env"` 中的 `${VAR_NAME}` 占位符展开？**
   `mcp.json` 中各 Server 的 `"env"` 字段支持对齐 **Claude Code `.mcp.json` 规范**的 `${VAR_NAME}` 环境变量展开：按名从 `MSH_HOME/.env` 或系统环境变量动态载入，从而保证 **`config.yaml` 与 `mcp.json` 均可保持零明文密钥**，全部敏感凭据统一隔离收口于 `MSH_HOME/.env`。

---

## 2. `MSH_HOME/mcp.json` 配置与 `${VAR_NAME}` 展开规范

### 2.1 文件结构与 Fail-closed 校验（`load_mcp_config()`）

- 文件路径固定为 `MSH_HOME/mcp.json`（默认 `%LOCALAPPDATA%\ms-harness\mcp.json`）。
- **文件不存在时**：默认无任何 MCP Server（返回空字典 `{}`，不自动生成干扰文件，前端自动隐藏 `mcp` 区块）。
- **文件存在时**：按 UTF-8 解析 JSON，执行严格 Fail-closed 校验（任一项不符立即抛出清晰 `ValueError`）：
  - 顶层必须为 JSON 对象，且仅允许 `{}` 或 `{"mcpServers": { ... }}`（拒绝未知顶层键）；
  - 每个 Server 名称必须为仅含字母、数字、下划线或连字符（`^[A-Za-z0-9_-]+$`）的非空标识，**禁止包含双下划线 `__` 或空白字符**（避免与 `<server>__<tool>` 分隔符冲突）；
  - 每个 Server 配置项必须为 JSON 对象，包含：
    - `command`（必填，非空 `string`）：可执行命令名或绝对路径（Windows 侧启动前自动经 `shutil.which()` 解析 `.cmd`/`.exe`）；
    - `args`（可选，`string[]`）：命令行参数列表；
    - `env`（可选，`Record<string, string>`）：附加注入给该子进程的环境变量字典；
    - `cwd`（可选，`string`）：子进程工作目录。

### 2.2 `server.env` 的 `${VAR_NAME}` 展开与最小权限隔离（`_resolve_server_env()`）

每次启动 MCP 子进程前（发现期与执行期均即时解析，不将明文密钥长期缓存在配置对象中），仅对 `server.env` 字典的**字符串值**中匹配 `${VAR_NAME}`（合法环境变量标识符 `[A-Za-z_][A-Za-z0-9_]*`）的占位符执行展开：

1. **查找优先级**：
   - 优先从 `MSH_HOME/.env`（经 `python-dotenv` 的 `dotenv_values()` 读取）按名查找非空值；
   - 若 `.env` 未定义该键或值为空占位（如 `MY_KEY=`），回退读取进程环境变量 `os.environ.get(VAR_NAME)`；
   - 若两处均未定义，直接 **Fail-closed 抛出 `ValueError`**，明确指出出错的 Server 名、`env` 键名、缺失变量名与 `MSH_HOME/.env` 路径。
2. **最小权限隔离（绝不泄露其他 `.env` 密钥）**：
   - 最终注入给子进程的环境变量为 `{**os.environ, **resolved_server_env}`；
   - 未在当前 `server.env` 中显式引用的 `MSH_HOME/.env` 密钥（特别是 `OPENROUTER_API_KEY`）**绝不会**被自动注入给任何 MCP 子进程；
   - 对 `command` / `args` / `cwd` 不执行模板替换，避免误伤含 `$` 的路径或脚本参数。

### 2.3 配置示例

**`MSH_HOME/.env`**：

```dotenv
OPENROUTER_API_KEY=sk-or-v1-xxx
TAVILY_API_KEY=tvly-xxx
GITHUB_PERSONAL_ACCESS_TOKEN=ghp_xxx
```

**`MSH_HOME/mcp.json`**（同时展示社区 `npx` MCP Server 与本地 Python stdio MCP Server）：

```json
{
  "mcpServers": {
    "web": {
      "command": "npx",
      "args": ["-y", "tavily-mcp@latest"],
      "env": {
        "TAVILY_API_KEY": "${TAVILY_API_KEY}"
      }
    },
    "github": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": {
        "GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_PERSONAL_ACCESS_TOKEN}"
      }
    },
    "local_chem": {
      "command": "python",
      "args": ["-u", "D:/my-mcp/chem_server.py"],
      "cwd": "D:/my-mcp",
      "env": {
        "CHEM_MODE": "strict"
      }
    }
  }
}
```

---

## 3. 极简 JSON-RPC 2.0 over stdio 引擎（`tools/mcp.py`）

为保持极简微内核与零重型 SDK 依赖，`tools/mcp.py` 仅基于 Python 标准库（`subprocess` / `threading` / `json` / `asyncio`）实现 MCP Tools 最小四步（NDJSON，每条 JSON 消息单行 `\n` 结尾，UTF-8 编码）：

1. **`initialize`**（请求，默认超时 `DISCOVERY_TIMEOUT = 15s`）：发送 `protocolVersion: "2025-03-26"`、`capabilities: {}`、`clientInfo: {"name": "ms-harness", "version": "0.1.0"}`；
2. **`notifications/initialized`**（通知）：握手确认；
3. **`tools/list`**（请求，默认超时 `15s`）：自动循环跟进 `nextCursor` 直至取完所有页（防 cursor 循环与重复工具名）；
4. **`tools/call`**（异步请求，默认超时 `CALL_TIMEOUT = 60s`）：传入原始工具名 `raw_name` 与参数对象 `arguments`。

### 3.1 传输健壮性与跨平台进程隔离

- **无弹窗与进程组隔离**：复用 `tools/shell.py` 跨平台规范——Windows 传 `creationflags=subprocess.CREATE_NO_WINDOW`，Linux/POSIX 传 `start_new_session=True`；
- **`stdout` 杂音容错**：逐行读取并解析 JSON，自动忽略部分 CLI 工具启动时误打到 `stdout` 的非 JSON 横幅杂音行，按 JSON-RPC `id` 精确路由响应；
- **`stderr` 持续排空与排障缓冲**：独立守护线程持续读取 `stderr` 防止管道写满死锁，保留最近 30 行环形缓冲，在握手超时、写入失败或进程崩溃时自动附带 `stderr` 尾部信息。

### 3.2 工具命名空间、Schema 映射与结果格式化

- **工具命名空间**：每个 MCP 工具暴露给大模型的 OpenAI Function Calling 名称统一为 **`<server_name>__<raw_tool_name>`**（例如 `web` 下的 `web_search` ➔ `web__web_search`），彻底消除跨 Server 工具重名冲突；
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

## 4. 双阶段进程生命周期（0 常驻后台进程 + 确定性清理）

MCP 子进程严格区分为**发现阶段**与**执行阶段**，确保平时零资源占用、会话内可保持有状态上下文，且任何退出路径下 100% 零僵尸/孤儿进程：

1. **发现阶段（Catalog / UI / Schema 冻结，`discover_mcp_servers()`）**：
   - 基于 `mcp.json` 的 `(resolved_path, st_mtime_ns, st_size)` 文件指纹做进程级线程安全缓存；
   - 缓存未命中或收到 `reload_agents` 时并发拉起各 Server 执行 `initialize` + `tools/list`，**拿到清单后立即关闭 `stdin` 并终止该发现子进程**；平时保持 **0 常驻后台子进程**。
2. **执行阶段（会话运行时池，`call_mcp_tool()`）**：
   - 当会话实际触发 `<server>__<tool>` 调用时，按 `(session_id, server_name)` 懒启动并复用 `McpStdioProcess`（同一会话内连续调用有状态 MCP 如 Playwright / SQLite 可保持会话状态，不同会话间完全进程隔离；同会话同 Server 串行加锁防并发交错）；
   - 业务错误（`isError` / JSON-RPC `error`）不销毁健康子进程；若子进程崩溃或传输超时断开，立即销毁失效实例，下次调用自动懒重建新进程。
3. **五重确定性清理钩子（统一复用 `kill_process_tree(pid)` 杀净进程树）**：
   - 单次 `tools/call` 遭遇 `asyncio.CancelledError`（如用户点击停止）或传输异常时，立即销毁对应 `(session_id, server_name)` 子进程树；
   - Web UI 删除会话（`delete_session`）时，调用 `await close_mcp_session(session_id)`；
   - Web UI 窗口切回触发 `reload_agents` 时，调用 `await close_all_mcp_sessions()` + `clear_mcp_cache()`；
   - `webui.py` 服务退出与 `headless.py` 无头任务结束的 `finally` 块中清理全部或对应会话的活跃 MCP 子进程；
   - 模块注册 `atexit.register(close_all_mcp_sessions_sync)` 兜底回收。

---

## 5. 全栈入口对齐速查

| 层次 | 文件 | MCP 契约 |
| --- | --- | --- |
| **存档层** | `session.py` | `meta.json` 持久化 `mcp: list[str]`（旧存档缺省归一化为 `[]`）；`Session.create` / `update_config` 将 `tools` + `mcp` 合并静态冻结为 `meta.tool_schemas`；`handoff` 完整继承 `mcp` |
| **预设层** | `config.py` / `agents.yaml` | Agent 预设支持可选 `mcp: list[str]`（非列表抛 `RuntimeError`），前端点击导入预设时按 `Object.hasOwn` 局部覆盖勾选态 |
| **编排层** | `tools/subagent.py` | `subagent(..., mcp=...)` 支持按整组挂载 MCP Server；空参 `subagent()` 手册自动追加 `可用 mcp Servers` 简表（`- "<name>" (<N> tools): <tool1, ...>`） |
| **无头 CLI** | `headless.py` | `task.yaml` 白名单包含可选 `mcp: list[str]`（非法报 `exit 2`），任务结束 `finally` 清理对应会话 MCP 子进程 |
| **通信协议** | `webui.py` / `protocol.ts` | `init_state` 与 `agents_updated` 下发 `mcp_servers: [{"name", "tool_count"}]`；`submit_chat`（新建）与 `update_config` 在 `config` 中携带 `mcp: string[]` |
| **前端视图** | `session-settings.ts` / `tool-block.ts` | `mcp_servers` 为空时隐藏；非空时在 `tools` 下方渲染干净的 `mcp` 4 列同构卡片（左 Checkbox + Server 名，右圆角 `tool_count` 数字胶囊，无 Tooltip/折叠抽屉）；消息流中 `<server>__<tool>` 自动走通用扳手（`Wrench`）卡片分支 |
