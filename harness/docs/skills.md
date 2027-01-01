# Harness 技能包（Scoped Skills）接入与配置契约

本文档定义 Harness 声明式知识扩展通道 **Scoped Skills** 的正交架构定位、与 **`agentskills.io`** 开放标准的对齐与微内核取舍、单一全局 `skills_dir` 发现与校验规范、会话级动态 Schema 静态编译与执行期只读安全契约（`harness/backend/src/ms_harness/tools/skill.py`），以及全栈 6 层入口对齐边界。

> 内核内置 5 大原语（`read` / `write` / `edit` / `shell` / `subagent`）及其 Google Docstring Schema 编译规则见 [内置工具与原语开发契约](./tools.md)；外部协议动态能力扩展见 [外部 MCP (stdio & Streamable HTTP) 接入与配置契约](./mcp.md)。

---

## 1. 正交定位与 `agentskills.io` 标准对齐 / 微内核取舍

Harness 将会话能力严格划分为三层正交通道，在配置文件、WebSocket 协议、`meta.json`、Tool Schema 编译顺序、Subagent 编排与 Web UI 面板中一律保持 **`tools` ➔ `skills` ➔ `mcp`** 统一顺序：

- **`tools: list[str]`（内置执行与编排原语）**：仅包含 5 个核心原语（`read`、`write`、`edit`、`shell`、`subagent`），经 `validate_tool_names()` 严格 Fail-closed 校验；
- **`skills: list[str]`（纯文本声明式知识包）**：按**技能包目录名**显式 Opt-in 启停（默认 `[]`），经 `validate_skill_names()` 严格 Fail-closed 校验；当且仅当列表非空时，编译期动态合成专属 `skill` 只读工具 Schema 并静态冻结写入 `meta.json` 的 `tool_schemas`（零代码执行入口）；
- **`mcp: list[str]`（外部协议动态能力）**：按 **MCP Server 整组名称**显式 Opt-in 启停（默认 `[]`），经 `validate_mcp_servers()` 严格 Fail-closed 校验，以 `<server>__<tool>` 命名空间合并冻结至 `meta.tool_schemas`（详见 [mcp.md](./mcp.md)）。

### 1.1 与 `agentskills.io` 官方规范 100% 原生对齐的 5 项

1. **文件夹即自包含发现单元**：每个技能包是一个独立文件夹 `<name>/`，必须包含入口文件 `SKILL.md` 及可选标准附属目录 `scripts/`、`references/`、`assets/`；以实际一级子目录名作为唯一权威 ID，不引入任何 `skills.json` 清单文件。
2. **三层渐进式披露（Progressive Disclosure）**：
   - **启动 / 目录期**：仅向模型暴露已启用技能的 `name + description` 紧凑目录；
   - **激活期（`skill(name)`）**：按需加载目标技能的 `SKILL.md` 正文、`skill_dir` 与标准附属目录文件清单；
   - **执行期（`skill(name, path)`）**：按需惰性读取具体附属纯文本资源，绝不预塞全量资源浪费上下文。
3. **目录内嵌专用工具 `description`（Tool Description Embedding）**：将已启用技能目录直接编译进 `skill` 工具的 `function.description`，**零污染 `system_prompt`**，严格维持 Harness「零内置 System Prompt 隐藏拼接、外置黑板完全透明可控」的纯净边界。
4. **`name` 必填 + JSON Schema `enum` 锁定 + 空选不注册**：`skill` 工具将 `name` 设为必填参数（`required: ["name"]`）并用 `enum` 精确锁定当前会话已启用白名单；当会话 `skills == []` 时，**完全不注册 `skill` 工具 Schema**，零 Token 占位、零幻觉诱因。
5. **过滤在目录层彻底隐藏**：未勾选的技能既不出现在 `skill` 工具的 `description` 目录中，也不出现在 `name` 参数的 `enum` 中，模型对未授权技能完全不可见。

### 1.2 主动做出的 3 项微内核取舍 / 增强

1. **单一全局 `skills_dir`（暂不扫描项目工作区 `.agents/skills/`）**：
   - 仅读取 `MSH_HOME/config.yaml` 中显式配置的全局 `skills_dir`，绝不自动扫描任何项目工作区下的隐式 `.agents/skills/` 或 `.skills/` 目录；
   - 彻底规避克隆不可信仓库时的隐式指令注入风险，同时省去交互式目录信任弹窗（Trust Check）与全局/工作区同名覆盖优先级的心智负担。
2. **`skill(name, path="")` 自带包内纯文本只读通道 + 严守零代码执行入口**：
   - 官方示例中的激活工具通常仅覆盖至 `SKILL.md`，依赖通用文件 `read` 工具再去读取 `references/` 等附属文件；
   - Harness 的 `skill` 工具原生支持可选 `path` 参数，直接只读 `SKILL.md` 及 `scripts/`、`references/`、`assets/` 下的非隐藏 UTF-8 纯文本——即使未开启 `read` / `shell` 的纯推理会话或纯 MCP Subagent，也能独立完成技能包全量参考文档查阅；
   - 与此同时严守**零代码执行入口**底线：`skill` 只能阅读 `scripts/` 下的源码文本，绝不提供任何命令或脚本运行能力；确需执行脚本时，须显式勾选 `shell` 原语。
3. **会话级 / Subagent 级显式勾选 `skills: list[str]`（默认 `[]` Opt-in + 静态冻结 + 无空参分支）**：
   - 全面对齐 `mcp: list[str]` 的正交心智模型：新建会话、Agent 预设、Subagent 与无头任务均默认 `skills: []` 按需显式勾选，并在编译期一次性静态冻结入 `meta.tool_schemas`（100% 保护会话多轮运行期 KV Cache，不受磁盘目录变动静默破坏）；
   - 主 Agent 通过既有的空参 `subagent()` 委派手册即可动态查阅全局可用 `skills` 清单并为子会话按需配装，彻底移除旧版盲猜式空参 `skill()` 自省分支，消除多余一跳工具调用开销。

---

## 2. 全局发现、目录规范与严格校验契约

### 2.1 单一全局大本营与目录结构（`discover_skills()`）

- **根目录解析（`_resolve_skills_root(cfg=None)`）**：读取 `MSH_HOME/config.yaml` 的 `skills_dir` 字段，经 `Path(skills_dir).expanduser()` 解析。若 `skills_dir` 未配置、非字符串、为空、路径不存在、非目录或发生 `OSError`，返回 `None`，`discover_skills()` 优雅返回空列表 `[]`（前端自动隐藏 `skills` 区块）。
- **标准技能包布局**：
  ```text
  <skills_dir>/
    <skill-name>/
      SKILL.md          # 必填：YAML frontmatter + Markdown 指令正文
      scripts/          # 可选：辅助脚本（只读文本）
      references/       # 可选：参考文档与规范（只读文本）
      assets/           # 可选：纯文本模板或静态资源
  ```
- **实时扫描规则（`_scan_skills(root)`）**：
  - 实时枚举 `skills_dir` 一级子项，**原生兼容目录软链接（Symlink）与 Windows Junction**（通过 `child.is_dir()` 判断目标类型）；
  - 目录名须通过 `_is_valid_skill_name()` 校验：非空、不含 `/`、`\`、`..`、`\x00`、`:`、不以 `.` 开头（跳过隐藏目录）、非绝对路径且 `Path(target).name == target`；
  - 仅收录内部存在常规文件 `SKILL.md` 的子目录，始终以**实际一级子目录名**为唯一权威标识符（忽略 frontmatter 内可能漂移的 `name` 字段），按目录名升序返回 `[{"name": str, "description": str}]`。

### 2.2 Frontmatter 解析与容错回退（`_parse_skill_description()`）

1. 按 `utf-8-sig` 读取 `SKILL.md`（自动剥离 UTF-8 BOM 并归一化 `\r\n` / `\r` 为 `\n`）；读取或解码失败返回空串 `""`。
2. 若文件以合法 YAML Frontmatter 块（`^---[ \t]*\n...\n---[ \t]*(?:\n|$)`）开头，每次新建独立的 **`ruamel.yaml` `YAML(typ="safe")`** 实例解析（避免多线程并发共享解析器状态）：
   - 提取顶层映射中的 `description`：为非空字符串或标量（非 `dict` / `list`）时，经 `_collapse_inline()` 将连续空白折叠为单空格作为单行简述返回。
3. **首段容错回退（`_extract_body_fallback()`）**：当无 Frontmatter、YAML 语法损坏或缺失有效 `description` 时，不崩溃、不丢弃该技能，而是从 Markdown 正文提取第一个非空非 `#` 标题段落压平为单行（若全文仅含标题则回退至首个 `#` 标题），超过 `_FALLBACK_DESC_MAX_CHARS = 200` 字符时截断并追加 `…`。

### 2.3 严格 Fail-closed 校验与手册格式化

- **`validate_skill_names(skills, available=None) -> list[str]`**：
  - 拒绝非列表、非字符串元素、空串、含首尾空白的名称、未通过 `_is_valid_skill_name()` 的非法名以及重复项；
  - 若 `skills` 为空列表且 `available is None`，直接短路返回 `[]`（不触发无谓的磁盘扫描）；
  - 若 `skills` 非空，基于传入的 `available` 或实时 `discover_skills()` 结果逐项校验存在性，任一名称不可用立即抛出清晰 `ValueError`；
  - 全部通过则返回**保序独立拷贝** `list[str]`。
- **`format_skills_doc(skills=None, indent="") -> str`**：将可用技能清单格式化为 `- "<name>": <description>`（无描述时为 `- "<name>"`）供 `subagent()` 空参委派手册拼接；无可用技能时返回空串 `""`。

---

## 3. 动态 Schema 静态编译与执行期安全只读契约

### 3.1 动态生成、静态冻结的 OpenAI Tool Schema（`build_skill_schema()`）

在 `tools/__init__.py` 的 `build_tool_schemas()` 中，按 **`tools` ➔ `skills` ➔ `mcp`** 顺序组装：

- 当 `selected_skills` 为空时，**不注册 `skill` 工具**（直接向 `build_skill_schema()` 传空列表将 Fail-closed 抛出 `ValueError`）；
- 当 `selected_skills` 非空时，将已启用技能清单嵌入 `description` 并将白名单注入 `name.enum`，一次性编译为如下 OpenAI Function Calling JSON Schema 并随会话持久化冻结至 `meta.json` 的 `tool_schemas`：

```json
{
  "type": "function",
  "function": {
    "name": "skill",
    "description": "遵循 agentskills.io 开放标准的只读技能知识加载工具（零代码执行入口，不依赖 read 或 shell）。\n\n已启用技能：\n- pdf-extract: 提取 PDF 结构化表格与文本\n- code-review: 严格代码审查与风险清单\n\n仅传 `name` 读取对应技能的 `SKILL.md` 全文、`skill_dir` 与标准附属目录（`scripts/`、`references/`、`assets/`）文件清单；同时传入 `name` 与 `path` 直接读取 `SKILL.md` 或上述标准子目录下的非隐藏 UTF-8 纯文本文件（超出 50000 字符会截断）。",
    "parameters": {
      "type": "object",
      "properties": {
        "name": {
          "type": "string",
          "enum": ["pdf-extract", "code-review"],
          "description": "目标技能名称（必填，须为已启用技能之一）。"
        },
        "path": {
          "type": "string",
          "description": "技能包内相对路径（可选），仅允许 `SKILL.md` 或 `scripts/`、`references/`、`assets/` 下的非隐藏 UTF-8 纯文本文件；留空时返回 `SKILL.md` 与附属文件清单。"
        }
      },
      "required": ["name"]
    }
  }
}
```

> 冻结后的 `meta.tool_schemas` 仅在会话配置修改了 `tools`、`skills` 或 `mcp` 时才会重新编译；普通运行期修改磁盘上的 `SKILL.md` 描述不会改写已冻结 Schema，从而 100% 保护多轮 Prompt / KV Cache，而执行 `skill(name)` 时读取的仍是磁盘最新正文内容。

### 3.2 执行期白名单二次硬拦截与安全只读通道（`create_skill_tool()`）

`build_tool_map()` 在 `selected_skills` 非空时调用 `create_skill_tool(selected_skills, available=...)` 生成同步只读闭包 `skill(name="", path="") -> str`（由 `loop.py` 经 `asyncio.to_thread` 在工作线程中执行，并与 5 大内置原语同属 `_NATIVE_TOOL_NAMES` 享受原生紧凑堆栈回传）。所有预期内拒绝对外返回带 `ERROR_PREFIX`（`错误：`）的 `ToolError`（UI 标记为 `failed`）：

1. **执行期白名单二次硬拦截**：
   - 闭包捕获不可变 `allowed_tuple` 与 `allowed_set`；即便上游模型无视 Schema `enum` 传入空串、带空白字符或未在本会话勾选的技能名，入口处立即硬拒绝并返回 `ToolError`（附本会话已启用技能列表）；
   - 随后实时校验 `skills_dir` 有效、逻辑目录 `root.resolve() / name` 位于根目录直属一级且存在 `SKILL.md`；支持技能目录本身为软链接或 Windows Junction，并取 `skill_dir = logical_dir.resolve()` 作为包内沙盒根。
2. **激活期调用 — `skill(name="<skill>")`（`path` 留空）**：
   - 强制校验 `skill_file.resolve().parent == skill_dir`，防止 `SKILL.md` 本身通过软链逃逸出所属技能包目录；
   - 返回定位头与正文：`# Skill: <name>\nskill_dir: <skill_dir.as_posix()>\n\n<SKILL.md 内容>`；
   - 若存在 `scripts/`、`references/` 或 `assets/` 标准子目录，`_scan_standard_files()` 递归扫描并按路径升序收集非隐藏常规文件（跳过 `.` 开头文件/目录、`__pycache__` 及任何 `resolve()` 越出 `skill_dir` 的软链），在末尾追加：
     `## 包内附属文件（可通过 skill(name="<name>", path="<rel_path>") 读取纯文本）`。
3. **执行期按需读取 — `skill(name="<skill>", path="<rel_path>")`**：
   - **白名单路径归一化（`_normalize_skill_rel_path()`）**：将反斜杠 `\` 统一为 `/`，剥离前导 `./`，拒绝空串、前导 `/`、`\x00`、`:`、路径段含 `.` / `..` 或以 `.` 开头的隐藏段；**仅放行 `SKILL.md` 或 `scripts/`、`references/`、`assets/` 下的相对路径**（拒绝包根目录其他杂项文件如 `README.md`、`secrets.txt`）；
   - **防软链越界校验**：对 `(skill_dir / norm_path).resolve()` 强制执行 `target_file.is_relative_to(skill_dir)` 校验并确认 `target_file.is_file()`，彻底阻断目录穿越与软链接逃逸。
4. **纯文本安全解码与截断（`_read_utf8_text_file()`）**：
   - 以二进制读取原始字节，若含 `b"\x00"` 立即作为二进制文件拒绝；
   - 按 `utf-8-sig` 解码并将换行符统一归一化为 LF（`\n`），解码失败返回非 UTF-8 错误；
   - 超出 **`SKILL_MAX_CHARS = 50000`** 字符时截断并在末尾附 `[文件共 N 字符，超出 50000 字符上限，仅展示前 50000 字符]` 提示。

---

## 4. 全栈 6 层入口对齐速查表

| 层次 | 文件 | Scoped Skills 契约 |
| --- | --- | --- |
| **存档层** | `session.py` / `handoff.py` | `meta.json` 持久化 `skills: list[str]`（旧存档缺省时内存无损归一化为 `[]`，绝不篡改磁盘）；`Session.create` / `update_config` 按 `tools ➔ skills ➔ mcp` 顺序合并静态冻结 `meta.tool_schemas`（冻结键为 `(tuple(tools), tuple(skills), tuple(mcp))`）；`handoff` 完整克隆继承 `skills` |
| **预设层** | `config.py` / `agents.yaml` | `config.yaml` 配置单一全局 `skills_dir`；`agents.yaml` 预设支持可选 `skills: list[str]`（`null` 归一化为 `[]`，非列表抛 `RuntimeError`）；前端 `agent-preset.ts` 导入预设时按 `Object.hasOwn` 局部覆盖 `skills` 勾选态 |
| **编排层** | `tools/subagent.py` | `subagent(..., skills=...)` 支持按名称启用技能（新建默认 `[]`，追问省略保持不变），经 `validate_skill_names()` 严格 Fail-closed 校验；空参 `subagent()` 手册自动拼接 `format_skills_doc()` 输出 `可用 skills` 简表；`status_only` 摘要展示 `skill(<name>)` 或 `skill(<name>, <path>)` |
| **无头 CLI** | `headless.py` / `main.py` | `task.yaml` 12 顶层键白名单包含可选 `skills: list[str]`（默认 `[]`，非法或不存在报 `exit 2`）；`msh --task` 示例模板同步列出 `skills: []` |
| **通信协议** | `webui.py` / `protocol.ts` | `init_state` 与 `agents_updated` 下发 `skills: string[]`（来自 `discover_skills()`，异常时降级 `[]` 并紧随 `error`）；`submit_chat`（新建）与 `update_config` 在 `config` 中携带 `skills: string[]`；`SessionMeta` / `SessionConfig` / `AgentPreset` 全量对齐 |
| **前端视图** | `session-settings.ts` / `tool-block.ts` | `skills` 为空时整体隐藏；非空时在 `tools` 与 `mcp` 之间渲染干净的 4 列同构卡片（左 Checkbox + 技能名，**无数字胶囊**、无 Tooltip/折叠抽屉）；`setSelectedTools()` 过滤非当前 `BUILTIN_TOOLS` 项以无损兼容老会话 `meta.tools` 中遗留的 `"skill"`；消息流 `tool-block.ts` 保留 `skill` 专属卡片（`Puzzle` 图标、`查阅技能` 动词、`name · path` 摘要） |
