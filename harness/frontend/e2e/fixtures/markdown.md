# Markdown 常见语法渲染测试

这是一段普通中文段落，包含 **加粗文本**、*斜体文本*、***粗斜体***、~~删除线~~、行内代码 `npm run build`，以及一个普通链接：[Markdown CommonMark 规范](https://commonmark.org/)。

> 这是一段引用块，用于测试 `blockquote` 的左边框与文字色阶。
>
> > 嵌套引用同样应该保持清晰层级，并与正文里的 `@tailwindcss/typography` 主题统一。

## 二级标题：列表与层级

### 三级标题：无序与嵌套列表

- 第一层项目：`markdown-it` 负责把 Markdown 文本解析为安全 HTML
  - 第二层子项：默认关闭原始 HTML，像 `<script>alert(1)</script>` 这样的内容会被安全转义
  - 第二层子项：借用 `markdown-it-texmath` 保护 `$` 与 `$$` 公式
- 第一层项目：MathJax 4 在浏览器端离线排版，支持右键菜单

### 三级标题：有序列表

1. 在左侧切换会话，验证旧节点的 `typesetClear` 清理是否正常
2. 在页面中任意公式上点击鼠标右键，验证 MathJax 上下文菜单
3. 在底部输入框输入新的 Markdown 或公式并发送，即时追加渲染

#### 四级标题：表格样式

| 模块 | 职责 | 状态 | 复杂度 |
| :--- | :--- | :---: | ---: |
| `markdown-it` | 解析 CommonMark 与表格 | 已接入 | $O(n)$ |
| `texmath` | 词法阶段保护 `$` / `$$` | 已接入 | $O(n)$ |
| `mathjax@4` | 浏览器离线 CHTML + 右键菜单 | 已接入 | 异步排版 |
| `highlight.js` | 块级代码语法高亮 | 已接入 | $O(n)$ |

---

## 代码块语法高亮测试

```ts
// dom.ts - 轻量 DOM 构建辅助函数
export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className = "",
  ...children: (Node | string)[]
): HTMLElementTagNameMap[K] {
  const element = document.createElement(tag);
  element.className = className;
  element.append(...children);
  return element;
}
```

```python
from dataclasses import dataclass

@dataclass
class Session:
    id: str
    title: str
    turns: int = 0

def summarize(session: Session) -> str:
    return f"[{session.id}] {session.title} ({session.turns} turns)"
```

```pwsh
# 在 Windows 宿主机验证构建与类型检查
Set-Location harness\frontend
npm run build
```

```
harness/frontend/
├── index.html
├── vite.config.ts
└── src/
    ├── index.css
    ├── markdown.ts
    └── session-messages.ts
```
