# Web MCP（`web_search` / `web_fetch`）

一个使用 uv 管理、通过 **MCP stdio** 传输的标准 MCP 服务。对外只提供两个工具：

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
TAVILY_API_KEY=
DEEPSEEK_API_KEY=
```

规则：

- `PROVIDER` 只接受 `tavily` 或 `deepseek`，无默认值。
- 只需填写当前 provider 对应的 API Key（`TAVILY_API_KEY` 或 `DEEPSEEK_API_KEY`）。
- 修改 `.env` 后需要重启 MCP 服务子进程（通常由 MCP 客户端重连完成）。
- **绝不 fallback**：缺少 `PROVIDER`、provider 非法、缺少对应 Key 或上游请求失败时，都不会自动切换到另一家服务商。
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

## 错误处理契约

配置缺失、配置非法、参数非法和可预期的上游失败都会抛出 MCP Python SDK 的 `ToolError`。SDK 将其转换为 MCP 工具执行错误结果（协议字段 `isError: true`），并把中文说明放入 `content` 供大模型阅读；服务子进程保持运行，且不会以正常成功结果误导模型。日志只写 stderr，stdout 严格留给 MCP 协议消息。

### DeepSeek HTTP 状态码映射（Search + Fetch）

`src/web_mcp/deepseek.py` 集中处理 DeepSeek 的非 2xx HTTP 响应。Search 和 Fetch 分别采用官方指南对应的状态码表，命中后返回：

1. 该状态码在官方表格「说明」列中的原文；
2. `（HTTP <状态码>）` 标记；
3. 官方表格下方的重试建议原文：「遇到 HTTP 408、429 或 5xx 错误时，请等待后重试。遇到 HTTP 402 时，请先充值再重试。对于其它 4xx 错误，如不修改请求，请勿重试。」

模型最终收到的文本外层还会带 MCP Python SDK 自动添加的前缀 `Error executing tool <工具名>: `。因此 DeepSeek Fetch 的 HTTP 404 会明确告知模型「未能获取可用的网页内容」及官方列出的几种原因，而不是笼统的 `404 Client Error`，避免模型在不修改 URL 的情况下反复抓取。代码本身不做自动重试，也不做 provider fallback。

- 对官方表格未列出的 HTTP 状态码：使用项目自定义兜底文案，只附状态码和截断后的 `error.message`，不透传 HTML 或超长响应体。
- HTTP 200 但正文为空、网络异常（未拿到 HTTP 响应）等非 HTTP 状态码错误：使用通用温和错误提示。
- Tavily 暂不映射官方 HTTP 错误表，保持原有通用错误处理。

### 错误文案来源对照（维护说明）

代码注释中也逐处标注了文案归属：

| 来源 | 范围 | 代码位置 |
| --- | --- | --- |
| **DeepSeek 官方原文** | 各 HTTP 状态码的说明文字、表下重试建议段落 | `deepseek.py` 中 `*_ERROR_DESCRIPTIONS`、`OFFICIAL_RETRY_GUIDANCE` |
| **本项目自定义文案** | `.env` 配置缺失/非法提示、URL/关键词校验提示、未列出 HTTP 状态码兜底、网络异常/空正文提示；外层中性 HTTP 状态码标注也属本项目添加 | `config.py`、`server.py`、`deepseek.py` 的自定义兜底段 |
| **MCP Python SDK 自动生成** | `ToolError` 外层的固定前缀 `Error executing tool <工具名>: `；未知工具名、入参不符合 inputSchema 的参数校验错误文本；未预期代码异常对外的通用隐藏信息；以及 stderr 上的工具失败日志 | 由 `mcp` 库（当前 2.4.1）内部生成，项目不手写或修改这部分文本 |

所有项目主动抛出的 `ToolError` 文本都通过 MCP 标准工具错误结果返回给模型，不会被当作正常工具成功结果。

## 代码结构

采用 uv 官方推荐的 `src` 布局：

```text
pyproject.toml
uv.lock
src/web_mcp/
├── server.py     # MCPServer 实例、工具契约、错误转换与 stdio 入口
├── config.py    # .env 加载、PROVIDER 与 API Key 校验
├── tavily.py    # Tavily HTTP 客户端（接口地址、payload、响应映射）
└── deepseek.py  # DeepSeek HTTP 客户端（接口地址、payload、响应映射）
```

## 测试

测试全部离线运行，不会调用真实的 Tavily / DeepSeek 接口：

```bash
uv run python -m unittest discover -s tests -v
```

## 参考规范与实现依据

以下全部为官方在线资料，**项目文档、代码运行和测试均不依赖本地 `tmp/` 目录或任何临时下载文件**：

| 主题 | 官方在线资料 | 本项目对应实现 |
| --- | --- | --- |
| MCP 工具结果与错误处理 | [MCP Specification：Server Tools](https://modelcontextprotocol.io/specification/latest/server/tools) | `ToolError` 转为工具错误结果（协议字段 `isError: true`），文本由 `content` 提供给模型 |
| MCP stdio 传输 | [MCP Specification：Transports](https://modelcontextprotocol.io/specification/latest/basic/transports) | `mcp.run(transport="stdio")`；stdout 仅用于 JSON-RPC，日志写 stderr |
| Python SDK 接口 | [MCP Python SDK 文档](https://py.sdk.modelcontextprotocol.io/) | `MCPServer`、`@mcp.tool()`、`ToolError`（MCP 2.x API） |
| uv 包项目布局 | [uv 官方指南：Packaging](https://docs.astral.sh/uv/guides/package/) | `pyproject.toml`、`uv_build`、`src/web_mcp` 包布局及 `[project.scripts]` |
| DeepSeek Fetch 错误码 | [DeepSeek 官方文档：网页抓取指南（Fetch）](https://api-docs.deepseek.com/zh-cn/guides/fetch.md) | `deepseek.py` 的 `FETCH_ERROR_DESCRIPTIONS` 与重试指引 |
| DeepSeek Search 错误码 | [DeepSeek 官方文档：网页搜索指南（Search）](https://api-docs.deepseek.com/zh-cn/guides/search.md) | `deepseek.py` 的 `SEARCH_ERROR_DESCRIPTIONS` 与重试指引 |
| Tavily 接口参考 | [Tavily 官方文档](https://docs.tavily.com/) | `tavily.py` 的 Search / Extract 请求与字段映射 |

DeepSeek 状态码文案以官方在线指南为上游依据。如果官方后续更新文案，应同步核对并修改 `deepseek.py` 顶部的映射表及其单元测试。
