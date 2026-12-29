import { el } from "../dom";
import { formatFileBadge } from "../file-badge";
import { copyButton } from "../ui";
import { createRewindControl } from "./rewind-control";
import { createMarkdownView } from "./text-block";
import type { UserMessage } from "./types";

export function renderUserBubble(message: UserMessage, onRewind: () => void): HTMLDivElement {
  const row = el("div", "group flex flex-col items-end gap-1.5");

  // 统一紧凑矩形附件卡片（图片、PDF、音视频、文本代码零分支同一套 DOM）
  if (message.assets?.length) {
    const cards = el("div", "flex max-w-[85%] flex-wrap justify-end gap-1.5");
    for (const asset of message.assets) {
      const badge = el(
        "span",
        "inline-flex h-5 shrink-0 items-center justify-center rounded bg-sidebar px-1.5 font-mono text-[10px] font-semibold tracking-wide text-muted-foreground",
        formatFileBadge(asset.name)
      );
      badge.dataset.fileBadge = "";
      const name = el("span", "min-w-0 truncate text-xs text-foreground", asset.name);
      const link = el(
        "a",
        "inline-flex max-w-56 items-center gap-2 rounded-lg border border-foreground/15 bg-background px-2.5 py-1.5 no-underline transition-colors hover:border-foreground/30 hover:bg-sidebar",
        badge,
        name
      );
      link.href = asset.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.title = asset.name;
      link.dataset.userAsset = "";
      cards.append(link);
    }
    row.append(cards);
  }

  // 文本气泡
  if (message.content) {
    const bubble = el(
      "div",
      "user-bubble min-w-0 max-w-[85%] rounded-2xl bg-sidebar px-4 py-2.5",
      createMarkdownView(message.content, { breaks: true, math: false })
    );
    row.append(bubble);
  }

  // 悬停操作栏：回溯 + 复制（纯附件无文字时不显示文字复制按钮）
  const actions = el(
    "div",
    "flex gap-0.5 opacity-0 group-hover:opacity-100 focus-within:opacity-100 has-[[data-rewind][hidden]]:opacity-100 transition-opacity",
    createRewindControl(onRewind),
    ...(message.content ? [copyButton(message.content)] : [])
  );
  row.append(actions);

  return row;
}
