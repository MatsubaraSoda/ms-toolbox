# Batch 模块

面向旗舰级大模型 Batch 端点（如 OpenRouter `/api/v1/batches`）的异步单轮问答模块。
每个批次提交 **1 个问题**（支持附加一个 Markdown/纯文本附件，不带 `tools`），最终将提问与回答分别落盘为 `question.md` 与 `answer.md`。

## 模块文件结构

```text
src/ms_toolbox/batch/
├── __init__.py      # 统一导出 submit, check, wait, list_batches, get_batch_items
├── config.py        # 读取与同步 BATCH_DIR/config.yaml 配置
├── client.py        # Batch 客户端交互、附件归档与结果落盘实现
├── gui_ask.py       # batch-ask 提问窗口（基于 Gooey，仅提交 POST）
└── gui_list.py      # batch-list 列表窗口（基于 wxPython，自动心跳刷新 + 打开 Markdown）
```

## 目录与落盘文件

数据统一存放在 `BATCH_DIR`（默认 `<user_config_dir>/ms-toolbox/batch/`，可通过环境变量 `MS_TOOLBOX_BATCH_DIR` 覆盖）：

```text
BATCH_DIR/
├── config.yaml                      # 配置：model / url / api_key
└── 20260416_173000_<uuid4>/         # 任务文件夹，文件夹名即 custom_id
    ├── assets/                      # （可选）原样归档的附件副本，如 assets/notes.md
    ├── meta.json                    # 任务元信息：{"title": "...", "attachment": "assets/..."}
    ├── question.md                  # 完整提问文本（若含附件，在末尾以 <file name="..."> 拼接）
    ├── request.json                 # POST 发送的请求体
    ├── response.json                # POST / GET 返回的完整 JSON（含 batch_id 与 status）
    └── answer.md                    # 任务 completed 后提取出的回答
```

- **标题允许重名**：底层始终以 `{YYYYMMDD_HHMMSS}_{uuid4}`（`custom_id`）作为唯一目录标识；`title` 保存在 `meta.json` 中（未填时自动截取问题首行）。
- **判断是否已提交 POST**：看文件夹内是否存在 `response.json`。存在则代表服务端已受理，后续只发 `GET` 更新它，绝不重复 `POST`。
- **判断是否结束**：看 `response.json` 的 `status` 是否在终态集合 `TERMINAL_STATUSES = {"completed", "failed", "expired", "cancelled"}` 中。

## GUI 桌面入口

通过 `[project.scripts]` 提供两个职责分离的桌面窗口：

1. **`batch-ask`（提问窗口）**
   - 基于 Gooey 构建，包含 **标题**、**附件**（Markdown/文本文件选择器）、**问题**（多行输入框）。
   - **仅负责执行 `submit`（`POST`）**，提交成功后即可继续提下一个问题或关闭窗口，绝不在该窗口内轮询 `GET`。
2. **`batch-list`（全部问题列表窗口）**
   - 基于 `wxPython` 构建（外观对齐 Gooey 默认配色），按行展示所有已提交任务的 `时间`、`标题`、原始 `status` 以及 **`提问`**、**`回答`** 两个按钮（点击调用系统默认 Markdown 阅读器打开对应的 `question.md` / `answer.md`）。
   - **智能心跳 + 手动刷新**：窗口打开期间默认每 15 秒检查一次；若存在未完成任务，在后台线程逐个执行单次 `check`（`GET`）并无闪烁更新界面；当所有任务均已进入终态时自动静默休眠（0 网络请求）。
   - **关窗即停**：关闭 `batch-list` 窗口后计时器与进程立即退出，桌面无此窗口即代表后台没有任何轮询请求在运行。

## 核心函数（`ms_toolbox.batch`）

1. **`submit(content: str, *, title: str = "", attachment: str | Path | None = None) -> str`**
   生成 `custom_id`，若有附件则拷贝至 `assets/` 并以 `<file name="...">` 拼入正文末尾，写入 `meta.json`、`question.md`、`request.json`，发送一次 `POST` 请求并将返回结果写入 `response.json`，返回 `custom_id`。
2. **`check(custom_id: str) -> dict`**
   读取 `response.json`（若已是终态则直接返回，不再发网络请求），调用一次 `GET` 接口覆盖更新 `response.json`。若最新状态为 `completed` 则提取回答写入 `answer.md`。
3. **`wait(custom_id: str, interval: int = 10) -> dict`**
   每隔 `interval` 秒循环调用 `check(custom_id)`，自动容忍 `HTTP 503` 与瞬时网络抖动，直到进入终态后返回响应字典。
4. **`list_batches(show_done: bool = False) -> list[str]`**
   扫描 `BATCH_DIR` 下已提交的任务文件夹并返回 `custom_id` 列表；默认仅返回未完成任务（全部完成时为 `[]`）。
5. **`get_batch_items(show_done: bool = True) -> list[dict]`**
   返回供列表界面展示的任务摘要字典列表（含 `custom_id`、`title`、`status`、`is_done`、`question_md`、`answer_md`），未完成任务置顶，同组内按提交时间倒序排列。
