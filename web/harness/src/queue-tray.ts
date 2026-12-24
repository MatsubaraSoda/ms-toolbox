/** Composer 上方的排队托盘；不进入消息列表 DOM */
import { el } from "./dom";

export interface QueueEntry {
  id: string;
  content: string;
  attachments: number;
  /** 尚未得到服务端确认 */
  sending?: boolean;
}

export function createQueueTray(onWithdraw: (id: string) => void) {
  const root = el(
    "ul",
    "w-full max-w-180 mb-2 max-h-32 shrink-0 overflow-y-auto rounded-xl border border-foreground/10 bg-sidebar/50 divide-y divide-foreground/10 scrollbar-thin"
  );
  root.hidden = true;
  let signature = "";

  function render(entries: QueueEntry[]) {
    const next = JSON.stringify(entries);
    if (next === signature) return;
    signature = next;
    root.hidden = entries.length === 0;
    root.replaceChildren(
      ...entries.map((entry) => {
        const button = el(
          "button",
          "shrink-0 rounded-md px-2 py-0.5 cursor-pointer hover:bg-foreground/5 hover:text-foreground disabled:cursor-default disabled:opacity-50 disabled:hover:bg-transparent",
          "撤回"
        );
        button.type = "button";
        button.disabled = entry.sending === true;
        button.addEventListener("click", () => {
          button.disabled = true;
          // 回执丢失时允许重试
          window.setTimeout(() => (button.disabled = false), 3000);
          onWithdraw(entry.id);
        });
        return el(
          "li",
          "flex items-center gap-2 px-3 py-1.5 text-xs text-muted-foreground",
          el("span", "shrink-0", entry.sending ? "发送中" : "排队中"),
          el("span", "min-w-0 flex-1 truncate text-foreground", entry.content.replace(/\s+/g, " ")),
          ...(entry.attachments ? [el("span", "shrink-0", `${entry.attachments} 个附件`)] : []),
          button
        );
      })
    );
  }

  return { root, render };
}