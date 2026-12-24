/** 消息流顶部的 System Prompt 折叠卡片；由会话 meta 驱动，不属于消息列表 */
import { ChevronRight, ScrollText } from "lucide";
import { el } from "../dom";
import { clearMath } from "../markdown";
import { icon } from "../ui";
import { createMarkdownView } from "./text-block";

export function createSystemPromptCard() {
  const preview = el("span", "min-w-0 flex-1 truncate text-xs");
  preview.dataset.whenClosed = "";
  const collapseHint = el("span", "flex-1 text-xs", "收起");
  collapseHint.dataset.whenOpen = "";
  const chevron = icon(ChevronRight, "size-3.5 shrink-0 transition-transform");
  chevron.setAttribute("data-chevron", "");

  const summary = el(
    "summary",
    "flex items-center gap-2 text-sm cursor-pointer text-muted-foreground hover:text-foreground",
    icon(ScrollText, "size-4 shrink-0"),
    el("span", "shrink-0 font-medium text-foreground", "System Prompt"),
    preview,
    collapseHint,
    chevron
  );
  const body = el("div", "mt-2 max-h-96 overflow-auto");
  const root = el(
    "details",
    "message-detail rounded-xl border border-foreground/10 bg-sidebar/50 px-4 py-3",
    summary,
    body
  );
  root.setAttribute("data-system-prompt", "");
  root.hidden = true;

  let current = "";

  /** 首次展开才渲染：此时节点必在文档中，公式能被排版 */
  function fill(): void {
    if (root.open && current && !body.firstChild) {
      body.append(createMarkdownView(current, { breaks: true, math: false }));
    }
  }
  root.addEventListener("toggle", fill);

  /** 内容未变时不动节点，保留展开与滚动位置 */
  function set(prompt: string): void {
    const next = prompt.trim() ? prompt : "";
    if (next === current) return;
    current = next;
    clearMath(body);
    body.replaceChildren();
    root.hidden = !current;
    preview.textContent = current.trim().split("\n")[0];
    fill();
  }

  /** 切换会话：收起并清空 */
  function reset(): void {
    root.open = false;
    set("");
  }

  return { root, set, reset };
}
