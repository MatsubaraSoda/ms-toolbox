import {
  ArrowRight,
  CircleAlert,
  CirclePause,
  CircleStop,
  Forward,
  type IconNode,
} from "lucide";
import { el } from "../dom";
import { icon } from "../ui";
import { sessionLabel, type TitleLookup } from "./session-title";
import type { InterruptBlock } from "./types";

export interface InterruptBlockContext {
  titleOf: TitleLookup;
  onOpenSession: (id: string) => void;
}

type ResumableReason = Exclude<InterruptBlock["reason"], "handoff">;

const INTERRUPT_META: Record<
  ResumableReason,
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

function renderHandoffCard(
  block: Extract<InterruptBlock, { reason: "handoff" }>,
  context: InterruptBlockContext
): HTMLDivElement {
  const fallback = block.nextTitle || block.nextSessionId;
  const targetTitle = block.nextSessionId
    ? sessionLabel(
        block.nextSessionId,
        fallback,
        context.titleOf,
        "min-w-0 truncate font-medium text-sky-950"
      )
    : el("span", "min-w-0 truncate font-medium text-sky-950", fallback || "（未知会话）");

  const info = el(
    "div",
    "min-w-0 flex-1",
    el("div", "font-medium text-sky-950", "已达上下文水位并完成交接，接力会话已就绪"),
    el(
      "div",
      "mt-0.5 flex min-w-0 items-center text-xs text-sky-900/75",
      el("span", "shrink-0", "接力会话："),
      targetTitle
    )
  );

  const leading = el(
    "div",
    "flex min-w-0 basis-52 flex-1 items-start gap-2.5",
    icon(Forward, "mt-0.5 size-4 shrink-0 text-sky-700"),
    info
  );

  const jumpButton = el(
    "button",
    "inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-medium text-white cursor-pointer hover:bg-sky-700 transition-colors disabled:cursor-not-allowed disabled:opacity-50",
    "前往新会话继续",
    icon(ArrowRight, "size-3.5 shrink-0")
  );
  jumpButton.type = "button";
  jumpButton.disabled = !block.nextSessionId;
  jumpButton.addEventListener("click", () => {
    if (block.nextSessionId) context.onOpenSession(block.nextSessionId);
  });

  const card = el(
    "div",
    "flex flex-wrap items-center justify-between gap-3 rounded-xl border border-sky-600/20 bg-sky-50/70 px-4 py-3 text-sm",
    leading,
    jumpButton
  );
  card.dataset.interrupt = "handoff";
  return card;
}

export function renderInterruptBlock(
  block: InterruptBlock,
  onResume: () => void,
  context: InterruptBlockContext
): HTMLDivElement {
  if (block.reason === "handoff") {
    return renderHandoffCard(block, context);
  }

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

  const row = el(
    "div",
    "flex items-center gap-3 border-y border-foreground/10 py-3 text-sm text-muted-foreground",
    symbol,
    info,
    actionButton
  );
  row.dataset.interrupt = block.reason;
  return row;
}
