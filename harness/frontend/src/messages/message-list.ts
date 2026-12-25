import { el } from "../dom";
import type { RetryState, SessionSummary } from "../protocol";
import { renderWaitingHint, setWaitingText } from "./waiting-hint";
import { clearMath } from "../markdown";
import { renderAssistantFooter } from "./assistant-footer";
import { renderInterruptBlock } from "./interrupt-block";
import { renderNotificationCard } from "./notification-card";
import { REWIND_TITLE } from "./rewind-control";
import { refreshSessionLabels, type TitleLookup } from "./session-title";
import { createSystemPromptCard } from "./system-prompt-card";
import {
  renderTextBlock,
  updateStreamingTextBlock,
} from "./text-block";
import {
  renderThoughtBlock,
  updateStreamingThoughtBlock,
} from "./thought-block";
import { renderToolBlock, updateToolBlock, type ToolBlockContext } from "./tool-block";
import type { Block, Message } from "./types";
import { renderUserBubble } from "./user-bubble";

export interface MessageCallbacks {
  onResume: () => void;
  onRewind: (index: number) => void;
  onOpenSession: (id: string) => void;
}

function renderBlock(block: Block, onResume: () => void, context: ToolBlockContext): HTMLElement {
  switch (block.type) {
    case "text":
      return renderTextBlock(block);
    case "thought":
      return renderThoughtBlock(block);
    case "tool":
      return renderToolBlock(block, context);
    case "interrupt":
      return renderInterruptBlock(block, onResume, context);
  }
}

/** 运行中的末条回复是否正在等模型：没有运行中的工具、没有正在吐字的块、也未中断 */
export function isAwaitingModel(message: Message | undefined, running: boolean): boolean {
  if (!running || message?.role !== "assistant") return false;
  if (message.blocks.at(-1)?.type === "interrupt") return false;
  return !message.blocks.some((block) =>
    block.type === "tool"
      ? block.status === "streaming" || block.status === "running"
      : "streaming" in block && block.streaming
  );
}

export function createSessionMessages({ onResume, onRewind, onOpenSession }: MessageCallbacks) {
  const root = el("section", "w-full max-w-180 min-w-0 h-fit py-6 px-4 flex flex-col gap-5");
  // System Prompt 卡片独立于消息行：list 的子元素下标必须与 ui_index 一一对应
  const systemPrompt = createSystemPromptCard();
  const list = el("div", "flex min-w-0 flex-col gap-5");
  root.append(systemPrompt.root, list);
  let titles = new Map<string, string>();
  const titleOf: TitleLookup = (id) => titles.get(id);
  const toolContext: ToolBlockContext = { titleOf, onOpenSession };

  /** 子会话改名只原地刷新标题文本，不重建节点 */
  function setSessions(sessions: SessionSummary[]): void {
    titles = new Map(sessions.map((s) => [s.id, s.title]));
    refreshSessionLabels(root, titleOf);
  }
  let previous: Message[] = [];
  let running = false;
  let retry: RetryState | null = null;

  /** 等待模型期间，在末条回复底部显示提示 */
  function syncWaiting(): void {
    let hint = list.querySelector("[data-waiting]");
    if (!isAwaitingModel(previous.at(-1), running)) {
      hint?.remove();
      return;
    }
    if (hint?.parentElement !== list.lastElementChild) {
      hint?.remove();
      hint = list.lastElementChild!.appendChild(renderWaitingHint());
    }
    setWaitingText(hint!, retry);
  }

  function setRetry(value: RetryState | null): void {
    retry = value;
    syncWaiting();
  }

  /** 运行中禁用回溯并收起未决的确认 */
  function setRunning(value: boolean): void {
    running = value;
    syncWaiting();
    for (const button of root.querySelectorAll<HTMLButtonElement>("[data-rewind]")) {
      button.disabled = value;
      button.title = value ? "运行中无法回溯，请先停止" : REWIND_TITLE;
      if (value) button.hidden = false;
    }
    if (!value) return;
    for (const panel of root.querySelectorAll<HTMLElement>("[data-rewind-confirm]")) panel.hidden = true;
  }

  function reset(): void {
    clearMath(list);
    list.replaceChildren();
    systemPrompt.reset();
    previous = [];
    retry = null;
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

      let row = list.children[i] as HTMLElement | undefined;
      if (!row || message.role !== "assistant" || old?.role !== "assistant") {
        const next =
          message.role === "user"
            ? renderUserBubble(message, () => onRewind(i))
            : message.role === "notification"
              ? renderNotificationCard(
                  message,
                  () => onOpenSession(message.childSessionId),
                  () => onRewind(i),
                  titleOf
                )
              : el("div", "flex min-w-0 flex-col gap-4 pb-4");
        if (row) {
          clearMath(row);
          row.replaceWith(next);
        } else {
          list.append(next);
        }
        row = next;
      }

      if (message.role !== "assistant") return;
      const assistantRow = row;

      const beforeBlocks = old?.role === "assistant" ? old.blocks : [];
      // 附加节点先摘除：行内子元素下标须与块一一对应
      assistantRow.querySelector(":scope > [data-assistant-footer]")?.remove();
      assistantRow.querySelector(":scope > [data-waiting]")?.remove();

      message.blocks.forEach((block, j) => {
        if (beforeBlocks[j] === block) return;

        const existing = assistantRow.children[j] as HTMLElement | undefined;
        const prior = beforeBlocks[j];

        // 流式思考：原地更新正文，不替换 <details>，保留展开状态和扫光动画
        if (
          existing &&
          prior?.type === "thought" &&
          block.type === "thought" &&
          prior.streaming &&
          block.streaming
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

        // 同一次工具调用：从参数生成到终态始终原地更新，保留展开状态与滚动位置
        if (
          existing &&
          prior?.type === "tool" &&
          block.type === "tool" &&
          (!prior.callId || !block.callId || prior.callId === block.callId)
        ) {
          updateToolBlock(existing as HTMLDetailsElement, block, toolContext);
          return;
        }

        const nextNode = renderBlock(block, onResume, toolContext);
        if (!existing) {
          assistantRow.append(nextNode);
          return;
        }

        // 用户手动展开/收起过的折叠块，在状态切换时继承他的选择
        if (
          nextNode instanceof HTMLDetailsElement &&
          existing instanceof HTMLDetailsElement &&
          prior?.type === block.type &&
          block.type !== "tool" &&
          existing.hasAttribute("data-manual")
        ) {
          nextNode.dataset.manual = "";
          nextNode.open = existing.open;
        }

        clearMath(existing);
        existing.replaceWith(nextNode);
      });

      trim(assistantRow, message.blocks.length);

      const footer = renderAssistantFooter(message);
      if (footer) assistantRow.append(footer);
    });

    trim(list, messages.length);
    previous = messages;
    setRunning(running);
  }

  return { root, render, reset, setRunning, setRetry, setSessions, setSystemPrompt: systemPrompt.set };
}
