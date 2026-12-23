import { el } from "./dom";
import { createElement, type IconNode } from "lucide";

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
