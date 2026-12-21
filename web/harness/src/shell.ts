import { createElement, PanelLeft } from "lucide";

export function createShell() {
  const shell = document.querySelector<HTMLElement>("#shell");
  if (!shell) {
    throw new Error("Missing #shell in index.html");
  }

  shell.className = "grid h-dvh grid-cols-[280px_minmax(0,1fr)] divide-x divide-border overflow-hidden";

  // 侧边栏
  const sidebar = document.createElement("aside");
  sidebar.className = "flex min-h-0 flex-col bg-background";

  const sidebarHeader = document.createElement("header");
  sidebarHeader.className = "flex h-12 shrink-0 items-center justify-between border-b border-border px-4";

  const appName = document.createElement("span");
  appName.textContent = "MatsubaraSoda Harness";
  appName.className = "font-semibold";

  const sidebarCloseButton = document.createElement("button");
  sidebarCloseButton.type = "button";
  sidebarCloseButton.className = "flex items-center justify-center";
  sidebarCloseButton.title = "折叠侧边栏";

  const sidebarToggleIcon = createElement(PanelLeft);
  sidebarToggleIcon.classList.add("size-4");

  sidebarCloseButton.append(sidebarToggleIcon);
  sidebarHeader.append(appName, sidebarCloseButton);

  const sidebarActions = document.createElement("div");
  sidebarActions.className = "flex shrink-0 flex-col p-4";

  // 只有内容区占用剩余高度并独立滚动。
  const sidebarContent = document.createElement("div");
  sidebarContent.className = "min-h-0 flex-1 overflow-y-auto";

  const sidebarFooter = document.createElement("footer");
  sidebarFooter.className = "flex shrink-0 flex-col border-t border-border p-4";

  sidebar.append(sidebarHeader, sidebarActions, sidebarContent, sidebarFooter);

  // 主区域
  const main = document.createElement("main");
  main.className = "flex min-h-0 min-w-0 flex-col";

  const mainHeader = document.createElement("header");
  mainHeader.className = "flex h-12 shrink-0 items-center justify-between gap-2 border-b border-border px-4";

  const mainView = document.createElement("div");
  mainView.className = "min-h-0 flex-1";

  main.append(mainHeader, mainView);
  shell.append(sidebar, main);

  return { sidebarActions, sidebarContent, sidebarFooter, mainHeader, mainView };
}
