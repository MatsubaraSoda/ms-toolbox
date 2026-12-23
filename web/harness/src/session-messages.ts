import { el } from "./dom";

export function createSessionMessages() {
  // 当前对话内容（暂用纯文本验证消息发送与会话切换链路）
  const root = el(
    "section",
    "w-full max-w-180 h-fit py-6 px-4 whitespace-pre-wrap text-sm leading-relaxed"
  );
  root.textContent = "Hello Messages!";

  function setText(text: string) {
    root.textContent = text;
  }

  return { root, setText };
}
