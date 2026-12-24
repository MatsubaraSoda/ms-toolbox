import { ChevronRight, Lightbulb } from "lucide";
import { el } from "../dom";
import { renderMarkdown } from "../markdown";
import { icon } from "../ui";
import { createMarkdownView } from "./text-block";
import type { ThoughtBlock } from "./types";

export function renderThoughtBlock(block: ThoughtBlock): HTMLDetailsElement {
  const isRunning = block.streaming === true;

  // 折叠标题栏：灯泡图标 + 状态文案 + 折叠箭头
  const summary = el(
    "summary",
    "flex items-center gap-2 text-sm cursor-pointer text-muted-foreground hover:text-foreground"
  );
  const label = el(
    "span",
    isRunning ? "thinking" : "",
    isRunning
      ? "正在思考…"
      : block.seconds === undefined
        ? "已思考"
        : `已思考 ${block.seconds} 秒`
  );
  const chevron = icon(ChevronRight, "size-3.5 shrink-0 transition-transform");
  chevron.setAttribute("data-chevron", "");
  summary.append(icon(Lightbulb, "size-4 shrink-0"), label, chevron);

  // 折叠正文区：左边框 + Markdown 内容
  const markdownNode = createMarkdownView(block.content, { streaming: isRunning });
  markdownNode.setAttribute("data-thought-body", "");

  const body = el(
    "div",
    "mt-3 ml-2 pl-4 border-l-2 border-foreground/10 text-muted-foreground",
    markdownNode
  );

  // 外层折叠容器
  const details = el("details", "message-detail", summary, body);
  // 用户手动展开/收起后打标记，流式结束时不再强制覆盖展开状态
  summary.addEventListener("click", () => {
    details.dataset.manual = "";
  });

  return details;
}

/** 原地更新正在思考中的正文，不打断扫光动画与展开状态 */
export function updateStreamingThoughtBlock(
  details: HTMLElement,
  content: string
): void {
  const body = details.querySelector<HTMLElement>("[data-thought-body]");
  if (body) {
    body.innerHTML = renderMarkdown(content);
  }
}
