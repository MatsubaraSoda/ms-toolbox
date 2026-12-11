# Harness 工具开发与接入契约

本文档记录 Harness 工具函数的同步/异步双模签名、Google Docstring 自动 Schema 解析规则、返回值封装契约（`str` 与 `ToolResult`）、`subagent` 子会话委派规范，以及新增工具组时的完整修改清单。

---

## 1. 函数定义与 Schema 自动解析约定

Harness 不要求工具继承任何基类，同时支持**同步函数**与**异步协程函数**（由 `kernel.py` 通过 `inspect.iscoroutinefunction` 自动分流）：

- **普通同步函数（`def`）**：适用于文件 I/O、子进程调用或同步 HTTP 请求，内核统一通过 `asyncio.to_thread()` 放入工作线程调用，避免阻塞事件循环。
- **异步协程函数（`async def`）**：适用于需要直接调度内核协程的工具（如 `subagent`），内核直接在当前事件循环中 `await` 调用。

### 1.1 上下文闭包注入

大模型无需感知的会话级环境参数（如 `session_id`、`workspace_dir`、`assets_dir`），统一通过外层工厂函数（如 `create_base_tools(workspace_dir)`）以闭包形式绑定，**不出现在工具函数的形参列表中**，确保最终暴露给模型的参数列表最小化。

### 1.2 Google 风格 Docstring 契约

`tools/utils.py` 中的 `function_to_tool(func)` 使用 `docstring_parser` 直接解析函数的 `__doc__` 生成 OpenAI Function Calling JSON Schema。编写工具函数时需严格遵循以下格式：

```python
def run_command(command: str, timeout: int = 30, background: bool = False) -> str:
    """在当前工作区对应的 Linux 容器中执行 Shell 命令。

    Args:
        command (str): 要执行的 Shell 命令（例如 "ls -la" 或 "python3 main.py"）。
        timeout (int, optional): 超时时间（秒），默认为 30。
        background (bool, optional): 是否在后台常驻运行，默认为 False。
    """
```

解析映射规则如下：

| Python / Docstring 元素 | 生成的 Schema 字段 | 约束说明 |
| --- | --- | --- |
| `func.__name__` | `function.name` | 工具唯一标识，同时作为 `tool_map` 的路由键 |
| Docstring 顶部描述段落 | `function.description` | 自动合并 `short_description` 与可选的 `long_description`（注意首句 `short_description` 同时会被 `format_tool_groups_doc` 提取为工具组摘要） |
| `Args:` 中的参数名与描述 | `parameters.properties[name]` | 每个形参均需在 `Args:` 中声明括号类型与说明 |
| 括号内的类型名 | `properties[name]` 类型定义 | 支持 `str` ➔ `string`、`int` ➔ `integer`、`float` ➔ `number`、`bool` ➔ `boolean`、`list` ➔ `array`、`list[str]` ➔ `{"type": "array", "items": {"type": "string"}}`、`dict` ➔ `object` |
| 类型后是否带 `, optional` | `parameters.required` | 未标注 `optional` 的参数自动列入 `required` 必填数组 |

---

## 2. 返回值与错误处理契约

工具函数支持返回普通字符串 `str` 或结构化的 `ToolResult` 实例（定义于 `tools/utils.py`）。

### 2.1 错误反馈原则：返回提示字符串 vs 抛出异常

- **预期内的业务错误（直接返回 `str`）**：如路径越界、文件不存在、`edit_file` 的 `old_str` 未找到或出现多次、命令执行超时、不支持的工具组/模型挡位、目标会话正在运行中等，应直接返回清晰的中文错误说明字符串，引导大模型自行修正参数重试。
- **非预期的代码异常（`kernel.py` 兜底捕获）**：若工具函数内部抛出未捕获异常，`kernel.py` 会捕获完整 Traceback 回传给模型，并附带明确指令：若属传参问题则修正重试，若属工具自身 Python 代码 Bug 则立即停止并向用户汇报。

### 2.2 `ToolResult` 三字段契约

当工具除基础文本外还需要触发**前端富媒体渲染**或**向大模型回传图片**时，返回 `ToolResult(result, details_extra, pending_user_content)`：

| 字段 | 类型 | 作用范围 | 契约说明 |
| --- | --- | --- | --- |
| `result` | `str` | 模型轨 + 前端轨 | 基础文本结果：在 `api_messages` 中包裹为 `{"result": ...}` 发给模型，在 `ui_messages` 中写入 `tool` 块的 `result` 字段展示于 `<pre>` 内 |
| `details_extra` | `Any`（默认 `None`） | 仅前端轨 | 非 `None` 时，`kernel.py` 会以**工具函数同名键** `tool_block[func_name] = details_extra` 挂载到 UI 的 `tool` 块上，供 `message-list.js` 识别并追加定制 DOM（如 `generate_image` 挂载文件名数组以展开渲染图片画廊） |
| `pending_user_content` | `list[dict]`（默认 `[]`） | 仅模型轨 | 存放 `chat/completions` 格式的多模态内容块（如 `image_url`）。待当前轮次所有 `tool_calls` 闭合后，由 `kernel.py` 统一借道追加一条 `role: "user"` 消息传给模型查看（如 `view_image`） |

---

## 3. 安全边界、外部服务与 Subagent 委派约定

### 3.1 工作区路径与会话隔离边界

- **文件读写限制**：`base.py` 使用 `resolve_workspace_path(workspace_dir, path)` 校验 `target.is_relative_to(base_dir)`；越界访问直接拦截拒绝，成功解析后统一返回 POSIX 风格的**工作区相对路径**，不泄露宿主机绝对路径前缀。
- **图片双路径查找**：`image.py` 的 `view_image` 使用 `resolve_image_path()` 依次在当前会话的 `assets/`（仅限单层文件名）与 `workspace_dir/`（校验工作区边界）中安全查找图片。
- **容器 `/skills` 全局挂载边界**：配置全局 `skills_dir` 后，`run_command` 启动容器时除挂载工作区至 `/workspace` 外，还会将宿主机技能目录读写挂载至 `/skills`（前置校验目录存在性，防止 Docker 在宿主机错误路径上静默创建空目录）；而宿主机侧的 `base` 工具组（`read_file` 等）与 `image` 工具组（`view_image`）仍严格限制在 `workspace_dir`（及会话 `assets/`）内，阅读 `SKILL.md` 与执行技能脚本统一约定通过 `run_command` 完成。
- **目标会话寻址校验**：`subagent.py` 唤醒已有 `session_id` 时，校验目标目录必须位于 `SESSIONS_DIR` 直接子目录且存在 `meta.json`，同时校验 `not kernel.is_running(session_id)`。

### 3.2 外部提供商与模型挡位契约

涉及第三方接口或模型挡位映射的工具模块，将厂商请求与长模型名细节收敛在模块顶部或底层适配函数中：

| 模块 | 内部映射 / 适配函数 | 契约说明 |
| --- | --- | --- |
| `tools/web.py` | `search(...)` / `fetch(...)` | 搜索返回 `[{"title": str, "url": str, "snippet": str}, ...]`；抓取返回 Markdown 正文 `str` |
| `tools/image.py` | `model_map` + `generate(...)` | 屏蔽生图接口细节，返回 `[{"bytes": bytes, "media_type": str}, ...]` 或 `"错误：..."` |
| `tools/subagent.py` | `SUBAGENT_MAP` | 启动时读取 `subagents.yaml` 并固定工具描述，新建子会话时将显式指定的挡位映射为具体的 OpenRouter `model` 与锁定 `provider` |

### 3.3 `subagent` 工具交互与类 HTTP 报文契约

`subagent` 工具赋予 Agent 像人类操作 Web UI 一样创建、配置和驱动独立会话的能力：

1. **动态工具组清单（单一数据源）**：`tools/__init__.py` 中的 `format_tool_groups_doc()` 遍历 `TOOL_GROUPS` 动态提取所有工具函数的名称与首句简述，自动拼入 `subagent.__doc__`（`model` 可选挡位则在启动时由 `subagents.yaml` 一次性固定，仅暴露挡位名以保护运行期 KV 缓存），支持主 Agent 在“纯指挥官模式”（自身仅勾选 `subagent`）下按需为子会话分配 `tools`。
2. **环境自动同步与三分支路由**：自动将调用方当前的 `workspace_dir` 同步写入目标会话（若唤醒旧会话时发生工作区变更且存在活跃容器，先停止旧容器以防挂载过期目录），并根据 `(session_id, prompt)` 组合路由为**新建会话**（强制要求显式指定 `model` 挡位）、**多轮追问**或**空 `prompt` 中断续跑**。
3. **类 HTTP 报文纯文本回传**：返回格式固定为 **`session_id: <id>\nstatus: <completed|max_steps|error|stopped>\n\n<body>`**。正常完成（`completed`）时仅提纯最后一轮最后一个 `text` 正文块带回主对话，隔离中间探索噪音。

---

## 4. 新增工具组接入清单（Checklist）

在 Harness 中新增一组工具（设为 `<group>`）时，按序对齐以下位置即可完成端到端接入：

1. **实现工具模块（`src/ms_toolbox/harness/tools/<group>.py`）**：编写带规范 Google Docstring 的工具函数（同步 `def` 或异步 `async def`），并提供工厂函数 `create_<group>_tools(...)`。
2. **注册工具组与动态目录（`src/ms_toolbox/harness/tools/__init__.py`）**：将 `"<group>"` 加入 `TOOL_GROUPS`，在 `format_tool_groups_doc()` 与 `build_tools()` 中接入对应工厂函数（`subagent` 的工具组说明会自动同步更新）。
3. **添加前端勾选项（`src/ms_toolbox/harness/site/index.html`）**：在 `#right-sidebar` 的 `tools` 区域新增 `<input type="checkbox" name="tools" value="<group>">`（如需默认启用，同步更新 `config.py` 的 `DEFAULT_HARNESS_CONFIG_YAML`）。
4. **（可选）前端图标与定制预览（`src/ms_toolbox/harness/site/js/message-list.js`）**：在 `createBlockEl()` 的 `toolIcons` 字典中配置专属图标（默认显示 `🔧`）；若使用了 `ToolResult.details_extra`，在同一分支内读取 `block.<func_name>` 渲染附加视图。
