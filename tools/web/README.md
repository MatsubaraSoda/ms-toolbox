# Web 外部联网工具（`web_search` / `web_fetch`）

本目录是接入 Harness `tools_dir` 的外部原生工具包（包名 `web`），对外只暴露两个联网工具：**搜索**与**网页抓取**。底层支持 Tavily 和 DeepSeek 两家服务商，通过本地 `config.yaml` 切换，调用方完全无感。

## 核心设计思路（为什么这么做）

- **扁平原生函数，不写 Schema**：在 `__init__.py` 末尾用 `TOOLS = [web_search, web_fetch]` 暴露两个普通同步 `def` 函数。Harness 负责读取 Google 风格 docstring 自动编译 OpenAI Function Calling Schema，并自动把同步函数放进工作线程（`asyncio.to_thread`）执行，所以我们不写 `async def`、不手写 Schema。
- **分层职责**：
  - `__init__.py`：只写**我们自己的对外契约**（函数签名、docstring、参数校验、统一输出格式、5 万字截断），以及读取 `config.yaml`、按 `provider` 分发。
  - `tavily.py` / `deepseek.py`：各自的**服务商客户端**，只负责自己家的请求地址、payload 组装和响应字段提取，把结果对齐成统一格式返回给 `__init__.py`。
- **在 Harness 进程内直接跑，不搞子进程**：讨论后明确放弃 `subprocess` 独立运行时方案——子进程涉及额外的进程生命周期管理，复杂且收益不大。本工具无内部状态、每次调用现读配置，直接在 Harness 进程里跑最干净；代码也不 import 任何 Harness 模块，方便单独调试。
- **零新增依赖**：HTTP 统一用 `requests`（不再用 `urllib` 手写包装），YAML 统一用 `ruamel.yaml`（`YAML(typ="safe")`），两者都是 Harness 自带依赖。
- **不过度设计**：个人自用项目。不做余额/用量查询（额度上限在服务商后台自行控制），不做自动重试或复杂兼容回退；失败直接抛异常，由 Harness 兜底格式化为 `错误：...` 返回给模型，不会中断会话。

## 对外协议契约（模型 / Harness 可见）

两个工具的 docstring 和返回内容中**均不出现服务商名字**。

1. **`web_search(query: str) -> str`**
   - 入参：`query` 搜索关键词。
   - 行为：返回 **5 条**结果（条数在客户端请求参数里写死为 5，不放进配置文件）。
   - 返回：JSON 数组字符串，每项固定为 `{"title": str, "url": str, "snippet": str}`；`snippet` 统一为**短摘要**；无结果时返回 `"[]"`。
2. **`web_fetch(url: str) -> str`**
   - 入参：`url` 完整网页链接（须以 `http://` 或 `https://` 开头，否则报 `ValueError`）。
   - 返回：Markdown 正文**纯文本**（不包 JSON、不带标题字段）。
   - 截断：保留 **50,000 字符**上限，超出截断并在末尾附 `[正文共 N 字符，超出 50000 字符上限，仅展示前 50000 字符]`。

## 配置契约（内部维护者可见）

只读 `__init__.py` 同目录下的 `config.yaml`，**每次调用实时读取**（改配置下次调用即生效，无需重启），**绝不读取全局环境变量或 `.env`**。

`config.yaml` 只有三个字段（全小写蛇形、顶格平铺，模板见 `config.example.yaml`）：

```yaml
provider: ""
tavily_api_key: ""
deepseek_api_key: ""
```

- 三个值默认均为空字符串 `""`（加引号，避免 YAML 把空白解析成 `None`）。
- `provider` **无默认值**，只接受 `tavily` 或 `deepseek`；为空或填错会直接报错（故意不设默认，防止一不小心误调 Tavily 扣费）。对应服务商的 key 为空也会报错。
- 旧的 `api_key` 单键配置已废弃，不再兼容。
- `config.yaml` 已被 `.gitignore` 忽略，不要提交真实 key。

## 本地参考资料（优先读这里，勿重复上网搜）

`tmp/` 目录下保管了开发时下载的官方文档（`tmp/` 已被 `.gitignore` 忽略，本机 agent 可直接读取；若换机器重新 clone 仓库，需重新拷贝或下载）：

| 文件 | 内容 |
| --- | --- |
| `tmp/tavily-search.md` | Tavily Search 接口文档（内嵌完整 OpenAPI YAML，含请求/响应/错误码 schema） |
| `tmp/tavily-extract.md` | Tavily Extract 接口文档（内嵌完整 OpenAPI YAML） |
| `tmp/deepseek-search.md` | DeepSeek 网页搜索接口文档（`POST /v1/tools/search`） |
| `tmp/deepseek-fetch.md` | DeepSeek 网页抓取接口文档（`POST /v1/tools/fetch`） |
| `tmp/deepseek-guide-search.md` | DeepSeek 网页搜索指南（搜索语法、计费、错误处理等） |
| `tmp/deepseek-guide-fetch.md` | DeepSeek 网页抓取指南（计费、错误处理等） |

注意事项与字段映射依据：

- **Tavily 文档开头的 frontmatter 不是 API 地址**：`tavily-*.md` 文件最顶部 YAML frontmatter 里的 `.well-known/search` 是 Tavily 文档站给 AI 搜索文档用的入口；真正的 API 在下方 `OpenAPI` 代码块里（`POST https://api.tavily.com/search` 和 `POST https://api.tavily.com/extract`，`Authorization: Bearer <key>`）。
- **短摘要映射**：对外 `snippet` 字段在 Tavily 取自结果项的 `content`，在 DeepSeek 取自结果项的 `snippet`（DeepSeek 另有 600–800 字的长摘要 `summary`，当前刻意不用，以后不够用再评估）。
- DeepSeek 接口 URL：`POST https://api.deepseek.com/v1/tools/search`（参数 `query`、`count`、`type: "text"`、`need_content: false`）与 `POST https://api.deepseek.com/v1/tools/fetch`（参数 `url` 为单个字符串，返回顶层 `content` 即 Markdown 正文）。注意 DeepSeek payload 里的 `"type": "text"` 指的是文本/图片搜索类型，与 Harness 无关。
