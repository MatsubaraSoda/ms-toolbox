# Harness Web UI

`web/harness` 是独立的 Vite + TypeScript 前端，使用原生 DOM、Tailwind CSS 和 Lucide。当前数据全部来自内存，刷新后重置。**Playground 和普通对话复用消息渲染器，但都还没有连接 Python 后端。** 剧本中的命令、联网检索、子助手和错误都是演示数据，不会真正执行。

## 运行与检查

在 `web/harness` 下执行：

```sh
npm ci             # 首次安装或锁文件变更后
npm run dev        # 打开 Vite 输出的本地地址
npm run typecheck  # 仅做 TypeScript 检查
npm run build      # 类型检查 + 生产构建
npm run preview    # 预览上一次构建
```

初始页面是「新建对话」。从侧栏选择 **Playground → 消息回放**，按播放观察完整过程，或用上一步、下一步逐个检查关键状态。切换场景会停止原来的计时器，重新进入时从第一步开始。

## 代码导读

建议先读一条剧本，再沿着数据流读播放器和渲染器：

```text
playground-scenes.ts  script(...cues) → Step[]
        ↓
playground.ts         选择关键帧，按时间采样当前块 → Message[]
        ↓
main.ts               协调导航、播放冻结、滚动和视图挂载
        ↓
session-messages.ts   render(messages) → 用户气泡、助手内容块和操作栏
        ↓
markdown.ts           Markdown 解析、代码高亮和公式排版
```

- [`shell.ts`](../src/shell.ts) 管理侧栏、顶栏、主滚动容器和底栏。小于 640px 时，侧栏独占页面，选择条目后收起。
- [`sessions.ts`](../src/sessions.ts) 绘制 Playground 和对话两组入口，以及标题和消息/设置切换按钮。选中项使用对象引用比较，传给 `render` 的活动项应来自对应列表。
- [`main.ts`](../src/main.ts) 用 `Selection` 区分 `draft`（草稿）、`session`（普通对话）、`scene`（场景）。场景不写入普通会话列表，不显示 Composer 和对话设置。普通对话由 [`mock.ts`](../src/mock.ts) 提供初始数据，发送时仅在本地追加用户消息。
- [`session-settings.ts`](../src/session-settings.ts) 管理配置表单和保存/取消；[`composer.ts`](../src/composer.ts) 负责输入与发送。离开设置视图会取消未保存的编辑。

## 场景与回放

| 场景 | 适合检查的行为 |
| --- | --- |
| 消息回放 | 两轮问答、连续读取文件、表格、PowerShell 等待输出、复制正文 |
| 工具调用 | 搜索、网页获取、文件读写改、Bash、子助手，以及工具失败的展开状态 |
| 中断与恢复 | 手动停止、步数上限、请求失败；分别用「继续执行」或「重试」恢复 |
| 流式 Markdown | 在代码围栏尚未闭合时单步停留，观察高亮；完成后检查 MathJax |
| 三个静态样例 | 普通 Markdown、数学与化学公式、溢出与边界情况；没有播放控制条 |

### 增加一条可播放的场景

在 [`playground-scenes.ts`](../src/playground-scenes.ts) 的 `scenes` 数组中增加一个唯一 `id` 的条目。例如：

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
- 只需要查看最终排版时，用 `{ id, title, markdown }`，不必写剧本。

[`playground.ts`](../src/playground.ts) 区分**关键步骤**和**步骤内的文本分片**。手动切步会暂停并显示目标帧；播放时根据经过的时间和固定分片序列计算可见前缀。暂停保留进度，重置回到首条用户消息，末尾再次播放从头开始。这里模拟的是 UI 收到的文本，不是原始 SSE 包或模型 token。

播放器暂停和对话中断是两个独立概念。暂停不会把 `running` 工具改成 `cancelled`；遇到 `interrupt` 帧则主动暂停，恢复时由下一帧替换提示，不把它留在后续历史里。播放器只负责时间，消息组件通过回调请求恢复。

## 消息与渲染约定

以 [`session-messages.ts`](../src/session-messages.ts) 导出的 `Message`、`Block`、`ToolBlock` 和 `Interrupt` 为准：

- `user` 展示 `content` 和可选 `assets`。用户操作栏提供文本复制；回溯仅有禁用入口，尚未实现历史截断或附件恢复。
- `assistant` 按顺序展示 `thought`、`text`、`tool`、`interrupt` 块。`complete` 后显示复制按钮，只合并 `text` 块的 Markdown 原文，不复制思考摘要和工具输出。
- 工具状态为 `running`、`completed`、`failed`、`cancelled`。执行中或失败默认展开，手动折叠/展开优先于下一次自动切换。工具失败是单个调用的结果，不等同于整轮中断。
- 中断原因是 `stopped`、`max_steps` 或 `error`。这三个状态与播放器的暂停标记分开保存。

**更新数据时不要原地修改旧消息。** 渲染器按位置和对象引用复用 DOM。追加内容时，保留未变化的消息和块，为变化的块及其外层消息创建新对象。换会话或整段替换历史时先 `reset()`，避免错误继承旧的展开状态。播放期间接近底部才自动跟随；手动切步会定位到底部。

流式更新只重新解析正在变化的 Markdown 块，不重画整段历史。`markdown-it` 会把尚未闭合的代码围栏解析到当前输入末尾，无需向原文补写结束围栏。明确标注且已注册的语言由 `highlight.js` 着色，其他内容按转义后的纯文本显示。公式先由 `markdown-it-texmath` 保护，正文完成后交给 MathJax 排版；移除已排版节点前清理对应的数学对象。

## 将来连接后端时

这里的消息类型是前端视图模型，不是已经确定的 WebSocket 协议。可对照 Python 的[双轨消息契约](../../../python/docs/harness/session.md)、[执行循环](../../../python/docs/harness/kernel.md)和[旧 Web UI 协议](../../../python/docs/harness/webui.md)。

1. 以 `ui_messages` 为显示来源，不直接遍历 `api_messages`。工具读取图片时借道 API `user` 发送的附件不是用户新提问，不应产生气泡或回溯入口。
2. 将 `stream_delta` 的 `thought` / `text` 增量合入当前临时块；收到正式快照后替换临时内容，避免重复追加。旧存档中的附件、完成标记和工具状态也需要适配。
3. 要复现「先显示参数，再等待结果」，后端需要在工具开始前通知前端，并能将结果关联回同一次调用。当前剧本演示的是目标行为。
4. 真实停止、恢复、重试和回溯需要单独接入后端。不要把播放器的上一步或重新开始映射为会话历史截断。

## 手动回归清单

- 在思考和正文输出时分别暂停，确认文本不再增长；前后切步后继续播放，确认没有重复内容。
- 手动收起执行中的工具，确认完成后没有强制展开；检查失败工具和三个中断状态。
- 播放中切换到普通对话，确认控制条消失、Composer 和设置恢复，旧计时器不再改写页面。
- 打开静态样例，检查表格、长代码行、数学和化学公式；收起侧栏或缩窄窗口，检查顶栏控件是否可用。
