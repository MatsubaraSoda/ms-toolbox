import "./index.css";
import { Settings } from "lucide";
import { el } from "./dom";
import { icon } from "./ui";
import { createShell } from "./shell";
import { createSessions, type SessionView } from "./sessions";
import { createComposer } from "./composer";
import { createSessionMessages } from "./messages/message-list";
import { createSessionSettings } from "./session-settings";
import { createStore, type State } from "./store";
import { createSocket } from "./ws";
import type { ServerMessage } from "./protocol";

document.body.className = "bg-background text-foreground";

const store = createStore();
const shell = createShell();

let currentView: SessionView = "settings";
/** 已发出新建会话请求，等待 session_loaded 回执后跳转 */
let creating = false;

const sessions = createSessions({
  onNewSession: () => navigate(null),
  onSelectSession: (id) => navigate(id),
  onShowMessages: () => showView("messages"),
  onShowSettings: () => showView("settings"),
});

const composer = createComposer({ onSend: handleSend });

const sessionMessages = createSessionMessages(() => {
  const { activeId } = store.getState();
  if (activeId) socket.send({ type: "continue_chat", session_id: activeId });
});

const sessionSettings = createSessionSettings({
  onSaveConfig: (config) => {
    const { activeId } = store.getState();
    if (activeId) socket.send({ type: "update_config", session_id: activeId, config });
  },
});

// 应用设置（暂未实现）
const appSettingsButton = el(
  "button",
  "flex h-9 items-center px-2.5 gap-2 rounded-lg text-sm text-muted-foreground cursor-pointer hover:text-foreground hover:bg-foreground/5 transition-colors",
  icon(Settings),
  "应用设置"
);
appSettingsButton.type = "button";

const notice = el("div", "w-full max-w-180 pb-2 text-xs text-red-700 wrap-anywhere");

// 组装页面
shell.sidebarActions.append(sessions.newSessionButton);
shell.sidebarContent.append(sessions.sessionList);
shell.sidebarFooter.append(appSettingsButton);
shell.mainHeader.append(
  sessions.sessionTitle,
  sessions.sessionMessagesButton,
  sessions.sessionSettingsButton
);
shell.mainFooter.append(notice, composer.root);

function showView(view: SessionView): void {
  // 新建对话草稿态只展示设置页
  const nextView: SessionView = store.getState().activeId === null ? "settings" : view;

  // 离开设置页时，未保存的编辑自动取消并还原
  if (currentView === "settings" && nextView !== "settings") sessionSettings.cancelEditing();

  currentView = nextView;
  shell.mainContent.replaceChildren(
    currentView === "messages" ? sessionMessages.root : sessionSettings.root
  );
  sessions.setActiveView(currentView);
}

// ---- State → 视图（按引用比较，只刷新变化的部分） ----

let rendered: State | null = null;
let scrollPending = false;

function render(state: State): void {
  const prev = rendered;
  rendered = state;

  const switched = !prev || prev.activeId !== state.activeId;
  const session = state.activeId ? state.loaded[state.activeId] : undefined;
  const before = prev?.activeId ? prev.loaded[prev.activeId] : undefined;
  const optionsChanged = !prev || prev.tools !== state.tools || prev.agents !== state.agents;

  if (switched || prev.sessions !== state.sessions) {
    sessions.render(state.sessions, state.activeId);
  }
  if (optionsChanged) sessionSettings.setOptions(state.tools, state.agents);

  if (switched) {
    shell.closeNarrowSidebar();
    sessionSettings.cancelEditing();
    sessionMessages.reset();
    scrollPending = true;
  }
  if (switched || optionsChanged || before?.meta !== session?.meta) {
    if (session) sessionSettings.setupSaved(session.meta);
    else if (state.activeId === null) sessionSettings.setupNew();
  }
  if (switched) {
    showView("messages");
    shell.mainContent.scrollTop = 0;
  }

  if (session && (switched || before?.messages !== session.messages)) {
    const view = shell.mainContent;
    const atBottom = view.scrollHeight - view.scrollTop - view.clientHeight < 48;
    sessionMessages.render(session.messages);
    if (currentView === "messages" && (scrollPending || atBottom)) {
      view.scrollTop = view.scrollHeight;
      scrollPending = false;
    }
  }

  notice.textContent = state.connected ? (state.error ?? "") : "连接已断开，正在重连…";
}

// ---- 路由：#draft 与 #session/<id> ----

function readHash(): string | null {
  const match = location.hash.match(/^#session\/(.+)$/);
  return match ? decodeURIComponent(match[1]) : null;
}

function loadActive(): void {
  const { activeId } = store.getState();
  if (activeId) socket.send({ type: "load_session", session_id: activeId });
}

function select(id: string | null): void {
  if (id === store.getState().activeId) return;
  creating = false;
  store.dispatch({ type: "select", id });
  // 未连接时由随后的 init_state 触发加载
  if (store.getState().connected) loadActive();
}

function navigate(id: string | null): void {
  const hash = id === null ? "#draft" : `#session/${encodeURIComponent(id)}`;
  if (location.hash !== hash) history.pushState(null, "", hash);
  select(id);
  shell.closeNarrowSidebar();
}

// ---- 动作与回执 ----

function handleSend(content: string): void {
  const { activeId } = store.getState();
  creating = activeId === null;
  socket.send({
    type: "submit_chat",
    session_id: activeId,
    content,
    client_id: crypto.randomUUID(),
    ...(creating && { config: sessionSettings.readConfig() }),
  });
}

function handleMessage(message: ServerMessage): void {
  store.dispatch(message);

  switch (message.type) {
    case "init_state":
      loadActive();
      break;
    case "session_loaded":
      // 新建回执：会话尚无任何消息
      if (creating && message.messages.length === 0) navigate(message.session_id);
      break;
    case "config_updated": {
      // 即使 meta 未变化也要退出编辑态
      const { activeId } = store.getState();
      if (activeId === message.session_id) sessionSettings.setupSaved(message.meta);
      break;
    }
    case "session_deleted":
      if (readHash() === message.session_id) history.replaceState(null, "", "#draft");
      break;
    case "workspace_error":
      creating = false;
      break;
    case "error": {
      const { activeId, loaded } = store.getState();
      if (message.request_type === "load_session" && activeId && !loaded[activeId]) {
        navigate(null);
      }
      break;
    }
  }
}

const socket = createSocket({
  onMessage: handleMessage,
  onStatus: (connected) => store.dispatch({ type: "connection", connected }),
});

window.addEventListener("hashchange", () => select(readHash()));
window.addEventListener("popstate", () => select(readHash()));

store.subscribe(render);
render(store.getState());
select(readHash());
