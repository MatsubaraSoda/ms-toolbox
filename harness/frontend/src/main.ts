import "./index.css";
import { FolderOpen } from "lucide";
import { el } from "./dom";
import { icon } from "./ui";
import { createShell } from "./shell";
import { createSessions, type SessionView } from "./sessions";
import { createComposer } from "./composer";
import { contextUsage } from "./usage";
import { createSessionMessages } from "./messages/message-list";
import { createSessionSettings } from "./session-settings";
import { createStore, findCopiedSession, isCreationReceipt, type State } from "./store";
import { initialConfig } from "./agent-preset";
import { draftKey, EMPTY_DRAFT } from "./drafts";
import { createQueueTray, type QueueEntry } from "./queue-tray";
import { createToaster } from "./toast";
import { createAutoScroll } from "./auto-scroll";
import { createSocket } from "./ws";
import { typesetDeferredMath } from "./markdown";
import type { ClientMessage, ServerMessage, SessionMeta, StoredAsset, UploadFile } from "./protocol";

document.body.className = "bg-background text-foreground";

const store = createStore();
const shell = createShell();

let currentView: SessionView = "settings";
const sessions = createSessions({
  onNewSession: () => navigate(null),
  onSelectSession: (id) => navigate(id),
  onShowMessages: () => showView("messages"),
  onShowSettings: () => showView("settings"),
  onCopy: (session_id) => {
    if (store.getState().copying) return;
    if (sendOnline({ type: "copy_session", session_id })) {
      store.dispatch({ type: "copy", sessionId: session_id });
    }
  },
  onRename: (session_id, title) => void sendOnline({ type: "rename_session", session_id, title }),
  onDelete: (session_id) => void sendOnline({ type: "delete_session", session_id }),
});

const toast = createToaster();
const activeKey = () => draftKey(store.getState().activeId);

const composer = createComposer({
  onInput: (text) => store.dispatch({ type: "draft_text", key: activeKey(), text }),
  onAttach: () => {
    const key = activeKey();
    return (files) => store.dispatch({ type: "draft_add", key, files });
  },
  onRemoveFile: (index) => store.dispatch({ type: "draft_remove_file", key: activeKey(), index }),
  onSend: () => void handleSend(),
  onRejectFile: (message) => toast(message),
  onStop: () => actOnActive((session_id) => ({ type: "stop_chat", session_id })),
});

const queueTray = createQueueTray((item_id) =>
  actOnActive((session_id) => ({ type: "withdraw_queued", session_id, item_id }))
);

const sessionMessages = createSessionMessages({
  onResume: () => actOnActive((session_id) => ({ type: "continue_chat", session_id })),
  onRewind: (ui_index) =>
    actOnActive((session_id) => ({ type: "rewind_session", session_id, ui_index })),
  onOpenSession: (id) => navigate(id),
});

const autoScroll = createAutoScroll(shell.mainContent, sessionMessages.root);

const sessionSettings = createSessionSettings({
  onSaveConfig: (config, title) => {
    const { activeId } = store.getState();
    if (activeId && sendOnline({ type: "update_config", session_id: activeId, config, title })) {
      store.dispatch({ type: "save_config", sessionId: activeId });
    }
  },
  onDraftChange: (config) => {
    if (store.getState().activeId === null) store.dispatch({ type: "new_config", config });
  },
  onDraftTitleChange: (title) => store.dispatch({ type: "new_title", title }),
  onClearWorkspaceError: () => store.dispatch({ type: "clear_workspace_error" }),
});

// 应用目录：由后端在资源管理器中打开 Harness 数据根目录
const appDirButton = el(
  "button",
  "flex h-9 items-center px-2.5 gap-2 rounded-lg text-sm text-muted-foreground cursor-pointer hover:text-foreground hover:bg-foreground/5 transition-colors",
  icon(FolderOpen),
  "应用目录"
);
appDirButton.type = "button";
appDirButton.title = "在资源管理器中打开应用数据目录";
appDirButton.addEventListener("click", () => void sendOnline({ type: "open_app_dir" }));

const notice = el("div", "w-full max-w-180 pb-2 text-xs text-red-700 empty:hidden");

// 组装页面
shell.sidebarActions.append(sessions.newSessionButton);
shell.sidebarContent.append(sessions.sessionList);
shell.sidebarFooter.append(appDirButton);
shell.mainHeader.append(
  sessions.sessionTitle,
  sessions.sessionMessagesButton,
  sessions.sessionSettingsButton
);
shell.mainFooter.append(notice, queueTray.root, composer.root);

function showView(view: SessionView): void {
  // 新建对话草稿态只展示设置页
  const nextView: SessionView = store.getState().activeId === null ? "settings" : view;

  const returning = currentView === "settings" && nextView === "messages";

  // 离开设置页时，未保存的编辑自动取消并还原
  if (currentView === "settings" && nextView !== "settings") sessionSettings.cancelEditing();

  currentView = nextView;
  shell.mainContent.replaceChildren(
    currentView === "messages" ? sessionMessages.root : sessionSettings.root
  );
  sessions.setActiveView(currentView);
  // 消息区未挂载期间到达的内容，挂载后补排公式
  if (currentView === "messages") typesetDeferredMath();
  if (returning) autoScroll.pin();
}

// ---- State → 视图（按引用比较，只刷新变化的部分） ----

let rendered: State | null = null;

function render(state: State): void {
  const prev = rendered;
  rendered = state;

  const switched = !prev || prev.activeId !== state.activeId;
  const session = state.activeId ? state.loaded[state.activeId] : undefined;
  const before = prev?.activeId ? prev.loaded[prev.activeId] : undefined;
  if (switched || prev.sessions !== state.sessions || prev.running !== state.running) {
    sessions.render(state.sessions, state.activeId, state.running);
  }
  if (!prev || prev.sessions !== state.sessions) sessionMessages.setSessions(state.sessions);
  if (!prev || prev.tools !== state.tools) sessionSettings.setTools(state.tools);
  if (!prev || prev.skills !== state.skills) sessionSettings.setSkills(state.skills);
  if (!prev || prev.mcpServers !== state.mcpServers) {
    sessionSettings.setMcpServers(state.mcpServers);
  }
  if (!prev || prev.agents !== state.agents) sessionSettings.setAgents(state.agents);

  if (switched) {
    shell.closeNarrowSidebar();
    sessionSettings.cancelEditing();
    sessionMessages.reset();
  }
  if (state.activeId === null) {
    if (
      switched ||
      prev.newConfig !== state.newConfig ||
      prev.newTitle !== state.newTitle ||
      prev.agents !== state.agents
    ) {
      sessionSettings.setupNew(state.newConfig ?? initialConfig(state.agents), state.newTitle);
    }
  } else if (session && (switched || before?.meta !== session.meta)) {
    if (!switched && before && onlyTitleChanged(before.meta, session.meta)) {
      sessionSettings.setTitle(session.meta.title);
    } else {
      sessionSettings.setupSaved(session.meta);
      sessionMessages.setSystemPrompt(session.meta.system_prompt);
    }
  }
  if (switched) {
    showView("messages");
    shell.mainContent.scrollTop = 0;
  }

  if (session && (switched || before?.messages !== session.messages)) {
    sessionMessages.render(session.messages);
  }
  // 切换会话或首次载入：内容上屏后贴底
  if (switched || (session && !before)) autoScroll.pin();

  const running = state.activeId !== null && state.running.includes(state.activeId);
  sessionMessages.setRunning(running);
  sessionMessages.setRetry(session?.retry ?? null);
  sessionSettings.setLocked(running || (state.activeId !== null && !session));
  const error = state.workspaceError;
  sessionSettings.setWorkspaceError(error && error.sessionId === state.activeId ? error.message : "");
  composer.render(state.drafts[draftKey(state.activeId)] ?? EMPTY_DRAFT, running);
  composer.setContext(
    session
      ? contextUsage(
          session.stored,
          session.contextLength,
          session.handoffLimit,
          session.pricingCliff,
          session.totalCost
        )
      : null
  );
  queueTray.render(queueEntries(state));
  notice.textContent = state.connected ? "" : "连接已断开，正在重连…";
}

function onlyTitleChanged(a: SessionMeta, b: SessionMeta): boolean {
  return JSON.stringify({ ...a, title: "" }) === JSON.stringify({ ...b, title: "" });
}

function queueEntries(state: State): QueueEntry[] {
  const queued = (state.activeId ? (state.loaded[state.activeId]?.queue ?? []) : [])
    .filter((item) => item.kind === "user")
    .map((item) => ({ id: item.id, content: item.content, attachments: item.assets?.length ?? 0 }));
  const sending = state.pending
    .filter((p) => p.sessionId === state.activeId)
    .map((p) => ({ id: p.clientId, content: p.content, attachments: p.files.length, sending: true }));
  return [...queued, ...sending];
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

/** 断线时拒绝操作：避免停止/回溯等请求在重连后才迟到执行 */
function actOnActive(build: (sessionId: string) => ClientMessage): void {
  const { activeId } = store.getState();
  if (activeId) sendOnline(build(activeId));
}

function sendOnline(message: ClientMessage): boolean {
  const sent = store.getState().connected && socket.send(message);
  if (!sent) toast("连接已断开，请稍后重试");
  return sent;
}

async function handleSend(): Promise<void> {
  const target = store.getState().activeId;
  const restore = target ? restoring.get(target) : undefined;
  if (restore) {
    // 附件还在读回草稿：等齐再发；读取失败或已切走则保留草稿
    if ((await restore) && store.getState().activeId === target) await handleSend();
    return;
  }

  const { activeId, connected, drafts, pending, newTitle } = store.getState();
  const draft = drafts[draftKey(activeId)] ?? EMPTY_DRAFT;
  const content = draft.text.trim();
  if (!content && !draft.files.length) return;
  if (!connected || !socket.isOpen()) return toast("连接已断开，内容已保留在输入框");
  if (activeId === null && pending.some((p) => p.sessionId === null)) {
    return toast("正在创建会话，请稍候");
  }

  const client_id = crypto.randomUUID();
  const config = activeId === null ? sessionSettings.readConfig() : undefined;
  const title = activeId === null ? newTitle.trim() : "";
  store.dispatch({ type: "submit", clientId: client_id });
  autoScroll.pin();
  socket.send({
    type: "submit_chat",
    session_id: activeId,
    content,
    client_id,
    ...(config && { config }),
    ...(title && { title }),
    ...(draft.files.length && { files: draft.files }),
  });
}

/** 会话 ID → 正在进行的附件恢复；结果为是否全部成功 */
const restoring = new Map<string, Promise<boolean>>();

/** 撤回或回溯后，把原附件重新读回草稿 */
function restoreAssets(sessionId: string, assets: StoredAsset[] = []): void {
  if (!assets.length) return;
  const task = Promise.all([restoring.get(sessionId) ?? true, loadAssets(sessionId, assets)]).then(
    ([earlier, current]) => earlier && current
  );
  restoring.set(sessionId, task);
  void task.then(() => {
    if (restoring.get(sessionId) === task) restoring.delete(sessionId);
  });
}

async function loadAssets(sessionId: string, assets: StoredAsset[]): Promise<boolean> {
  try {
    const files = await Promise.all(
      assets.map(async ({ saved_name, orig_name }): Promise<UploadFile> => {
        const response = await fetch(
          `/sessions/${encodeURIComponent(sessionId)}/assets/${encodeURIComponent(saved_name)}`
        );
        if (!response.ok) throw new Error(response.statusText);
        const blob = await response.blob();
        const data_url = await new Promise<string>((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result));
          reader.onerror = () => reject(reader.error);
          reader.readAsDataURL(blob);
        });
        return { name: orig_name, data_url };
      })
    );
    store.dispatch({ type: "draft_add", key: sessionId, files });
    return true;
  } catch {
    toast("附件恢复失败，请重新添加");
    return false;
  }
}

function handleMessage(message: ServerMessage): void {
  const before = store.getState();
  const created = isCreationReceipt(before, message);
  const copied = findCopiedSession(before, message);
  store.dispatch(message);

  switch (message.type) {
    case "init_state":
      loadActive();
      // 断线前发出的请求需要快照对账
      for (const id of new Set(before.pending.filter((p) => p.orphaned).map((p) => p.sessionId))) {
        if (id && id !== before.activeId) socket.send({ type: "load_session", session_id: id });
      }
      break;
    case "session_loaded":
      if (created && before.activeId === null) navigate(message.session_id);
      break;
    case "queue_withdrawn":
      if (!message.ok) toast("消息已被处理，无法撤回");
      else restoreAssets(message.session_id, message.item?.assets);
      break;
    case "session_rewound":
      // 只有发起方收到 assets；不能从本地缓存推断，否则旁观标签页会被塞入图片
      restoreAssets(message.session_id, message.assets);
      break;
    case "config_updated": {
      // 即使 meta 未变化也要退出编辑态
      const { activeId } = store.getState();
      if (activeId === message.session_id) sessionSettings.setupSaved(message.meta);
      break;
    }
    case "session_copied":
      if (copied) navigate(copied);
      break;
    case "session_deleted":
      if (readHash() === message.session_id) history.replaceState(null, "", "#draft");
      break;
    case "workspace_error":
      toast(message.message);
      break;
    case "error": {
      toast(message.message);
      const { activeId, loaded } = store.getState();
      // 快速切换时，上一个会话的失败回执不能把当前会话踢回 #draft
      const current = !message.session_id || message.session_id === activeId;
      if (message.request_type === "load_session" && current && activeId && !loaded[activeId]) {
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

// 全局防误跳守卫：仅阻止拖到 composer 外空白处松手时浏览器默认打开文件离开当前页（空白处不高亮、不接附件）
const isFileDrag = (event: DragEvent): boolean =>
  Boolean(event.dataTransfer?.types && [...event.dataTransfer.types].includes("Files"));
window.addEventListener("dragover", (event) => {
  if (isFileDrag(event)) event.preventDefault();
});
window.addEventListener("drop", (event) => {
  if (isFileDrag(event)) event.preventDefault();
});

// 外部改完 agents.yaml 切回网页即热更新
window.addEventListener("focus", () => {
  if (store.getState().connected) socket.send({ type: "reload_agents" });
});

store.subscribe(render);
render(store.getState());
select(readHash());
