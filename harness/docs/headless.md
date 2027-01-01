# Harness 无头 CLI 契约（`msh --task`）

本文档定义 `msh` 命令行入口（`harness/backend/src/ms_harness/main.py`）与无头任务执行器（`headless.py`）的完整契约。无头模式与 `tools/subagent.py` **100% 同构**：复用同一套报文格式化、头部解析、会话查找与完结判定逻辑（`format_subagent_result` / `parse_subagent_report_header` / `_find_session_id` / `_is_finished` / `_preflight`），面向外部 Agent、自动化脚本及批处理调度。

---

## 1. 命令形态

```bash
# 空参或 -h / --help：不启动 Web 服务（防误占 8000 端口），打印完整用法与 task.yaml 模板，exit 0
msh
msh -h
msh --help

# 启动 Web UI（省略 PORT 或传 0 时读取 config.yaml 的 port，默认 8000）
msh --webui
msh --webui 8080

# 兼容旧版端口参数（等价于 --webui <PORT>，供 E2E 等既有脚本继续使用）
msh --port 8080

# 执行无头 YAML 任务（仅向 stdout 输出标准报文）
msh --task path/to/task.yaml
```

- `--task` 不能与 `--webui` 或 `--port` 同时传入；`--webui` 与 `--port` 也不能同时指定；冲突时向 `stderr` 输出 `错误：...` 并以退出码 `2` 退出。
- 端口范围须在 `1..65535` 之间（`0` 表示回退读取 `config.yaml` 的 `port`）。
- 数据根目录默认位于用户配置目录下的 `ms-harness/`（Windows 下为 `%LOCALAPPDATA%\ms-harness\`），可通过环境变量 `MSH_HOME` 覆盖。
- 若真实标准流在旧版 Windows 管道上不是 UTF-8，`main.py` 会在入口处自动切换为 UTF-8（`errors="replace"`），避免中文与符号编码异常。

---

## 2. `task.yaml` 标准格式与严格校验

使用 `ruamel.yaml`（`YAML(typ="safe")`）按 UTF-8 读取，顶层必须是键值映射（YAML `dict`），且**仅允许以下 12 个顶层键**（出现任何未知键立即以 `exit 2` 报错，防止拼写错误静默失效）：

```yaml
# session_id: ""                      # 留空新建会话；填已有 ID 则追问 / 续跑 / status_only 查询
# status_only: false                  # true 时仅只读查询 session_id 当前状态，不启动、不修改存档
title: "示例任务"                     # 可选：会话标题（新建默认按时间戳生成；唤醒省略/null/空串则保持不变）
model: "google/gemini-4-hydrogen"     # 新建必填：任意 OpenRouter 模型 ID（不受 subagents.yaml 白名单限制）
provider: ""                          # 可选：锁定单一上游渠道 slug（留空自动路由；唤醒显式 "" 可清空锁定）
effort: "medium"                      # 可选：max / xhigh / high / medium / low / minimal / none（新建默认 medium）
workspace_dir: "."                    # 可选：新建默认 os.getcwd()；相对路径 resolve 后校验目录存在
tools:                                # 可选：仅限 5 个内置原语（read / write / edit / shell / subagent）
  - read                              #       严格 Fail-closed 校验：未知、重复或非法工具名直接报 exit 2
  - write
  - edit
  - shell
skills:                               # 可选：会话级启用的技能包目录名列表（须存在于 config.yaml 的 skills_dir）
  - code-review                       #       严格 Fail-closed 校验：未知、重复或非法名称直接报 exit 2
mcp:                                  # 可选：启用的 MCP Server 整组名称列表（须在 MSH_HOME/mcp.json 中定义）
  - web                               #       严格 Fail-closed 校验：未知或重复 Server 名直接报 exit 2
system_prompt: ""                     # 可选：系统提示词（新建默认空；唤醒省略或 null 则保持不变）
prompt: |                             # 新建必填；已有会话留空可原地续跑（已完结/已交接则幂等返回原结论）
  请检查当前工作区并输出简要结论。
```

### 字段校验细则（任意失败均向 `stderr` 打印 `错误：<原因>` 并 `exit 2`）

| 字段 | 类型与语义 | 校验规则 |
| --- | --- | --- |
| `session_id` | `str`（可选） | 去首尾空白；为空表示新建，非空须经 `_find_session_id` 验证存在（拒绝路径穿越与非法别名） |
| `status_only` | `bool`（可选，默认 `false`） | 为 `true` 时必须提供有效的 `session_id` |
| `prompt` | `str` | 新建时去空白后须非空；保留多行原文；已有会话留空或全空白视为续跑 / 幂等查询 |
| `model` | `str` | **不受 `subagents.yaml` 白名单限制**；新建必填非空，更新时显式传入空串报 `exit 2`；目录存在性与模态由启动前 `kernel.build_request` 预检 |
| `provider` | `str`（可选） | 新建默认 `""`；更新时显式 `""` 表示清空渠道锁定（恢复自动路由） |
| `effort` | `str`（可选） | 统一 OpenRouter 7 档 `VALID_EFFORTS = ("max", "xhigh", "high", "medium", "low", "minimal", "none")`（不再支持 `"default"`）。新建时省略 / `null` / `""` 归一为默认 `"medium"`，传 `"default"` 或其他非法值报 `exit 2`；更新已有会话时省略 / `null` 保持不变，显式传 `""` / `"default"` / 非法值报 `exit 2`，对历史 `baseline_effort == ""` 旧存档尝试改档触发锁定报错 `exit 2`（见 [session.md](./session.md) §2） |
| `workspace_dir` | `str`（可选） | 新建缺省取 `os.getcwd()`；相对路径按 `Path(raw).expanduser().resolve()` 解析，必须 `is_dir()`；更新时显式传空串报 `exit 2` |
| `tools` | `list[str]`（可选） | 新建默认 `[]`；直接经 `validate_tool_names()` 严格 Fail-closed 校验，所有元素须不重复且仅属于 `BUILTIN_TOOLS`（5 内置原语，不再内置 `pwsh`/`bash` 旧名映射），非法或未知报 `exit 2` |
| `skills` | `list[str]`（可选） | 新建默认 `[]`；直接经 `validate_skill_names()` 严格 Fail-closed 校验，所有元素须不重复且属于全局 `skills_dir` 中存在的技能目录名（见 [skills.md](./skills.md)），非法或未知报 `exit 2` |
| `mcp` | `list[str]`（可选） | 新建默认 `[]`；直接经 `validate_mcp_servers()` 严格 Fail-closed 校验，所有元素须不重复且属于 `MSH_HOME/mcp.json` 中定义的 Server 名称（见 [mcp.md](./mcp.md)），非法或未知报 `exit 2` |
| `system_prompt` | `str`（可选） | 新建默认 `""`；保留原文换行；更新时省略或 `null` 保持不变，显式 `""` 可清空 |
| `title` | `str`（可选） | 去首尾空白；新建留空用默认时间戳标题；更新时非空才覆盖 |

此外，若全局 `config.yaml` 解析损坏（抛出 `RuntimeError`），同样捕获并转化为 `stderr` `错误：...` + `exit 2`。

---

## 3. 执行路由（与 `subagent` 工具同构）

1. **`status_only: true`（只读查询）**：校验 `session_id` 存在后加载 `Session`，零副作用输出 `format_subagent_result(session)`（注：独立 CLI 进程不共享 Web UI 内存中的 `running_tasks`，仅反映磁盘已落盘状态）。
2. **新建（`session_id` 为空）**：校验 `prompt`、`model`、`workspace_dir`、`tools`、`skills` 与 `mcp` → 组装完整 8 配置键（`workspace_dir`、`model`、`provider`、`effort`、`tools`、`skills`、`mcp`、`system_prompt`）→ `Session.create(cfg, title=title)` → `session.add_user_message(prompt)` → 执行 `kernel.build_request(session)` 预检（失败则立即 `Session.delete(session.id)` 不留脏存档，输出 `错误：...` 并 `exit 2`）→ `await kernel.run(session)`（`finally` 中调用 `await close_all_mcp_sessions()` 确定性清理该任务拉起的所有 MCP 子进程与 HTTP 会话）→ 重新 `Session.load(session.id)` 并输出报文。
3. **已有会话 — 幂等完结**：`prompt` 为空且 `_is_finished(session)` 为真（无中断且无待处理队列/后台任务，或中断原因为 `handoff`）时，直接输出 `format_subagent_result(session)`，不改配置、不重发请求。
4. **已有会话 — 追问 / 原地续跑**：若 YAML 中显式传入非 `null` 的配置更新项（`workspace_dir` / `model` / `provider` / `effort` / `tools` / `skills` / `mcp` / `system_prompt` / `title`），先检查 `effort` 锁定并在内存中套用配置做 `_preflight` 预检（失败不落盘、`exit 2`），通过后调用 `session.update_config(updates)`（捕获 `ValueError` 转 `exit 2`）。随后：
   - `prompt` 非空：`session.add_user_message(prompt)` 后 `await kernel.run(session)`（追问或放弃旧中断直接提问）；
   - `prompt` 为空：`session.pop_interrupt()` 后 `await kernel.run(session)`（原地续跑 `max_steps` / `error` / `stopped`）；
   - `finally` 中调用 `await close_all_mcp_sessions()` 确定性清理活跃 MCP 子进程与 HTTP 会话，完成后重新 `Session.load(session.id)` 并输出报文。

> **根会话内置 `subagent` 闭环**：当 `task.yaml` 的 `tools` 包含 `subagent` 时，`kernel.run(session)` 会在本进程内等待后台子会话结算并唤醒根会话完成汇总后才退出输出最终报文。

---

## 4. 纯净输出契约与退出码

外层 Agent 通过 `shell` 工具调用 `msh --task` 时，底层会将 `stderr` 合并到 `stdout`（`stderr=STDOUT`）。因此执行器在预检与 `await kernel.run(session)` 期间重定向屏蔽内部 `stdout` / `stderr` 打印（如重试堆栈与告警），确保**正常执行结束时仅向 `stdout` 输出唯一一份标准报文**：

```text
session_id: 20261117_205125_07f55bc3-...
status: completed

<Markdown 正文>
```

- 报文头固定为两行 `session_id: ...` 与 `status: ...`，空行后接正文；
- 当 `status: handoff` 时，正文内包含独立一行 `next_session_id: <新会话 ID>`，后续可填该 `session_id` 与新 `prompt` 接力推进；
- `status: max_steps` 包含单次步数上限暂停与队列达到自动唤醒上限两种情况，均可填原 `session_id` 且留空 `prompt` 原地续跑；
- 退出码与 `subagent` 的 `ToolError` 判定严格一致：

| 退出码 | 条件 | 输出流 |
| --- | --- | --- |
| `0` | `completed` / `max_steps` / `handoff` / `stopped`；或空参 / `-h` / `--help` | `stdout`（标准报文或帮助文本） |
| `1` | `status: error`（会话运行期请求、配置或重试耗尽异常） | `stdout`（带 `status: error` 的完整标准报文） |
| `2` | CLI 参数冲突/非法、`task.yaml` 校验失败、`config.yaml` 损坏、启动前预检失败（新建自动删空会话） | `stderr`（`错误：<中文原因>`，不污染 `stdout`） |
