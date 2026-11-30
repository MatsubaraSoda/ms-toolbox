# Harness 会话存档与双轨消息契约

本文档记录 Harness 本地会话目录（`src/ms_toolbox/harness/session.py`）的三件套文件布局（`meta.json`、`ui_messages.json`、`api_messages.json`）、双轨消息数据结构与上游协议兼容约定，以及基于 `rewind_to` 锚点的双轨同步回溯机制。

---

## 1. 会话目录与文件布局

所有会话（无论是人类在网页端创建的对话，还是 `subagent` 工具派生的子会话）一律平等、平铺保存在 `%LOCALAPPDATA%\ms-toolbox\harness\sessions\`（即 `config.SESSIONS_DIR`）下，每个会话独占一个子目录，不维护任何父子引用字段：

### 1.1 `session_id` 命名与排序规范

会话目录名即 `session_id`，固定采用 **`{YYYYMMDD_HHMMSS}_{uuid4}`** 格式（例如 `20261117_205125_07f55bc3-...`）：

- `session.make_default_title()` 直接按该固定字符切片生成初始默认标题（如 `11-17 20:51 · 07f55bc3`）。
- `session.list_sessions()` 扫描所有包含 `meta.json` 的会话目录，仅读取轻量的 `meta.json` 获取标题，并按 `meta.json` 与 `ui_messages.json` 两者较大的最后修改时间（`st_mtime`）**从新到旧**排序返回。

### 1.2 目录内文件职责

| 路径 | 落盘方法 / 时机 | 说明 |
| --- | --- | --- |
| `meta.json` | `save_meta()`（创建、改名或更新配置时覆盖保存） | **会话元数据与配置**：平铺保存 `id`、`title` 与会话级模型/工具/环境参数 |
| `ui_messages.json` | `save_messages()`（每次消息或状态变更覆盖保存） | **前端渲染轨**：纯消息列表（`list[dict]`），供外壳界面展示思考、工具、正文与中断块 |
| `api_messages.json` | `save_messages()`（每次消息或状态变更覆盖保存） | **模型协议轨**：纯历史消息列表（`list[dict]`），供内核组装 `chat/completions` 请求 |
| `assets/` | 首次上传图片附件或调用生图工具时创建 | 存放当前会话独立的上传图片与生图文件，统一重命名为 `{uuid4}.{ext}`，通过 HTTP `/sessions/{session_id}/assets/{filename}` 暴露预览 |
| `http_logs/` | `save_http()`（每次收到大模型响应后按序写入） | 存放五位序号文件（如 `00001.json`），记录当次完整 `{"request": ..., "response": ...}` 原始流水 |
| `error.txt` | `save_error()`（请求或解析响应报错时覆盖写入） | 保存最近一次异常的完整 Python 堆栈信息，便于排查报错现场 |

---

## 2. `meta.json` 结构契约

`meta.json` 作为单会话配置的唯一数据源，不引入任何嵌套层或父子关联字段：

```json
{
  "id": "20261117_205125_07f55bc3-...",
  "title": "11-17 20:51 · 07f55bc3",
  "docker_image": "nikolaik/python-nodejs:python3.12-nodejs26",
  "workspace_dir": "D:/path/to/project",
  "model": "google/gemini-4-carbon",
  "provider": "google-ai-studio/flex",
  "tools": ["base", "run_command", "subagent"],
  "system_prompt": "你是一位助手..."
}
```

---

## 3. `ui_messages.json` 结构契约（前端渲染轨）

`ui_messages.json` 顶层直接为 JSON 数组（`list[dict]`）。注意：**数组内不存储 `system` 消息**（网页顶置的 System 卡片由前端直接读取 `meta.system_prompt` 独立渲染）。

### 3.1 消息角色结构

| `role` | 写入时机 | 字段结构 | 说明 |
| --- | --- | --- | --- |
| `user` | 每轮调用 `add_user_message()` 追加一条 | `role`, `content` (`str`), `rewind_to` (`int`), `assets` (`list[dict]`, 可选) | `rewind_to` 记录追加前 `api_messages` 的长度；若有图片附件，`assets` 元素为 `{"saved_name": str, "orig_name": str}` |
| `assistant` | 紧跟每条 `user` 消息一并初始化占位 | `role`, `blocks` (`list[dict]`) | 单轮 Agent 多步循环产生的所有思考、工具调用、正文与中断状态均按序追加进同一个 `blocks` 数组 |

### 3.2 `assistant.blocks` 四类内容块与中断接口契约

内核 `kernel.py` 写入与前端 `message-list.js` 渲染严格对齐以下 4 种 `block.type`：

| `type` | 必填字段 | 可选字段 | 契约与渲染说明 |
| --- | --- | --- | --- |
| `thought` | `content` (`str`) | 无 | 模型思考过程；Web UI 渲染为折叠 `<details>`（`💭 思考过程`） |
| `text` | `content` (`str`) | 无 | 模型回复正文；Web UI 直接按 Markdown + MathJax 渲染，`subagent` 工具提取最后一个 `text` 块作为最终结论汇报 |
| `tool` | `name` (`str`), `args` (`dict`), `result` (`str`) | `<func_name>`（与工具函数同名的扩展字段） | 展示入参 JSON 与纯文本结果；若存在工具同名扩展字段（如 `generate_image: ["xxx.png"]`），前端自动附加定制视图 |
| `interrupt` | `reason` (`"max_steps"` \| `"stopped"` \| `"error"`) | `detail` (`str`) | 仅可能出现在末尾 `assistant` 消息的最后一项，标记本轮循环暂停原因 |

围绕末尾 `interrupt` 块，`Session` 提供以下安全操作约定：

- **`get_interrupt() -> dict | None`**：检查末尾消息是否为 `assistant` 且最后一个 block 为 `type == "interrupt"`，是则返回该字典，否则返回 `None`。
- **`pop_interrupt() -> dict | None`**：仅在 `get_interrupt()` 非空时弹出末尾中断块并落盘（防止无按钮约束的 Subagent 或 CLI 误删正常正文块）。
- **放弃恢复自动清理**：`add_user_message()` 在追加新提问开头会自动调用一次 `pop_interrupt()`，收起上一轮未恢复而遗留的旧中断块。

---

## 4. `api_messages.json` 结构契约（模型协议轨）

`api_messages.json` 顶层直接为 `chat/completions` 历史消息数组（不含 `system`；发请求时由 `kernel.py` 在内存中动态顶置 `meta.system_prompt`）。为屏蔽不同上游模型与网关的协议差异，写入时遵循以下四条约定：

1. **用户图片压缩与编码**：上传的本地图片经 `to_image_url()` 等比缩放至长边不超过 `1568px` 并转为 WebP 格式的 Base64 Data URL，与文本组装为 `content` 数组（`text` + `image_url`）。
2. **思考签名原样回传（`reasoning_details`）**：当上游响应的 `message` 中包含 `reasoning_details`（如 Gemini `google-vertex/global` 渠道触发工具调用时附带的加密思考签名）时，原封不动存入该条 `assistant` 消息并在后续轮次带回，防止上游校验失败断流。
3. **工具返回值 JSON 对象包裹**：`role: "tool"` 消息的 `content` 统一包裹为 `json.dumps({"result": tool_result.result})`，避免以 `[` 或 `{` 开头的纯文本（如 `pyproject.toml`）被 OpenRouter / Gemini 协议转换器误当作 JSON 解析而截断丢失；`ui_messages` 中的 `tool.result` 则保留原始纯文本以保证阅读体验。
4. **工具多模态结果借道 `user` 消息**：主流接口不支持在 `role: "tool"` 中直接回传图片；当一轮所有 `tool_calls` 闭合后，若工具产出了 `pending_user_content`（如 `view_image`），统一追加一条 `role: "user"` 消息携带这些多模态块供模型下一轮查看。

---

## 5. 双轨对齐与对话回溯（`rewind`）

由于单轮多步工具调用会在 `api_messages` 中产生多组 `assistant` ➔ `tool`（及借道 `user`）消息，且 `interrupt` 块仅存于 `ui_messages` 中，`ui_messages` 与 `api_messages` 的数组长度**并非 1:1 对应**。

### `rewind_to` 锚点截断机制

1. **打锚点**：每次调用 `Session.add_user_message()`（清理旧中断块之后、追加新消息之前），将当前 `len(self.api_messages)` 记录到该条 UI `user` 消息的 `"rewind_to"` 字段中。
2. **双轨同步截断**：当触发 `Session.rewind(ui_index)` 时，读取目标 `user` 消息的 `rewind_to` 索引并同步切片落盘：
   - `self.ui_messages = self.ui_messages[:ui_index]`
   - `self.api_messages = self.api_messages[:rewind_to]`

由此，该轮提问及之后产生的所有模型回复、工具调用与多模态借道消息在两条轨道上被精确抹除，同时原提问文本返回前端回填至输入框。
