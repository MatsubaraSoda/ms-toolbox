import { el } from "../dom";
import { renderMarkdown, typesetMath } from "../markdown";
import type { TextBlock } from "./types";

const PROSE_CLASS =
  "mathjax-ignore prose prose-neutral prose-sm max-w-none wrap-anywhere";

/** 创建纯 Markdown 富文本节点（供正文块与思考块共用） */
export function createMarkdownView(
  content: string,
  { streaming = false, breaks = false, math = true } = {}
): HTMLDivElement {
  const box = el("div", PROSE_CLASS);
  box.innerHTML = renderMarkdown(content, { breaks, math });

  if (streaming) {
    box.classList.add("streaming");
  } else if (math) {
    typesetMath(box);
  }

  return box;
}

/** 渲染助手正文块 */
export function renderTextBlock(block: TextBlock): HTMLDivElement {
  return createMarkdownView(block.content, { streaming: block.streaming });
}

/** 原地更新流式正文，不替换外层节点 */
export function updateStreamingTextBlock(node: HTMLElement, content: string): void {
  node.innerHTML = renderMarkdown(content);
}
