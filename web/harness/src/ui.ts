import { el } from './dom';
import { createElement, type IconNode } from "lucide";

export function icon(source: IconNode, className = "size-4"): SVGElement {
    return createElement(source, { class: className });
}

export function iconButton(source: IconNode, title: string):
HTMLButtonElement {
    const button = el(
        "button",
        "flex size-8 shrink-0 items-center justify-center text-muted-foreground hover:text-foreground",
        icon(source)
    );
    button.type = "button";
    button.title = title;
    return button;
}