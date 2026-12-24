import { showcases } from "./mock";
import type {
  Block,
  InterruptBlock,
  Message,
  MessageGroup,
  ToolBlock,
} from "./messages/types";
import { workbenchScenes } from "./playground-samples";

// 手写的是完整内容。播放器只需要在关键帧之间切分思考和正文，不模拟原始 SSE。
export type Step = {
  messages: Message[];
  duration: number;
  interrupt?: boolean;
  stream?: string;
};

export type Scene = { id: string; title: string } & (
  | { groups: MessageGroup[] }
  | { steps: Step[] }
  | { markdown: string }
);

type Cue =
  | string
  | InterruptBlock
  | { thought: string }
  | { reply: string }
  | Omit<ToolBlock, "type">;

function tool(
  name: ToolBlock["name"],
  args: ToolBlock["args"],
  result: string,
  status: ToolBlock["status"] = "completed"
): Cue {
  return { name, args, result, status };
}

function script(...cues: Cue[]): Step[] {
  const steps: Step[] = [];
  let history: Message[] = [];
  let blocks: Block[] = [];

  function frame(block: Block, duration: number, stream?: string, complete = false) {
    const messages: Message[] = [
      ...history,
      { role: "assistant", blocks: [...blocks, block], complete },
    ];
    steps.push({ messages, duration, stream, interrupt: block.type === "interrupt" });
  }

  for (const cue of cues) {
    if (typeof cue === "string") {
      history = [...(steps.at(-1)?.messages ?? []), { role: "user", content: cue }];
      blocks = [];
      steps.push({ messages: history, duration: 600 });
    } else if ("type" in cue) {
      // 继续时用下一帧取代中断提示，不写入后续历史。
      frame(cue, 0);
    } else if ("thought" in cue) {
      frame({ type: "thought", content: "" }, 2000, cue.thought);
      const done: Block = { type: "thought", content: cue.thought, seconds: 2 };
      frame(done, 450);
      blocks.push(done);
    } else if ("reply" in cue) {
      const duration = Math.max(1200, cue.reply.length * 32);
      // 额外设置一个可单步到达的中间态，方便检查未闭合的 Markdown。
      const middle = Math.floor(Array.from(cue.reply).length / 2);
      const prefix = Array.from(cue.reply).slice(0, middle).join("");
      frame({ type: "text", content: "", streaming: true }, duration / 2, prefix);
      frame(
        { type: "text", content: prefix, streaming: true },
        duration / 2,
        cue.reply.slice(prefix.length)
      );
      const done: Block = { type: "text", content: cue.reply };
      frame(done, 1100, undefined, true);
      blocks.push(done);
    } else {
      frame({ type: "tool", name: cue.name, args: cue.args, status: "running" }, 1800);
      const done: ToolBlock = { type: "tool", ...cue };
      frame(done, 600);
      blocks.push(done);
    }
  }

  return steps;
}

export const playbackScenes: Scene[] = [
  {
    id: "conversation",
    title: "消息回放",
    steps: script(
      "帮我看看这个项目的前端技术栈，尤其是 Markdown 渲染部分。",
      { thought: "先看项目依赖，再核对 Markdown 的渲染入口。" },
      tool(
        "read",
        { path: "package.json" },
        '{ "dependencies": { "markdown-it": "^15.2.1", "highlight.js": "^11.13.0" } }'
      ),
      tool(
        "read",
        { path: "src/markdown.ts" },
        "export function renderMarkdown(source: string): string {\n  return md.render(source);\n}"
      ),
      {
        reply: `这个前端用 **Vite + TypeScript** 构建，直接操作 DOM。Markdown 渲染分为三部分：

| 功能 | 使用的库 |
| --- | --- |
| 解析 Markdown | markdown-it |
| 代码高亮 | highlight.js |
| 数学与化学公式 | MathJax 4 |

\`renderMarkdown()\` 负责生成 HTML，公式在内容挂载后再排版。`,
      },
      "顺便帮我跑一下类型检查。",
      { thought: "检查 package.json 中定义的 typecheck 脚本。" },
      tool(
        "pwsh",
        { command: "npm run typecheck" },
        "> harness-webui typecheck\n> tsc --noEmit\n\n退出代码 0 · 1.8 秒"
      ),
      { reply: "类型检查已通过，`tsc --noEmit` 没有报告错误。" }
    ),
  },
  {
    id: "tools",
    title: "工具调用",
    steps: script(
      "在容器里整理一份项目笔记，请子助手复核。",
      { thought: "查阅文档，整理离线渲染说明，再检查生成的文件。" },
      tool(
        "web_search",
        { query: "markdown-it HTML rendering" },
        "markdown-it · API documentation\nhttps://markdown-it.github.io/markdown-it/"
      ),
      tool(
        "web_fetch",
        { url: "https://markdown-it.github.io/markdown-it/" },
        "MarkdownIt.render(src [, env]) → String"
      ),
      tool("read", { path: "docs/render.md" }, "文件不存在：docs/render.md", "failed"),
      tool(
        "write",
        { path: "docs/render.md", content: "# 渲染\n\n调用 md.render()。" },
        "已写入 docs/render.md"
      ),
      tool(
        "edit",
        { path: "docs/render.md", old_str: "# 渲染", new_str: "# Markdown 渲染" },
        "替换 1 处。"
      ),
      tool("bash", { command: "wc -l docs/render.md" }, "2 docs/render.md"),
      tool(
        "subagent",
        { task: "复核 docs/render.md 中的示例" },
        "示例与项目使用的 API 一致。"
      ),
      { reply: "已新建 `docs/render.md`，子助手复核了其中的示例。" }
    ),
  },
  {
    id: "interrupts",
    title: "中断与恢复",
    steps: script(
      "查一下流式 Markdown 如何处理尚未闭合的代码块。",
      tool(
        "web_search",
        { query: "streaming markdown code fence" },
        "用户手动停止了工具执行",
        "cancelled"
      ),
      { type: "interrupt", reason: "stopped" },
      { thought: "先用本地示例观察未闭合的围栏。" },
      tool("read", { path: "src/markdown.ts" }, "return md.render(source);"),
      {
        type: "interrupt",
        reason: "max_steps",
        detail: "本轮工具调用已完成，可以继续。",
      },
      { thought: "整理代码块在流式渲染时的表现。" },
      { type: "interrupt", reason: "error", detail: "等待模型响应超时（模拟）。" },
      {
        reply:
          "围栏没有闭合时，解析器会把后续文本暂时当作代码。收到结束围栏后，再将后面的内容渲染为普通段落。",
      }
    ),
  },
  {
    id: "stream",
    title: "流式 Markdown",
    steps: script(
      "用 TypeScript 写一个求和函数，再给出等差数列求和公式。",
      {
        reply:
          "用 `reduce` 累加即可：\n\n```ts\nfunction sum(values: number[]): number {\n  return values.reduce((total, value) => total + value, 0);\n}\n```\n\n对于从 1 到 $n$ 的连续整数，还可以直接使用：\n\n$$\n\\sum_{i=1}^{n} i = \\frac{n(n+1)}{2}\n$$",
      }
    ),
  },
  ...showcases,
];

export { workbenchScenes };
export const scenes: Scene[] = [...workbenchScenes, ...playbackScenes];
