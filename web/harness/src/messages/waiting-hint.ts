/** 首个输出块到达前的占位行；版式与思考块标题一致，替换时不跳动 */
import { Lightbulb } from "lucide";
import { el } from "../dom";
import { icon } from "../ui";

export function renderWaitingHint(): HTMLDivElement {
  const hint = el(
    "div",
    "flex items-center gap-2 text-sm text-muted-foreground",
    icon(Lightbulb, "size-4 shrink-0 animate-pulse motion-reduce:animate-none"),
    el("span", "thinking", "等待响应…")
  );
  hint.setAttribute("data-waiting", "");
  hint.setAttribute("role", "status");
  return hint;
}
