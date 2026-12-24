/** 等待模型输出时的占位行（首字前、工具执行完毕后、自动重试中）；版式与思考块标题一致，替换时不跳动 */
import { Lightbulb } from "lucide";
import { el } from "../dom";
import type { RetryState } from "../protocol";
import { icon } from "../ui";

export function renderWaitingHint(): HTMLDivElement {
  const hint = el(
    "div",
    "flex items-center gap-2 text-sm text-muted-foreground",
    icon(Lightbulb, "size-4 shrink-0 animate-pulse motion-reduce:animate-none"),
    el("span", "thinking")
  );
  hint.setAttribute("data-waiting", "");
  hint.setAttribute("role", "status");
  return hint;
}

export function setWaitingText(hint: Element, retry: RetryState | null): void {
  const text = retry
    ? `网络波动，正在自动重试 (${retry.attempt}/${retry.max_attempts})…`
    : "等待响应…";
  const label = hint.querySelector("span")!;
  // 文案不变时不写 DOM，避免打断扫光动画
  if (label.textContent !== text) label.textContent = text;
}
