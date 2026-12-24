import { iconButton } from "./ui";
import { PanelLeft } from "lucide";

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
  mainHeader.className = "flex h-12 shrink-0 items-center gap-1 border-b border-foreground/10 px-4";

  // 主区域中部
  const mainContent = document.createElement("div");
  mainContent.className = "min-h-0 flex-1 flex justify-center overflow-y-auto scrollbar-thin scrollbar-thumb-transparent hover:scrollbar-thumb-muted-foreground/35 focus-within:scrollbar-thumb-muted-foreground/35";

  // 主区域底部（放 composer / usageBar）
  const mainFooter = document.createElement("div");
  mainFooter.className = "flex flex-col items-center shrink-0 px-4 py-6 bg-background";

  main.append(mainHeader, mainContent, mainFooter);
  shell.append(sidebar, main);

  // 小窗口下侧栏占用整页，避免 260px 侧栏把播放器和消息挤出视口。
  const narrow = matchMedia("(width < 640px)");
  const setCollapsed = (collapsed: boolean) => {
    isSidebarCollapsed = collapsed;
    main.hidden = narrow.matches && !collapsed;
    shell.style.gridTemplateColumns = narrow.matches ? "minmax(0, 1fr)" : "";

    shell.toggleAttribute("data-collapsed", isSidebarCollapsed);
    sidebar.toggleAttribute("data-collapsed", isSidebarCollapsed);
    sidebarToggleButton.title = isSidebarCollapsed ? "展开侧边栏" : "折叠侧边栏";
    isSidebarCollapsed ? mainHeader.prepend(sidebarToggleButton) : sidebarHeader.append(sidebarToggleButton);
  }
  sidebarToggleButton.addEventListener("click", () => setCollapsed(!isSidebarCollapsed));
  narrow.addEventListener("change", () => setCollapsed(narrow.matches));
  setCollapsed(narrow.matches);
  function closeNarrowSidebar() {
    if (narrow.matches) setCollapsed(true);
  }

  return { closeNarrowSidebar, sidebarHeader, sidebarActions, sidebarContent, sidebarFooter, mainHeader, mainContent, mainFooter };
}
