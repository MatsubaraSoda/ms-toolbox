import type { MessageGroup } from "./messages/types";

const SAMPLE_IMAGE_URL =
  "data:image/svg+xml," +
  encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180" viewBox="0 0 320 180">
      <rect width="320" height="180" fill="#f5f5f5"/>
      <rect x="20" y="20" width="280" height="140" rx="12" fill="#e5e5e5"/>
      <text x="160" y="96" text-anchor="middle" fill="#737373" font-family="sans-serif" font-size="14">示例图片附件 (320×180)</text>
    </svg>`
  );

const userBubbleGroup: MessageGroup = {
  title: "用户气泡 · src/messages/user-bubble.ts",
  messages: [
    {
      role: "user",
      content: "帮我看看工具卡片的样式怎么调更舒服？",
    },
    {
      role: "user",
      content:
        "这是一条较长的多行提问，用来观察用户气泡的最大宽度、行高、内边距以及自动换行效果。\n\n悬停在气泡上时，下方应该浮现回溯和复制按钮。",
    },
    {
      role: "user",
      content: "顺便看一下这张截图里的对齐问题。",
      assets: [{ name: "sample-attachment.svg", url: SAMPLE_IMAGE_URL }],
    },
  ],
};

const thoughtBlockGroup: MessageGroup = {
  title: "思考过程 · src/messages/thought-block.ts",
  messages: [
    {
      role: "assistant",
      complete: false,
      blocks: [
        {
          type: "thought",
          defaultOpen: true,
          content: "正在检查 `src/messages/` 下的组件拆分结构，确认样式和增量更新边界",
        },
        {
          type: "thought",
          seconds: 3,
          content: "默认收起状态：点击标题可以展开查看思考内容。",
        },
        {
          type: "thought",
          seconds: 5,
          defaultOpen: true,
          content:
            "默认展开状态，方便直接打磨左边框、缩进和文字层级：\n\n1. 标题区的灯泡图标与「已思考 N 秒」；\n2. 左侧竖线 `border-l-2` 的颜色与间距；\n3. 内部行内公式 $O(n \\log n)$ 与普通文字是否和谐。",
        },
      ],
    },
  ],
};

const toolBlockGroup: MessageGroup = {
  title: "工具卡片 · src/messages/tool-block.ts",
  messages: [
    {
      role: "assistant",
      complete: false,
      blocks: [
        {
          type: "tool",
          name: "read",
          status: "completed",
          defaultOpen: true,
          args: { path: "src/messages/tool-block.ts", offset: 1, limit: 40 },
          result:
            "1: import { Bot, ChevronRight, ... } from \"lucide\";\n2: import { el } from \"../dom\";\n3: import { icon } from \"../ui\";",
        },
        {
          type: "tool",
          name: "read",
          status: "failed",
          args: { path: "src/not-found.ts" },
          result: "错误：找不到文件 src/not-found.ts",
        },
        {
          type: "tool",
          name: "write",
          status: "completed",
          args: { path: "docs/notes.md", content: "# 开发笔记\n\n记录组件样式打磨过程。" },
          result: "已写入 docs/notes.md",
        },
        {
          type: "tool",
          name: "edit",
          status: "completed",
          defaultOpen: true,
          args: {
            path: "src/messages/tool-block.ts",
            old_str: "bg-neutral-50",
            new_str: "bg-sidebar/50",
          },
          result: "已替换 1 处匹配。",
        },
        {
          type: "tool",
          name: "pwsh",
          status: "running",
          args: { command: "npm run typecheck", timeout: 30 },
        },
        {
          type: "tool",
          name: "pwsh",
          status: "completed",
          defaultOpen: true,
          args: { command: "npm run typecheck" },
          result: "> harness-webui typecheck\n> tsc --noEmit\n\n退出代码 0 · 1.2 秒",
        },
        {
          type: "tool",
          name: "bash",
          status: "cancelled",
          defaultOpen: true,
          args: { command: "pytest -v tests/" },
          result: "用户手动停止了工具执行",
        },
        {
          type: "tool",
          name: "web_search",
          status: "completed",
          args: { query: "Tailwind CSS v4 theme variables" },
          result: "Theme variables - Tailwind CSS\nhttps://tailwindcss.com/docs/theme",
        },
        {
          type: "tool",
          name: "web_fetch",
          status: "completed",
          args: { url: "https://tailwindcss.com/docs/theme" },
          result: "Use @theme to define custom design tokens in Tailwind CSS v4.",
        },
        {
          type: "tool",
          name: "subagent",
          status: "completed",
          args: { task: "复核 src/messages/ 下的导出类型与引用关系" },
          result: "检查完成，所有模块引用均正常。",
        },
        {
          type: "tool",
          name: "mcp:github/get_issue",
          status: "completed",
          defaultOpen: true,
          args: { repo: "ms-toolbox/harness", issue_number: 42, include_comments: false },
          result: '{ "title": "支持工具卡片按工具类型定制样式", "state": "open" }',
        },
      ],
    },
  ],
};

const interruptBlockGroup: MessageGroup = {
  title: "中断提示 · src/messages/interrupt-block.ts",
  messages: [
    {
      role: "assistant",
      complete: false,
      blocks: [
        { type: "interrupt", reason: "stopped" },
        {
          type: "interrupt",
          reason: "max_steps",
          detail: "本轮已完成最大步数限制，点击「继续执行」可接着运行。",
        },
        {
          type: "interrupt",
          reason: "error",
          detail: "上游模型响应超时（504 Gateway Timeout），可以点击重试。",
        },
      ],
    },
  ],
};

const textBlockGroup: MessageGroup = {
  title: "助手正文 · src/messages/text-block.ts",
  messages: [
    {
      role: "assistant",
      complete: false,
      blocks: [
        {
          type: "text",
          streaming: true,
          content: "正在流式输出一段回复，用来观察末尾的闪烁光标以及行内代码 `npm run dev` 的排版",
        },
      ],
    },
    {
      role: "assistant",
      complete: true,
      blocks: [
        {
          type: "text",
          content: `这是一条完整的助手回复（底部应显示复制按钮），包含代码高亮与公式：

\`\`\`ts
export function formatToolName(name: string): string {
  return name.startsWith("mcp:") ? name.slice(4) : name;
}
\`\`\`

行内公式 $E = mc^2$ 与块级公式：

$$
\\sum_{i=1}^{n} i = \\frac{n(n+1)}{2}
$$`,
        },
      ],
    },
  ],
};

const ALL_COMPONENT_GROUPS: MessageGroup[] = [
  userBubbleGroup,
  thoughtBlockGroup,
  toolBlockGroup,
  interruptBlockGroup,
  textBlockGroup,
];

export interface WorkbenchScene {
  id: string;
  title: string;
  groups: MessageGroup[];
}

export const workbenchScenes: WorkbenchScene[] = [
  { id: "blocks", title: "全部组件总览", groups: ALL_COMPONENT_GROUPS },
  { id: "user-bubble", title: "用户气泡", groups: [userBubbleGroup] },
  { id: "thought-block", title: "思考过程", groups: [thoughtBlockGroup] },
  { id: "tool-block", title: "工具卡片", groups: [toolBlockGroup] },
  { id: "interrupt-block", title: "中断提示", groups: [interruptBlockGroup] },
  { id: "text-block", title: "助手正文", groups: [textBlockGroup] },
];
