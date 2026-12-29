# Harness 工具开发与接入契约

本文档记录 Harness 内置工具与 `tools_dir` 外部原生工具的扁平化架构边界、同步/异步双模函数签名、Google Docstring 自动 Schema 解析规则、`ToolResult` 双字段返回契约，以及文件系统三原语（`read` / `write` / `edit`）、统一本地终端（`shell`）、子会话编排（`subagent`）、`agentskills.io` 只读技能加载（`skill`）与 `tools_dir` 外部原生工具导入的实现规范。

---

## 1. 极简内置原语架构边界与函数签名约定

### 1.1 全面扁平化与扩展边界铁律

受 **Pi Agent** 与 **FreeHand** 启发，Harness 彻底取消“工具组（Tool Group）”概念，内置工具为独立一等原语（`BUILTIN_TOOLS`，共 **6 个**）：

1. **宿主机文件系统三原语**：`read`、`write`、`edit`（恒定作用于宿主机 `HostFS`）
2. **统一本地终端原语**：`shell`（启动时按 `sys.platform` 静态绑定 Windows PowerShell 7 或 Linux Bash）
3. **编排与知识原语**：`subagent`、`skill`

- **独立挂载与统一 Fail-closed 校验（Clean Cut）**：每个工具在 `agents.yaml`、Web UI 设置栏、`subagent(..., tools=[...])` 与 `msh --task` 中逐一独立开关。后端通过单一入口 `validate_tool_names()` 执行严格精确校验：拒绝非列表、非字符串、空串或含首尾空白、重复项以及不在 `BUILTIN_TOOLS ∪ tools_dir 外部工具` 集合中的任何未知/历史工具名（不再内置 `pwsh` / `bash` 旧名映射或静默忽略垫片）。
- **双轨扩展边界**：内置工具表不再扩充垂直领域工具；未来扩展能力按形态走两条零侵入通道：
  - **声明式知识与工作流规范**：通过遵循 `agentskills.io` 开放标准的 **`skill`** 只读工具按需加载（零代码执行入口）；
  - **垂直领域函数 / 原生能力**：通过 `config.yaml` 的 **`tools_dir`** 外部原生 Python 工具目录按需导入（零 SDK 依赖，与内置工具共享同一 `tools: string[]` 列表与 Schema 编译链路）。

### 1.2 同步 / 异步双模与上下文闭包注入

工具函数不继承任何基类，由 `kernel.py` 通过 `inspect.iscoroutinefunction` 自动分流：

- **普通同步函数（`def`）**：适用于文件 I/O、子进程执行或同步 HTTP 请求，内核统一通过 `asyncio.to_thread()` 放入工作线程执行，不阻塞事件循环。
- **异步协程函数（`async def`）**：适用于直接调度内核协程的工具（`subagent`）以及必须响应停止的长耗时命令（`shell`），内核直接在当前事件循环中 `await` 调用。同步工具被停止时只能放弃等待，线程本身仍会跑完，因此会启动子进程的工具应写成协程，并在 `CancelledError` 时自行清理。
- **上下文闭包注入**：大模型无需感知的会话级环境参数（如文件系统后端实例 `fs`、`session_id`、`workspace_dir`、`shell_outputs_dir`、`model_id`、`modalities`），统一通过外层工厂函数（如 `create_fs_tools(...)`、`create_shell_tool(...)`）以闭包形式绑定，**不出现在工具函数的形参列表中**，保证暴露给模型的 Schema 最简正交。

### 1.3 Google 风格 Docstring 契约

`tools/utils.py` 中的 `function_to_tool(func)` 使用 `docstring_parser` 直接解析函数的 `__doc__` 生成 OpenAI Function Calling JSON Schema（`shell` 在模块加载时按平台绑定静态 `__doc__`）：

```python
async def shell(command: str, timeout: int = 30) -> str:
    """在当前工作区所在的 Windows 宿主机上执行 PowerShell 7 (pwsh) 命令。

    Args:
        command (str): PowerShell 7 命令。
        timeout (int, optional): 超时秒数，默认 30；超时将终止整棵子进程树。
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
- **预期内的业务错误（返回 `ToolError`）**：`ToolError` 是 `str` 子类（定义于 `tools/utils.py`），模型收到的文本不变，内核据此把 UI 工具块标为 `failed`。除 `shell` 非零退出报文（`exit_code: N\noutput:\n...`）与 `subagent` 状态报文（`session_id: ...\nstatus: error\n\n...`）保留既有键值结构外，其余内置工具与 `loop.py` 未知工具的失败文案统一使用 `ERROR_PREFIX`（`错误：`）开头。失败分支须显式返回：
  - `read` / `write` / `edit`：所有 `错误：…` 分支（`read` 对不支持对应模态模型的 `[图片已省略：…]` / `[PDF已省略：…]` / `[音频已省略：…]` / `[视频已省略：…]` 提示不算失败）；
  - `shell`：平台不支持、可执行文件缺失、超时、命令 `exit_code != 0`（文本格式不变）；
  - `skill`：`skills_dir` 未配置或不存在、传 `path` 但未传 `name`、非法技能名（路径穿越 / 非单纯一级子目录名）、目标技能缺失（附可用清单提示）、`path` 不在 `SKILL.md` 或 `scripts/` / `references/` / `assets/` 非隐藏白名单内、路径/软链越界、目标文件缺失、含 `\x00` 二进制文件或非 UTF-8 编码；
  - `subagent`：所有前置校验拒绝（统一剥离内层重复 `错误：` 后输出 `错误：子会话未启动（前置校验未通过）：…`），以及回执 `status: error`（查阅手册、`completed`、`handoff`、`async_launched`、`queued`、`running`、`stopped`、`max_steps` 不算失败）。
- **系统元提示统一采用半角方括号 `[...]`**：模态省略（`[图片已省略：…]` / `[PDF已省略：…]` / `[音频已省略：…]` / `[视频已省略：…]`）、附件溯源与读取失败降级（`[附件: …]`、`[用户附件: …]`、`[附件读取失败: …]`）、分页与正文截断以及子会话状态说明均统一使用 `[...]` 包裹。
- **非预期的代码异常（`loop.py` 兜底捕获，不捕获 `asyncio.CancelledError`）**：若工具函数内部抛出未捕获 `Exception`，`loop.py` 一律先将完整堆栈落盘至 `session.save_error(full_tb)`（`error.txt`），并标记该工具块为 `status="failed"`、作为 `role: "tool"` 写回协议轨，绝不打断或崩溃会话循环；回传文案按来源分流：
  - **内置工具**：经 `_format_compact_traceback()` 过滤最外层调度帧并裁剪中间栈帧（超过 6 帧仅留前 2 后 4、全文上限 2400 字符），以 `UNCAUGHT_EXCEPTION_PREFIX` 开头回传精简堆栈与弹性处理指引；
  - **非内置外部工具（`tools_dir`）**：统一格式化为 `错误：<ExceptionType>: <detail>`（若异常文本已以 `错误：` 开头则原样保留，空详情仅输出 `错误：<ExceptionType>`），便于模型直接理解失败原因并自纠，同时保留完整堆栈在 `error.txt` 中供排查。

### 2.2 `ToolResult` 双字段契约

当工具除基础文本外还需要**向大模型回传多模态附件（图片、PDF、音频或视频）**时，返回 `ToolResult(result, pending_user_content)`：

| 字段 | 类型 | 作用范围 | 契约说明 |
| --- | --- | --- | --- |
| `result` | `str` | 模型轨 + 前端轨 | 基础文本结果：在 `api_messages` 中包裹为 `{"result": ...}` 发给模型，在 `ui_messages` 中写入 `tool` 块的 `result` 字段展示于 `<pre>` 内 |
| `pending_user_content` | `list[dict]`（默认 `[]`） | 仅模型轨 | 存放 OpenRouter `chat/completions` 格式的多模态内容块（`read` 加载图片 / PDF / 音频 / 视频时均先置一条 `{"type": "text", "text": "[附件: <path> (<mime>, <meta>)]"}` 便于多附件并发溯源，再附 `image_url` / `file` / `input_audio` / `video_url` 块）。待当前轮次所有 `tool_calls` 闭合后，由 `loop.py` 统一借道追加一条以 `TOOL_MULTIMODAL_HEADER`（`"[工具加载的多模态附件]"`）开头的 `role: "user"` 消息传给模型查看 |

---

## 3. 核心原语实现契约

### 3.1 宿主机文件系统后端、五模态感知与文件三原语（`tools/fs.py` + `tools/media.py`）

文件系统工具不设人为路径越界栅栏（允许自由访问工作区、`~` 或超长输出落盘目录等任意宿主机路径），文件三原语恒定作用于宿主机 `HostFS`；五模态二进制魔数嗅探、体积守卫、PDF 分页切片与协议块编码全部收口于单一模块 **`tools/media.py`**（由 `tools/fs.py`、`session.py` 与 `webui.py` 三处同源复用，杜绝重复白名单）：

#### 业界参考标准与设计溯源

所有多模态格式边界、阈值与编码规范均对标业界成熟 Coding Agent Harness 实证标准：

| 模态 | 核心规则与阈值 | 业界参考来源 |
| --- | --- | --- |
| **光栅图片** | 魔数识别 5 种光栅图（`PNG`/`JPEG`/`GIF`/`WEBP`/`BMP` 含 DIB 结构校验）；内存中经 Pillow 统一色彩模式并等比缩放至 `1568×1568` 框内编码为 `WEBP` Base64 Data URL（`detail: "auto"`）；`.svg` 始终按纯文本处理 | **Anthropic Claude Vision / Claude Code** 视觉缩放规范 |
| **PDF 文档** | 魔数 `%PDF-` 识别 + 纯 Python `pypdf`（零外部系统二进制依赖）校验未加密且至少 1 页；**直读上限 `10` 页**（`≤10` 页可省略 `pages` 整份直传，`>10` 页强制 `pages` 参数），**单次切片上限 `20` 页**；以 OpenRouter 原生 `type: "file"` 直传（绝不挂载 `file-parser` OCR 插件） | **Anthropic Claude Code `Read` 工具**（`10` 页直读 / `>10` 页强制分页 / 单次 `≤20` 页） |
| **音频与视频** | 严格二进制魔数 / 帧同步头识别（零 `ffmpeg` 有损转码，原字节 Base64 直传）：音频支持 `WAV` / `AIFF` / `FLAC` / `OGG` / `MP3`（ID3 或 MPEG 帧同步头）/ `AAC`（ADTS）/ `M4A`（ISO BMFF `ftyp`），编码为 OpenRouter `input_audio`（**纯 Base64，无 `data:` 前缀**）；视频支持 `MP4` / `MOV` / `WebM` / `MPEG`，编码为 `video_url`（刻意不识别裸 `.ts` 以防 TypeScript 代码误判）；**单文件统一硬上限 `MAX_FILE_BYTES = 20 MiB`**（所有模态均不再豁免超限读入） | **Google Gemini CLI**（`MAX_FILE_SIZE_MB = 20`、魔数防 `.ts` 误判、零转码直传）与 **OpenCode**（`MAX_MEDIA_INGEST_BYTES = 20 MiB`） |
| **UTF-8 文本 / 代码** | 未命中上述二进制媒体魔数、前 8192 字节不含 `\x00` 且可按 UTF-8 解码（含 `.py`、`.ts`、`.tsx`、`.md`、`.json`、`.svg`、`.html`、`Dockerfile` 等）；其余未知二进制一律 Fail-closed 报错拒绝 | 与用户附件 `--- Content from referenced files ---` 模板同源（见 [session.md](./session.md) §4） |

#### 实现契约细节

1. **恒定注入 `HostFS(workspace_dir)`**：
   - 在 `build_tool_map()` 中，只要启用了 `read` / `write` / `edit` 任一原语，恒定注入 **`HostFS(workspace_dir)`**（以宿主机 `workspace_dir` 为相对路径锚点读写宿主机文件），并透传当前模型的 `modalities` 集合。
   - `HostFS` 暴露极简双原语接口：`read_bytes(path) -> bytes` 与 `write_bytes(path, data)`。
   - `read_bytes` 拒绝非普通文件；超过 `READ_MAX_BYTES = MAX_FILE_BYTES`（`20 MiB`）的文件一律直接报错（所有模态统一执行，不再对大图豁免，`read` 与 `edit` 共用）。
2. **`read(path, offset=1, limit=2000, pages="")` 五模态感知与分页契约**：
   - **严格参数互斥（Fail-closed）**：非 PDF 文件若传入非空 `pages` 参数直接返回 `ToolError`（提示文本文件请改用 `offset`/`limit`），避免静默忽略分页参数。
   - **光栅图片**：模型 `modalities` 含 `"image"` 时经 Pillow 缩放编码为 `1568×1568` WebP 并通过 `pending_user_content` 返回 `[附件: {path} ({mime}, {w}x{h})]` + `image_url`；否则校验尺寸完整性后返回温和省略提示 `[图片已省略：'{path}' ({mime}, {w}x{h})，当前模型 '{model_id}' 不支持图像输入]`（非 `ToolError`）。
   - **PDF 文档**：模型 `modalities` 含 `"file"` 时经 `slice_pdf_bytes()` 校验与按需内存中无损抽取目标页（1-indexed，支持 `"5"`、`"1-10"`、`"1-5,8"`，未传 `pages` 且 `>10` 页或单次 `>20` 页、越界、加密、损坏均返回 `ToolError`；覆盖全页时复用原字节），产出 `[附件: {path} (application/pdf, {page_desc})]` + `file` 块；不支持 `"file"` 时校验页数并返回 `[PDF已省略：'{path}' (application/pdf, 共 {N} 页)，当前模型 '{model_id}' 不支持文件输入]`。
   - **音频与视频**：模型 `modalities` 含 `"audio"` / `"video"` 时零转码原字节 Base64 编码为 `input_audio` / `video_url` 块返回；不支持时分别返回 `[音频已省略：'{path}' ({mime}, {size_desc})，当前模型 '{model_id}' 不支持音频输入]` / `[视频已省略：'{path}' ({mime}, {size_desc})，当前模型 '{model_id}' 不支持视频输入]`。
   - **未知二进制拦截与纯文本分页**：未知二进制或非 UTF-8 文件直接返回 `ToolError`；合法 UTF-8 文本（含 `.svg`）按 1-indexed 行号分页返回，受 `READ_MAX_LINES = 2000` 与 `READ_MAX_CHARS = 50000` 双重上限保护，未读完时附分页续读指引。
3. **`write(path, content)` 与 `edit(path, old_str, new_str)` 纯文本契约**：
   - `write` 自动创建缺失父目录，统一将换行符规整为 `\n`（LF）并以 UTF-8 写入。
   - `edit` 强制要求 `old_str` 在文件中**唯一命中 1 次**（`0` 次或多次均报错提示补充上下文）；修改前自动嗅探原文件字节流中的 `\r\n` / `\n`，归一化替换后按**原文件换行符风格**还原写回，避免污染既有 CRLF 文件。

### 3.2 本地终端命令执行契约（`tools/shell.py`）

`shell` 是唯一的内置终端原语，模块加载时按 `sys.platform` 静态判定运行平台并绑定对应执行器与静态 Docstring（保护 Prompt Cache 前缀；其他未支持平台仍注册 Schema，调用时返回明确 `ToolError`）。

| 工具名 | 执行环境 | 参数签名 | 传参机制与输出落盘目录 |
| --- | --- | --- | --- |
| `shell` | Windows 宿主机（PowerShell 7 `pwsh`）/ Linux 宿主机（Bash `bash`） | `shell(command, timeout=30)` | `MSH_CMD` 进程环境变量 + `stdin=DEVNULL`；超长落盘至宿主机 `sessions/<id>/shell_outputs/` |

两平台共享以下工程规范：

1. **环境变量传参（Env Transport）+ `stdin=subprocess.DEVNULL`**：
   脚本内容不拼接进命令行 `argv`（彻底突破 Windows `CreateProcessW` 32KB 长度死限制，同时实现零引号二次转义），也不占用 `stdin` 管道（保持 `DEVNULL`，任何尝试读取交互输入的子命令立即收到 `EOF` 退出，绝不挂起或误吞下半截脚本）。Runner 启动后立即清理自身环境中的 `MSH_CMD` 变量。
2. **输出流合并与配置化截断（`shell_max_output_chars`）**：
   执行统一采用 `stderr=subprocess.STDOUT` 将标准输出与标准错误按真实时间穿插顺序合并为单一 `output:`；单次返回上限由 `config.yaml` 的 `shell_max_output_chars` 控制（默认 `50000` 字符），超出时头尾各保留一半并在中间注明省略字数与完整输出落盘路径（`sessions/<id>/shell_outputs/00001.txt`）。
3. **`shell` 的 Windows（PowerShell 7）分支细节**：
   - 尾部自动追加 `if (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE } else { exit 1 } }` 确保外部程序非零退出码与 Cmdlet 错误可靠透传；
   - 注入无 BOM UTF-8 控制台编码与 `NO_COLOR=1`，Python 侧 `decode_bytes()` 支持按行从 UTF-8 降级至 GBK 解码；
   - 使用 `CREATE_NO_WINDOW` 启动；超时捕获或手动停止（`CancelledError`）时通过 `taskkill /F /T /PID` 连根强杀整棵子进程树并抢救已输出内容；常驻进程须由命令自身以独立后台方式启动（如 `Start-Process`）。
4. **`shell` 的 Linux（Bash）分支细节**：
   - 通过 `BASH_RUNNER = '__msh_c=$MSH_CMD; unset MSH_CMD; eval -- "$__msh_c"'` 执行，天然透传最后退出码并兼容多行脚本；
   - 使用 `start_new_session=True` 启动独立进程组；超时或手动停止（`CancelledError`）时通过 `os.killpg(os.getpgid(proc.pid), signal.SIGKILL)` 终止整组子进程并回收残留输出；
   - 超长输出单侧落盘至宿主机 `sessions/<id>/shell_outputs/00001.txt`；不提供 `background` 参数，常驻进程须由命令自身脱离（如 `nohup ... > log 2>&1 &` 并重定向标准输出，避免阻塞输出管道）。

### 3.3 `subagent` 空参懒加载手册与编排契约（`tools/subagent.py`）

`subagent` 赋予主 Agent 创建、配置和驱动独立子会话的能力，采用**“两阶段按需懒加载”**设计：

1. **第一阶段：纯静态极简常驻 Schema**：
   `subagent.__doc__` 不包含任何动态模型列表或其他工具描述（`required: []`），100% 保护主会话运行期 KV 缓存；同时也解除了启动读死配置的限制，修改 `subagents.yaml` 后无需重启 `msh` 即可实时生效。
2. **第二阶段：纯空参 `subagent()` 返回动态完整手册**：
   当所有入参（含 `effort` 与 `workspace_dir`）均为默认值时，不创建会话，而是经 `asyncio.to_thread` 在工作线程中实时读取 `subagents.yaml`（以 OpenRouter 标准 `model` 为唯一键；每条除 `model` 必填外，支持可选 `provider`、`effort` 与自定义备注 `note`，其中 `effort` 为 7 档之一，缺省 / 空串 / 旧版 `"default"` / 非法值平滑归一化为 `""` 表示使用全局默认 `medium`），按需拉取并缓存 OpenRouter 模型目录（`/api/v1/models`）与指定 `provider` 的端点定价（`/api/v1/models/{author}/{slug}/endpoints`），为每个子模型紧凑展示：
   - 模型 ID、支持模态（对不支持 `"image"` 的纯文本模型显式提示勿派看图任务）、上下文窗口（如 `1.05M` / `1M` / `200K`）、配置的 `provider` 与默认 `effort`（如 `默认 effort: \`max\`` 或 `默认 effort: \`medium\``）；
   - 真实单价（`$/1M`，优先取匹配 `provider` 端点的折扣价如 `google-ai-studio/flex`，未命中或失败时静默回退顶层模型价），若存在 `pricing.overrides[].min_prompt_tokens` 长上下文涨价悬崖则紧跟警示（如 `⚠️ >272K 涨至 In $16.00 / Out $60.00`）；
   - 自定义 `note` 与精简后的官方 `description`（去 Markdown / URL 噪音，截断在 160 字符以内）；
   - 若处于离线环境或非 OpenRouter 渠道，100% 优雅回退为基础展示，绝不报错或阻塞主事件循环；同时输出 `format_tools_doc()` 提取的内置工具职责清单（若配置了 `tools_dir` 外部工具，在内置 6 原语后紧凑追加外部工具列表 `- "<name>": <description>`）、`effort` 与 `workspace_dir` 规则、**本地工作区相对路径交接铁律**以及调用模式与前后台速查。
3. **四分支路由、`effort` / `workspace_dir` 可选参数与类 HTTP 报文回传**：
   - 根据入参路由为：**查阅手册**（全空参）、**新建会话**（`session_id` 空 + `prompt` + `model`）、**多轮追问**（已有 `session_id` + 非空 `prompt`）或**中断续跑**（已有 `session_id` + 空 `prompt`；对已正常完成且无排队/后台子任务的会话，以及停在 `reason="handoff"` 的已交接原会话，均直接幂等返回结果、无任何写入；其余中断则继续运行以恢复或消费队列）。
   - **`effort` 可选参数**：接受 OpenRouter 7 档（`max` / `xhigh` / `high` / `medium` / `low` / `minimal` / `none`）；去首尾空白后非空且不在 7 档内（含 `"default"`）一律返回前置校验 `ToolError`（列出 7 档，不创建/不修改会话）。新建留空采用 `subagents.yaml` 预设或默认 `medium`；唤醒已有会话留空保持不变，传入有效 7 档时若目标为历史 `baseline_effort == ""` 旧存档则返回 `ToolError` 拒绝修改，否则经 `_preflight` 预检后随 `update_config` 落盘。
   - **`workspace_dir` 可选参数**：子会话独立工作区目录路径（决定 `read` / `write` / `edit` 相对路径根目录与 `shell` 默认工作目录）；去首尾空白后非空时先 `expanduser()`，相对路径相对于**当前父会话 `workspace_dir`** 解析（`(Path(parent_workspace_dir) / p).resolve()`），绝对路径直接 `.resolve()`，必须存在且为目录（否则返回前置校验 `ToolError`）。新建留空继承父会话工作区；唤醒已有会话留空保持子会话原工作区不变，非空则经 `_preflight` 预检后随 `update_config` 落盘。
   - 子会话拥有独立的 `child_session_id` 与独立上下文；传入 `tools` 时经 `validate_tool_names()` 严格 Fail-closed 校验（支持内置 6 原语与 `tools_dir` 外部工具，拒绝未知/重复/非法名称）后落盘并冻结 `tool_schemas`。
   - 执行完毕后统一按 **`session_id: <id>\nstatus: <completed|handoff|max_steps|error|stopped|async_launched|queued|running>\n\n<body>`** 格式回传：正常完成时提纯最后一轮最后一个 `text` 正文块；触发 `handoff` 时保留并回传交接总结正文、接力新会话 `next_session_id` 及直接唤醒接力新会话的调用指引。
4. **前台 / 后台与只读查询**（`run_in_background`、`status_only`，均默认 `False`；调度细节见 [内核契约](./kernel.md) §3.4）：

   | 调用 | 目标状态 | 行为 |
   | --- | --- | --- |
   | 任意带 `session_id` 的执行调用 | 自身，或沿同步等待链 / 后台归属链的祖先 | 拒绝（防环路与死锁） |
   | `status_only=True` | 任意（须已存在） | 只读：运行中返回 `running` + 正在生成参数的工具名 / 草稿 / 当前工具单行紧凑参数摘要（换行折叠且 120 字符安全截断：`read` 含 `path`/`offset`/`limit`、`write` 含 `path`/字符数、`edit` 含 `path`、`shell`（及旧名 `pwsh`/`bash` 兜底）含 `command`/`timeout`、`skill` 显示 `skill()` 或 `skill(<name>)`、`subagent` 含 `status_only`/`manual`/`session_id`/`title`/`prompt`/`model`/`effort`/`ws`/`bg=True`，格式为 `[正在执行工具] <name>: <summary>`）/ 最近正文摘要；空闲返回真实状态与结论。忽略其他参数，不启动、不弹中断、不改归属 |
   | 空 `prompt` | 空闲且已完结（无中断+无队列+无后台子任务，或停在 `handoff` 中断） | 幂等直接返回结果（`handoff` 提示唤醒 `next_session_id` 或传非空 `prompt`） |
   | `run_in_background=True` | 空闲（新建 / 追问 / 续跑） | 先用 `build_request` 校验（失败则不落盘、不启动），再启动并返回 `async_launched` |
   | `run_in_background=True` + `prompt` | 忙碌 | `prompt` 以 `kind="user"` 入子会话队列，归属改挂当前会话，返回 `queued`；`effort` / `workspace_dir` / `tools` / `system_prompt` / `title` 不生效 |
   | `run_in_background=True` 无 `prompt` | 忙碌 | 仅返回 `running` 提示 |
   | `run_in_background=False` | 忙碌 | 拒绝 |
   | `run_in_background=False` | 空闲 | 撤销原有后台归属，同步等待子会话静默后返回结果 |

   “忙碌”指运行中，或正被某调用方同步等待。

### 3.4 `skill` 独立只读技能工具契约（`tools/skill.py`，遵循 `agentskills.io` 开放标准）

`skill(name="", path="")` 是严格遵循 **`agentskills.io` 开放标准**的独立只读技能知识加载工具，**零代码执行入口、不依赖 `read` 或 `shell` 工具即可独立完成技能全量知识查阅**，采用单一全局 `skills_dir` 与渐进自省设计（会话中途增删 Skill 热生效，且绝不动态改写工具 Schema 以 100% 保护 Prompt Cache）：

1. **单一全局大本营（`_get_skill_roots(cfg)`）**：仅读取 `config.yaml` 中配置的全局 `skills_dir`（为空则返回 `[]`），绝不扫描任何项目工作区下的隐式 `.skills` 目录；兼容目录软链接与 Windows Junction。
2. **纯静态 Docstring**：`name` 与 `path` 均标注为 `optional`（`required: []`），明确声明只读语义与 `agentskills.io` 标准目录白名单。
3. **第 1 跳（空参 `skill()`，目录自省）**：未配置或目录不存在时返回 `ToolError`（若 `name` 为空却传入了 `path` 亦返回 `ToolError`）；实时扫描一级非隐藏子目录中含 `SKILL.md` 的目录，用 `ruamel.yaml` 的 `YAML(typ="safe")` 解析顶部 frontmatter（`--- ... ---`）并将 `description` 压平为单行（缺失或 YAML 损坏时容错回退正文首段非空文本，不崩溃）；清单始终以**实际子目录文件夹名**为权威标识符（按目录名排序），空目录返回明确提示文本。
4. **第 2 跳（仅传 `skill(name="...")`，加载主文档与附属清单）**：严格拒绝包含 `/`、`\`、`..`、`:`、`\x00`、隐藏前缀 `.` 或非单纯一级子目录名的非法 `name`，并确保 `SKILL.md` 解析后未越出所在 `skill_dir`（允许 `skill_dir` 本身为目录软链接 / Junction）；未命中时返回 `ToolError` 并附上当前可用技能名列表；命中后返回以正斜杠 `skill_dir.resolve().as_posix()` 为定位头的 `# Skill: <name>\nskill_dir: <posix_path>\n\n<SKILL.md 内容>`。若技能包下存在 `agentskills.io` 标准子目录（`scripts/`、`references/`、`assets/`），`_scan_standard_files()` 递归列出其中非隐藏常规文件（跳过 `.` 开头、`__pycache__` 及越界软链），在末尾追加 `## 包内附属文件（可通过 skill(name="<name>", path="<rel_path>") 读取纯文本）` 清单。
5. **第 3 跳（带参 `skill(name="...", path="...")`，标准白名单只读文件读取）**：`_normalize_skill_rel_path()` 将反斜杠归一化为正斜杠并仅放行 `SKILL.md` 或 `scripts/`、`references/`、`assets/` 下的非隐藏相对路径（拒绝绝对路径、`..`、隐藏段、冒号、`\x00` 及标准子目录外的任意路径如 `README.md` / `secrets.txt`），随后通过 `resolve().is_relative_to(skill_dir)` 阻断软链越界。所有读取走 `_read_utf8_text_file()`：拒绝含 `\x00` 的二进制文件与非 UTF-8 文件，按 `utf-8-sig` 解码并统一归一化为 LF（`\n`）换行，超过 `SKILL_MAX_CHARS = 50000` 字符时截断并在末尾附 `[文件共 N 字符，超出 50000 字符上限，仅展示前 50000 字符]` 提示。

### 3.5 `tools_dir` 外部原生工具导入契约（`tools/external.py`）

当垂直能力需要直接暴露为原生 Function Calling 工具（零 CLI 胶水、零 Harness SDK 依赖）时，可在 `config.yaml` 中配置全局 `tools_dir`，由 `tools/external.py` 动态扫描并编译为 `ExternalToolEntry(name, func, schema, description, source)`：

1. **零 SDK 依赖与发现规则**：
   - `tools_dir` 未配置或目录不存在时静默返回空映射 `{}`（不影响内置工具）。
   - 目录存在时按名称字典序扫描两类入口（跳过以 `.` 或 `_` 开头的隐藏项及 `__pycache__`）：
     - 一级包目录 `<pkg>/__init__.py`（注册至隔离命名空间 `msh_ext_tools.<pkg>` 并设置 `submodule_search_locations`，天然支持包内 `from .helper import ...` 相对导入）；
     - 顶层单文件模块 `<mod>.py`。
   - 合法性校验：模块短名必须为合法 Python 标识符且不可与同目录其他包/文件重名；模块必须显式定义顶层 `TOOLS`（类型为 `list` 或 `tuple`），其元素须全部为可调用对象且函数名为合法标识符。
2. **冲突阻断与 Schema 严检**：
   - **禁止覆盖内置工具**（与 `BUILTIN_TOOLS` 同名直接抛 `ValueError`）；
   - **禁止外部工具之间重名**（跨模块/同模块重名直接抛 `ValueError`）；
   - **严格 Docstring 与签名完整性校验**：必须具备非空 Google 风格 Docstring 与有效 `short_description`，复用 `function_to_tool()` 编译 OpenAI Schema，并校验函数签名中所有位置/关键字形参均已在 Docstring `Args:` 中声明，防止生成残缺 Schema。
3. **热缓存与会话级 Schema 冻结**：
   - `load_external_tools()` 基于 `tools_dir` 绝对路径、内置工具名集合与所有候选 `.py` 文件的 `(rel_path, st_mtime_ns, st_size)` 指纹做进程级线程安全热缓存（提供 `clear_external_tools_cache()` 供测试或手动重置）；修改或增删外部工具文件后自动重新加载。
   - 外部工具勾选后与内置工具合入同一个 `meta.tools` 数组，并在 `Session.create()` / `Session.update_config()` 时连同内置工具一起编译冻结为 `meta.json` 中的 `tool_schemas`（详见 [session.md](./session.md) §2），保证会话运行期 KV Cache 稳定。
   - 支持同步 `def`（`asyncio.to_thread`）与异步 `async def`（直接 `await`）双模执行，未捕获异常由 `loop.py` 自动兜底转为 `错误：...` + `failed`（见 §2.1）。

---

## 4. 内置原语调整对齐清单（维护参考）

日常扩展声明式知识与工作流优先通过 **`skill`**（`agentskills.io`），扩展原生函数工具优先通过 **`tools_dir`**，保持 6 大内置原语稳定。若未来确需调整内置原语本身，按序对齐以下 4 处即可：

1. **工具实现模块（`harness/backend/src/ms_harness/tools/<module>.py`）**：编写带规范 Google Docstring 的函数及闭包工厂函数。
2. **工具注册表与组装闸门（`harness/backend/src/ms_harness/tools/__init__.py`）**：同步更新 `BUILTIN_TOOLS`、`format_tools_doc()`、`build_tool_schemas()` 与 `build_tool_map()`（`subagent` 空参手册的工具清单与 `validate_tool_names()` 会自动随之更新）。
3. **前端工具清单**：内置勾选项由后端 `init_state.tools`（即 `BUILTIN_TOOLS`）动态下发、外部工具由 `init_state.external_tools` 动态下发，无需改 HTML；同步 `harness/frontend/src/agent-preset.ts` 的回退清单 `DEFAULT_TOOLS`（`normalizeTools()` 仅做保序去重）。
4. **前端消息流工具展示（`harness/frontend/src/messages/tool-block.ts`）**：内置工具对齐图标、动作文案、参数生成期文案（`drafting`）与 `TARGET_KEYS`；所有非内置外部工具自动走通用 `Wrench` 扳手分支与通用入参摘要，无需硬编码。
