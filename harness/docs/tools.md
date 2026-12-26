# Harness 工具开发与接入契约

本文档记录 Harness 内置工具的扁平化架构边界、同步/异步双模函数签名、Google Docstring 自动 Schema 解析规则、`ToolResult` 双字段返回契约，以及文件系统三原语（`read` / `write` / `edit`）、双轨互斥终端（`pwsh` / `bash`）、联网检索（`web_search` / `web_fetch`）、子会话编排（`subagent`）与插件插槽（`skill`）的实现规范。

---

## 1. 极简内置原语架构边界与函数签名约定

### 1.1 全面扁平化与扩展边界铁律

受 **Pi Agent** 与 **FreeHand** 启发，Harness 彻底取消“工具组（Tool Group）”概念，内置工具为独立一等原语（`BUILTIN_TOOLS`，当前过渡期含 `web_search` / `web_fetch` 共 **9 个**）：

1. **环境自适应的文件系统三原语**：`read`、`write`、`edit`
2. **互斥的双轨终端原语**：`pwsh`（Windows 宿主机）、`bash`（Linux Docker 容器）
3. **环境无关的网络、编排与扩展原语**：`web_search`、`web_fetch`、`subagent`、`skill`

- **独立挂载与无包袱忽略**：每个工具在 `agents.yaml`、Web UI 右侧边栏及 `subagent(..., tools=[...])` 中逐一独立开关；`build_tools()` 遇到不在 `BUILTIN_TOOLS` 中的未知或旧配置名称（如历史上的 `base`、`image`、`powershell`）直接静默忽略并保持去重顺序。
- **扩展边界**：内置工具表不再扩充垂直领域工具；未来任何新增垂直能力一律通过 **`skill`** 插槽（外部 Skill / CLI 桥接）接入。

### 1.2 同步 / 异步双模与上下文闭包注入

工具函数不继承任何基类，由 `kernel.py` 通过 `inspect.iscoroutinefunction` 自动分流：

- **普通同步函数（`def`）**：适用于文件 I/O、子进程执行或同步 HTTP 请求，内核统一通过 `asyncio.to_thread()` 放入工作线程执行，不阻塞事件循环。
- **异步协程函数（`async def`）**：适用于直接调度内核协程的工具（`subagent`）以及必须响应停止的长耗时命令（`pwsh`、`bash`），内核直接在当前事件循环中 `await` 调用。同步工具被停止时只能放弃等待，线程本身仍会跑完，因此会启动子进程的工具应写成协程，并在 `CancelledError` 时自行清理。
- **上下文闭包注入**：大模型无需感知的会话级环境参数（如文件系统后端实例 `fs`、`container_id`、`workspace_dir`、`pwsh_outputs_dir`、`bash_outputs_dir`、`model_id`、`supports_image`），统一通过外层工厂函数（如 `create_fs_tools(...)`、`create_pwsh_tool(...)`）以闭包形式绑定，**不出现在工具函数的形参列表中**，保证暴露给模型的 Schema 最简正交。

### 1.3 Google 风格 Docstring 契约

`tools/utils.py` 中的 `function_to_tool(func)` 使用 `docstring_parser` 直接解析函数的 `__doc__` 生成 OpenAI Function Calling JSON Schema：

```python
async def pwsh(command: str, timeout: int = 30) -> str:
    """在当前工作区所在的 Windows 宿主机上执行 PowerShell 7 (pwsh) 命令。

    Args:
        command (str): 要执行的 PowerShell 7 命令。
        timeout (int, optional): 超时时间（秒），默认为 30。
    """
```

解析映射规则如下：

| Python / Docstring 元素 | 生成的 Schema 字段 | 约束说明 |
| --- | --- | --- |
| `func.__name__` | `function.name` | 工具唯一标识，同时作为 `tool_map` 的路由键 |
| Docstring 顶部描述段落 | `function.description` | 自动合并 `short_description` 与可选的 `long_description`（注意首句 `short_description` 同时会被 `format_tools_doc()` 提取用于生成 `subagent` 动态手册中的工具清单） |
| `Args:` 中的参数名与描述 | `parameters.properties[name]` | 每个形参均需在 `Args:` 中声明括号类型与说明 |
| 括号内的类型名 | `properties[name]` 类型定义 | 支持 `str` ➔ `string`、`int` ➔ `integer`、`float` ➔ `number`、`bool` ➔ `boolean`、`list` ➔ `array`、`list[str]` ➔ `{"type": "array", "items": {"type": "string"}}`、`dict` ➔ `object` |
| 类型后是否带 `, optional` | `parameters.required` | 未标注 `optional` 的参数自动列入 `required` 必填数组 |

---

## 2. 返回值与错误处理契约

工具函数支持返回普通字符串 `str` 或结构化的 `ToolResult` 实例（定义于 `tools/utils.py`）。

### 2.1 错误反馈与异常兜底契约（硅碳同构 / Caller-Agnostic）

所有工具文案、回执与错误提示一律保持**调用方中立（Caller-Agnostic）**，不使用第一人称 `"我"` 或假设上游必为人类用户，确保同一套文案在 `人类 ➔ 主 Agent` 与多层递归 `父 Agent ➔ Subagent` 调用链下语义均自洽。

- **统一协议常量（`tools/utils.py`）**：导出 `ERROR_PREFIX = "错误："`、`TOOL_STOPPED_RESULT = "工具执行已中止。"` 与 `UNCAUGHT_EXCEPTION_PREFIX = "[Harness 工具内部未捕获异常]"` 作为单一事实来源，供 `loop.py`、`handoff.py` 与各工具模块共享引用（禁止硬编码复制）。
- **预期内的业务错误（返回 `ToolError`）**：`ToolError` 是 `str` 子类（定义于 `tools/utils.py`），模型收到的文本不变，内核据此把 UI 工具块标为 `failed`。除 `pwsh` / `bash` 非零退出报文（`exit_code: N\noutput:\n...`）与 `subagent` 状态报文（`session_id: ...\nstatus: error\n\n...`）保留既有键值结构外，其余内置工具与 `loop.py` 未知工具的失败文案统一使用 `ERROR_PREFIX`（`错误：`）开头。失败分支须显式返回：
  - `read` / `write` / `edit`：所有 `错误：…` 分支（`read` 对不支持图像模型的 `[图片已省略：…]` 提示不算失败）；
  - `pwsh` / `bash`：启动失败、超时、前台命令 `exit_code != 0`（文本格式不变）、`bash` 后台启动失败；
  - `web_search` / `web_fetch`：配置缺失、不支持的 provider、HTTP / 网络错误、抓取失败；
  - `skill`：`skills_dir` 未配置或不存在、非法技能名（路径穿越 / 非单纯一级子目录名）、目标技能缺失（附可用清单提示）、`SKILL.md` 读取失败或路径越界；
  - `subagent`：所有前置校验拒绝（统一剥离内层重复 `错误：` 后输出 `错误：子会话未启动（前置校验未通过）：…`），以及回执 `status: error`（查阅手册、`completed`、`handoff`、`async_launched`、`queued`、`running`、`stopped`、`max_steps` 不算失败）。
- **系统元提示统一采用半角方括号 `[...]`**：模态省略（`[图片已省略：…]`）、附件溯源与读取失败降级（`[附件: …]`、`[附件读取失败: …]`）、分页与正文截断以及子会话状态说明均统一使用 `[...]` 包裹。
- **非预期的代码异常（`loop.py` 兜底捕获）**：若工具函数内部抛出未捕获异常，`loop.py` 将完整堆栈落盘至 `session.save_error(full_tb)`（`error.txt`），同时经 `_format_compact_traceback()` 过滤最外层调度帧并裁剪中间栈帧（超过 6 帧仅留前 2 后 4、全文上限 2400 字符），以 `UNCAUGHT_EXCEPTION_PREFIX` 开头回传精简堆栈与弹性处理指引（区分参数错误与工具内部缺陷：不阻塞主线时可改用其他途径继续并在最终回复中附带说明，仅主线受阻时中止并向调用方上报摘要）。

### 2.2 `ToolResult` 双字段契约

当工具除基础文本外还需要**向大模型回传多模态附件（如光栅图片）**时，返回 `ToolResult(result, pending_user_content)`：

| 字段 | 类型 | 作用范围 | 契约说明 |
| --- | --- | --- | --- |
| `result` | `str` | 模型轨 + 前端轨 | 基础文本结果：在 `api_messages` 中包裹为 `{"result": ...}` 发给模型，在 `ui_messages` 中写入 `tool` 块的 `result` 字段展示于 `<pre>` 内 |
| `pending_user_content` | `list[dict]`（默认 `[]`） | 仅模型轨 | 存放 `chat/completions` 格式的多模态内容块（`read` 加载图片时在 `image_url` 前置 `{"type": "text", "text": "[附件: <path> (<mime>, <w>x<h>)]"}` 以便多图并发时精确溯源）。待当前轮次所有 `tool_calls` 闭合后，由 `loop.py` 统一借道追加一条以 `TOOL_MULTIMODAL_HEADER`（`"[工具加载的多模态附件]"`）开头的 `role: "user"` 消息传给模型查看 |

---

## 3. 核心原语实现契约

### 3.1 可插拔文件系统后端与文件三原语（`tools/fs.py`）

文件系统工具不设人为路径越界栅栏（允许自由访问工作区、`~`、超长输出落盘目录或容器内 `/tmp`、`/etc/Dockerfile` 等任意路径），而是**由会话当前启用的终端工具唯一决定底层文件系统作用域**：

1. **`HostFS` 与 `ContainerFS` 自动路由**：
   - 在 `build_tools()` 中：若会话启用了 `"bash"`，自动注入 **`ContainerFS(container_id, workspace_dir)`**（通过 `docker exec -e MSH_PATH` 在隔离容器 `msh-{session_id}` 内以 `/workspace` 为基准目录执行原始字节读写；容器未启动时自动拉起）；
   - 若未启用 `"bash"`（启用了 `"pwsh"` 或纯文件会话），自动注入 **`HostFS(workspace_dir)`**（以宿主机 `workspace_dir` 为相对路径锚点读写宿主机文件）。
   - 两个后端统一暴露极简双原语接口：`read_bytes(path) -> bytes` 与 `write_bytes(path, data)`。
   - `read_bytes` 拒绝非普通文件；超过 `READ_MAX_BYTES`（20MB）且文件头不是光栅图的文件直接报错（`read` 与 `edit` 共用）。`ContainerFS` 的每次读写 `docker exec` 超时 30 秒。
2. **`read(path, offset=1, limit=2000)` 多模态与分页契约**：
   - **只认二进制魔数，不信文件后缀**：嗅探文件头字节精确识别 5 种光栅图（`PNG`、`JPEG`、`GIF`、`WEBP` 以及带 DIB 头部合法性校验的 `BMP`），防止伪装成 `.png` 的 HTML 错误页混入多模态块触发上游 `400` 错误。
   - **纯内存图片压缩与第一层模态降级**：命中光栅图时在内存中经 Pillow 统一色彩/调色板模式并等比缩放至 `1568x1568` 编码为 `WEBP` Base64 Data URL（`HostFS` 与 `ContainerFS` 共用同一纯内存管线），并在 `pending_user_content` 中前置 `[附件: {path} ({mime_type}, {width}x{height})]` 文本块便于多图并发溯源；若当前模型不支持 `"image"` 输入，不产出 `pending_user_content`，仅读取图片宽高并返回 `[图片已省略：'{path}' ({mime_type}, {width}x{height})，当前模型 '{model_id}' 不支持图像输入]`。
   - **未知二进制拦截与纯文本分页**：未命中光栅图但前 8KB 含 `NUL (\x00)` 字节或 UTF-8 解码失败时直接拦截报错；其余合法 UTF-8 文件（包括 `.svg` 源码）按 1-indexed 行号分页返回，受 `READ_MAX_LINES = 2000` 与 `READ_MAX_CHARS = 50000` 双重上限保护，未读完时在末尾附带明确的分页续读调用指引。
3. **`write(path, content)` 与 `edit(path, old_str, new_str)` 纯文本契约**：
   - `write` 自动创建缺失父目录，统一将换行符规整为 `\n`（LF）并以 UTF-8 写入。
   - `edit` 强制要求 `old_str` 在文件中**唯一命中 1 次**（`0` 次或多次均报错提示补充上下文）；修改前自动嗅探原文件字节流中的 `\r\n` / `\n`，归一化替换后按**原文件换行符风格**还原写回，避免污染既有 CRLF 文件。

### 3.2 双轨互斥终端命令执行契约（`tools/pwsh.py` & `tools/bash.py`）

同一会话最多只能启用一种终端工具（`SHELL_TOOLS = ("pwsh", "bash")`），由 `build_tools()` 单点闸门统一校验：若同时勾选两者，直接在发送 LLM 请求前抛出 `ValueError` 并由 `kernel.py` 转为 `reason="error"` 中断回显。

| 工具名 | 执行环境 | 参数签名 | 传参机制与输出落盘目录 |
| --- | --- | --- | --- |
| `pwsh` | Windows 宿主机（PowerShell 7 `pwsh`） | `pwsh(command, timeout=30)` | `MSH_CMD` 进程环境变量 + `stdin=DEVNULL`；超长落盘至宿主机 `sessions/<id>/pwsh_outputs/` |
| `bash` | 按会话隔离的 `--rm` Linux Docker 容器（`msh-{id}`） | `bash(command, timeout=30, background=False)` | `docker exec -e MSH_CMD` + `stdin=DEVNULL`；超长双侧同步落盘至宿主机 `bash_outputs/` 与容器 `/tmp/bash_outputs/` |

两套终端共享以下工程规范：

1. **环境变量传参（Env Transport）+ `stdin=subprocess.DEVNULL`**：
   脚本内容不拼接进命令行 `argv`（彻底突破 Windows `CreateProcessW` 32KB 长度死限制，同时实现零引号二次转义），也不占用 `stdin` 管道（保持 `DEVNULL`，任何尝试读取交互输入的子命令立即收到 `EOF` 退出，绝不挂起或误吞下半截脚本）。Runner 启动后立即清理自身环境中的 `MSH_CMD` 变量。
2. **输出流合并与配置化截断（`shell_max_output_chars`）**：
   两者前台执行均采用 `stderr=subprocess.STDOUT` 将标准输出与标准错误按真实时间穿插顺序合并为单一 `output:`；单次返回上限由 `config.yaml` 的 `shell_max_output_chars` 控制（默认 `50000` 字符），超出时头尾各保留一半并在中间注明省略字数与完整输出落盘路径。
3. **`pwsh` 专属细节**：
   - 尾部自动追加 `if (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE } else { exit 1 } }` 确保外部程序非零退出码与 Cmdlet 错误可靠透传；
   - 注入无 BOM UTF-8 控制台编码与 `NO_COLOR=1`，Python 侧 `decode_bytes()` 支持按行从 UTF-8 降级至 GBK 解码；
   - 超时捕获后通过 `taskkill /F /T /PID` 连根强杀整棵子进程树并抢救已输出内容；手动停止（`CancelledError`）时同样强杀整棵进程树后继续向上抛出。
4. **`bash` 专属细节**：
   - 容器挂载当前工作区至 `/workspace`（及可选全局 `skills_dir` 至 `/skills`），在取消勾选 `bash`、工作区变更、删除会话或 `msh` 退出时自动 `docker rm -f` 销毁（前三者不依赖内存中的 `active_containers`，服务重启后遗留的容器同样清理）；
   - 前台命令被停止时，除终止 `docker exec` 客户端外，还会在容器内按该次命令注入的环境变量 `MSH_EXEC_ID` 扫描 `/proc` 并 `kill -9` 全部后代进程（含 `setsid` / `nohup` 派生者，不落 PID 文件，要求镜像提供 `tr` 与 `grep`）；`background=True` 启动的进程不受影响；
   - `background=True` 时通过子 Shell `(__msh_c=$MSH_CMD; unset MSH_CMD; eval -- "$__msh_c") > /tmp/bg_<hex>.log 2>&1` 完整捕获多语句后台输出；
   - 超长输出以宿主机 `sessions/<id>/bash_outputs/00001.txt` 的自增序号为准留档，并同步写入容器 `/tmp/bash_outputs/00001.txt`（向容器内模型返回容器侧路径）；
   - 通过镜像构建约定 `COPY Dockerfile /etc/Dockerfile` 与简短 Docstring，零常驻 Token 引导模型按需自省环境配方并利用容器原生 `/tmp` 加速高频小文件 I/O。

### 3.3 独立联网工具契约（`tools/web.py`）

`web_search(query)` 与 `web_fetch(url)` 作为两个完全独立的扁平工具暴露（分别返回 JSON 数组摘要与 Markdown 网页正文），直接运行在 Harness 宿主进程中调用底层提供商接口（当前支持 Tavily），不受当前会话终端环境（`pwsh` / `bash`）影响。请求超时 30 秒，任何失败（含正文为空）都返回 `ToolError("错误：…")` 而不抛异常。`web_fetch` 正文超过 50,000 字符时截断并注明总长度。

### 3.4 `subagent` 空参懒加载手册与跨环境编排契约（`tools/subagent.py`）

`subagent` 赋予主 Agent 创建、配置和驱动独立子会话的能力，采用**“两阶段按需懒加载”**设计：

1. **第一阶段：纯静态极简常驻 Schema**：
   `subagent.__doc__` 不包含任何动态模型列表或其他工具描述（`required: []`），100% 保护主会话运行期 KV 缓存；同时也解除了启动读死配置的限制，修改 `subagents.yaml` 后无需重启 `msh` 即可实时生效。
2. **第二阶段：纯空参 `subagent()` 返回动态完整手册**：
   当所有入参均为默认值时，不创建会话，而是经 `asyncio.to_thread` 在工作线程中实时读取 `subagents.yaml`（以 OpenRouter 标准 `model` 为唯一键；每条除 `model` 必填外，支持可选 `provider`、`effort` 与自定义备注 `note`，均自动去除首尾空白并向后兼容旧配置），按需拉取并缓存 OpenRouter 模型目录（`/api/v1/models`）与指定 `provider` 的端点定价（`/api/v1/models/{author}/{slug}/endpoints`），为每个子模型紧凑展示：
   - 模型 ID、支持模态（对不支持 `"image"` 的纯文本模型显式提示勿派看图任务）、上下文窗口（如 `1.05M` / `1M` / `200K`）与配置的 `provider`；
   - 真实单价（`$/1M`，优先取匹配 `provider` 端点的折扣价如 `google-ai-studio/flex`，未命中或失败时静默回退顶层模型价），若存在 `pricing.overrides[].min_prompt_tokens` 长上下文涨价悬崖则紧跟警示（如 `⚠️ >272K 涨至 In $16.00 / Out $60.00`）；
   - 自定义 `note` 与精简后的官方 `description`（去 Markdown / URL 噪音，截断在 160 字符以内）；
   - 若处于离线环境或非 OpenRouter 渠道，100% 优雅回退为基础展示，绝不报错或阻塞主事件循环；同时输出 `format_tools_doc()` 提取的内置工具职责清单、终端互斥与文件系统跟随规则、**跨环境工作区相对路径交接铁律**以及调用模式与前后台速查。
3. **四分支路由、独立容器隔离与类 HTTP 报文回传**：
   - 根据入参路由为：**查阅手册**（全空参）、**新建会话**（`session_id` 空 + `prompt` + `model`）、**多轮追问**（已有 `session_id` + 非空 `prompt`）或**中断续跑**（已有 `session_id` + 空 `prompt`；对已正常完成且无排队/后台子任务的会话，以及停在 `reason="handoff"` 的已交接原会话，均直接幂等返回结果、无任何写入；其余中断则继续运行以恢复或消费队列）。
   - 子会话拥有独立的 `child_session_id` 与专属容器 `msh-{child_session_id}`，与主会话环境互不干扰；多轮唤醒时若移除了 `"bash"` 或工作区变更，自动调用 `stop_container(child_session_id)` 回收闲置容器。
   - 执行完毕后统一按 **`session_id: <id>\nstatus: <completed|handoff|max_steps|error|stopped|async_launched|queued|running>\n\n<body>`** 格式回传：正常完成时提纯最后一轮最后一个 `text` 正文块；触发 `handoff` 时保留并回传交接总结正文、接力新会话 `next_session_id` 及直接唤醒接力新会话的调用指引。
4. **前台 / 后台与只读查询**（`run_in_background`、`status_only`，均默认 `False`；调度细节见 [内核契约](./kernel.md) §3.4）：

   | 调用 | 目标状态 | 行为 |
   | --- | --- | --- |
   | 任意带 `session_id` 的执行调用 | 自身，或沿同步等待链 / 后台归属链的祖先 | 拒绝（防环路与死锁） |
   | `status_only=True` | 任意（须已存在） | 只读：运行中返回 `running` + 正在生成参数的工具名 / 草稿 / 当前工具单行紧凑参数摘要（换行折叠且 120 字符安全截断：`read` 含 `path`/`offset`/`limit`、`write` 含 `path`/字符数、`edit` 含 `path`、`pwsh`/`bash` 含 `command`/`background`/`timeout`、`web_search` 含 `query`、`web_fetch` 含 `url`、`skill` 显示 `skill()` 或 `skill(<name>)`、`subagent` 含 `status_only`/`manual`/`session_id`/`title`/`prompt`/`model`/`bg=True`，格式为 `[正在执行工具] <name>: <summary>`）/ 最近正文摘要；空闲返回真实状态与结论。忽略其他参数，不启动、不弹中断、不改归属 |
   | 空 `prompt` | 空闲且已完结（无中断+无队列+无后台子任务，或停在 `handoff` 中断） | 幂等直接返回结果（`handoff` 提示唤醒 `next_session_id` 或传非空 `prompt`） |
   | `run_in_background=True` | 空闲（新建 / 追问 / 续跑） | 先用 `build_request` 校验（失败则不落盘、不启动），再启动并返回 `async_launched` |
   | `run_in_background=True` + `prompt` | 忙碌 | `prompt` 以 `kind="user"` 入子会话队列，归属改挂当前会话，返回 `queued`；`tools` / `system_prompt` / `title` 不生效 |
   | `run_in_background=True` 无 `prompt` | 忙碌 | 仅返回 `running` 提示 |
   | `run_in_background=False` | 忙碌 | 拒绝 |
   | `run_in_background=False` | 空闲 | 撤销原有后台归属，同步等待子会话静默后返回结果 |

   “忙碌”指运行中，或正被某调用方同步等待。

### 3.5 `skill` 插件插槽工具契约（`tools/skill.py`）

`skill(name="")` 是面向外部技能扩展包的统一内置入口，采用**单一全局 `skills_dir` + 策略 B 静态范畴锚点 + 两跳渐进自省**设计（会话中途增删 Skill 热生效，且绝不动态改写工具 Schema 以 100% 保护 Prompt Cache）：

1. **单一全局大本营（`_get_skill_roots(cfg)`）**：仅读取 `config.yaml` 中配置的全局 `skills_dir`（为空则返回 `[]`），绝不扫描任何项目工作区下的隐式 `.skills` 目录；兼容目录软链接与 Windows Junction。
2. **静态范畴锚点 Docstring**：首句固定列明外部技能覆盖范畴（联网搜索与网页抓取、领域知识库、批处理与专用工作流等），`name` 标注为 `optional`（`required: []`），消除中小模型发现盲区同时支持无参调用。
3. **第 1 跳（空参 `skill()`，目录自省）**：未配置或目录不存在时返回 `ToolError`；实时扫描一级非隐藏子目录中含 `SKILL.md` 的目录，用 `ruamel.yaml` 的 `YAML(typ="safe")` 解析顶部 frontmatter（`--- ... ---`）并将 `description` 压平为单行（缺失或 YAML 损坏时容错回退正文首段非空文本，不崩溃）；清单始终以**实际子目录文件夹名**为权威标识符（按目录名排序），空目录返回明确提示文本。
4. **第 2 跳（带参 `skill(name="...")`，加载全文）**：严格拒绝包含 `/`、`\`、`..`、`:`、`\x00`、隐藏前缀 `.` 或非单纯一级子目录名的非法 `name`，并确保 `SKILL.md` 解析后未越出所在 `skill_dir`（允许 `skill_dir` 本身为目录软链接 / Junction）；未命中时返回 `ToolError` 并附上当前可用技能名列表以便一轮自纠；命中后返回以正斜杠 `skill_dir.resolve().as_posix()` 为定位头的 `# Skill: <name>\nskill_dir: <posix_path>\n\n<SKILL.md 完整内容>`，随后模型按指南借用终端或 `read` 工具执行。

---

## 4. 内置原语调整对齐清单（维护参考）

日常扩展垂直能力请优先通过 **`skill`** 插槽实现，保持内置原语稳定。若未来确需调整内置原语本身，按序对齐以下 4 处即可：

1. **工具实现模块（`harness/backend/src/ms_harness/tools/<module>.py`）**：编写带规范 Google Docstring 的函数及闭包工厂函数。
2. **工具注册表与组装闸门（`harness/backend/src/ms_harness/tools/__init__.py`）**：同步更新 `BUILTIN_TOOLS`（若属终端工具则同步更新 `SHELL_TOOLS`）、`format_tools_doc()` 与 `build_tools()`（`subagent` 空参手册的工具清单会自动随之更新）。
3. **前端工具清单**：设置栏勾选项由后端 `init_state.tools`（即 `BUILTIN_TOOLS`）动态下发，无需改 HTML；同步 `harness/frontend/src/agent-preset.ts` 的回退清单 `DEFAULT_TOOLS`（终端工具另需核对 `exclusiveShell()`）。
4. **前端消息流工具展示（`harness/frontend/src/messages/tool-block.ts`）**：对齐图标、动作文案与参数生成期文案（`drafting`）字典及摘要字段 `TARGET_KEYS`（缺省回退为通用扳手图标），并按需更新同目录 `types.ts` 的工具名类型。
