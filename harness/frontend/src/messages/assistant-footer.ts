/** 回复底栏：左侧复制按钮，右侧模型与 Provider 标识 */
import { el } from "../dom";
import { copyButton } from "../ui";
import { usageDetail, usageSummary } from "../usage";
import type { AssistantMessage } from "./types";

export function extractReplyCopyText(message: AssistantMessage): string | null {
  if (!message.complete) return null;
  const text = message.blocks
    .filter((block) => block.type === "text")
    .map((block) => block.content)
    .join("\n\n");
  if (!text.trim()) return null;
  return text;
}

function replyCopyButton(message: AssistantMessage): HTMLButtonElement | null {
  const text = extractReplyCopyText(message);
  if (!text) return null;

  const button = copyButton(text);
  button.setAttribute("data-copy-reply", "");
  // 让图标与正文左缘对齐
  button.classList.add("-ml-2");
  return button;
}

/** 仍在生成、或两项内容都没有时返回 null */
export function renderAssistantFooter(message: AssistantMessage): HTMLElement | null {
  if (message.streaming) return null;
  const copy = replyCopyButton(message);
  const { usage } = message;
  const summary = usage ? usageSummary(usage) : "";
  if (!copy && !summary) return null;

  const footer = el("div", "flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-muted-foreground");
  footer.setAttribute("data-assistant-footer", "");
  if (copy) footer.append(copy);
  if (usage && summary) {
    const stats = el("span", "min-w-0 flex-1 select-text break-words tabular-nums", summary);
    stats.setAttribute("data-usage", "");
    stats.title = usageDetail(usage);
    footer.append(stats);
  }
  return footer;
}
