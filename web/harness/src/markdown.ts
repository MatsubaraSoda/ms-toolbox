import MarkdownIt from "markdown-it";
import texmath from "markdown-it-texmath";
import hljs from "highlight.js/lib/common";
import dockerfile from "highlight.js/lib/languages/dockerfile";
import dos from "highlight.js/lib/languages/dos";
import latex from "highlight.js/lib/languages/latex";
import powershell from "highlight.js/lib/languages/powershell";

// 在 common 精选集（约 37 种主流语言）基础上补充高频语言，保持体积克制且离线完备。
hljs.registerLanguage("powershell", powershell);
hljs.registerLanguage("dockerfile", dockerfile);
hljs.registerLanguage("dos", dos);
hljs.registerLanguage("latex", latex);

// 使用最简 markdown-it 配置：
// - 通过原生 highlight 回调接入 highlight.js（仅高亮显式声明且已注册的语言，未标注语言保持纯文本）；
// - 借用 texmath 的 dollars 规则在词法阶段保护 $ / $$ 公式，渲染时原样输出给浏览器端 MathJax 4 排版。
const md = new MarkdownIt().use(texmath, {
  delimiters: "dollars",
  engine: {
    renderToString: (tex: string) => tex,
  },
});

md.set({
  highlight(str, lang) {
    const normalized = lang.trim().toLowerCase();
    const code = str.replace(/\n$/, "");
    if (normalized && hljs.getLanguage(normalized)) {
      const highlighted = hljs.highlight(code, {
        language: normalized,
        ignoreIllegals: true,
      }).value;
      return `<pre><code class="hljs language-${md.utils.escapeHtml(normalized)}">${highlighted}</code></pre>`;
    }
    return `<pre><code class="hljs">${md.utils.escapeHtml(code)}</code></pre>`;
  },
});

md.renderer.rules.math_inline = (tokens, idx) =>
  `<span class="mathjax-process">$${md.utils.escapeHtml(tokens[idx].content)}$</span>`;
md.renderer.rules.math_inline_double = (tokens, idx) =>
  `<span class="mathjax-process">$$${md.utils.escapeHtml(tokens[idx].content)}$$</span>`;
md.renderer.rules.math_block = (tokens, idx) =>
  `<div class="math-block mathjax-process">$$${md.utils.escapeHtml(tokens[idx].content)}$$</div>\n`;
md.renderer.rules.math_block_eqno = (tokens, idx) => {
  const tex = md.utils.escapeHtml(tokens[idx].content);
  const eqno = md.utils.escapeHtml(tokens[idx].info);
  return `<div class="math-block mathjax-process">$$${tex} \\tag{${eqno}}$$</div>\n`;
};

function waitForMathJaxStartup(): Promise<MathJaxGlobal | undefined> {
  const mj = window.MathJax;
  if (mj?.startup?.promise) {
    return mj.startup.promise.then(() => window.MathJax);
  }

  return new Promise((resolve) => {
    const startedAt = Date.now();
    const check = () => {
      const current = window.MathJax;
      if (current?.startup?.promise) {
        current.startup.promise.then(() => resolve(window.MathJax));
        return;
      }
      if (Date.now() - startedAt > 10_000) {
        resolve(undefined);
        return;
      }
      window.setTimeout(check, 30);
    };
    check();
  });
}

let typesetting = false;
let nextTarget: HTMLElement | null = null;

export function renderMarkdown(source: string): string {
  return md.render(source);
}

export function clearMath(el: HTMLElement): void {
  window.MathJax?.typesetClear?.([el]);
}

export function typesetMath(el: HTMLElement): void {
  if (typesetting) {
    nextTarget = el;
    return;
  }

  typesetting = true;
  // 延后到微任务再执行，确保调用方紧随其后的同步 DOM 挂载（如切视图）已经完成。
  Promise.resolve()
    .then(() => waitForMathJaxStartup())
    .then((mj) => {
      if (!mj?.typesetPromise || !el.isConnected) return;
      return mj.typesetPromise([el]);
    })
    .finally(() => {
      typesetting = false;
      if (nextTarget) {
        const target = nextTarget;
        nextTarget = null;
        typesetMath(target);
      }
    });
}
