# Harness Web UI

`web/harness` 是独立的 Vite + TypeScript 前端，使用原生 DOM、Tailwind CSS 和 Lucide。当前数据全部来自内存，刷新后会话数据会重置，但**当前停留页面（URL Hash）与滚动位置会自动恢复**。**样式锻造台、场景回放和普通对话共用同一套消息渲染组件，目前都还没有连接 Python 后端。** 剧本与样本中的命令、联网检索、子助手和错误都是演示数据，不会真正执行。

## 运行与检查

在 `web/harness` 下执行：

```sh
npm ci             # 首次安装或锁文件变更后
npm run dev        # 打开 Vite 输出的本地地址（默认 5173）
npm run typecheck  # 仅做 TypeScript 检查
npm run build      # 类型检查 + 生产构建
npm run preview    # 预览上一次构建
```

首次访问默认进入「新建对话」（`#draft`）。

- 调单个消息块样式时，从侧栏选择 **样式锻造台**（如 `#playground/blocks`、`#playground/tool-block`），直接修改 `src/messages/` 下同名文件并保存；Vite 刷新后会自动回到当前 Hash 与滚动位置，无需手动重新导航或点开折叠块。
- 检查动态流式与交互时，从侧栏选择 **场景与排版 → 消息回放** 等剧本，按播放或用上一步、下一步逐帧观察（URL 会同步记录当前步数，如 `#playground/conversation/3`）。

## 代码导读

数据流与文件职责如下：

```text
playground-samples.ts   静态组件样本组（单页 + blocks 总览复用同一份数据）
playground-scenes.ts    script(...cues) → Step[]，汇总 workbenchScenes / playbackScenes
        ↓
playground.ts           选择关键帧，按时间采样流式前缀 → Message[]
        ↓
main.ts                 协调导航、URL Hash 与滚动恢复、播放冻结和视图挂载
        ↓
messages/               消息列表容器与各元素独立组件
  ├── types.ts          Message / Block / ToolBlock / ThoughtBlock / InterruptBlock
  ├── message-list.ts   外层容器、增量 DOM 复用、renderGroups() 分组静态展示
  ├── user-bubble.ts    用户气泡与悬停操作栏
  ├── thought-block.ts  思考过程折叠块与流式原地更新
  ├── tool-block.ts     工具调用卡片（8 个内置工具 + 未来 MCP 通用兜底）
  ├── interrupt-block.ts 中断提示条与恢复按钮
  └── text-block.ts     Markdown 正文视图与流式原地更新
        ↓
markdown.ts             markdown-it 解析、highlight.js 高亮与 MathJax 4 批量排队排版
```

- [`shell.ts`](../src/shell.ts) 管理侧栏、顶栏、主滚动容器和底栏。小于 640px 时，侧栏独占页面，选择条目后收起。
- [`sessions.ts`](../src/sessions.ts) 绘制「样式锻造台」「场景与排版」「对话」三组入口，以及顶栏标题和消息/设置切换按钮。选中项使用对象引用比较，传给 `render` 的活动项应来自对应列表。
- [`main.ts`](../src/main.ts) 用 `Selection` 区分 `draft`（草稿）、`session`（普通对话）、`scene`（锻造台或回放/排版场景），并将当前状态同步到 URL Hash（`#draft`、`#session/<id>`、`#playground/<id>`、`#playground/<id>/<step>`），同时通过 `sessionStorage` 在整页刷新时恢复 `mainContent.scrollTop`。普通对话由 [`mock.ts`](../src/mock.ts) 提供初始数据，发送时仅在本地追加用户消息。
- [`session-settings.ts`](../src/session-settings.ts) 管理配置表单和保存/取消；[`composer.ts`](../src/composer.ts) 负责输入与发送；[`ui.ts`](../src/ui.ts) 提供 `icon`、`iconButton` 与 `copyButton`。

## 样式锻造台与场景回放

### 样式锻造台（静态组件样本）

全部样本定义在 [`playground-samples.ts`](../src/playground-samples.ts) 中，总览页与单组件页共用同一份数据与同一套渲染组件：

| 入口 | URL Hash | 对应组件源码 |
| --- | --- | --- |
| 全部组件总览 | `#playground/blocks` | 汇总下方 5 组，同屏对照整体间距与层级 |
| 用户气泡 | `#playground/user-bubble` | [`messages/user-bubble.ts`](../src/messages/user-bubble.ts) |
| 思考过程 | `#playground/thought-block` | [`messages/thought-block.ts`](../src/messages/thought-block.ts) |
| 工具卡片 | `#playground/tool-block` | [`messages/tool-block.ts`](../src/messages/tool-block.ts) |
| 中断提示 | `#playground/interrupt-block` | [`messages/interrupt-block.ts`](../src/messages/interrupt-block.ts) |
| 助手正文 | `#playground/text-block` | [`messages/text-block.ts`](../src/messages/text-block.ts) |

### 场景与排版

| 场景 | URL Hash | 适合检查的行为 |
| --- | --- | --- |
| 消息回放 | `#playground/conversation` | 两轮问答、连续读取文件、表格、PowerShell 等待输出、复制正文 |
| 工具调用 | `#playground/tools` | 搜索、网页获取、文件读写改、Bash、子助手，以及工具失败的展开状态 |
| 中断与恢复 | `#playground/interrupts` | 手动停止、步数上限、请求失败；分别用「继续执行」或「重试」恢复 |
| 流式 Markdown | `#playground/stream` | 在代码围栏尚未闭合时单步停留，观察高亮；完成后检查 MathJax |
| 三个静态样例 | `#playground/markdown` / `math` / `overflow` | 普通 Markdown、数学与化学公式、溢出与边界情况；没有播放控制条 |

### 增加一条可播放的场景

在 [`playground-scenes.ts`](../src/playground-scenes.ts) 的 `playbackScenes` 数组中增加一个唯一 `id` 的条目。例如：

```ts
{
  id: "read-example",
  title: "读取文件示例",
  steps: script(
    "请读一下 README。",
    { thought: "检查项目说明。" },
    tool("read", { path: "README.md" }, "# 示例项目"),
    { type: "interrupt", reason: "max_steps" },
    { reply: "项目标题是 **示例项目**。" },
  ),
},
```

- 用字符串开始一轮用户提问。`thought` 生成进行中和完成两帧；`tool` 先显示参数，再显示结果，第四个参数可指定 `failed` 或 `cancelled`。
- `reply` 生成开始、中间和完成三帧，代表这一轮的最终回答。下一轮用新的用户字符串开始。可恢复的 `interrupt` 后要有可继续的步骤。
- 只需要查看最终排版时，用 `{ id, title, markdown }`；需要静态分组预览组件时，用 `{ id, title, groups }`。

[`playground.ts`](../src/playground.ts) 区分**关键步骤**和**步骤内的文本分片**。手动切步会暂停并显示目标帧；播放时根据经过的时间和固定分片序列计算可见前缀。暂停保留进度，重置回到首条用户消息，末尾再次播放从头开始。这里模拟的是 UI 收到的文本，不是原始 SSE 包或模型 token。

播放器暂停和对话中断是两个独立概念。暂停不会把 `running` 工具改成 `cancelled`；遇到 `interrupt` 帧则主动暂停，恢复时由下一帧替换提示，不把它留在后续历史里。播放器只负责时间，消息组件通过回调请求恢复。

## 消息与渲染约定

以 [`messages/types.ts`](../src/messages/types.ts) 导出的 `Message`、`Block`、`ToolBlock`、`ThoughtBlock` 和 `InterruptBlock` 为准：

- `user` 展示 `content` 和可选 `assets`。用户操作栏提供文本复制；回溯仅有禁用入口，尚未实现历史截断或附件恢复。
- `assistant` 按顺序展示 `thought`、`text`、`tool`、`interrupt` 块。`complete` 后显示复制按钮（`[data-copy-reply]`），只合并 `text` 块的 Markdown 原文，不复制思考摘要和工具输出。
- 工具 `name` 为 8 个内置工具时使用专属图标和动词文案，其余名称（如未来 MCP 工具）自动回退到通用工具卡片；`args` 支持任意 JSON 值（`Record<string, unknown>`）。状态为 `running`、`completed`、`failed`、`cancelled`，执行中或失败默认展开，手动折叠/展开优先于下一次自动切换。静态样本可通过可选 `defaultOpen` 指定初始展开态。
- 折叠块（思考过程与工具调用）统一通过 `[data-chevron]` 控制箭头旋转，通过 `[data-thought-body]` 定位流式思考更新节点，不依赖 DOM 位置或标签名。
- 中断原因是 `stopped`、`max_steps` 或 `error`。这三个状态与播放器的暂停标记分开保存。

**更新数据时不要原地修改旧消息。** 渲染器按位置和对象引用复用 DOM。追加内容时，保留未变化的消息和块，为变化的块及其外层消息创建新对象。换会话或整段替换历史时先 `reset()`，避免错误继承旧的展开状态。播放期间接近底部才自动跟随；手动切步会定位到底部。

流式更新只重新解析正在变化的 Markdown 块，不重画整段历史。`markdown-it` 会把尚未闭合的代码围栏解析到当前输入末尾，无需向原文补写结束围栏。明确标注且已注册的语言由 `highlight.js` 着色，其他内容按转义后的纯文本显示。公式先由 `markdown-it-texmath` 保护，正文完成后交给 [`markdown.ts`](../src/markdown.ts) 的 `typesetMath()` 批处理队列统一排版；移除节点前通过 `clearMath()` 取消排队并清理对应的 MathJax 对象。

## 将来连接后端时

这里的消息类型是前端视图模型，包含部分面向新前端的目标体验字段，不是已经确定的 WebSocket 协议。可对照 Python 的[双轨消息契约](../../../python/docs/harness/session.md)、[执行循环](../../../python/docs/harness/kernel.md)和[旧 Web UI 协议](../../../python/docs/harness/webui.md)。

1. 以 `ui_messages` 为显示来源，不直接遍历 `api_messages`。工具读取图片时借道 API `user` 发送的附件不是用户新提问，不应产生气泡或回溯入口。
2. 将 `stream_delta` 的 `thought` / `text` 增量合入当前临时块；收到正式快照后替换临时内容，避免重复追加。旧存档中的附件、完成标记和工具状态也需要适配。
3. 要复现「先显示参数，再等待结果」，后端需要在工具开始前通知前端，并能将结果关联回同一次调用。当前剧本演示的是目标行为。
4. 真实停止、恢复、重试和回溯需要单独接入后端。不要把播放器的上一步或重新开始映射为会话历史截断。

## 手动回归清单

- 打开 `#playground/blocks` 检查 5 组组件同屏渲染与多块 MathJax 公式同时排版；向下滚动后刷新页面，确认 Hash 与滚动位置原地恢复。
- 打开任意单组件页（如 `#playground/tool-block`）改一行 Tailwind 保存，确认 Vite 刷新后停在原页且折叠块保持预期展开态。
- 在思考和正文输出时分别暂停，确认文本不再增长；前后切步后刷新确认停在对应步骤，继续播放确认没有重复内容。
- 手动收起执行中的工具，确认完成后没有强制展开；检查失败工具、MCP 兜底卡片和三个中断状态。
- 播放中切换到普通对话，确认控制条消失、Composer 和设置恢复，旧计时器不再改写页面。
- 打开静态样例，检查表格、长代码行、数学和化学公式；收起侧栏或缩窄窗口，检查顶栏控件是否可用。
