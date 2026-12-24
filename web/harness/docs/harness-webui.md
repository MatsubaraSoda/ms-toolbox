# Harness Web UI

`web/harness` 是独立的 Vite + TypeScript 前端（原生 DOM、Tailwind CSS、Lucide），经 WebSocket 连接 Python 后端。

## 运行与检查

先启动后端（`msh`，端口 8000），再在 `web/harness` 下执行：

```sh
npm ci
npm run dev                    # /ws 与 /sessions 代理到 127.0.0.1:8000
npm run typecheck
npm run build
npx playwright test e2e/unit   # 纯 Node，不需要浏览器与后端
```

## 单向数据流

```text
ws.ts ──ServerMessage──▶ store.ts (reducer) ──State──▶ main.ts render() ──▶ 视图模块
  ▲                          ▲ adapter.ts                                     │
  └──ClientMessage────────── main.ts 动作 ◀───────────────回调─────────────────┘
```

| 文件 | 职责 |
| --- | --- |
| `protocol.ts` | C→S / S→C 消息与存档结构类型，协议的唯一前端定义 |
| `ws.ts` | 连接 `/ws`、指数退避重连、断线待发队列、连接态通知 |
| `store.ts` | 纯 reducer、结构共享、订阅；按 `session_id` 归属状态 |
| `adapter.ts` | 存档消息 + 流式草稿 → 视图 `Message[]`，含旧存档兼容 |
| `main.ts` | 路由、动作发送、一次性回执、State → 视图 |
| `shell.ts` / `sessions.ts` / `session-settings.ts` / `composer.ts` | 视图；不碰 WebSocket 与 store，互不 import |
| `messages/*`、`markdown.ts` | 消息渲染 |

## 状态约定

- **结构共享**：`message-list.ts` 按引用复用 DOM。`share()` 让内容未变的消息与块沿用旧引用，从而保留折叠展开状态。不要原地修改 State。
- **流式去重**：`session_loaded` 给出 `draft` + `draft_seq`；`stream_delta.seq <= seq` 丢弃。`messages` 快照清空草稿但保留 `seq`。未加载会话的增量忽略。
- **重连**：`init_state` 将各会话的草稿与序号归零（服务端可能已重启），`main.ts` 随即对当前会话发 `load_session`。
- **路由**：仅 `#draft` 与 `#session/<id>`；加载不存在的会话回到 `#draft`。切换或刷新后滚到底，之后仅在接近底部时跟随。

## 视图约定

- 视图消息与 `ui_messages` 下标一一对应。`AssistantMessage.complete` 为「非运行或非末条，且末块非 `interrupt`」，为真时显示复制回复按钮。
- `ThoughtBlock.streaming` 仅实时生成时为 `true`；没有 `seconds` 的已完成思考显示「已思考」。
- 旧存档工具块缺 `status` 按 `completed`（结果为手动停止文案时按 `cancelled`）；会话未运行而块仍为 `running` 按 `cancelled`。
- 草稿合成为末条助手消息尾部的临时 `thought` / `text` 块。
- 流式正文只做 Markdown 渲染，定稿后经 `typesetMath()` 排版；移除节点前调用 `clearMath()`。
- 排版回归样例在 `e2e/fixtures/*.md`。

## 尚未接线

已接：列表、加载、流式展示、发送/新建、继续/重试、设置回显与保存。
未接：停止、回溯、附件、排队条、通知卡片；会话复制/改名/删除、选目录、打开配置、agents 刷新、运行指示。

协议细节见 [`webui.py` 协议文档](../../../python/docs/harness/webui.md)与[双轨消息契约](../../../python/docs/harness/session.md)。
