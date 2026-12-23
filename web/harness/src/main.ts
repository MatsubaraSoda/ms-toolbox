import "./index.css";
import { createElement, Settings } from "lucide";
import { mockSessions } from "./mock";
import { createShell } from "./shell";
import { createSessions } from "./sessions";

document.body.className = "bg-background text-foreground";

const shell = createShell();
const sessions = createSessions(mockSessions);

// 应用设置（暂未实现）
const appSettingsButton = document.createElement("button");
appSettingsButton.type = "button";
appSettingsButton.className = "flex h-9 items-center px-2.5 gap-2 rounded-lg text-sm text-muted-foreground hover:text-foreground hover:bg-foreground/5";

const appSettingsIcon = createElement(Settings);
appSettingsIcon.classList.add("size-4");
appSettingsButton.append(appSettingsIcon, "应用设置");

// 组装侧边栏
shell.sidebarActions.append(sessions.newSessionButton);
shell.sidebarContent.append(sessions.sessionList);
shell.sidebarFooter.append(appSettingsButton);

// 组装主区域
shell.mainHeader.append(sessions.sessionTitle, sessions.sessionMessagesButton, sessions.sessionSettingsButton);
