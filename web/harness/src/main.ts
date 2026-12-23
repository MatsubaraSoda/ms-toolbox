import "./index.css";
import { Settings } from "lucide";
import { el } from "./dom";
import { icon } from "./ui";
import { mockAgents, mockSessions, mockTools, type MockSession } from "./mock";
import { createShell } from "./shell";
import { createSessions, type SessionView } from "./sessions";
import { createComposer } from "./composer";
import { createSessionMessages } from "./session-messages";
import { createSessionSettings, type SessionConfig, type SessionMeta } from "./session-settings";

document.body.className = "bg-background text-foreground";

// 模拟前端持有的会话数据与核心状态（后续接入 WebSocket 时替换这部分状态源即可）
const sessionStore: MockSession[] = mockSessions.map((session) => ({
  ...session,
  meta: { ...session.meta, tools: [...session.meta.tools] },
}));
let activeSessionId: string | null = null;
let currentView: SessionView = "settings";
let nextSessionNumber = sessionStore.length + 1;

const shell = createShell();

const sessions = createSessions({
  onNewSession: () => enterNewSession(),
  onSelectSession: (id) => selectSession(id),
  onShowMessages: () => showView("messages"),
  onShowSettings: () => showView("settings"),
});

const composer = createComposer({
  onSend: (text) => handleSend(text),
});

const sessionMessages = createSessionMessages();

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
  sessions.sessionMessagesButton,
  sessions.sessionSettingsButton
);
shell.mainFooter.append(composer.root);

function getActiveSession(): MockSession | undefined {
  if (activeSessionId === null) return undefined;
  return sessionStore.find((session) => session.id === activeSessionId);
}

function showView(view: SessionView) {
  // 新建对话草稿态只展示设置页
  const nextView: SessionView = activeSessionId === null ? "settings" : view;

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

function enterNewSession() {
  sessionSettings.cancelEditing();
  activeSessionId = null;
  sessionSettings.setupNew();
  sessions.render(sessionStore, activeSessionId);
  showView("settings");
}

function selectSession(id: string) {
  const session = sessionStore.find((item) => item.id === id);
  if (!session) return;

  sessionSettings.cancelEditing();
  activeSessionId = session.id;
  sessionSettings.setupSaved(session.meta);
  sessionMessages.setText(session.messagesText);
  sessions.render(sessionStore, activeSessionId);
  showView("messages");
}

function handleSend(text: string) {
  if (activeSessionId === null) {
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
      messagesText: `Hello Messages!\n${text}`,
    };

    sessionStore.unshift(newSession);
    activeSessionId = newSession.id;
    sessionSettings.setupSaved(newSession.meta);
    sessionMessages.setText(newSession.messagesText);
    sessions.render(sessionStore, activeSessionId);
    showView("messages");
    return;
  }

  // 已有对话发消息：若设置页处于未保存的编辑态则自动取消
  sessionSettings.cancelEditing();
  const activeSession = getActiveSession();
  if (!activeSession) return;

  activeSession.messagesText += `\n${text}`;
  sessionMessages.setText(activeSession.messagesText);
  showView("messages");
}

function handleSaveConfig(config: SessionConfig) {
  const activeSession = getActiveSession();
  if (!activeSession) return;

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

// 刚打开页面时直接进入「新建对话」状态
enterNewSession();
