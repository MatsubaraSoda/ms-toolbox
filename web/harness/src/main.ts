import "./index.css";
import { Settings } from "lucide";
import { el } from "./dom";
import { icon } from "./ui";
import { mockAgents, mockSessions, mockTools, type MockSession } from "./mock";
import { createShell } from "./shell";
import { createSessions, type SessionView } from "./sessions";
import { createPlayground } from "./playground";
import {
  playbackScenes,
  scenes,
  workbenchScenes,
  type Scene,
} from "./playground-scenes";
import { createComposer } from "./composer";
import { createSessionMessages } from "./messages/message-list";
import {
  createSessionSettings,
  type SessionConfig,
  type SessionMeta,
} from "./session-settings";

document.body.className = "bg-background text-foreground";

// 模拟前端持有的会话数据与核心状态（后续接入 WebSocket 时替换这部分状态源即可）
const sessionStore: MockSession[] = mockSessions.map((session) => ({
  ...session,
  meta: { ...session.meta, tools: [...session.meta.tools] },
}));

type Selection =
  | { kind: "draft" }
  | { kind: "session"; item: MockSession }
  | { kind: "scene"; item: Scene };

let selection: Selection = { kind: "draft" };
let currentView: SessionView = "settings";
let nextSessionNumber = 1;
let activeHash = "";

const shell = createShell();

const sessions = createSessions({
  onNewSession: () => enterNewSession(),
  onSelectSession: (id) => {
    const item = sessionStore.find((session) => session.id === id);
    if (item) select({ kind: "session", item });
  },
  onSelectScene: (id) => {
    const item = scenes.find((scene) => scene.id === id);
    if (item) select({ kind: "scene", item });
  },
  onShowMessages: () => showView("messages"),
  onShowSettings: () => showView("settings"),
});

const composer = createComposer({
  onSend: (text) => handleSend(text),
});

const sessionMessages = createSessionMessages(() => {
  if (selection.kind === "scene" && "steps" in selection.item) {
    playground.resume();
  }
});

const playground = createPlayground(
  (messages, playing, seek) => {
    const view = shell.mainContent;
    const atBottom = view.scrollHeight - view.scrollTop - view.clientHeight < 48;
    sessionMessages.root.toggleAttribute("data-frozen", !playing);
    sessionMessages.render(messages);
    if (seek || atBottom) view.scrollTop = view.scrollHeight;
  },
  (stepIndex) => {
    if (selection.kind !== "scene" || !("steps" in selection.item)) return;
    const hash = formatHash(selection, stepIndex);
    updateHash(hash, true);
  }
);

const sessionSettings = createSessionSettings({
  tools: mockTools,
  agents: mockAgents,
  onSaveConfig: (config) => handleSaveConfig(config),
});

// 应用设置（暂未实现）
const appSettingsButton = el(
  "button",
  "flex h-9 items-center px-2.5 gap-2 rounded-lg text-sm text-muted-foreground cursor-pointer hover:text-foreground hover:bg-foreground/5 transition-colors",
  icon(Settings),
  "应用设置"
);
appSettingsButton.type = "button";

// 组装侧边栏
shell.sidebarActions.append(sessions.newSessionButton);
shell.sidebarContent.append(sessions.sessionList);
shell.sidebarFooter.append(appSettingsButton);

// 组装主区域
shell.mainHeader.append(
  sessions.sessionTitle,
  playground.root,
  sessions.sessionMessagesButton,
  sessions.sessionSettingsButton
);
shell.mainFooter.append(composer.root);

// 记录当前页面滚动位置，改代码触发 Vite 刷新时可以原地恢复
shell.mainContent.addEventListener("scroll", () => {
  const key = `harness:scroll:${window.location.hash || "#draft"}`;
  sessionStorage.setItem(key, String(shell.mainContent.scrollTop));
});

function formatHash(target: Selection, stepIndex = 0): string {
  if (target.kind === "draft") return "#draft";
  if (target.kind === "session") return `#session/${target.item.id}`;
  if (stepIndex > 0) return `#playground/${target.item.id}/${stepIndex + 1}`;
  return `#playground/${target.item.id}`;
}

function updateHash(hash: string, replace = false): void {
  activeHash = hash;
  if (window.location.hash === hash) return;
  if (replace) {
    window.history.replaceState(null, "", hash);
  } else {
    window.history.pushState(null, "", hash);
  }
}

function showView(view: SessionView) {
  // 新建对话草稿态只展示设置页
  const nextView: SessionView = selection.kind === "draft" ? "settings" : view;

  // 离开设置页时，未保存的编辑自动取消并还原
  if (currentView === "settings" && nextView !== "settings") {
    sessionSettings.cancelEditing();
  }

  currentView = nextView;
  shell.mainContent.replaceChildren(
    currentView === "messages" ? sessionMessages.root : sessionSettings.root
  );
  sessions.setActiveView(currentView);
}

interface SelectOptions {
  initialStep?: number;
  syncHash?: boolean;
}

function select(next: Selection, options: SelectOptions = {}) {
  const { initialStep = 0, syncHash = true } = options;

  sessionSettings.cancelEditing();
  selection = next;
  shell.closeNarrowSidebar();
  playground.load();
  sessionMessages.reset();
  sessionMessages.root.removeAttribute("data-frozen");
  shell.mainFooter.hidden = next.kind === "scene";

  sessions.render(
    sessionStore,
    workbenchScenes,
    playbackScenes,
    next.kind === "draft" ? undefined : next.item
  );

  if (syncHash) {
    updateHash(formatHash(next, initialStep));
  }

  if (next.kind === "draft") {
    sessionSettings.setupNew();
    showView("settings");
    shell.mainContent.scrollTop = 0;
  } else {
    showView("messages");
    if (next.kind === "session") {
      sessionSettings.setupSaved(next.item.meta);
      sessionMessages.render(next.item.messages);
      shell.mainContent.scrollTop = 0;
    } else if ("steps" in next.item) {
      playground.load(next.item.steps, initialStep);
      if (initialStep === 0) {
        shell.mainContent.scrollTop = 0;
      }
    } else if ("groups" in next.item) {
      sessionMessages.renderGroups(next.item.groups);
      shell.mainContent.scrollTop = 0;
    } else {
      sessionMessages.setMarkdown(next.item.markdown);
      shell.mainContent.scrollTop = 0;
    }
  }
}

function restoreFromHash(restoreScroll = false): void {
  const currentHash = window.location.hash || "#draft";
  if (!restoreScroll && currentHash === activeHash) return;
  activeHash = currentHash;

  const raw = window.location.hash.replace(/^#\/?/, "");
  const parts = raw ? raw.split("/") : [];

  let restoredPlaybackStep = false;

  if (parts[0] === "playground" && parts[1]) {
    const scene = scenes.find((item) => item.id === parts[1]);
    if (scene) {
      const parsedStep = parts[2] ? Number.parseInt(parts[2], 10) : 1;
      const initialStep =
        Number.isFinite(parsedStep) && parsedStep > 1 ? parsedStep - 1 : 0;
      restoredPlaybackStep = "steps" in scene && initialStep > 0;
      select({ kind: "scene", item: scene }, { initialStep, syncHash: false });
    } else {
      select({ kind: "draft" }, { syncHash: false });
    }
  } else if (parts[0] === "session" && parts[1]) {
    const session = sessionStore.find((item) => item.id === parts[1]);
    if (session) {
      select({ kind: "session", item: session }, { syncHash: false });
    } else {
      select({ kind: "draft" }, { syncHash: false });
    }
  } else {
    select({ kind: "draft" }, { syncHash: false });
  }

  if (restoreScroll && !restoredPlaybackStep) {
    const key = `harness:scroll:${window.location.hash || "#draft"}`;
    const saved = Number(sessionStorage.getItem(key));
    if (Number.isFinite(saved) && saved > 0) {
      shell.mainContent.scrollTop = saved;
    }
  }
}

function enterNewSession() {
  select({ kind: "draft" });
}

function handleSend(text: string) {
  if (selection.kind === "scene") return;
  if (selection.kind === "draft") {
    // 新建对话的第一条消息：读取当前表单配置，创建会话并自动切到消息页
    const config = sessionSettings.readConfig();
    const meta: SessionMeta = {
      ...config,
      baseline_effort: config.effort,
    };

    const singleLine = text.replace(/\s+/g, " ");
    const title = singleLine.length > 24 ? `${singleLine.slice(0, 24)}...` : singleLine;

    const newSession: MockSession = {
      id: `new-${nextSessionNumber++}`,
      title,
      meta,
      messages: [{ role: "user", content: text }],
    };

    sessionStore.unshift(newSession);
    select({ kind: "session", item: newSession });
    return;
  }

  const session = selection.item;
  session.messages = [...session.messages, { role: "user", content: text }];
  showView("messages");
  sessionMessages.render(session.messages);
  shell.mainContent.scrollTop = shell.mainContent.scrollHeight;
}

function handleSaveConfig(config: SessionConfig) {
  if (selection.kind !== "session") return;
  const activeSession = selection.item;

  // 同步后端 Session.update_config 的 baseline_effort 保护规则
  const baseline = activeSession.meta.baseline_effort;
  const nextEffort = baseline === "" ? "" : config.effort || activeSession.meta.effort;

  activeSession.meta = {
    ...config,
    effort: nextEffort,
    baseline_effort: baseline,
  };

  // 保存后恢复只读锁定态，停留在设置页等待用户手动切回消息页
  sessionSettings.setupSaved(activeSession.meta);
}

window.addEventListener("hashchange", () => restoreFromHash());
window.addEventListener("popstate", () => restoreFromHash());

// 启动时根据 URL Hash 恢复上次停留的页面（默认进入「新建对话」）
restoreFromHash(true);
