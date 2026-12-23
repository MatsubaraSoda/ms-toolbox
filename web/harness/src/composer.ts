import { el } from "./dom";
import { icon, iconButton } from "./ui";
import { Paperclip, ArrowUp } from "lucide";

export interface ComposerCallbacks {
  onSend: (text: string) => void;
}

export function createComposer(callbacks: ComposerCallbacks) {
  const root = el(
    "div",
    "w-full max-w-180 flex flex-col rounded-2xl border border-foreground/15 focus-within:border-foreground/25 transition-colors"
  );

  const textarea = el(
    "textarea",
    "field-sizing-content max-h-48 w-full resize-none px-4 pt-4 pb-2 outline-none overflow-y-auto scrollbar-thin scrollbar-thumb-transparent hover:scrollbar-thumb-muted-foreground/35"
  );
  textarea.placeholder = "输入内容...";

  const toolbar = el("div", "flex items-center px-2 pb-2");

  // 附件功能暂未实现，先保留按钮占位。
  const attachmentButton = iconButton(Paperclip, "添加附件");

  const sendButton = el(
    "button",
    "ml-auto flex size-8 shrink-0 items-center justify-center rounded-full bg-muted-foreground text-background cursor-pointer transition-colors hover:bg-foreground",
    icon(ArrowUp)
  );
  sendButton.type = "button";
  sendButton.title = "发送";

  function submit() {
    const text = textarea.value.trim();
    if (!text) return;

    textarea.value = "";
    callbacks.onSend(text);
  }

  sendButton.addEventListener("click", submit);
  textarea.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      submit();
    }
  });

  toolbar.append(attachmentButton, sendButton);
  root.append(textarea, toolbar);

  return { root };
}
