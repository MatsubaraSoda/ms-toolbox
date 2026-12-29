import { createContextRing } from "./context-ring";
import { el } from "./dom";
import { formatFileBadge } from "./file-badge";
import { icon, iconButton } from "./ui";
import { Paperclip, ArrowUp, Square, X } from "lucide";
import type { ComposerDraft } from "./drafts";
import type { UploadFile } from "./protocol";

export interface ComposerCallbacks {
  onInput: (text: string) => void;
  /** 返回调用时所在会话的写入器，避免异步读取期间切换会话串台 */
  onAttach: () => (files: UploadFile[]) => void;
  onRemoveFile: (index: number) => void;
  onSend: () => void;
  /** 附件前置快速校验被拒或读取失败 */
  onRejectFile: (message: string) => void;
  onStop: () => void;
}

/** 与后端 media.MAX_FILE_BYTES 对齐的单文件体积硬上限（20 MiB） */
export const MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024;

function readFile(file: File): Promise<UploadFile> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () =>
      resolve({
        name: file.name || (file.type.startsWith("image/") || !file.type ? "image.png" : "attachment"),
        data_url: String(reader.result),
      });
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

function hasDraggedFiles(event: DragEvent): boolean {
  return Boolean(event.dataTransfer?.types && [...event.dataTransfer.types].includes("Files"));
}

/** 输入框永不 disabled：内容完全由会话草稿驱动 */
export function createComposer(callbacks: ComposerCallbacks) {
  const root = el(
    "div",
    "w-full max-w-180 flex flex-col rounded-2xl border border-foreground/15 focus-within:border-foreground/25 data-[dragover=true]:border-foreground/35 data-[dragover=true]:ring-2 data-[dragover=true]:ring-foreground/15 data-[dragover=true]:bg-sidebar/50 transition-colors"
  );
  const previews = el("div", "flex flex-wrap gap-1.5 px-4 pt-3 empty:hidden");

  const textarea = el(
    "textarea",
    "field-sizing-content max-h-48 w-full resize-none px-4 pt-4 pb-2 outline-none overflow-y-auto scrollbar-thin scrollbar-thumb-transparent hover:scrollbar-thumb-muted-foreground/35"
  );
  textarea.placeholder = "输入内容...";

  const picker = el("input");
  picker.type = "file";
  picker.multiple = true;
  picker.hidden = true;

  const attachmentButton = iconButton(Paperclip, "添加附件");
  const roundClass =
    "flex size-8 shrink-0 items-center justify-center rounded-full cursor-pointer transition-colors disabled:cursor-wait disabled:opacity-40";
  const stopButton = el("button", `${roundClass} border border-foreground/15 hover:bg-foreground/5`, icon(Square, "size-3 fill-current"));
  stopButton.type = "button";
  stopButton.title = "停止";
  stopButton.hidden = true;
  const sendButton = el("button", `${roundClass} bg-muted-foreground text-background hover:bg-foreground`, icon(ArrowUp));
  sendButton.type = "button";

  async function attach(list: Iterable<File>) {
    const accepted: File[] = [];
    let emptyRejected = false;
    let tooLargeRejected = false;

    for (const file of list) {
      if (file.size === 0) {
        emptyRejected = true;
        continue;
      }
      if (file.size > MAX_ATTACHMENT_BYTES) {
        tooLargeRejected = true;
        continue;
      }
      accepted.push(file);
    }

    if (emptyRejected) callbacks.onRejectFile("附件不能为空文件");
    if (tooLargeRejected) callbacks.onRejectFile("附件大小不能超过 20MB");
    if (!accepted.length) return;

    const add = callbacks.onAttach();
    try {
      add(await Promise.all(accepted.map(readFile)));
    } catch {
      callbacks.onRejectFile("附件读取失败，请重试");
    }
  }

  attachmentButton.addEventListener("click", () => picker.click());
  picker.addEventListener("change", async () => {
    await attach(picker.files ?? []);
    picker.value = "";
  });
  textarea.addEventListener("paste", (event) => {
    const files = [...(event.clipboardData?.files ?? [])];
    if (!files.length) return;
    event.preventDefault();
    void attach(files);
  });

  // 拖拽热区严格锁定在 composer.root；计数器与 relatedTarget 协同避免子元素进出闪烁
  let dragDepth = 0;
  const setDragOver = (active: boolean) => {
    if (active) root.dataset.dragover = "true";
    else delete root.dataset.dragover;
  };
  root.addEventListener("dragenter", (event) => {
    if (!hasDraggedFiles(event)) return;
    event.preventDefault();
    dragDepth += 1;
    setDragOver(true);
  });
  root.addEventListener("dragover", (event) => {
    if (!hasDraggedFiles(event)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
    setDragOver(true);
  });
  root.addEventListener("dragleave", (event) => {
    if (!hasDraggedFiles(event) && !root.dataset.dragover) return;
    dragDepth = Math.max(0, dragDepth - 1);
    const next = event.relatedTarget as Node | null;
    if (dragDepth === 0 || (next !== null && !root.contains(next))) {
      dragDepth = 0;
      setDragOver(false);
    }
  });
  root.addEventListener("drop", (event) => {
    dragDepth = 0;
    setDragOver(false);
    const files = [...(event.dataTransfer?.files ?? [])];
    if (!files.length) return;
    event.preventDefault();
    void attach(files);
  });

  textarea.addEventListener("input", () => callbacks.onInput(textarea.value));
  sendButton.addEventListener("click", () => callbacks.onSend());
  textarea.addEventListener("keydown", (event) => {
    // Shift+Enter 换行走浏览器默认行为
    if (event.key !== "Enter" || event.shiftKey) return;
    // 输入法选词回车不发送；keyCode 229 兼容 Safari
    if (event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    callbacks.onSend();
  });

  let stopTimer: number | undefined;
  stopButton.addEventListener("click", () => {
    stopButton.disabled = true;
    stopTimer = window.setTimeout(() => (stopButton.disabled = false), 3000);
    callbacks.onStop();
  });

  let files: UploadFile[] | null = null;

  function render(draft: ComposerDraft, running: boolean) {
    if (textarea.value !== draft.text) textarea.value = draft.text;
    if (stopButton.hidden === running) {
      window.clearTimeout(stopTimer);
      stopButton.disabled = false;
      stopButton.hidden = !running;
    }
    sendButton.title = running ? "加入队列 (Enter)" : "发送 (Enter)";
    if (files === draft.files) return;
    files = draft.files;
    previews.replaceChildren(
      ...files.map((file, index) => {
        const badge = el(
          "span",
          "inline-flex h-5 shrink-0 items-center justify-center rounded bg-sidebar px-1.5 font-mono text-[10px] font-semibold tracking-wide text-muted-foreground",
          formatFileBadge(file.name)
        );
        badge.dataset.fileBadge = "";
        const name = el("span", "min-w-0 truncate text-xs text-foreground", file.name);
        const remove = el(
          "button",
          "flex size-5 shrink-0 items-center justify-center rounded text-muted-foreground cursor-pointer transition-colors hover:bg-foreground/10 hover:text-foreground",
          icon(X, "size-3")
        );
        remove.type = "button";
        remove.title = `移除 ${file.name}`;
        remove.addEventListener("click", () => callbacks.onRemoveFile(index));
        const card = el(
          "div",
          "inline-flex max-w-60 items-center gap-2 rounded-lg border border-foreground/15 bg-background py-1.5 pl-2.5 pr-1.5",
          badge,
          name,
          remove
        );
        card.title = file.name;
        card.dataset.draftFile = "";
        return card;
      })
    );
  }

  const contextRing = createContextRing();
  const actions = el("div", "ml-auto flex items-center gap-2", contextRing.root, stopButton, sendButton);
  root.append(previews, textarea, el("div", "flex items-center px-2 pb-2", attachmentButton, actions), picker);

  return { root, render, setContext: contextRing.render };
}
