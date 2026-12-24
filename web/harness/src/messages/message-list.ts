import { el } from "../dom";
import { clearMath } from "../markdown";
import { copyButton } from "../ui";
import { renderInterruptBlock } from "./interrupt-block";
import {
  createMarkdownView,
  renderTextBlock,
  updateStreamingTextBlock,
} from "./text-block";
import {
  renderThoughtBlock,
  updateStreamingThoughtBlock,
} from "./thought-block";
import { renderToolBlock } from "./tool-block";
import type { AssistantMessage, Block, Message, MessageGroup } from "./types";
import { renderUserBubble } from "./user-bubble";

function renderBlock(block: Block, onResume: () => void): HTMLElement {
  switch (block.type) {
    case "text":
      return renderTextBlock(block);
    case "thought":
      return renderThoughtBlock(block);
    case "tool":
      return renderToolBlock(block);
    case "interrupt":
      return renderInterruptBlock(block, onResume);
  }
}

function createReplyCopyButton(message: AssistantMessage): HTMLButtonElement | null {
  if (!message.complete) return null;
  const text = message.blocks
    .filter((block) => block.type === "text")
    .map((block) => block.content)
    .join("\n\n");
  if (!text) return null;

  const button = copyButton(text);
  button.setAttribute("data-copy-reply", "");
  return button;
}

function renderMessageStatic(message: Message, onResume: () => void): HTMLDivElement {
  if (message.role === "user") {
    return renderUserBubble(message);
  }

  const row = el("div", "flex flex-col gap-4 pb-4");
  for (const block of message.blocks) {
    row.append(renderBlock(block, onResume));
  }
  const replyCopy = createReplyCopyButton(message);
  if (replyCopy) {
    row.append(replyCopy);
  }
  return row;
}

export function createSessionMessages(onResume: () => void) {
  const root = el("section", "w-full max-w-180 min-w-0 h-fit py-6 px-4 flex flex-col gap-5");
  let previous: Message[] = [];

  function reset(): void {
    clearMath(root);
    root.replaceChildren();
    previous = [];
  }

  function trim(parent: Element, count: number): void {
    while (parent.children.length > count) {
      const last = parent.lastElementChild as HTMLElement;
      clearMath(last);
      last.remove();
    }
  }

  /**
   * 增量渲染消息列表：
   * 消息和块按顺序追加，未变化的对象沿用原 DOM，保留展开状态、扫光动画与代码块滚动位置。
   */
  function render(messages: Message[]): void {
    messages.forEach((message, i) => {
      const old = previous[i];
      if (old === message) return;

      let row = root.children[i] as HTMLElement | undefined;
      if (!row || message.role === "user" || old?.role !== "assistant") {
        const next =
          message.role === "user"
            ? renderUserBubble(message)
            : el("div", "flex flex-col gap-4 pb-4");
        if (row) {
          clearMath(row);
          row.replaceWith(next);
        } else {
          root.append(next);
        }
        row = next;
      }

      if (message.role !== "assistant") return;
      const assistantRow = row;

      const beforeBlocks = old?.role === "assistant" ? old.blocks : [];
      assistantRow.querySelector(":scope > [data-copy-reply]")?.remove();

      message.blocks.forEach((block, j) => {
        if (beforeBlocks[j] === block) return;

        const existing = assistantRow.children[j] as HTMLElement | undefined;
        const prior = beforeBlocks[j];

        // 流式思考：原地更新正文，不替换 <details>，保留展开状态和扫光动画
        if (
          existing &&
          prior?.type === "thought" &&
          block.type === "thought" &&
          prior.seconds === undefined &&
          block.seconds === undefined
        ) {
          if (block.content !== prior.content) {
            updateStreamingThoughtBlock(existing, block.content);
          }
          return;
        }

        // 流式正文：原地更新 Markdown，不替换节点
        if (
          existing &&
          prior?.type === "text" &&
          block.type === "text" &&
          prior.streaming &&
          block.streaming
        ) {
          if (block.content !== prior.content) {
            updateStreamingTextBlock(existing, block.content);
          }
          return;
        }

        const nextNode = renderBlock(block, onResume);
        if (!existing) {
          assistantRow.append(nextNode);
          return;
        }

        // 用户手动展开/收起过的折叠块，在状态切换时继承他的选择
        if (
          nextNode instanceof HTMLDetailsElement &&
          existing instanceof HTMLDetailsElement &&
          prior?.type === block.type &&
          existing.hasAttribute("data-manual")
        ) {
          nextNode.dataset.manual = "";
          nextNode.open = existing.open;
        }

        clearMath(existing);
        existing.replaceWith(nextNode);
      });

      trim(assistantRow, message.blocks.length);

      const replyCopy = createReplyCopyButton(message);
      if (replyCopy) {
        assistantRow.append(replyCopy);
      }
    });

    trim(root, messages.length);
    previous = messages;
  }

  /** 按分组静态展示组件样本（用于样式锻造台的「全部组件总览」及单组件子页） */
  function renderGroups(groups: MessageGroup[]): void {
    reset();

    for (const group of groups) {
      const heading = el(
        "h3",
        "text-xs font-medium text-muted-foreground border-b border-foreground/10 pb-2",
        group.title
      );
      const list = el("div", "flex flex-col gap-5");
      for (const message of group.messages) {
        list.append(renderMessageStatic(message, onResume));
      }
      root.append(el("div", "flex flex-col gap-4 mb-4", heading, list));
    }
  }

  /** 直接渲染整篇静态 Markdown 样例 */
  function setMarkdown(text: string): void {
    reset();
    root.append(createMarkdownView(text));
  }

  return { root, render, renderGroups, reset, setMarkdown };
}
