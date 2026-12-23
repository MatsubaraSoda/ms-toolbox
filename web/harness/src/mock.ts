import type { Session } from "./sessions";
import type { AgentPreset, SessionMeta, Tool } from "./session-settings";

export interface MockSession extends Session {
  meta: SessionMeta;
  messagesText: string;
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

// 暂时模拟后端读取的智能体预设（保留 默认 / 开发 / 学习 / 模型 四类，支持局部覆盖）
export const mockAgents: AgentPreset[] = [
  {
    name: "【默认】",
    workspace_dir: "/workspace/demo-project",
    tools: [],
    model: "example/model-default",
    provider: "example-provider/default",
  },
  {
    name: "【开发】开发者老师",
    workspace_dir: "/workspace/demo-project",
    tools: ["read", "write", "edit", "pwsh"],
    model: "example/model-default",
    provider: "example-provider/default",
    system_prompt: "# 开发者老师\n\n协助梳理思路、编写与重构个人项目代码。",
  },
  {
    name: "【学习】有机化学",
    workspace_dir: "/workspace/organic-chemistry",
    tools: ["read", "write", "edit", "bash"],
    model: "example/model-study",
    provider: "example-provider/default",
    system_prompt: "# 有机化学学习助手\n\n辅助梳理有机化学知识点并点评课后习题。",
  },
  {
    name: "【模型】example-alt",
    model: "example/model-alt",
    provider: "alt-provider",
  },
];

function createDefaultMeta(overrides: Partial<SessionMeta> = {}): SessionMeta {
  const effort = overrides.effort ?? "";
  return {
    effort,
    baseline_effort: overrides.baseline_effort ?? effort,
    workspace_dir: "/workspace/demo-project",
    model: "example/model-default",
    provider: "example-provider/default",
    tools: [],
    system_prompt: "",
    ...overrides,
  };
}

// 暂时模拟后端返回的对话列表与配置：覆盖不同长度标题、滚动效果，以及有无 baseline_effort 两种锁定场景。
export const mockSessions: MockSession[] = [
  {
    id: "1",
    title: "开发者老师 · 前端架构练习（可切换 effort）",
    meta: createDefaultMeta({
      effort: "high",
      baseline_effort: "high",
      tools: ["read", "write", "edit", "pwsh"],
      system_prompt: mockAgents[1].system_prompt ?? "",
    }),
    messagesText: "Hello Messages!\n【会话 1】创建时 effort=high，编辑时可切换其他档位，但不能改回 default。",
  },
  {
    id: "2",
    title: "超级长长长长长长长长长长长长长长长长的标题（effort 锁定）",
    meta: createDefaultMeta({
      effort: "",
      baseline_effort: "",
      workspace_dir: "/workspace/organic-chemistry",
      model: "example/model-study",
      tools: ["read", "write", "edit", "bash"],
      system_prompt: mockAgents[2].system_prompt ?? "",
    }),
    messagesText: "Hello Messages!\n【会话 2】创建时 effort=default，进入编辑态后 effort 仍保持锁定。",
  },
  {
    id: "3",
    title: "TypeScript 原生 DOM 操作",
    meta: createDefaultMeta({ effort: "medium", baseline_effort: "medium", tools: ["read", "edit"] }),
    messagesText: "Hello Messages!\nTypeScript 原生 DOM 操作",
  },
  {
    id: "4",
    title: "Tailwind CSS v4 布局练习",
    meta: createDefaultMeta({ tools: ["read", "write", "edit"] }),
    messagesText: "Hello Messages!\nTailwind CSS v4 布局练习",
  },
  {
    id: "5",
    title: "Harness 前端架构重构",
    meta: createDefaultMeta({
      effort: "xhigh",
      baseline_effort: "xhigh",
      model: "example/model-alt",
      provider: "alt-provider",
      tools: ["read", "write", "edit", "pwsh", "subagent"],
    }),
    messagesText: "Hello Messages!\nHarness 前端架构重构",
  },
  {
    id: "6",
    title: "如何实现流式 Markdown 渲染？",
    meta: createDefaultMeta({ tools: ["web_search", "web_fetch"] }),
    messagesText: "Hello Messages!\n如何实现流式 Markdown 渲染？",
  },
  {
    id: "7",
    title: "新对话",
    meta: createDefaultMeta(),
    messagesText: "Hello Messages!",
  },
  {
    id: "8",
    title: "新对话",
    meta: createDefaultMeta(),
    messagesText: "Hello Messages!",
  },
  {
    id: "9",
    title: "A",
    meta: createDefaultMeta(),
    messagesText: "Hello Messages!",
  },
  {
    id: "10",
    title: "examples/demo-app/src/components/ConversationList.ts",
    meta: createDefaultMeta({ tools: ["read"] }),
    messagesText: "Hello Messages!",
  },
  {
    id: "11",
    title: "📝 明天的开发计划",
    meta: createDefaultMeta({ effort: "low", baseline_effort: "low" }),
    messagesText: "Hello Messages!",
  },
  {
    id: "12",
    title: "VeryLongSessionTitleWithoutAnySpacesForTestingTruncation",
    meta: createDefaultMeta(),
    messagesText: "Hello Messages!",
  },
];

for (let i = mockSessions.length + 1; i <= 50; i++) {
  mockSessions.push({
    id: String(i),
    title: `模拟对话 ${i}`,
    meta: createDefaultMeta(),
    messagesText: `Hello Messages!\n模拟对话 ${i}`,
  });
}
