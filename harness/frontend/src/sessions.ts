import { el } from "./dom";
import { shortSessionId } from "./messages/session-title";
import { icon, iconButton } from "./ui";
import { Plus, Settings2, MessageSquare, Ellipsis, Copy, Pencil, Trash2, type IconNode } from "lucide";
import type { SessionSummary } from "./protocol";

export type SessionView = "messages" | "settings";

export interface SessionsCallbacks {
  onNewSession: () => void;
  onSelectSession: (id: string) => void;
  onShowMessages: () => void;
  onShowSettings: () => void;
  onCopy: (id: string) => void;
  onRename: (id: string, title: string) => void;
  onDelete: (id: string) => void;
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

  // 更多操作菜单：单例挂在 body 上，列表重绘不会关闭它，也不被侧栏滚动区裁剪
  let menuTarget: SessionSummary | null = null;
  let runningIds: string[] = [];

  const menu = el(
    "div",
    "fixed m-0 w-36 flex-col gap-0.5 rounded-xl border border-foreground/10 bg-background p-1 text-foreground shadow-lg open:flex"
  );
  menu.popover = "auto";

  function menuItem(source: IconNode, label: string, run: (target: SessionSummary) => void) {
    const button = el(
      "button",
      "flex h-8 items-center gap-2 rounded-lg px-2 text-sm cursor-pointer hover:bg-foreground/5 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent",
      icon(source),
      label
    );
    button.type = "button";
    button.addEventListener("click", () => {
      const target = menuTarget;
      menu.hidePopover();
      if (target) run(target);
    });
    return button;
  }

  const copyItem = menuItem(Copy, "复制", ({ id }) => callbacks.onCopy(id));
  const renameItem = menuItem(Pencil, "重命名", ({ id, title }) => {
    const next = prompt("重命名对话", title)?.trim();
    if (next && next !== title) callbacks.onRename(id, next);
  });
  const deleteItem = menuItem(Trash2, "删除", ({ id, title }) => {
    if (confirm(`确定删除对话「${title}」吗？`)) callbacks.onDelete(id);
  });
  const menuHint = el("p", "px-2 py-1 text-xs text-muted-foreground", "运行中不可复制、改名或删除");
  menu.append(
    copyItem,
    renameItem,
    deleteItem,
    menuHint
  );
  document.body.append(menu);

  function syncMenu() {
    const running = !!menuTarget && runningIds.includes(menuTarget.id);
    copyItem.disabled = renameItem.disabled = deleteItem.disabled = running;
    menuHint.hidden = !running;
  }

  function openMenu(target: SessionSummary, anchor: HTMLElement) {
    menuTarget = target;
    syncMenu();
    const rect = anchor.getBoundingClientRect();
    menu.showPopover();
    const below = rect.bottom + 4;
    menu.style.inset = "auto";
    menu.style.left = `${Math.max(8, rect.right - menu.offsetWidth)}px`;
    menu.style.top = `${below + menu.offsetHeight > innerHeight ? rect.top - menu.offsetHeight - 4 : below}px`;
  }

  function runningDot() {
    const dot = el(
      "span",
      "relative mr-1 flex size-2 shrink-0",
      el("span", "absolute inline-flex size-full animate-ping rounded-full bg-emerald-500 opacity-60 motion-reduce:hidden"),
      el("span", "relative inline-flex size-2 rounded-full bg-emerald-500")
    );
    dot.setAttribute("role", "img");
    dot.setAttribute("aria-label", "运行中");
    dot.title = "运行中";
    return dot;
  }

  function render(sessions: SessionSummary[], activeId: string | null, running: string[]) {
    runningIds = running;
    if (menuTarget && !sessions.some((item) => item.id === menuTarget?.id)) menu.hidePopover();
    syncMenu();

    const listItems = sessions.map((item) => {
      const li = el(
        "li",
        "group flex h-8 shrink-0 items-center rounded-lg text-muted-foreground hover:text-foreground hover:bg-foreground/5 data-active:text-foreground data-active:bg-foreground/10 transition-colors"
      );
      li.toggleAttribute("data-active", item.id === activeId);

      const button = el(
        "button",
        "flex h-full min-w-0 flex-1 items-center px-2.5 text-sm cursor-pointer",
        el("span", "truncate", item.title)
      );
      button.type = "button";
      button.addEventListener("click", () => callbacks.onSelectSession(item.id));

      const more = iconButton(Ellipsis, "更多操作");
      more.classList.replace("size-8", "size-7");
      more.classList.add("opacity-0", "group-hover:opacity-100", "focus-visible:opacity-100", "pointer-coarse:opacity-100");
      more.addEventListener("click", () => openMenu(item, more));

      li.append(button);
      if (running.includes(item.id)) li.append(runningDot());
      li.append(more);
      return li;
    });

    sessionList.replaceChildren(
      el(
        "section",
        "mb-6",
        el("h2", "px-2.5 mb-2 text-xs font-medium text-muted-foreground", "对话"),
        el("ul", "flex flex-col gap-1", ...listItems)
      )
    );
    const active = sessions.find((item) => item.id === activeId);
    // 列表尚未合入当前会话（首帧、刚派生的子会话）时显示短 ID
    sessionTitle.textContent = active?.title ?? (activeId ? shortSessionId(activeId) : "新建对话");
    sessionMessagesButton.hidden = activeId === null;
    sessionSettingsButton.hidden = activeId === null;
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
