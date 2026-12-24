import { CircleAlert, CirclePause, CircleStop, type IconNode } from "lucide";
import { el } from "../dom";
import { icon } from "../ui";
import type { InterruptBlock } from "./types";

const INTERRUPT_META: Record<
  InterruptBlock["reason"],
  { icon: IconNode; title: string; actionLabel: string; isError?: boolean }
> = {
  stopped: {
    icon: CircleStop,
    title: "已停止",
    actionLabel: "继续执行",
  },
  max_steps: {
    icon: CirclePause,
    title: "已达到最大执行步数",
    actionLabel: "继续执行",
  },
  error: {
    icon: CircleAlert,
    title: "请求失败",
    actionLabel: "重试",
    isError: true,
  },
};

export function renderInterruptBlock(
  block: InterruptBlock,
  onResume: () => void
): HTMLDivElement {
  const meta = INTERRUPT_META[block.reason];

  const symbol = icon(
    meta.icon,
    meta.isError ? "size-4 shrink-0 text-red-600" : "size-4 shrink-0"
  );

  const info = el("div", "flex-1 min-w-0 wrap-anywhere", meta.title);
  if (block.detail) {
    info.append(el("div", "text-xs", block.detail));
  }

  const actionButton = el(
    "button",
    "shrink-0 rounded-lg border border-foreground/10 bg-background px-3 py-1.5 text-xs text-foreground cursor-pointer hover:bg-sidebar transition-colors disabled:cursor-wait disabled:opacity-50",
    meta.actionLabel
  );
  actionButton.type = "button";
  actionButton.addEventListener("click", () => {
    // 防连点；请求被拒时稍后恢复可点
    actionButton.disabled = true;
    window.setTimeout(() => (actionButton.disabled = false), 2000);
    onResume();
  });

  return el(
    "div",
    "flex items-center gap-3 border-y border-foreground/10 py-3 text-sm text-muted-foreground",
    symbol,
    info,
    actionButton
  );
}
