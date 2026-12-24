import {
  Bot, Check, ChevronRight, CircleAlert, CirclePause, CircleStop, Copy, FilePenLine,
  FilePlus2, FileText, Globe, Lightbulb, LoaderCircle, Search, SquareTerminal, Terminal, Undo2, X,
} from "lucide";
import { el } from "./dom";
import { clearMath, renderMarkdown, typesetMath } from "./markdown";
import { icon, iconButton } from "./ui";

const tools = {
  read: [FileText, "读取文件"], write: [FilePlus2, "写入文件"], edit: [FilePenLine, "编辑文件"],
  pwsh: [Terminal, "运行命令"], bash: [SquareTerminal, "运行命令"],
  web_search: [Search, "搜索"], web_fetch: [Globe, "获取网页"], subagent: [Bot, "委派任务"],
} as const;

export type ToolBlock = {
  type: "tool";
  name: keyof typeof tools;
  args: Record<string, string>;
  status: "running" | "completed" | "failed" | "cancelled";
  result?: string;
};
export type Interrupt = { type: "interrupt"; reason: "stopped" | "max_steps" | "error"; detail?: string };
export type Block = ToolBlock | Interrupt
  | { type: "thought"; content: string; seconds?: number }
  | { type: "text"; content: string; streaming?: boolean };
export type Message =
  | { role: "user"; content: string; assets?: { name: string; url: string }[] }
  | { role: "assistant"; blocks: Block[]; complete: boolean };

function copyButton(text: string) {
  const button = iconButton(Copy, "复制");
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(text);
      button.replaceChildren(icon(Check));
      button.title = "已复制";
    } catch {
      button.replaceChildren(icon(X));
      button.title = "复制失败，请检查剪贴板权限";
    }
    setTimeout(() => {
      button.replaceChildren(icon(Copy));
      button.title = "复制";
    }, 1600);
  };
  return button;
}

function userMessage(message: Extract<Message, { role: "user" }>) {
  const row = el("div", "group flex flex-col items-end gap-1");
  for (const asset of message.assets ?? []) {
    const img = el("img", "max-w-[80%] max-h-60 rounded-xl");
    img.src = asset.url;
    img.alt = asset.name;
    row.append(img);
  }
  const rewind = iconButton(Undo2, "回溯到此处（尚未接入）");
  rewind.disabled = true;
  if (message.content) row.append(el("div", "max-w-[85%] rounded-2xl bg-sidebar px-4 py-2.5 text-sm leading-6 whitespace-pre-wrap wrap-anywhere", message.content));
  row.append(el("div", "flex gap-0.5 opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity [@media(hover:none)]:opacity-100", rewind, copyButton(message.content)));
  return row;
}

function markdown(content: string, streaming = false) {
  const article = el("article", "mathjax-ignore prose prose-neutral prose-sm max-w-none wrap-anywhere");
  article.innerHTML = renderMarkdown(content);
  if (streaming) article.classList.add("streaming");
  else typesetMath(article);
  return article;
}

function toolContent(block: ToolBlock) {
  const code = "px-4 py-3 text-xs leading-5 whitespace-pre-wrap wrap-anywhere max-h-72 overflow-auto";
  const args = block.args.command ?? JSON.stringify(block.args, null, 2);
  const output = block.status === "running"
    ? el("div", "flex gap-2 items-center px-4 py-3 text-xs text-muted-foreground", icon(LoaderCircle, "size-3.5 animate-spin"), "等待输出…")
    : el("pre", code, block.result || "（无输出）");
  return el("div", "mt-3 rounded-xl border border-foreground/10 bg-neutral-50 divide-y divide-foreground/10",
    el("div", "", el("div", "px-4 pt-3 text-xs text-muted-foreground", block.name === "pwsh" ? "PowerShell" : block.name), el("pre", code, args)), output);
}

function renderBlock(block: Block, resume: () => void) {
  if (block.type === "text") return markdown(block.content, block.streaming);
  if (block.type === "interrupt") {
    const [symbol, title] = ({
      stopped: [CircleStop, "已停止"], max_steps: [CirclePause, "已达到最大执行步数"], error: [CircleAlert, "请求失败"],
    } as const)[block.reason];
    const retry = el("button", "shrink-0 rounded-lg border border-foreground/10 bg-background px-3 py-1.5 text-xs text-foreground cursor-pointer hover:bg-sidebar", block.reason === "error" ? "重试" : "继续执行");
    retry.onclick = resume;
    return el("div", "flex items-center gap-3 border-y border-foreground/10 py-3 text-sm text-muted-foreground",
      icon(symbol, block.reason === "error" ? "size-4 text-red-600" : "size-4"),
      el("div", "flex-1 min-w-0 wrap-anywhere", title, el("div", "text-xs", block.detail ?? "")), retry);
  }
  const summary = el("summary", "flex items-center gap-2 text-sm cursor-pointer text-muted-foreground hover:text-foreground");
  const details = el("details", "message-detail", summary);
  // 用户手动展开/收起后，执行结束不再替他决定。
  summary.onclick = () => { details.dataset.manual = ""; };
  if (block.type === "thought") {
    const running = block.seconds === undefined;
    summary.append(icon(Lightbulb), el("span", running ? "thinking" : "", running ? "正在思考…" : `已思考 ${block.seconds} 秒`));
    details.append(el("div", "mt-3 ml-2 pl-4 border-l-2 border-foreground/10 text-muted-foreground", markdown(block.content, running)));
  } else {
    const [symbol, verb] = tools[block.name];
    const label = { running: `正在${verb}`, completed: `已${verb}`, failed: `${verb}失败`, cancelled: `已取消${verb}` }[block.status];
    const target = block.args.path ?? block.args.command ?? block.args.query ?? block.args.url ?? block.args.task;
    summary.append(icon(symbol, "size-4 shrink-0"), el("span", "shrink-0", label), el("span", "truncate font-mono text-xs", target ?? ""));
    if (block.status === "failed") summary.classList.add("text-red-700");
    details.open = block.status === "running" || block.status === "failed";
    details.append(toolContent(block));
  }
  summary.append(icon(ChevronRight, "size-3.5 shrink-0 transition-transform"));
  return details;
}

export function createSessionMessages(onResume: () => void) {
  const root = el("section", "w-full max-w-180 min-w-0 h-fit py-6 px-4 flex flex-col gap-5");
  let previous: Message[] = [];

  function reset() {
    clearMath(root);
    root.replaceChildren();
    previous = [];
  }

  // 消息和块按顺序追加，未变化的对象沿用原 DOM，保留展开状态与代码块滚动位置。
  function render(messages: Message[]) {
    messages.forEach((message, i) => {
      const old = previous[i];
      if (old === message) return;
      let row = root.children[i] as HTMLElement;
      if (message.role === "user" || old?.role !== "assistant") {
        const next = message.role === "user" ? userMessage(message) : el("div", "flex flex-col gap-4 pb-4");
        if (row) { clearMath(row); row.replaceWith(next); }
        else root.append(next);
        row = next;
      }
      if (message.role !== "assistant") return;
      const before = old?.role === "assistant" ? old.blocks : [];
      row.querySelector(":scope > button")?.remove();
      message.blocks.forEach((block, j) => {
        if (before[j] === block) return;
        const last = row.children[j] as HTMLElement;
        const prior = before[j];
        // 增量更新不替换 summary，保留键盘焦点、展开状态和正在运行的扫光动画。
        if (prior?.type === "thought" && block.type === "thought" &&
            prior.seconds === undefined && block.seconds === undefined) {
          const article = last.querySelector("article")!;
          if (block.content !== prior.content) article.innerHTML = renderMarkdown(block.content);
          return;
        }
        if (prior?.type === "text" && block.type === "text" && prior.streaming && block.streaming) {
          if (block.content !== prior.content) last.innerHTML = renderMarkdown(block.content);
          return;
        }
        const node = renderBlock(block, onResume);
        if (!last) { row.append(node); return; }
        if (node instanceof HTMLDetailsElement && last instanceof HTMLDetailsElement && before[j]?.type === block.type) {
          if (last.hasAttribute("data-manual")) {
            node.dataset.manual = "";
            node.open = last.open;
          }
        }
        clearMath(last);
        last.replaceWith(node);
      });
      trim(row, message.blocks.length);
      if (message.complete) {
        const text = message.blocks.filter(b => b.type === "text").map(b => b.content).join("\n\n");
        if (text) row.append(copyButton(text));
      }
    });
    trim(root, messages.length);
    previous = messages;
  }

  function trim(parent: Element, count: number) {
    while (parent.children.length > count) {
      const last = parent.lastElementChild as HTMLElement;
      clearMath(last);
      last.remove();
    }
  }

  function setMarkdown(text: string) {
    reset();
    root.append(markdown(text));
  }

  return { root, render, reset, setMarkdown };
}
