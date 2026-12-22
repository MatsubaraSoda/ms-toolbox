import { createElement, PanelLeft, Paperclip, Folder, ArrowUp } from "lucide";

export function createShell() {
  const shell = document.querySelector<HTMLElement>("#shell");
  if (!shell) {
    throw new Error("Missing #shell in index.html");
  }

  shell.className = "h-dvh grid grid-cols-[260px_minmax(0,1fr)] divide-x divide-foreground/10 overflow-hidden data-collapsed:grid-cols-1";
  let isSidebarCollapsed = false;

  // 侧边栏
  const sidebar = document.createElement("aside");
  sidebar.className = "flex min-h-0 flex-col bg-sidebar data-collapsed:hidden";

  const sidebarHeader = document.createElement("header");
  sidebarHeader.className = "flex h-12 shrink-0 items-center justify-between border-b border-foreground/10 px-4";

  const appName = document.createElement("span");
  appName.textContent = "MatsubaraSoda Harness";
  appName.className = "font-semibold tracking-tight";

  const sidebarToggleButton = document.createElement("button");
  sidebarToggleButton.type = "button";
  sidebarToggleButton.className = "flex shrink-0 items-center justify-center text-muted-foreground hover:text-foreground";
  sidebarToggleButton.title = "折叠侧边栏";

  const sidebarToggleIcon = createElement(PanelLeft);
  sidebarToggleIcon.classList.add("size-4");
  sidebarToggleButton.append(sidebarToggleIcon);
  sidebarHeader.append(appName, sidebarToggleButton);

  const sidebarActions = document.createElement("div");
  sidebarActions.className = "flex shrink-0 flex-col px-4 pt-4 pb-6";

  // 只有内容区占用剩余高度并独立滚动。
  const sidebarContent = document.createElement("div");
  sidebarContent.className = "min-h-0 flex-1 px-4 overflow-y-auto scrollbar-thin scrollbar-thumb-transparent hover:scrollbar-thumb-muted-foreground/35";

  const sidebarFooter = document.createElement("footer");
  sidebarFooter.className = "flex shrink-0 flex-col border-t border-foreground/10 px-4 py-2 mt-2";

  sidebar.append(sidebarHeader, sidebarActions, sidebarContent, sidebarFooter);

  // 主区域
  const main = document.createElement("main");
  main.className = "flex min-h-0 min-w-0 flex-col";

  const mainHeader = document.createElement("header");
  mainHeader.className = "flex h-12 shrink-0 items-center gap-2 border-b border-foreground/10 px-4";

  const mainContent = document.createElement("div");
  mainContent.className = "min-h-0 flex-1";

  const mainFooter = document.createElement("div");
  mainFooter.className = "flex flex-col items-center shrink-0 px-4 pb-6";

  const composer = document.createElement("div");
  composer.className = "w-full max-w-180 flex flex-col rounded-2xl border border-foreground/15 focus-within:border-foreground/25";

  const composerInput = document.createElement("textarea");
  composerInput.className = "field-sizing-content max-h-48 w-full resize-none px-4 py-3 outline-none overflow-y-auto scrollbar-thin scrollbar-thumb-transparent hover:scrollbar-thumb-muted-foreground/35";
  composerInput.placeholder = "输入内容...";

  const composerToolbar = document.createElement("div");
  composerToolbar.className = "flex items-center px-4 pb-2 gap-3";

  const attachmentButton = document.createElement("button");
  attachmentButton.type = "button";
  attachmentButton.className = "flex shrink-0 items-center justify-center text-muted-foreground hover:text-foreground";
  attachmentButton.title = "添加附件";

  const attachmentIcon = createElement(Paperclip);
  attachmentIcon.classList.add("size-4");
  attachmentButton.append(attachmentIcon);

  const workspaceDirButton = document.createElement("button");
  workspaceDirButton.type = "button";
  workspaceDirButton.className = "flex shrink-0 items-center justify-center text-muted-foreground hover:text-foreground gap-1 text-sm";

  const workspaceDirIcon = createElement(Folder);
  workspaceDirIcon.classList.add("size-4");
  workspaceDirButton.append(workspaceDirIcon, "ms-toolbox-harness");

  const sendButton = document.createElement("button");
  sendButton.type = "button";
  sendButton.className = "ml-auto flex size-8 shrink-0 items-center justify-center rounded-full bg-muted-foreground text-background hover:bg-foreground";
  sendButton.title = "发送";

  const sendIcon = createElement(ArrowUp);
  sendIcon.classList.add("size-4");
  sendButton.append(sendIcon);

  composerToolbar.append(attachmentButton, workspaceDirButton, sendButton);
  composer.append(composerInput, composerToolbar);

  const usageBar = document.createElement("div");
  
  mainFooter.append(composer, usageBar);

  main.append(mainHeader, mainContent, mainFooter);
  shell.append(sidebar, main);

  sidebarToggleButton.addEventListener("click", () => {
    isSidebarCollapsed = !isSidebarCollapsed;

    shell.toggleAttribute("data-collapsed", isSidebarCollapsed);
    sidebar.toggleAttribute("data-collapsed", isSidebarCollapsed);
    sidebarToggleButton.title = isSidebarCollapsed ? "展开侧边栏" : "折叠侧边栏";
    isSidebarCollapsed ? mainHeader.prepend(sidebarToggleButton) : sidebarHeader.append(sidebarToggleButton);
  })

  return { sidebarActions, sidebarContent, sidebarFooter, mainHeader, mainView: mainContent };
}
