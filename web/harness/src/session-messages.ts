import { el } from "./dom";
import { clearMath, renderMarkdown, typesetMath } from "./markdown";

export function createSessionMessages() {
  // 外层负责与设置页 / 输入框保持一致的居中列宽，内层挂 Tailwind Typography 的 prose 样式
  const root = el("section", "w-full max-w-180 min-w-0 h-fit py-6 px-4");
  const content = el("article", "mathjax-ignore prose prose-neutral prose-sm max-w-none");
  root.append(content);

  function setText(text: string) {
    clearMath(content);
    content.innerHTML = renderMarkdown(text);
    typesetMath(content);
  }

  setText("Hello Messages!");

  return { root, setText };
}
