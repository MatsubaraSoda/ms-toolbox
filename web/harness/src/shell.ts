import { el } from "./dom";
import { icon, iconButton } from "./ui";
import { createElement, PanelLeft, Paperclip, Folder, ArrowUp, ChevronDown } from "lucide";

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

  const sessionSettings = document.createElement("section");
  sessionSettings.className = "w-full max-w-180 h-fit flex flex-col gap-2 py-6 px-4";

  const sessionSettingsPreset = el("fieldset", "shrink-0 flex min-w-0 flex-col gap-2");
  const sessionSettingsConfig = el("fieldset", "shrink-0 flex min-w-0 flex-col gap-2");

  // 智能体预设
  const agentSelect = el(
    "select",
    "flex h-9 items-center px-2.5 rounded-lg shrink-0 border border-foreground/5 focus-within:border-foreground/10 outline-0",
    el("option", "", "【默认】")
  )
  const agent = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", "tracking-tight text-muted-foreground text-sm", "agent"),
    agentSelect
  )

  // 思考强度
  const effortSelect = el(
    "select",
    "flex h-9 items-center px-2.5 rounded-lg shrink-0 border border-foreground/5 focus-within:border-foreground/10 outline-0",
    el("option", "", "default"),
    el("option", "", "max"),
    el("option", "", "xhigh"),
    el("option", "", "high"),
    el("option", "", "medium"),
    el("option", "", "low"),
    el("option", "", "minimal"),
    el("option", "", "none"),
  );
  const effort = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", "tracking-tight text-muted-foreground text-sm", "effort"),
    effortSelect
  );

  // 项目文件夹
  const workspaceDirInput = el(
    "input",
    "flex h-9 items-center px-2.5 rounded-lg shrink-0 border border-foreground/5 focus-within:border-foreground/10 outline-0",
  );
  workspaceDirInput.type = "text";
  const workspaceDir = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", "tracking-tight text-muted-foreground text-sm", "workspace_dir"),
    workspaceDirInput
  );

  // 模型
  const modelInput = el(
    "input",
    "flex h-9 items-center px-2.5 rounded-lg shrink-0 border border-foreground/5 focus-within:border-foreground/10 outline-0",
  );
  modelInput.type = "text";
  const model = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", "tracking-tight text-muted-foreground text-sm", "model"),
    modelInput
  );

  // 提供商
  const providerInput = el(
    "input",
    "flex h-9 items-center px-2.5 rounded-lg shrink-0 border border-foreground/5 focus-within:border-foreground/10 outline-0",
  );
  providerInput.type = "text";
  const provider = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", "tracking-tight text-muted-foreground text-sm", "provider"),
    providerInput
  );

  // 内置工具，八个
  // read write edit pwsh bash web_search web_fetch subagent
  const mockTools = [
    { id: "read" },
    { id: "write" },
    { id: "edit" },
    { id: "pwsh" },
    { id: "bash" },
    { id: "web_search"},
    { id: "web_fetch" },
    { id: "subagent" },
  ];

  const tools = el(
    "fieldset",
    "shrink-0 flex min-w-0 flex-col gap-1",
    el("legend", "mb-1.5 tracking-tight text-muted-foreground text-sm", "tools")
  );

  for (const tool of mockTools) {
    const toolInput = el("input", "size-4 accent-foreground");
    toolInput.type = "checkbox";
    toolInput.name = "tools";
    toolInput.value = tool.id;

    const toolOption = el(
      "label",
      "flex min-h-9 items-center gap-2 rounded-lg px-2.5 text-sm cursor-pointer transition-colors hover:bg-foreground/5 has-checked:bg-foreground/10 has-disabled:cursor-not-allowed has-disabled:opacity-50",
      toolInput,
      tool.id
    );

    tools.append(toolOption);
  }

  // 系统提示词
  const systemPrompt = el(
    "label",
    "shrink-0 flex flex-col gap-1.5",
    el("span", "tracking-tight text-muted-foreground text-sm", "system_prompt"),
    el(
      "textarea",
      "field-sizing-content min-h-80 w-full resize-none outline-none border border-foreground/5 focus-within:border-foreground/10 rounded-lg px-2 py-1 text-sm bg-foreground/5"
    )
  );

  sessionSettingsPreset.append(agent);
  sessionSettingsConfig.append(effort, workspaceDir, model, provider, tools, systemPrompt);
  sessionSettings.append(sessionSettingsPreset, sessionSettingsConfig);
  mainContent.append(sessionSettings);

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
