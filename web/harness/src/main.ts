import "./index.css";
import { createElement, Settings } from "lucide";
import { createShell } from "./shell";
import { createSessions } from "./sessions";

document.body.className = "bg-background text-foreground";

const shell = createShell();
const sessions = createSessions();

// 应用设置（暂未实现）
const appSettingsButton = document.createElement("button");
appSettingsButton.type = "button";
appSettingsButton.className = "flex h-10 items-center justify-center gap-2 rounded-lg text-sm";

const appSettingsIcon = createElement(Settings);
appSettingsIcon.classList.add("size-4");
appSettingsButton.append(appSettingsIcon, "应用设置");

// 组装侧边栏
shell.sidebarActions.append(sessions.newSessionButton);
shell.sidebarContent.append(sessions.sessionList);
shell.sidebarFooter.append(appSettingsButton);

// 组装主区域，mainView 暂时留白
shell.mainHeader.append(sessions.sessionTitle, sessions.sessionSettingsButton);
