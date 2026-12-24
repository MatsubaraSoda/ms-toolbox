/** 顶部轻量提示，自动消失；同文案不重复堆叠 */
import { el } from "./dom";

export function createToaster() {
  const root = el("div", "pointer-events-none fixed inset-x-0 top-14 z-50 flex flex-col items-center gap-2 px-4");
  root.setAttribute("role", "status");
  document.body.append(root);
  const active = new Set<string>();

  return (message: string) => {
    if (active.has(message)) return;
    active.add(message);
    const node = el(
      "div",
      "max-w-120 rounded-xl border border-foreground/10 bg-background px-4 py-2 text-sm text-red-700 shadow-lg wrap-anywhere",
      message
    );
    root.append(node);
    window.setTimeout(() => {
      node.remove();
      active.delete(message);
    }, 4000);
  };
}