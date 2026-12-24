/** 引用其他会话的标题文本：渲染时查一次，会话列表变化后原地刷新 */
import { el } from "../dom";

export type TitleLookup = (sessionId: string) => string | undefined;

/** 会话 ID 形如 `日期_时间_uuid`，取 uuid 前 8 位 */
export const shortSessionId = (id: string): string => id.slice(16, 24) || id;

export function sessionLabel(
  id: string,
  fallback: string,
  titleOf: TitleLookup,
  className: string
): HTMLSpanElement {
  const label = el("span", className, titleOf(id) || fallback);
  label.dataset.sessionTitle = id;
  label.dataset.fallback = fallback;
  return label;
}

export function refreshSessionLabels(root: HTMLElement, titleOf: TitleLookup): void {
  for (const label of root.querySelectorAll<HTMLElement>("[data-session-title]")) {
    const text = titleOf(label.dataset.sessionTitle!) || label.dataset.fallback!;
    if (label.textContent !== text) label.textContent = text;
  }
}
