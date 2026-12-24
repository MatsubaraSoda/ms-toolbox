import {
  Bot,
  ChevronRight,
  FilePenLine,
  FilePlus2,
  FileText,
  Globe,
  LoaderCircle,
  Search,
  SquareTerminal,
  Terminal,
  Wrench,
  type IconNode,
} from "lucide";
import { el } from "../dom";
import { icon } from "../ui";
import type { BuiltinToolName, ToolBlock, ToolStatus } from "./types";

interface ToolMeta {
  icon: IconNode;
  verb: string;
  /** 卡片内参数区顶部显示的名称（不填则用工具原名） */
  displayName?: string;
}

const BUILTIN_TOOLS: Record<BuiltinToolName, ToolMeta> = {
  read: { icon: FileText, verb: "读取文件" },
  write: { icon: FilePlus2, verb: "写入文件" },
  edit: { icon: FilePenLine, verb: "编辑文件" },
  pwsh: { icon: Terminal, verb: "运行命令", displayName: "PowerShell" },
  bash: { icon: SquareTerminal, verb: "运行命令", displayName: "Bash" },
  web_search: { icon: Search, verb: "搜索" },
  web_fetch: { icon: Globe, verb: "获取网页" },
  subagent: { icon: Bot, verb: "委派任务" },
};

const FALLBACK_TOOL: ToolMeta = {
  icon: Wrench,
  verb: "调用工具",
};

function getToolMeta(name: string): ToolMeta {
  return name in BUILTIN_TOOLS
    ? BUILTIN_TOOLS[name as BuiltinToolName]
    : FALLBACK_TOOL;
}

function getStatusLabel(status: ToolStatus, verb: string): string {
  switch (status) {
    case "running":
      return `正在${verb}`;
    case "completed":
      return `已${verb}`;
    case "failed":
      return `${verb}失败`;
    case "cancelled":
      return `已取消${verb}`;
  }
}

/** 与后端 tools/ 的真实参数名一致，按优先级排列 */
const TARGET_KEYS: Record<BuiltinToolName, string[]> = {
  read: ["path"],
  write: ["path"],
  edit: ["path"],
  pwsh: ["command"],
  bash: ["command"],
  web_search: ["query"],
  web_fetch: ["url"],
  subagent: ["title", "prompt", "session_id"],
};

/** 提取折叠行右侧的简短目标摘要（路径、命令、查询词等） */
export function getToolTarget(block: ToolBlock): string {
  const keys =
    block.name in TARGET_KEYS
      ? TARGET_KEYS[block.name as BuiltinToolName]
      : ["path", "command", "query", "url"];
  for (const key of keys) {
    const value = block.args[key];
    if (typeof value === "string" && value.length > 0) {
      return value;
    }
  }
  return block.name in BUILTIN_TOOLS ? "" : block.name;
}

/** 格式化参数展示文本（后续可在这里按工具定制：如 read 函数样式、JSON 高亮等） */
function formatToolArgs(block: ToolBlock): string {
  if (typeof block.args.command === "string") {
    return block.args.command;
  }
  return JSON.stringify(block.args, null, 2);
}

/** 工具卡片主体：上半区显示工具名与参数，下半区显示运行中或返回结果 */
function renderToolCard(block: ToolBlock, meta: ToolMeta): HTMLDivElement {
  const codeClass =
    "px-4 py-3 text-xs leading-5 whitespace-pre-wrap wrap-anywhere max-h-72 overflow-auto";

  // 1. 参数区
  const header = el(
    "div",
    "px-4 pt-3 text-xs text-muted-foreground",
    meta.displayName ?? block.name
  );
  const argsPre = el("pre", codeClass, formatToolArgs(block));
  const argsSection = el("div", "", header, argsPre);

  // 2. 结果区
  const outputSection =
    block.status === "running"
      ? el(
          "div",
          "flex gap-2 items-center px-4 py-3 text-xs text-muted-foreground",
          icon(LoaderCircle, "size-3.5 animate-spin"),
          "等待输出…"
        )
      : el("pre", codeClass, block.result || "（无输出）");

  return el(
    "div",
    "mt-3 rounded-xl border border-foreground/10 bg-sidebar/50 divide-y divide-foreground/10",
    argsSection,
    outputSection
  );
}

export function renderToolBlock(block: ToolBlock): HTMLDetailsElement {
  const meta = getToolMeta(block.name);
  const statusLabel = getStatusLabel(block.status, meta.verb);
  const target = getToolTarget(block);

  // 折叠标题栏：工具图标 + 状态动词 + 目标摘要 + 折叠箭头
  const summary = el(
    "summary",
    "flex items-center gap-2 text-sm cursor-pointer text-muted-foreground hover:text-foreground"
  );
  if (block.status === "failed") {
    summary.classList.add("text-red-700");
  }

  const chevron = icon(ChevronRight, "size-3.5 shrink-0 transition-transform");
  chevron.setAttribute("data-chevron", "");

  summary.append(
    icon(meta.icon, "size-4 shrink-0"),
    el("span", "shrink-0", statusLabel),
    el("span", "truncate font-mono text-xs", target),
    chevron
  );

  // 外层折叠容器（运行中或失败默认展开）
  const details = el("details", "message-detail", summary, renderToolCard(block, meta));
  details.open = block.status === "running" || block.status === "failed";

  // 用户手动展开/收起后打标记，状态变化时不再强行改写展开态
  summary.addEventListener("click", () => {
    details.dataset.manual = "";
  });

  return details;
}
