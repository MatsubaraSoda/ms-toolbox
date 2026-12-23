import type { Session } from "./sessions";
import type { Tool } from "./session-settings";

// 暂时模拟后端返回的对话列表：观察不同长度的标题和列表滚动效果。
export const mockSessions: Session[] = [
  { id: "1", title: "阿巴阿巴阿巴" },
  { id: "2", title: "超级长长长长长长长长长长长长长长长长的标题" },
  { id: "3", title: "TypeScript 原生 DOM 操作" },
  { id: "4", title: "Tailwind CSS v4 布局练习" },
  { id: "5", title: "Harness 前端架构重构" },
  { id: "6", title: "如何实现流式 Markdown 渲染？" },
  { id: "7", title: "新对话" },
  { id: "8", title: "新对话" },
  { id: "9", title: "A" },
  { id: "10", title: "examples/demo-app/src/components/ConversationList.ts" },
  { id: "11", title: "📝 明天的开发计划" },
  { id: "12", title: "VeryLongSessionTitleWithoutAnySpacesForTestingTruncation" },
];

for (let i = mockSessions.length + 1; i <= 50; i++) {
  mockSessions.push({ id: String(i), title: `模拟对话 ${i}` });
}

// 暂时模拟后端返回的内置工具列表：read write edit pwsh bash web_search web_fetch subagent
export const mockTools: Tool[] = [
  { id: "read" },
  { id: "write" },
  { id: "edit" },
  { id: "pwsh" },
  { id: "bash" },
  { id: "web_search" },
  { id: "web_fetch" },
  { id: "subagent" },
];
