import { Undo2 } from "lucide";
import { el } from "../dom";
import { copyButton, iconButton } from "../ui";
import type { UserMessage } from "./types";

export function renderUserBubble(message: UserMessage): HTMLDivElement {
  const row = el("div", "group flex flex-col items-end gap-1");

  // 图片附件（如果有）
  for (const asset of message.assets ?? []) {
    const img = el("img", "max-w-[80%] max-h-60 rounded-xl border border-foreground/10");
    img.src = asset.url;
    img.alt = asset.name;
    row.append(img);
  }

  // 文本气泡
  if (message.content) {
    const bubble = el(
      "div",
      "max-w-[85%] rounded-2xl bg-sidebar px-4 py-2.5 text-sm leading-6 whitespace-pre-wrap wrap-anywhere",
      message.content
    );
    row.append(bubble);
  }

  // 悬停操作栏：回溯 + 复制
  const rewindButton = iconButton(Undo2, "回溯到此处（尚未接入）");
  rewindButton.disabled = true;

  const actions = el(
    "div",
    "flex gap-0.5 opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity",
    rewindButton,
    copyButton(message.content)
  );
  row.append(actions);

  return row;
}
