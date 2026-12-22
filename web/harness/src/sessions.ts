import { createElement, Plus, Settings2 } from "lucide";

interface Session {
  id: string;
  title: string;
}

export function createSessions() {
  // Mock 数据：观察不同长度的标题和列表滚动效果。
  const sessions: Session[] = [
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

  for (let i = sessions.length + 1; i <= 50; i++) {
    sessions.push({ id: String(i), title: `模拟对话 ${i}` });
  }

  let activeSessionId: string | null = sessions[0]?.id ?? null;

  // 新建对话
  const newSessionButton = document.createElement("button");
  newSessionButton.type = "button";
  newSessionButton.className = "flex h-9 items-center px-2.5 gap-2 rounded-lg border border-foreground/10 bg-background text-sm hover:border-foreground/25 transition-colors";

  const newSessionIcon = createElement(Plus);
  newSessionIcon.classList.add("size-4");
  newSessionButton.append(newSessionIcon, "新建对话");

  // 对话列表
  const sessionList = document.createElement("ul");
  sessionList.className = "flex flex-col gap-1";

  for (const session of sessions) {
    const sessionItem = document.createElement("li");
    sessionItem.className = "flex h-8 shrink-0 items-center rounded-lg text-muted-foreground hover:text-foreground hover:bg-foreground/5";

    const sessionButton = document.createElement("button");
    sessionButton.type = "button";
    sessionButton.className = "flex h-full min-w-0 flex-1 items-center px-2.5 text-sm";

    const sessionItemTitle = document.createElement("span");
    sessionItemTitle.className = "truncate";
    sessionItemTitle.textContent = session.title;

    sessionButton.append(sessionItemTitle);
    sessionItem.append(sessionButton);
    sessionList.append(sessionItem);
  }

  // 当前对话标题
  const activeSession = sessions.find((session) => session.id === activeSessionId);
  const sessionTitle = document.createElement("span");
  sessionTitle.className = "flex-1 truncate";
  sessionTitle.textContent = activeSession?.title ?? "未选择对话";

  // 当前对话设置
  const sessionSettingsButton = document.createElement("button");
  sessionSettingsButton.type = "button";
  sessionSettingsButton.className = "flex shrink-0 items-center justify-center text-muted-foreground hover:text-foreground";
  sessionSettingsButton.title = "当前对话设置";

  const sessionSettingsIcon = createElement(Settings2);
  sessionSettingsIcon.classList.add("size-4");
  sessionSettingsButton.append(sessionSettingsIcon);

  return { newSessionButton, sessionList, sessionTitle, sessionSettingsButton };
}
