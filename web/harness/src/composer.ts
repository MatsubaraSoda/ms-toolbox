import { createContextRing } from "./context-ring";
import { el } from "./dom";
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
  /** 粘贴或拖入了不支持的图片格式 */
  onRejectImage: () => void;
  onStop: () => void;
}

/** 后端（Pillow）能解码的光栅格式 */
const ALLOWED_IMAGES = new Set(["image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"]);

function readImage(file: File): Promise<UploadFile> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ name: file.name || "image.png", data_url: String(reader.result) });
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

/** 输入框永不 disabled：内容完全由会话草稿驱动 */
export function createComposer(callbacks: ComposerCallbacks) {
  const root = el(
    "div",
    "w-full max-w-180 flex flex-col rounded-2xl border border-foreground/15 focus-within:border-foreground/25 transition-colors"
  );
  const previews = el("div", "flex flex-wrap gap-2 px-4 pt-3 empty:hidden");

  const textarea = el(
    "textarea",
    "field-sizing-content max-h-48 w-full resize-none px-4 pt-4 pb-2 outline-none overflow-y-auto scrollbar-thin scrollbar-thumb-transparent hover:scrollbar-thumb-muted-foreground/35"
  );
  textarea.placeholder = "输入内容...";

  const picker = el("input");
  picker.type = "file";
  picker.accept = [...ALLOWED_IMAGES].join(",");
  picker.multiple = true;
  picker.hidden = true;

  const attachmentButton = iconButton(Paperclip, "添加图片");
  const roundClass =
    "flex size-8 shrink-0 items-center justify-center rounded-full cursor-pointer transition-colors disabled:cursor-wait disabled:opacity-40";
  const stopButton = el("button", `${roundClass} border border-foreground/15 hover:bg-foreground/5`, icon(Square, "size-3 fill-current"));
  stopButton.type = "button";
  stopButton.title = "停止";
  stopButton.hidden = true;
  const sendButton = el("button", `${roundClass} bg-muted-foreground text-background hover:bg-foreground`, icon(ArrowUp));
  sendButton.type = "button";

  async function attach(list: Iterable<File>) {
    const all = [...list].filter((file) => file.type.startsWith("image/"));
    const images = all.filter((file) => ALLOWED_IMAGES.has(file.type));
    if (images.length < all.length) callbacks.onRejectImage();
    if (!images.length) return;
    const add = callbacks.onAttach();
    add(await Promise.all(images.map(readImage)));
  }

  attachmentButton.addEventListener("click", () => picker.click());
  picker.addEventListener("change", async () => {
    await attach(picker.files ?? []);
    picker.value = "";
  });
  textarea.addEventListener("paste", (event) => {
    const files = [...(event.clipboardData?.files ?? [])];
    // 只有不支持的格式时放行默认行为，同一剪贴板里的文本照常粘贴
    if (files.some((file) => ALLOWED_IMAGES.has(file.type))) event.preventDefault();
    void attach(files);
  });
  // 拖入文件：拦下浏览器默认的「打开该文件」（会离开页面、丢失草稿）
  root.addEventListener("dragover", (event) => {
    if (event.dataTransfer?.types.includes("Files")) event.preventDefault();
  });
  root.addEventListener("drop", (event) => {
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
        const img = el("img", "size-14 rounded-lg border border-foreground/10 object-cover");
        img.src = file.data_url;
        img.alt = file.name;
        const remove = el(
          "button",
          "absolute -top-1.5 -right-1.5 flex size-5 items-center justify-center rounded-full border border-foreground/10 bg-background text-muted-foreground cursor-pointer hover:text-foreground",
          icon(X, "size-3")
        );
        remove.type = "button";
        remove.title = `移除 ${file.name}`;
        remove.addEventListener("click", () => callbacks.onRemoveFile(index));
        return el("div", "relative", img, remove);
      })
    );
  }

  const contextRing = createContextRing();
  const actions = el("div", "ml-auto flex items-center gap-2", contextRing.root, stopButton, sendButton);
  root.append(previews, textarea, el("div", "flex items-center px-2 pb-2", attachmentButton, actions), picker);

  return { root, render, setContext: contextRing.render };
}