import {
  Bot,
  ChevronRight,
  CircleAlert,
  FilePenLine,
  FilePlus2,
  FileText,
  LoaderCircle,
  Puzzle,
  SquareTerminal,
  Terminal,
  Wrench,
  type IconNode,
} from "lucide";
import { el } from "../dom";
import { icon } from "../ui";
import {
  extractFirstPartialStringField,
  extractPartialStringField,
  hasTrueFlag,
} from "./partial-json";
import { sessionLabel, shortSessionId, type TitleLookup } from "./session-title";
import type { BuiltinToolName, ToolBlock, ToolStatus } from "./types";

interface ToolMeta {
  icon: IconNode;
  verb: string;
  /** 参数生成期间的完整状态文案 */
  drafting: string;
  /** 卡片内参数区顶部显示的名称（不填则用工具原名） */
  displayName?: string;
}

const BUILTIN_TOOLS: Record<BuiltinToolName, ToolMeta> = {
  read: { icon: FileText, verb: "读取文件", drafting: "正在准备读取文件" },
  write: { icon: FilePlus2, verb: "写入文件", drafting: "正在撰写文件" },
  edit: { icon: FilePenLine, verb: "编辑文件", drafting: "正在准备编辑文件" },
  shell: { icon: Terminal, verb: "运行命令", drafting: "正在构建命令", displayName: "Shell" },
  subagent: { icon: Bot, verb: "委派任务", drafting: "正在撰写委派指令" },
  // skill 已改为按会话 skills 动态挂载，消息流仍保留专属工具卡片渲染
  skill: { icon: Puzzle, verb: "查阅技能", drafting: "正在准备查阅技能" },
  // 旧存档工具块兼容项：保留终端图标与原展示名，不退化为通用扳手
  pwsh: { icon: Terminal, verb: "运行命令", drafting: "正在构建命令", displayName: "PowerShell" },
  bash: { icon: SquareTerminal, verb: "运行命令", drafting: "正在构建命令", displayName: "Bash" },
};

const GENERIC_SUMMARY_MAX_CHARS = 120;

function isBuiltinTool(name: string): name is BuiltinToolName {
  return Object.hasOwn(BUILTIN_TOOLS, name);
}

function getToolMeta(name: string): ToolMeta {
  if (isBuiltinTool(name)) return BUILTIN_TOOLS[name];
  // 所有非内置外部工具统一走通用扳手渲染分支，严禁硬编码特定外部工具名
  return {
    icon: Wrench,
    verb: `调用 ${name}`,
    drafting: `正在准备调用 ${name}`,
  };
}

/** 参数生成期间的标题文案；subagent 按已到达的参数细分 */
export function getDraftingLabel({ name, argsText = "" }: ToolBlock): string {
  if (name === "subagent") {
    if (hasTrueFlag(argsText, "status_only")) return "正在查询子任务状态";
    if (extractPartialStringField(argsText, "session_id")) return "正在准备追问子任务";
    if (hasTrueFlag(argsText, "run_in_background")) return "正在准备后台子任务";
  }
  return getToolMeta(name).drafting;
}

function getStatusLabel(status: Exclude<ToolStatus, "streaming">, verb: string, external: boolean): string {
  switch (status) {
    case "running":
      return `正在${verb}`;
    case "completed":
      return `已${verb}`;
    case "failed":
      return external ? `${verb} 失败` : `${verb}失败`;
    case "cancelled":
      return `已取消${verb}`;
  }
}

export interface ToolBlockContext {
  titleOf: TitleLookup;
  onOpenSession: (id: string) => void;
}

const stringArg = (block: ToolBlock, key: string): string => {
  const value = block.args[key];
  return typeof value === "string" ? value : "";
};

/** 空参调用只返回手册（与后端 subagent 的判断一致） */
function isManualLookup({ args }: ToolBlock): boolean {
  const {
    prompt,
    session_id,
    title,
    model,
    effort,
    workspace_dir,
    system_prompt,
    tools,
    mcp,
    run_in_background,
  } = args;
  return (
    !prompt && !session_id && !title && !model && !effort && !workspace_dir && !run_in_background &&
    system_prompt == null && !(Array.isArray(tools) && tools.length) && !(Array.isArray(mcp) && mcp.length)
  );
}

/** subagent 关联的子会话：入参优先，否则取返回报文头 */
export function getSubagentSessionId(block: ToolBlock): string {
  if (block.name !== "subagent") return "";
  return stringArg(block, "session_id") || (block.result?.match(/^session_id:\s*(\S+)/m)?.[1] ?? "");
}

/** 折叠标题的动词；subagent 按实际动作细分 */
export function getToolVerb(block: ToolBlock): string {
  if (block.name !== "subagent") return getToolMeta(block.name).verb;
  if (block.args.status_only) return "查询子任务状态";
  if (isManualLookup(block)) return "查阅 Subagent 手册";
  // 只认报文头，避免子会话结论里的同名文本
  if (/^session_id:[^\n]*\nstatus: queued/.test(block.result ?? "")) return "追加子任务指令";
  if (block.args.session_id) return stringArg(block, "prompt") ? "追问子任务" : "续跑子任务";
  return block.args.run_in_background ? "启动后台子任务" : "委派子任务";
}

/** 子会话标题查不到时的兜底文本 */
function subagentFallback(block: ToolBlock): string {
  const id = getSubagentSessionId(block);
  return stringArg(block, "title") || stringArg(block, "prompt") || (id && shortSessionId(id));
}

/** 与后端内置工具的真实参数名一致，按优先级排列 */
const TARGET_KEYS: Record<BuiltinToolName, string[]> = {
  read: ["path"],
  write: ["path"],
  edit: ["path"],
  shell: ["command"],
  subagent: ["title", "prompt", "session_id"],
  skill: ["name"],
  pwsh: ["command"],
  bash: ["command"],
};

function compactText(text: string, maxChars: number): string {
  const flat = text.replace(/\s+/g, " ").trim();
  return flat.length <= maxChars ? flat : `${flat.slice(0, maxChars)}…`;
}

function formatCompactValue(value: unknown, maxChars: number): string {
  if (typeof value === "string") return compactText(value, maxChars);
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (value === null) return "null";
  try {
    return compactText(JSON.stringify(value) ?? "", maxChars);
  } catch {
    return compactText(String(value), maxChars);
  }
}

/** 非内置外部工具的通用紧凑入参摘要：单字符串参数直出其值，其余按 key=value 紧凑拼接 */
export function formatGenericArgsSummary(args: Record<string, unknown>): string {
  const entries = Object.entries(args).filter(([, value]) => {
    if (value === undefined) return false;
    if (typeof value === "string") return value.trim().length > 0;
    return true;
  });
  if (entries.length === 0) return "";
  if (entries.length === 1 && typeof entries[0][1] === "string") {
    return compactText(entries[0][1], GENERIC_SUMMARY_MAX_CHARS);
  }
  const parts = entries.map(([key, value]) => `${key}=${formatCompactValue(value, 60)}`);
  return compactText(parts.join(", "), GENERIC_SUMMARY_MAX_CHARS);
}

/** 提取折叠行右侧的简短目标摘要（内置工具按专属字段，外部工具走通用紧凑摘要） */
export function getToolTarget(block: ToolBlock, titleOf?: TitleLookup): string {
  if (!isBuiltinTool(block.name)) {
    if (block.status === "streaming") {
      return compactText(extractFirstPartialStringField(block.argsText ?? ""), GENERIC_SUMMARY_MAX_CHARS);
    }
    return formatGenericArgsSummary(block.args);
  }

  const keys = TARGET_KEYS[block.name];
  if (block.status === "streaming") {
    if (block.name === "skill") {
      const name = extractPartialStringField(block.argsText ?? "", "name").trim();
      const rel = extractPartialStringField(block.argsText ?? "", "path").trim();
      if (name && rel) return `${name} · ${rel}`;
      return name;
    }
    for (const key of keys) {
      const value = extractPartialStringField(block.argsText ?? "", key);
      if (value.trim().length > 0) return value;
    }
    return "";
  }
  if (block.name === "subagent") {
    if (!block.args.status_only && isManualLookup(block)) return "";
    const id = getSubagentSessionId(block);
    return (id && titleOf?.(id)) || subagentFallback(block);
  }
  if (block.name === "skill") {
    const name = stringArg(block, "name").trim();
    const rel = stringArg(block, "path").trim();
    if (name && rel) return `${name} · ${rel}`;
    return name;
  }
  for (const key of keys) {
    const value = block.args[key];
    if (typeof value === "string" && value.trim().length > 0) {
      return value;
    }
  }
  return "";
}

/** 格式化参数展示文本（仅终端命令展示纯命令文本，其余统一展示完整 JSON） */
function formatToolArgs(block: ToolBlock): string {
  if (
    (block.name === "shell" || block.name === "pwsh" || block.name === "bash") &&
    typeof block.args.command === "string"
  ) {
    return block.args.command;
  }
  return JSON.stringify(block.args, null, 2);
}

const CODE_CLASS =
  "px-4 py-3 text-xs leading-5 whitespace-pre-wrap wrap-anywhere max-h-72 overflow-auto";
const TARGET_CLASS = "min-w-0 truncate font-mono text-xs";

/** 追加式的内容只补尾部（不打断选区）；整体替换时保住滚动位置 */
function setPreText(pre: HTMLElement, text: string): void {
  if (pre.textContent === text) return;
  const node = pre.firstChild;
  if (node instanceof Text && text.startsWith(node.data)) {
    node.appendData(text.slice(node.data.length));
    return;
  }
  const top = pre.scrollTop;
  pre.textContent = text;
  pre.scrollTop = top;
}

/** 结果区：等参数 → 等输出 → 返回结果；同一阶段不重建节点 */
function updateOutput(slot: HTMLElement, block: ToolBlock): void {
  const phase = block.status === "streaming" || block.status === "running" ? block.status : "done";
  if (slot.dataset.toolOutput !== phase) {
    slot.dataset.toolOutput = phase;
    slot.replaceChildren(
      phase === "streaming"
        ? el("div", "px-4 py-3 text-xs text-muted-foreground/70", "等待参数生成完毕…")
        : phase === "running"
          ? el(
              "div",
              "flex gap-2 items-center px-4 py-3 text-xs text-muted-foreground",
              icon(LoaderCircle, "size-3.5 animate-spin"),
              "等待输出…"
            )
          : el("pre", CODE_CLASS)
    );
  }
  if (phase === "done") setPreText(slot.querySelector("pre")!, block.result || "（无输出）");
}

/** 标题栏内的跳转按钮；点击不得触发折叠切换 */
function openSessionButton(id: string, onOpenSession: (id: string) => void): HTMLButtonElement {
  const button = el(
    "button",
    "shrink-0 rounded-lg border border-foreground/10 bg-background px-2.5 py-0.5 text-xs text-foreground cursor-pointer hover:bg-sidebar transition-colors",
    "查看子会话"
  );
  button.type = "button";
  button.dataset.openSession = id;
  button.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    onOpenSession(id);
  });
  return button;
}

/** 右侧摘要：关联了子会话时显示其标题并附跳转按钮 */
function updateTarget(summary: HTMLElement, block: ToolBlock, context: ToolBlockContext): void {
  const childId = getSubagentSessionId(block);
  const fallback = childId ? subagentFallback(block) : "";
  let target = summary.querySelector<HTMLElement>("[data-tool-target]")!;

  if ((target.dataset.sessionTitle ?? "") !== childId || (target.dataset.fallback ?? "") !== fallback) {
    const next = childId
      ? sessionLabel(childId, fallback, context.titleOf, TARGET_CLASS)
      : el("span", TARGET_CLASS);
    next.setAttribute("data-tool-target", "");
    target.replaceWith(next);
    target = next;
  }
  if (!childId) {
    const text = getToolTarget(block, context.titleOf);
    if (target.textContent !== text) target.textContent = text;
  }

  const button = summary.querySelector<HTMLElement>("[data-open-session]");
  if ((button?.dataset.openSession ?? "") === childId) return;
  button?.remove();
  if (childId) target.after(openSessionButton(childId, context.onOpenSession));
}

/** 把节点更新到 block 的当前状态；同一次调用的整个生命周期复用一个 <details> */
export function updateToolBlock(
  details: HTMLDetailsElement,
  block: ToolBlock,
  context: ToolBlockContext
): void {
  const meta = getToolMeta(block.name);
  const failed = block.status === "failed";
  const streaming = block.status === "streaming";
  const summary = details.querySelector("summary")!;

  // 默认只在执行中展开（失败靠红色标题提示，避免非零退出码刷屏）；用户操作过则不再干预
  if (details.dataset.status !== block.status && !("manual" in details.dataset)) {
    details.open = block.status === "running";
  }
  details.dataset.status = block.status;
  details.dataset.callId = block.callId ?? "";

  summary.className = `flex items-center gap-2 text-sm cursor-pointer ${
    failed ? "text-red-600 hover:text-red-700" : "text-muted-foreground hover:text-foreground"
  }`;

  const external = !isBuiltinTool(block.name);
  const iconKey = failed ? "failed" : external ? "external" : block.name;
  if (summary.dataset.icon !== iconKey) {
    summary.dataset.icon = iconKey;
    summary.firstElementChild!.replaceWith(icon(failed ? CircleAlert : meta.icon, "size-4 shrink-0"));
  }

  // 文案与类名不变时不写 DOM，避免打断扫光动画
  const label = summary.querySelector<HTMLElement>("[data-tool-status]")!;
  const text =
    block.status === "streaming"
      ? getDraftingLabel(block)
      : getStatusLabel(block.status, getToolVerb(block), external);
  if (label.textContent !== text) label.textContent = text;
  label.classList.toggle("thinking", streaming);

  updateTarget(summary, block, context);

  const name = details.querySelector<HTMLElement>("[data-tool-name]")!;
  name.textContent = meta.displayName ?? block.name;
  const args = details.querySelector<HTMLElement>("[data-tool-args]")!;
  setPreText(args, streaming ? (block.argsText ?? "") : formatToolArgs(block));
  args.classList.toggle("args-caret", streaming);

  updateOutput(details.querySelector<HTMLElement>("[data-tool-output]")!, block);
}

/** 折叠标题栏（图标 + 状态动词 + 摘要 + 箭头）与卡片主体（参数区 + 结果区）的骨架 */
export function renderToolBlock(block: ToolBlock, context: ToolBlockContext): HTMLDetailsElement {
  const chevron = icon(ChevronRight, "size-3.5 shrink-0 transition-transform");
  chevron.setAttribute("data-chevron", "");
  const status = el("span", "shrink-0");
  status.setAttribute("data-tool-status", "");
  const target = el("span", TARGET_CLASS);
  target.setAttribute("data-tool-target", "");
  // 首个子节点是图标占位，由 updateToolBlock 填充
  const summary = el("summary", "", el("span"), status, target, chevron);

  const name = el("div", "px-4 pt-3 text-xs text-muted-foreground");
  name.setAttribute("data-tool-name", "");
  const args = el("pre", CODE_CLASS);
  args.setAttribute("data-tool-args", "");
  const output = el("div");
  output.setAttribute("data-tool-output", "");
  const card = el(
    "div",
    "mt-3 rounded-xl border border-foreground/10 bg-sidebar/50 divide-y divide-foreground/10",
    el("div", "", name, args),
    output
  );

  const details = el("details", "message-detail", summary, card);
  // 用户手动展开/收起后打标记，状态变化时不再强行改写展开态
  summary.addEventListener("click", () => {
    details.dataset.manual = "";
  });
  updateToolBlock(details, block, context);
  return details;
}
