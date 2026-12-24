import { el } from "./dom";
import { Check, Copy, X, createElement, type IconNode } from "lucide";

export function icon(source: IconNode, className = "size-4"): SVGElement {
  return createElement(source, { class: className });
}

export function iconButton(source: IconNode, title: string): HTMLButtonElement {
  const button = el(
    "button",
    "flex size-8 shrink-0 items-center justify-center rounded-lg text-muted-foreground cursor-pointer transition-colors hover:bg-foreground/5 hover:text-foreground data-active:bg-foreground/10 data-active:text-foreground disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent disabled:hover:text-muted-foreground",
    icon(source)
  );
  button.type = "button";
  button.title = title;
  return button;
}

export function copyButton(text: string): HTMLButtonElement {
  const button = iconButton(Copy, "复制");
  let resetTimer: number | undefined;

  button.addEventListener("click", async () => {
    window.clearTimeout(resetTimer);
    try {
      await navigator.clipboard.writeText(text);
      button.replaceChildren(icon(Check));
      button.title = "已复制";
    } catch {
      button.replaceChildren(icon(X));
      button.title = "复制失败，请检查剪贴板权限";
    }
    resetTimer = window.setTimeout(() => {
      button.replaceChildren(icon(Copy));
      button.title = "复制";
    }, 1600);
  });

  return button;
}
