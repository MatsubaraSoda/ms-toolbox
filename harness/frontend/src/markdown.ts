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
// - math 时借用 texmath 的 dollars 规则在词法阶段保护 $ / $$ 公式，渲染时原样输出给浏览器端 MathJax 4 排版。
function createRenderer(math: boolean) {
  const md = new MarkdownIt();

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

  // 默认软换行合并为空格；用户手写文本（气泡、System Prompt）需保留换行
  md.renderer.rules.softbreak = (_tokens, _idx, _options, env) => (env?.breaks ? "<br>\n" : "\n");

  md.renderer.rules.table_open = () => '<div class="table-scroll"><table>\n';
  md.renderer.rules.table_close = () => "</table></div>\n";

  if (!math) return md;

  md.use(texmath, {
    delimiters: "dollars",
    engine: {
      renderToString: (tex: string) => tex,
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
  return md;
}

const mathMd = createRenderer(true);
/** 用户手写文本：裸 $ 变量不得被当作公式 */
const plainMd = createRenderer(false);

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
const pendingTargets = new Set<HTMLElement>();
/** 排版时尚未挂载的节点（如停留在设置页时到达的消息） */
const deferredTargets = new Set<HTMLElement>();

export function renderMarkdown(source: string, { breaks = false, math = true } = {}): string {
  return (math ? mathMd : plainMd).render(source, { breaks });
}

export function clearMath(container: HTMLElement): void {
  for (const set of [pendingTargets, deferredTargets]) {
    for (const target of set) {
      if (container.contains(target)) set.delete(target);
    }
  }
  window.MathJax?.typesetClear?.([container]);
}

export function typesetMath(el: HTMLElement): void {
  pendingTargets.add(el);
  if (typesetting) return;
  flushMathQueue();
}

/** 视图挂载后补排此前脱离文档的节点 */
export function typesetDeferredMath(): void {
  for (const target of deferredTargets) {
    deferredTargets.delete(target);
    typesetMath(target);
  }
}

function flushMathQueue(): void {
  typesetting = true;
  // 延后到微任务再执行，确保调用方紧随其后的同步 DOM 挂载（如切视图）已经完成。
  Promise.resolve()
    .then(() => waitForMathJaxStartup())
    .then((mj) => {
      const targets: HTMLElement[] = [];
      for (const node of pendingTargets) {
        if (node.isConnected) targets.push(node);
        else deferredTargets.add(node);
      }
      pendingTargets.clear();
      if (!mj?.typesetPromise || targets.length === 0) return;
      return mj.typesetPromise(targets);
    })
    .finally(() => {
      typesetting = false;
      if (pendingTargets.size > 0) {
        flushMathQueue();
      }
    });
}
