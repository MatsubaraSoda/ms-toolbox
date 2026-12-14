# Batch 模块

面向旗舰级大模型 Batch 端点（如 OpenRouter `/api/v1/batches`）的异步问答模块。
每个批次仅提交 **1 个纯文本问题**（一问一答，不带 `tools`），最终将大模型的回答落盘为 Markdown 文件。

## 模块文件结构

```text
src/ms_toolbox/batch/
├── __init__.py      # 统一导出 submit, check, wait, list_batches
├── config.py        # 读取与同步 BATCH_DIR/config.yaml 配置
└── client.py        # Batch 客户端交互与结果落盘实现
```

## 目录与落盘文件

数据统一存放在 `BATCH_DIR`（`<user_config_dir>/ms-toolbox/batch/`）：

```text
BATCH_DIR/
├── config.yaml                      # 配置：model / url / api_key
└── 20260415_173000_<uuid4>/         # 任务文件夹，文件夹名即 custom_id
    ├── request.json                 # POST 发送的请求体
    ├── response.json                # POST / GET 返回的完整 JSON（含 batch_id 与 status）
    └── answer.md                    # 任务 completed 后提取出的回答
```

- **判断是否已提交 POST**：看文件夹内是否存在 `response.json`。存在则代表服务端已受理，后续只发 `GET` 更新它，绝不重复 `POST`。
- **判断是否结束**：看 `response.json` 的 `status` 是否在终态集合 `TERMINAL_STATUSES = {"completed", "failed", "expired", "cancelled"}` 中。

## GET 状态处理

| `status` | 客户端下一步 |
|---|---|
| `validating`、`in_progress`、`finalizing`、`cancelling` | 稍后再查，不必观察到每个阶段 |
| `completed` | 停止轮询；检查 `request_counts.failed`，从 `results` 提取回答写入 `answer.md` |
| `failed` | 停止轮询，查看 `error` |
| `expired`、`cancelled` | 停止轮询，不假定有完整结果 |

轮询过程中若遇到 `HTTP 503`（刚创建完服务端尚未同步）或瞬时网络抖动（如 `SSLError`、`Timeout`），捕获异常等待下一轮重试即可，不中断循环。

## 核心函数（`ms_toolbox.batch`）

实现在 `ms_toolbox.batch.client` 中，并通过 `ms_toolbox.batch` 顶层直接导出。所有函数统一围绕 **`custom_id: str`**（取餐号）交互，仅保留 4 个公开函数：

1. **`submit(content: str) -> str`**（下单）
   生成 `custom_id`（`{YYYYMMDD_HHMMSS}_{uuid4}`），创建任务目录并写入 `request.json`，发送一次 `POST` 请求，将返回结果写入 `response.json`，最后返回 `custom_id`。
2. **`check(custom_id: str) -> dict`**（问一次做好没）
   读取对应目录下的 `response.json` 获取服务端 `batch_id`，调用一次 `GET` 接口并覆盖更新 `response.json`。若最新状态为 `completed` 且尚未生成 `answer.md`，则提取回答写入 `answer.md`。返回最新的响应字典。
3. **`wait(custom_id: str, interval: int = 10) -> dict`**（在店里等餐）
   在 `while True` 循环中每隔 `interval` 秒调用一次 `check(custom_id)`，捕获网络抖动与 `503` 错误自动重试，直到 `status` 进入终态后退出循环并返回响应字典。
4. **`list_batches(show_done: bool = False) -> list[str]`**（查看取餐号列表）
   扫描 `BATCH_DIR` 下所有已提交（存在 `response.json`）的任务文件夹，返回 `custom_id` 字符串列表：
   - `show_done=False`（默认）：仅返回尚未完成的任务；**理想情况下（所有任务均已处理完毕）返回空列表 `[]`**。
   - `show_done=True`：返回全部已提交任务，且**未完成的排在前面，已完成的排在后面**。

## 使用示例

```python
from ms_toolbox.batch import check, list_batches, submit, wait

# 1. 默认工作流：下单 -> 等餐直到生成 answer.md（中途可随时 Ctrl+C）
cid = submit("脑筋急转弯：什么门不能关？")
wait(cid)

# 2. 关掉程序后重新回来，拉取所有尚未完成的任务（全部完成时 list_batches() 为 []）
tasks = list_batches()
for t in tasks:
    check(t)
```
