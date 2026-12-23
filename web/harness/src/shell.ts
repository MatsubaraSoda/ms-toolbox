import { iconButton } from "./ui";
import { createElement, PanelLeft, Paperclip, ArrowUp } from "lucide";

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

  const sidebarToggleButton = iconButton(PanelLeft, "折叠侧边栏");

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

  // 主区域顶部
  const mainHeader = document.createElement("header");
  mainHeader.className = "flex h-12 shrink-0 items-center border-b border-foreground/10 px-4";

  // 主区域中部
  // scroll-pb-8：输入文字触发自动滚屏追随光标时，浏览器默认只让光标贴边；预留 32px 底部滚动内边距，确保文本框底边圆角和容器底部留白完整露出。
  const mainContent = document.createElement("div");
  mainContent.className = "min-h-0 flex-1 flex justify-center overflow-y-auto scroll-pb-8 scrollbar-thin scrollbar-thumb-transparent hover:scrollbar-thumb-muted-foreground/35";

  // 主区域底部 composer usageBar
  const mainFooter = document.createElement("div");
  mainFooter.className = "flex flex-col items-center shrink-0 px-4 py-6 bg-background";

  const composer = document.createElement("div");
  composer.className = "w-full max-w-180 flex flex-col rounded-2xl border border-foreground/15 focus-within:border-foreground/25";

  const composerTextArea = document.createElement("textarea");
  composerTextArea.className = "field-sizing-content max-h-48 w-full resize-none px-4 pt-4 pb-2 outline-none overflow-y-auto scrollbar-thin scrollbar-thumb-transparent hover:scrollbar-thumb-muted-foreground/35";
  composerTextArea.placeholder = "输入内容...";

  const composerToolbar = document.createElement("div");
  composerToolbar.className = "flex items-center px-2 pb-2";

  const attachmentButton = iconButton(Paperclip, "添加附件");

  const sendButton = document.createElement("button");
  sendButton.type = "button";
  sendButton.className = "ml-auto flex size-8 shrink-0 items-center justify-center rounded-full bg-muted-foreground text-background hover:bg-foreground";
  sendButton.title = "发送";

  const sendIcon = createElement(ArrowUp);
  sendIcon.classList.add("size-4");
  sendButton.append(sendIcon);

  composerToolbar.append(attachmentButton, sendButton);
  composer.append(composerTextArea, composerToolbar);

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

  return { sidebarHeader, sidebarActions, sidebarContent, sidebarFooter, mainHeader, mainContent, mainFooter };
}
