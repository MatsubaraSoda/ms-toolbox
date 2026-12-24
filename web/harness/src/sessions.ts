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
  onSelectScene: (id: string) => void;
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
  const sessionList = el("div");

  // 当前对话标题
  const sessionTitle = el("span", "flex-1 min-w-0 text-sm truncate");

  // 当前对话内容 / 设置切换按钮
  const sessionMessagesButton = iconButton(MessageSquare, "当前对话内容");
  sessionMessagesButton.addEventListener("click", () => callbacks.onShowMessages());

  const sessionSettingsButton = iconButton(Settings2, "当前对话设置");
  sessionSettingsButton.addEventListener("click", () => callbacks.onShowSettings());

  function group(
    title: string,
    items: Session[],
    active: Session | undefined,
    select: (id: string) => void
  ) {
    const listItems: HTMLLIElement[] = [];

    for (const item of items) {
      const li = el(
        "li",
        "flex h-8 shrink-0 items-center rounded-lg text-muted-foreground hover:text-foreground hover:bg-foreground/5 data-active:text-foreground data-active:bg-foreground/10 transition-colors"
      );
      li.toggleAttribute("data-active", item === active);

      const button = el(
        "button",
        "flex h-full min-w-0 flex-1 items-center px-2.5 text-sm cursor-pointer",
        el("span", "truncate", item.title)
      );
      button.type = "button";
      button.addEventListener("click", () => select(item.id));

      li.append(button);
      listItems.push(li);
    }

    return el(
      "section",
      "mb-6",
      el("h2", "px-2.5 mb-2 text-xs font-medium text-muted-foreground", title),
      el("ul", "flex flex-col gap-1", ...listItems)
    );
  }

  function render(
    sessions: Session[],
    workbench: Session[],
    playgrounds: Session[],
    active?: Session
  ) {
    sessionList.replaceChildren(
      group("样式锻造台", workbench, active, callbacks.onSelectScene),
      group("场景与排版", playgrounds, active, callbacks.onSelectScene),
      group("对话", sessions, active, callbacks.onSelectSession)
    );
    sessionTitle.textContent = active?.title ?? "新建对话";
    const showTabs = !!active && sessions.includes(active);
    sessionMessagesButton.hidden = !showTabs;
    sessionSettingsButton.hidden = !showTabs;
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
