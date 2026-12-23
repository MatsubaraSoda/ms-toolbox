import { el } from "./dom";
import { icon, iconButton } from "./ui";
import { Plus, Settings2, MessageSquare } from "lucide";

export interface Session {
  id: string;
  title: string;
}

export type SessionView = "messages" | "settings";

export interface SessionsCallbacks {
  onNewSession: () => void;
  onSelectSession: (id: string) => void;
  onShowMessages: () => void;
  onShowSettings: () => void;
}

export function createSessions(callbacks: SessionsCallbacks) {
  // 新建对话
  const newSessionButton = el(
    "button",
    "flex h-9 items-center px-2.5 gap-2 rounded-lg border border-foreground/10 bg-background text-sm cursor-pointer hover:border-foreground/25 transition-colors",
    icon(Plus),
    "新建对话"
  );
  newSessionButton.type = "button";
  newSessionButton.addEventListener("click", () => callbacks.onNewSession());

  // 对话列表
  const sessionList = el("ul", "flex flex-col gap-1");

  // 当前对话标题
  const sessionTitle = el("span", "flex-1 min-w-0 text-sm truncate");

  // 当前对话内容 / 设置切换按钮
  const sessionMessagesButton = iconButton(MessageSquare, "当前对话内容");
  sessionMessagesButton.addEventListener("click", () => callbacks.onShowMessages());

  const sessionSettingsButton = iconButton(Settings2, "当前对话设置");
  sessionSettingsButton.addEventListener("click", () => callbacks.onShowSettings());

  function render(sessions: Session[], activeSessionId: string | null) {
    const items: HTMLLIElement[] = [];

    for (const session of sessions) {
      const sessionItem = el(
        "li",
        "flex h-8 shrink-0 items-center rounded-lg text-muted-foreground hover:text-foreground hover:bg-foreground/5 data-active:text-foreground data-active:bg-foreground/10 transition-colors"
      );
      sessionItem.toggleAttribute("data-active", session.id === activeSessionId);

      const sessionButton = el(
        "button",
        "flex h-full min-w-0 flex-1 items-center px-2.5 text-sm cursor-pointer",
        el("span", "truncate", session.title)
      );
      sessionButton.type = "button";
      sessionButton.addEventListener("click", () => callbacks.onSelectSession(session.id));

      sessionItem.append(sessionButton);
      items.push(sessionItem);
    }

    sessionList.replaceChildren(...items);

    const activeSession = sessions.find((session) => session.id === activeSessionId);
    sessionTitle.textContent = activeSession?.title ?? "新建对话";

    // 新建对话草稿态尚未产生消息，只展示设置页，因此隐藏顶栏视图切换按钮。
    const isDraft = activeSessionId === null;
    sessionMessagesButton.hidden = isDraft;
    sessionSettingsButton.hidden = isDraft;
  }

  function setActiveView(view: SessionView) {
    sessionMessagesButton.toggleAttribute("data-active", view === "messages");
    sessionSettingsButton.toggleAttribute("data-active", view === "settings");
  }

  return {
    newSessionButton,
    sessionList,
    sessionTitle,
    sessionMessagesButton,
    sessionSettingsButton,
    render,
    setActiveView,
  };
}
