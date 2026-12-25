import { Bot, ChevronRight } from "lucide";
import { el } from "../dom";
import { icon } from "../ui";
import { createRewindControl } from "./rewind-control";
import { sessionLabel, shortSessionId, type TitleLookup } from "./session-title";
import { createMarkdownView } from "./text-block";
import type { NotificationMessage, NotificationStatus } from "./types";

const STATUS: Record<NotificationStatus, { label: string; tone: string }> = {
  completed: { label: "完成", tone: "bg-green-600/10 text-green-800" },
  handoff: { label: "已交接", tone: "bg-sky-600/10 text-sky-800" },
  max_steps: { label: "达最大步数", tone: "bg-amber-500/15 text-amber-800" },
  stopped: { label: "已停止", tone: "bg-foreground/10 text-muted-foreground" },
  error: { label: "出错", tone: "bg-red-600/10 text-red-700" },
};

export function renderNotificationCard(
  message: NotificationMessage,
  onOpen: () => void,
  onRewind: () => void,
  titleOf: TitleLookup
): HTMLDivElement {
  const status = STATUS[message.status] ?? STATUS.error;
  const badge = el("span", `rounded-full px-2 py-0.5 text-xs ${status.tone}`, status.label);
  badge.dataset.notificationStatus = message.status;
  const open = el(
    "button",
    "shrink-0 rounded-lg border border-foreground/10 bg-background px-2.5 py-1 text-xs cursor-pointer hover:bg-sidebar transition-colors",
    "查看子会话"
  );
  open.type = "button";
  open.disabled = !message.childSessionId;
  open.addEventListener("click", onOpen);

  const header = el(
    "div",
    "flex flex-wrap items-center gap-2 text-sm",
    icon(Bot, "size-4 shrink-0 text-muted-foreground"),
    el("span", "font-medium", "后台任务通知"),
    badge,
    sessionLabel(
      message.childSessionId,
      message.childTitle || shortSessionId(message.childSessionId),
      titleOf,
      "min-w-0 flex-1 truncate text-xs text-muted-foreground"
    ),
    createRewindControl(onRewind),
    open
  );

  const chevron = icon(ChevronRight, "size-3.5 shrink-0 transition-transform");
  chevron.setAttribute("data-chevron", "");
  const preview = message.content.trim().split("\n")[0] ?? "";
  // 展开后正文首行即预览内容，摘要换成收起提示
  const closedLabel = el("span", "truncate", preview || "查看结论");
  closedLabel.dataset.whenClosed = "";
  const openLabel = el("span", "", "收起结论");
  openLabel.dataset.whenOpen = "";
  const details = el(
    "details",
    "message-detail mt-2",
    el(
      "summary",
      "flex items-center gap-1.5 text-xs cursor-pointer text-muted-foreground hover:text-foreground",
      chevron,
      closedLabel,
      openLabel
    ),
    el("div", "mt-2 max-h-96 overflow-auto", createMarkdownView(message.content))
  );

  return el("div", "rounded-xl border border-foreground/10 bg-sidebar/50 px-4 py-3", header, details);
}