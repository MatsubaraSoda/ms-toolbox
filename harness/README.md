# Harness (`msh`)

MatsubaraSoda 个人 AI Agent Harness —— 轻量级本地 Web UI Agent 运行环境，采用前后端二元解耦工程与统一产品级文档库。

## 目录结构

```text
harness/
├── README.md        # 顶层一页通导航（本文件）
├── docs/            # 统一架构说明与各层契约文档
├── backend/         # 独立 Python 包（ms-harness / 模块 ms_harness / CLI 入口 msh）
└── frontend/        # 独立 Web 前端（Vite + TypeScript + Tailwind CSS v4）
```

- **后端（`backend/`）**：基于 `uv` 与 `uv_build` 管理，按「存储层 `session.py` ➔ 内核层 `kernel.py` ➔ 外壳与 5 大内置原语 `webui.py` / `tools/`」分层。单端口同时托管静态构建产物 `src/ms_harness/webdist/`、会话附件与 WebSocket 通信。
- **前端（`frontend/`）**：原生 DOM + Tailwind CSS v4 + Lucide + 本地离线 MathJax 4，构建产物直接输出至 `../backend/src/ms_harness/webdist/`（不入库，随 wheel 分发）。
- **用户数据目录**：默认平铺存放于系统配置目录（Windows 下为 `%LOCALAPPDATA%\ms-harness\`，包含 `.env`、`config.yaml`、`mcp.json`、`agents.yaml`、`subagents.yaml` 与 `sessions/`），支持通过环境变量 `MSH_HOME` 覆盖。其中 API Key 等敏感凭据隔离存放于 `.env`，`mcp.json` 对齐社区 `mcpServers` JSON 标准，支持 `stdio` 与 `Streamable HTTP` 双标准传输、`env` / `headers` 的 `${VAR_NAME}` 展开及 `includeTools` / `excludeTools` 子工具静态过滤。

## 安装与运行

需要先构建一次前端静态产物，再以 editable 模式安装为全局 CLI 工具 `msh`（需要 Node.js 22+ 与 Python 3.12+ / `uv`）：

```bash
# 1. 构建前端产物到 backend/src/ms_harness/webdist/
cd harness/frontend
npm ci
npm run build

# 2. 以 editable 模式安装全局命令 msh
cd ../backend
uv tool install -e .

# 3. 查看帮助与 task.yaml 模板（不启动 Web 服务）
msh

# 4. 启动本地 Web UI（默认 http://localhost:8000；亦兼容旧版 msh --port 8080）
msh --webui
msh --webui 8080

# 5. 无头模式执行 YAML 任务（仅向 stdout 输出与 subagent 同构的标准报文）
msh --task task.yaml
```

## 开发、构建与测试速查

### 后端（`harness/backend/`）

```bash
cd harness/backend
uv sync                  # 创建虚拟环境并安装依赖（含 pytest）
uv run pytest -q         # 运行后端单元测试与协议测试
uv run msh --port 8080   # 在隔离测试时可加 MSH_HOME=/tmp/msh-dev
uv build                 # 构建 sdist / wheel（需先构建前端）
```

### 前端与全栈 E2E（`harness/frontend/`）

```bash
cd harness/frontend
npm ci                         # 安装前端依赖
npm run dev                    # 启动 Vite 开发服务器（代理 /ws 与 /sessions 到 127.0.0.1:8000）
npm run typecheck              # TypeScript 类型检查
npm run build                  # 类型检查 + 产出到 ../backend/src/ms_harness/webdist/
npx playwright test e2e/unit   # 纯 Node 单元测试（无需浏览器与后端）
npx playwright test            # 全量单元测试 + 离线浏览器 E2E（需先 npm run build）
```

## 架构与契约文档（`docs/`）

| 文档 | 核心内容 |
| --- | --- |
| **[总览与配置说明](docs/overview.md)** | 产品特性、`.env` / `config.yaml` / `mcp.json` / `agents.yaml` / `subagents.yaml` 配置规范、5 大内置原语与源码导读 |
| **[内核调度与执行循环契约](docs/kernel.md)** | LLM OS 四层边界、`build_request` 前置校验、ReAct 循环、瞬态重试、统一队列与后台子会话结算 |
| **[会话存档与双轨消息契约](docs/session.md)** | `sessions/` 三件套文件布局、`meta.json`（含 `tools`、`skills`、`mcp` 与冻结 `tool_schemas`） / `ui_messages.json` / `api_messages.json` 契约与 `rewind` 回溯 |
| **[内置工具与原语开发契约](docs/tools.md)** | 5 大内置原语扁平架构、Google Docstring Schema 解析、`ToolResult` / `ToolError` 与 `subagent` 懒加载手册 |
| **[技能包（Scoped Skills）接入与配置契约](docs/skills.md)** | `tools` ➔ `skills` ➔ `mcp` 正交定位、`agentskills.io` 对齐取舍、单一全局 `skills_dir` 发现校验、动态 Schema 静态冻结与执行期只读安全契约 |
| **[外部 MCP (stdio & Streamable HTTP) 接入与配置契约](docs/mcp.md)** | `mcp.json` 双标准传输与 `${VAR_NAME}` 展开、`includeTools`/`excludeTools` 子工具过滤、`<server>__<tool>` 命名空间与双阶段生命周期 |
| **[HTTP + WebSocket 通信协议契约](docs/protocol.md)** | `webui.py` 单端口静态托管、访问安全边界与前后端 WebSocket 全量消息类型定义 |
| **[无头 CLI 契约](docs/headless.md)** | `msh --webui` / `msh --task` 入口规范、`task.yaml` 12 键白名单校验、同构报文格式与 `0/1/2` 退出码 |
| **[前端架构与视图规范](docs/frontend.md)** | `harness/frontend` 单向数据流、状态约定、流式渲染与设置面板（含 `tools` / `skills` / `mcp` 4 列开关）规范、离线 E2E 验收体系 |
