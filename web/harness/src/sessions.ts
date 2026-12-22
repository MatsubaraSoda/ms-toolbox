import { createElement, Plus, Settings2 } from "lucide";

export interface Session {
  id: string;
  title: string;
}

export function createSessions(sessions: Session[]) {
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

  const sessionItems = new Map<string, HTMLLIElement>();

  for (const session of sessions) {
    const sessionItem = document.createElement("li");
    sessionItem.className = "flex h-8 shrink-0 items-center rounded-lg text-muted-foreground hover:text-foreground hover:bg-foreground/5 data-active:text-foreground data-active:bg-foreground/10";
    sessionItems.set(session.id, sessionItem);

    const sessionButton = document.createElement("button");
    sessionButton.type = "button";
    sessionButton.className = "flex h-full min-w-0 flex-1 items-center px-2.5 text-sm";
    sessionButton.addEventListener("click", () => selectSession(session.id));

    const sessionItemTitle = document.createElement("span");
    sessionItemTitle.className = "truncate";
    sessionItemTitle.textContent = session.title;

    sessionButton.append(sessionItemTitle);
    sessionItem.append(sessionButton);
    sessionList.append(sessionItem);
  }

  // 当前对话标题
  const sessionTitle = document.createElement("span");
  sessionTitle.className = "flex-1 text-sm truncate";

  // 当前对话设置
  const sessionSettingsButton = document.createElement("button");
  sessionSettingsButton.type = "button";
  sessionSettingsButton.className = "flex shrink-0 items-center justify-center text-muted-foreground hover:text-foreground";
  sessionSettingsButton.title = "当前对话设置";

  const sessionSettingsIcon = createElement(Settings2);
  sessionSettingsIcon.classList.add("size-4");
  sessionSettingsButton.append(sessionSettingsIcon);

  // 切换当前对话：activeSessionId 只在这里修改，保证标题和列表高亮同步更新。
  function selectSession(id: string | null) {
    activeSessionId = id;

    const activeSession = sessions.find((session) => session.id === activeSessionId);
    sessionTitle.textContent = activeSession?.title ?? "未选择对话";

    for (const [itemId, item] of sessionItems) {
      item.toggleAttribute("data-active", itemId === activeSessionId);
    }
  }

  selectSession(activeSessionId);

  return { newSessionButton, sessionList, sessionTitle, sessionSettingsButton };
}
