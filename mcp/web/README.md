# Web MCP（`web_search` / `web_fetch`）

一个使用 uv 管理、通过 **MCP stdio** 传输的标准 MCP 服务，同时提供与 MCP 共用同一内核的本地 CLI 入口（`web-cli`）。对外只提供两个工具：

- `web_search(query: str) -> str`：搜索互联网，返回 JSON 数组字符串，每项为 `{"title", "url", "snippet"}`，最多 5 条。
- `web_fetch(url: str) -> str`：抓取网页正文（Markdown），超过 50,000 字符时截断并附加说明。

底层支持 Tavily 和 DeepSeek。两个工具的对外名称、参数和返回格式不暴露服务商名称。

## 环境与运行

要求已安装 [`uv`](https://docs.astral.sh/uv/)（Python 版本见 `.python-version`，由 uv 自动准备环境）。

```bash
# 首次或依赖变更后同步依赖
uv sync

# 复制环境变量模板并填写（Windows PowerShell）
Copy-Item .env.example .env

# 启动 MCP stdio 服务（正常由 MCP 客户端托管，无需手动常驻）
uv run web-mcp
```

### `.env` 配置

项目只读取项目根目录的 `.env`，不读取旧的 `config.yaml`。`.env` 在服务启动时加载一次，已存在的环境变量优先于 `.env` 中的同名值。

```dotenv
PROVIDER=deepseek
# Tavily 支持单个 Key，也支持用英文半角逗号分隔多个 Key（如 tvly-key-a,tvly-key-b）
TAVILY_API_KEY=
DEEPSEEK_API_KEY=
```

规则：

- `PROVIDER` 只接受 `tavily` 或 `deepseek`，无默认值。
- 只需填写当前 provider 对应的 API Key（`TAVILY_API_KEY` 或 `DEEPSEEK_API_KEY`）。
- `TAVILY_API_KEY` 多 Key 规则：**只按英文半角逗号 `,` 分隔**（中文全角逗号 `，` 不当作分隔符），每项自动去首尾空格、忽略空项、按顺序去重；单个 Key 写法不变。不读取 `_2`、`_3` 等编号变量。
- 修改 `.env` 后需要重启 MCP 服务子进程（通常由 MCP 客户端重连完成）；CLI 每次执行是新进程，自然读取最新 `.env`。
- **绝不跨 provider fallback（保留）**：缺少 `PROVIDER`、provider 非法、缺少当前 provider 对应 Key 或 **DeepSeek** 上游请求失败时，都不会自动切换到另一家服务商。Tavily 额度全部不可用时也不会切换到 DeepSeek。
- **Tavily 多 Key 轮换（仅 Tavily 内部）**：
  - 每次 Tavily Search / Extract 调用从全部已配置 Key 中**随机抽取**一个发起请求。
  - 仅当上游返回额度限制状态码 **`432`（Key/Plan Limit exceeded）或 `433`（PayGo Limit exceeded）** 时，在**本次调用内部**跳过该 Key，从本次尚未试过的剩余 Key 中继续随机重试，直到成功或全部试完。
  - `429`（频率限流）、`401`（Key 无效/缺失）、`400/422`（参数/校验错误）、网络异常等均**不触发换 Key**。
  - **不做跨请求记忆、不落盘状态**：只在单次函数调用内部维护“本次已试过的 Key”集合，调用结束即丢弃（无黑名单文件、无跨调用内存标记）；下次调用或进程重开时所有 Key 重新参与随机。
  - 安全提示：多 Key 池适合放同类型的免费号 Key。如果某个 Key 所属账号开启了 Pay-as-you-go 自动按量付费（官方定价 $0.008/credit），免费额度用尽后正常请求会**消耗付费额度**；随机抽取不会区分“免费余额”与“付费余额”，请勿混入不想扣费的 Key。
- **Tavily 1 QPS 时间窗口**：
  - 同一进程内**所有发往 Tavily 的 HTTP 请求**（Search、Extract、不同 Key、以及换 Key 重试）共用一个发车间隔 **≥ 1 秒**的闸门（并发到达的请求在闸门处排队，每秒最多放行 1 个）。
  - MCP stdio 模式下同一服务子进程内持续生效；CLI 模式下每条命令进程内部生效（每条命令通常只发 1 次请求，重试时也遵守 1 秒间隔）。
  - 背景：Tavily 官方 Rate Limits 指南标称免费 Researcher 套餐为 **100 RPM（按组织/个人账户计）**，本地 1 QPS（≤ 60 RPM）窗口是为了平滑模型并发工具调用、避免瞬时突发触发 `429` 的保守保护。
- `.env` 已在 `.gitignore` 中忽略，请勿提交真实密钥。

## 接入 MCP 客户端

在支持 MCP 的客户端配置中加入。把下面的 `/path/to/ms-toolbox/mcp/web` 替换为您本机克隆仓库后 `mcp/web` 目录的实际路径（不要使用 Git 仓库地址，必须是本地绝对路径）：

```json
{
  "mcpServers": {
    "web": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "/path/to/ms-toolbox/mcp/web",
        "web-mcp"
      ]
    }
  }
}
```

> 出于隐私与安全考虑，文档示例不会写死任何人的本机用户名、盘符路径或真实 API Key。`.env` 只保存在您本机，提交到公开仓库前请确认 `git status` 中不包含它。

stdio 服务的标准输出（stdout）严格保留给 MCP JSON-RPC 消息；运行日志写入标准错误（stderr）。

## 本地命令行（CLI）调用方式

除了作为 MCP stdio 服务被客户端挂载，也可以通过 `uv run` 直接用命令行调用**同一套工具内核**。适合未在客户端原生挂载 MCP、但具备 shell / 命令行能力的 agent 或人工调试使用。

```bash
# 查看全部工具及其 inputSchema（JSON）
uv run web-cli --list-tools

# 搜索：子命令名 = MCP 工具名，参数名与 MCP 参数一致
uv run web-cli web_search --query "OpenRouter Realtime API"

# 抓取网页正文
uv run web-cli web_fetch --url "https://openrouter.ai/"

# 等价写法（不经过 pyproject scripts 入口时也可用）
uv run python -m web_mcp.cli web_search --query "OpenRouter Realtime API"
```

契约说明：

- **同一内核复用**：CLI 动态读取 `web_mcp.server.mcp` 的 `list_tools()` 生成参数解析器，并调用 `mcp.call_tool()`；`server.py` 的工具签名、参数契约与成功返回格式不变（仅错误处理对称补充了 `TavilyAPIError` 透传），MCP 的 `web-mcp` stdio 入口不变。
- **参数一致**：子命令为工具名（`web_search` / `web_fetch`），参数为 MCP 参数的 `--参数名`（`--query` / `--url`），必填/可选、参数数量与类型由同一份 `inputSchema` 决定。
- **配置一致**：每次 CLI 启动时与 MCP 启动一样调用 `load_environment()` 加载项目根目录 `.env`（规则同为进程已有环境变量优先）；因为是新进程，每次命令自然读取最新 `.env`。
- **成功输出一致**：stdout 原样输出 MCP 工具结果文本内容（不额外包装 JSON、不加换行）。
- **错误表现**：CLI 不走 JSON-RPC 信封；工具失败（`ToolError`）时把与 MCP `isError` 相同的错误文本写入 stderr，并以退出码 `1` 结束（stdout 保持为空）。命令行参数格式错误由 `argparse` 拒绝，退出码为 `2`，不会调用上游 API。
- **切换日志不污染正文**：Tavily 多 Key 遇到 `432`/`433` 切换时，只在 stderr 输出不含 Key 内容的提示（仅写 Key 在配置中的序号 `#1`、`#2`），stdout 仍然只输出工具正文。

## 错误处理契约

配置缺失、配置非法、参数非法和可预期的上游失败都会抛出 MCP Python SDK 的 `ToolError`。SDK 将其转换为 MCP 工具执行错误结果（协议字段 `isError: true`），并把错误说明文本放入 `content` 供大模型阅读；服务子进程保持运行，且不会以正常成功结果误导模型。日志只写 stderr，stdout 严格留给 MCP 协议消息。

### DeepSeek HTTP 状态码映射（Search + Fetch）

`src/web_mcp/deepseek.py` 集中处理 DeepSeek 的非 2xx HTTP 响应。Search 和 Fetch 分别采用官方指南对应的状态码表，命中后返回：

1. 该状态码在官方表格「说明」列中的原文；
2. `（HTTP <状态码>）` 标记；
3. 官方表格下方的重试建议原文：「遇到 HTTP 408、429 或 5xx 错误时，请等待后重试。遇到 HTTP 402 时，请先充值再重试。对于其它 4xx 错误，如不修改请求，请勿重试。」

模型最终收到的文本外层还会带 MCP Python SDK 自动添加的前缀 `Error executing tool <工具名>: `。因此 DeepSeek Fetch 的 HTTP 404 会明确告知模型「未能获取可用的网页内容」及官方列出的几种原因，而不是笼统的 `404 Client Error`，避免模型在不修改 URL 的情况下反复抓取。代码本身不做自动重试，也不做 provider fallback。

- 对官方表格未列出的 HTTP 状态码：使用项目自定义兜底文案，只附状态码和截断后的 `error.message`，不透传 HTML 或超长响应体。
- HTTP 200 但正文为空、网络异常（未拿到 HTTP 响应）等非 HTTP 状态码错误：使用通用温和错误提示。

### Tavily HTTP 状态码映射（Search + Extract，官方文案优先）

`src/web_mcp/tavily.py` 集中处理 Tavily 的非 2xx HTTP 响应，状态码表分别来自 Tavily 官方 Search 与 Extract 接口参考（OpenAPI `responses` 表，英文原文逐字引用）。格式为：

1. 对应端点官方状态码 `description` 原文（如 429 的 `Too Many Requests. Error messages and retry delays can vary by rate-limit rule.`）+ `（HTTP <状态码>）`；
2. 若运行期响应 JSON 带有 `detail.error` 等上游错误文字：附上 `上游返回：<上游实际文字>`（真实本次返回）；
3. 若运行期未给 `detail.error` 且官方表提供了无占位符的具体示例：附上 `官方文档示例：<示例原文>`（明确标注是文档示例而非本次返回）。
   - 特别注意：官方 `432` 的示例是 `<432 Custom Forbidden Error (e.g ...)>` 模板，官方说明其消息可自定义，因此代码**不把尖括号模板当固定文案**，以官方描述 + 上游实际返回为准。

针对特殊状态码：

- **`429`（频率限流）**：不换 Key、不自动长睡眠；额外附上 `Retry-After` 响应头返回值（若有）、官方 `Retry-After` 说明原文（`When present, the number of seconds to wait before retrying. Read the returned value; the delay can vary.`）以及官方 Rate Limits 指南原句（`If the response includes Retry-After, wait the indicated number of seconds before retrying.`），供模型按官方建议等待。
- **`432` / `433`（额度限制）**：先在本次调用内随机换未试过的 Key 重试；只有**全部 Key 都返回额度限制**时才抛 `TavilyAPIError`，文本首行是明确标注的项目自定义汇总（`本次调用已尝试全部 N 个 Tavily API Key，当前额度均不可用，未切换到其他服务商。`），后附最后一次上游错误的官方说明与详情。
- 其余状态码（`401`、`400`、`422`、`434`、`500` 等）：按官方说明与上游/示例文案返回，不触发换 Key。
- `server.py` 像处理 `DeepSeekAPIError` 一样将 `TavilyAPIError` 原样转换为 `ToolError`（MCP 协议结果仍带 SDK 前缀 `Error executing tool <工具名>: ` 与 `isError: true`；CLI 在 stderr 输出同一错误文本并退出码为 1），不套“暂时失败”外壳误导模型对余额耗尽立即重试。网络超时/连接失败等非 HTTP 状态码异常仍走通用温和错误提示。

### 错误文案来源对照（维护说明）

代码注释中也逐处标注了文案归属：

| 来源 | 范围 | 代码位置 |
| --- | --- | --- |
| **DeepSeek 官方原文** | 各 HTTP 状态码的说明文字、表下重试建议段落 | `deepseek.py` 中 `*_ERROR_DESCRIPTIONS`、`OFFICIAL_RETRY_GUIDANCE` |
| **Tavily 官方原文** | Search/Extract 各 HTTP 状态码说明、无占位符的官方错误示例、`Retry-After` 头说明及官方 429 重试指导句 | `tavily.py` 中 `*_ERROR_DESCRIPTIONS`、`OFFICIAL_ERROR_EXAMPLES`、`OFFICIAL_RETRY_AFTER_DESCRIPTION`、`OFFICIAL_429_RETRY_GUIDANCE` |
| **本项目自定义文案** | `.env` 配置缺失/非法提示、URL/关键词校验提示、未列出 HTTP 状态码兜底、网络异常/空正文提示、Tavily 多 Key 全部额度耗尽时的中文汇总行与 stderr 切换提示；外层中性 `（HTTP <状态码>）`、`上游返回：` 等结构标签 | `config.py`、`server.py`、`deepseek.py`、`tavily.py` 的自定义文案段 |
| **MCP Python SDK 自动生成** | `ToolError` 外层的固定前缀 `Error executing tool <工具名>: `；未知工具名、入参不符合 inputSchema 的参数校验错误文本；未预期代码异常对外的通用隐藏信息；以及 stderr 上的工具失败日志 | 由 `mcp` 库（当前 2.4.1）内部生成，项目不手写或修改这部分文本 |

所有项目主动抛出的 `ToolError` 文本都通过 MCP 标准工具错误结果返回给模型，不会被当作正常工具成功结果。

## 代码结构

采用 uv 官方推荐的 `src` 布局：

```text
pyproject.toml
uv.lock
src/web_mcp/
├── server.py     # MCPServer 实例、工具契约、错误转换与 stdio 入口
├── cli.py        # 本地 CLI 入口（复用 server.mcp 的 schema 与 call_tool）
├── config.py     # .env 加载、PROVIDER 与 API Key 校验
├── tavily.py     # Tavily 客户端（Search/Extract、多 Key 轮换、1 QPS 闸门、官方错误文案）
└── deepseek.py   # DeepSeek HTTP 客户端（接口地址、payload、响应映射）
```

## 测试

测试全部离线运行，不会调用真实的 Tavily / DeepSeek 接口：

```bash
uv run python -m unittest discover -s tests -v
```

## 参考规范与实现依据

以下全部为官方在线资料，**项目文档、代码运行和测试均不依赖任何临时下载文件或本地非跟踪目录**：

| 主题 | 官方在线资料 | 本项目对应实现 |
| --- | --- | --- |
| MCP 工具结果与错误处理 | [MCP Specification：Server Tools](https://modelcontextprotocol.io/specification/latest/server/tools) | `ToolError` 转为工具错误结果（协议字段 `isError: true`），文本由 `content` 提供给模型 |
| MCP stdio 传输 | [MCP Specification：Transports](https://modelcontextprotocol.io/specification/latest/basic/transports) | `mcp.run(transport="stdio")`；stdout 仅用于 JSON-RPC，日志写 stderr |
| Python SDK 接口 | [MCP Python SDK 文档](https://py.sdk.modelcontextprotocol.io/) | `MCPServer`、`@mcp.tool()`、`ToolError`（MCP 2.x API） |
| uv 包项目布局 | [uv 官方指南：Packaging](https://docs.astral.sh/uv/guides/package/) | `pyproject.toml`、`uv_build`、`src/web_mcp` 包布局及 `[project.scripts]` |
| DeepSeek Fetch 错误码 | [DeepSeek 官方文档：网页抓取指南（Fetch）](https://api-docs.deepseek.com/zh-cn/guides/fetch.md) | `deepseek.py` 的 `FETCH_ERROR_DESCRIPTIONS` 与重试指引 |
| DeepSeek Search 错误码 | [DeepSeek 官方文档：网页搜索指南（Search）](https://api-docs.deepseek.com/zh-cn/guides/search.md) | `deepseek.py` 的 `SEARCH_ERROR_DESCRIPTIONS` 与重试指引 |
| Tavily Search 接口参考 | [Tavily Search API Reference](https://docs.tavily.com/api-reference/endpoint/search.md) | `tavily.py` 的 Search 请求映射、`SEARCH_ERROR_DESCRIPTIONS` 与错误示例 |
| Tavily Extract 接口参考 | [Tavily Extract API Reference](https://docs.tavily.com/api-reference/endpoint/extract.md) | `tavily.py` 的 Extract 请求映射、`EXTRACT_ERROR_DESCRIPTIONS` |
| Tavily 限流指南 | [Tavily Rate Limits 指南](https://docs.tavily.com/guides/rate-limits.md) | `tavily.py` 的 `OFFICIAL_429_RETRY_GUIDANCE` 及 1 QPS 窗口背景说明 |
| Tavily 额度说明 | [Tavily Credits & Pricing](https://docs.tavily.com/guides/api-credits) | 免费额度与 Pay-as-you-go 计费说明（README 风险提示依据） |

DeepSeek 与 Tavily 的状态码文案均以官方在线文档为上游依据。如果官方后续更新文案，应同步核对并修改 `deepseek.py` / `tavily.py` 顶部的官方文案映射表及对应单元测试。
