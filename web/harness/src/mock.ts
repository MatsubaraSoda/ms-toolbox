import type { Session } from "./sessions";
import type { AgentPreset, SessionMeta, Tool } from "./session-settings";

export interface MockSession extends Session {
  meta: SessionMeta;
  messagesText: string;
}

// 暂时模拟后端返回的内置工具列表：read write edit pwsh bash web_search web_fetch subagent
export const mockTools: Tool[] = [
  { id: "read" },
  { id: "write" },
  { id: "edit" },
  { id: "pwsh" },
  { id: "bash" },
  { id: "web_search" },
  { id: "web_fetch" },
  { id: "subagent" },
];

// 暂时模拟后端读取的智能体预设（保留 默认 / 开发 / 学习 / 模型 四类，支持局部覆盖）
export const mockAgents: AgentPreset[] = [
  {
    name: "【默认】",
    workspace_dir: "/workspace/demo-project",
    tools: [],
    model: "example/model-default",
    provider: "example-provider/default",
  },
  {
    name: "【开发】开发者老师",
    workspace_dir: "/workspace/demo-project",
    tools: ["read", "write", "edit", "pwsh"],
    model: "example/model-default",
    provider: "example-provider/default",
    system_prompt: "# 开发者老师\n\n协助梳理思路、编写与重构个人项目代码。",
  },
  {
    name: "【学习】有机化学",
    workspace_dir: "/workspace/organic-chemistry",
    tools: ["read", "write", "edit", "bash"],
    model: "example/model-study",
    provider: "example-provider/default",
    system_prompt: "# 有机化学学习助手\n\n辅助梳理有机化学知识点并点评课后习题。",
  },
  {
    name: "【模型】example-alt",
    model: "example/model-alt",
    provider: "alt-provider",
  },
];

function createDefaultMeta(overrides: Partial<SessionMeta> = {}): SessionMeta {
  const effort = overrides.effort ?? "";
  return {
    effort,
    baseline_effort: overrides.baseline_effort ?? effort,
    workspace_dir: "/workspace/demo-project",
    model: "example/model-default",
    provider: "example-provider/default",
    tools: [],
    system_prompt: "",
    ...overrides,
  };
}

const MARKDOWN_SHOWCASE = `# Markdown 常见语法渲染测试

这是一段普通中文段落，包含 **加粗文本**、*斜体文本*、***粗斜体***、~~删除线~~、行内代码 \`npm run build\`，以及一个普通链接：[Markdown CommonMark 规范](https://commonmark.org/)。

> 这是一段引用块，用于测试 \`blockquote\` 的左边框与文字色阶。
>
> > 嵌套引用同样应该保持清晰层级，并与正文里的 \`@tailwindcss/typography\` 主题统一。

## 二级标题：列表与层级

### 三级标题：无序与嵌套列表

- 第一层项目：\`markdown-it\` 负责把 Markdown 文本解析为安全 HTML
  - 第二层子项：默认关闭原始 HTML，像 \`<script>alert(1)</script>\` 这样的内容会被安全转义
  - 第二层子项：借用 \`markdown-it-texmath\` 保护 \`$\` 与 \`$$\` 公式
- 第一层项目：MathJax 4 在浏览器端离线排版，支持右键菜单

### 三级标题：有序列表

1. 在左侧切换会话，验证旧节点的 \`typesetClear\` 清理是否正常
2. 在页面中任意公式上点击鼠标右键，验证 MathJax 上下文菜单
3. 在底部输入框输入新的 Markdown 或公式并发送，即时追加渲染

#### 四级标题：表格样式

| 模块 | 职责 | 状态 | 复杂度 |
| :--- | :--- | :---: | ---: |
| \`markdown-it\` | 解析 CommonMark 与表格 | 已接入 | $O(n)$ |
| \`texmath\` | 词法阶段保护 \`$\` / \`$$\` | 已接入 | $O(n)$ |
| \`mathjax@4\` | 浏览器离线 CHTML + 右键菜单 | 已接入 | 异步排版 |
| \`highlight.js\` | 块级代码语法高亮 | 已接入 | $O(n)$ |

---

## 代码块语法高亮测试

\`\`\`ts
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
\`\`\`

\`\`\`python
from dataclasses import dataclass

@dataclass
class Session:
    id: str
    title: str
    turns: int = 0

def summarize(session: Session) -> str:
    return f"[{session.id}] {session.title} ({session.turns} turns)"
\`\`\`

\`\`\`pwsh
# 在 Windows 宿主机验证构建与类型检查
Set-Location web\\harness
npm run build
\`\`\`

\`\`\`
web/harness/
├── index.html
├── vite.config.ts
└── src/
    ├── index.css
    ├── markdown.ts
    └── session-messages.ts
\`\`\`
`;

const MATH_AND_CHEM_SHOWCASE = `# 数学公式与化学方程式测试（MathJax 4 + mhchem）

> 提示：在下方任意行内公式、块级公式或化学方程式上**点击鼠标右键**，都应能正常打开 MathJax 4 的上下文菜单（查看 / 复制 TeX、缩放设置等）。

## 1. 行内公式与 Markdown 符号保护测试

1. 欧拉恒等式：$e^{i\\pi} + 1 = 0$，质能方程：$E = mc^2$。
2. 含多个下划线与星号的表达式（测试不被 Markdown 误解析为斜体）：$a_{i,j}^* \\cdot b_{j,k}^* = c_{i,k}$。
3. 偏微分与热力学关系：$\\left(\\frac{\\partial G}{\\partial T}\\right)_P = -S$，其中 $G = H - TS$。

## 2. 块级数学公式

高斯积分与带编号公式测试：

$$
\\int_{-\\infty}^{+\\infty} e^{-x^2}\\,dx = \\sqrt{\\pi}
$$ (1)

多行对齐推导（\`aligned\` 环境）：

$$
\\begin{aligned}
\\nabla \\cdot \\mathbf{E} &= \\frac{\\rho}{\\varepsilon_0} \\\\
\\nabla \\cdot \\mathbf{B} &= 0 \\\\
\\nabla \\times \\mathbf{E} &= -\\frac{\\partial \\mathbf{B}}{\\partial t} \\\\
\\nabla \\times \\mathbf{B} &= \\mu_0 \\mathbf{J} + \\mu_0 \\varepsilon_0 \\frac{\\partial \\mathbf{E}}{\\partial t}
\\end{aligned}
$$

线性代数矩阵与特征值：

$$
A = \\begin{pmatrix}
\\lambda_1 & 1 & 0 \\\\
0 & \\lambda_1 & 0 \\\\
0 & 0 & \\lambda_2
\\end{pmatrix}, \\quad \\det(A - \\lambda I) = (\\lambda_1 - \\lambda)^2(\\lambda_2 - \\lambda)
$$

## 3. 有机化学与 \`mhchem\` 专项测试

行内化学式与离子：浓硫酸 $\\ce{H2SO4}$、乙酸 $\\ce{CH3COOH}$、三价铁离子 $\\ce{Fe^3+}$、重铬酸根 $\\ce{Cr2O7^2-}$、碳-14 同位素 $\\ce{^{14}_{6}C}$。

### 酯化反应（可逆平衡与反应条件）

$$
\\ce{CH3COOH + CH3CH2OH <=>[\\text{浓 } H2SO4][\\Delta] CH3COOCH2CH3 + H2O}
$$

### 苯的硝化反应

$$
\\ce{C6H6 + HNO3 ->[\\text{浓 } H2SO4][50\\text{--}60\\,^\\circ\\text{C}] C6H5NO2 + H2O}
$$

### 氧化还原反应配平（酸性重铬酸钾氧化乙醇）

$$
\\ce{3 CH3CH2OH + 2 Cr2O7^2- + 16 H+ -> 3 CH3COOH + 4 Cr^3+ + 11 H2O}
$$

### 沉淀与气体符号

$$
\\ce{CaCO3(s) + 2 HCl(aq) -> CaCl2(aq) + H2O(l) + CO2 ^}
$$
`;

const EDGE_CASES_SHOWCASE = `# 边界与溢出行为测试

## 1. 超长单行代码（检查横向滚动而不撑破页面）

\`\`\`ts
const extremelyLongConfigurationLine = "https://example.com/assets/mathjax/mathjax-newcm-font/chtml/woff2/MathJax_Main-Regular.woff2?cache=offline&mode=strict&verify=no-horizontal-page-overflow-in-shell-layout";
\`\`\`

## 2. 超长块级公式（检查容器是否溢出）

$$
f(x) = a_0 + \\sum_{n=1}^{\\infty} \\left( a_n \\cos\\frac{n\\pi x}{L} + b_n \\sin\\frac{n\\pi x}{L} \\right) = \\frac{1}{L}\\int_{-L}^{L} f(t)\\,dt + \\sum_{n=1}^{\\infty} \\frac{1}{L}\\int_{-L}^{L} f(t)\\cos\\frac{n\\pi(x-t)}{L}\\,dt
$$

## 3. 较宽表格测试

| 参数名 | 类型 | 默认值 | 说明 | 备注 |
| --- | --- | --- | --- | --- |
| \`loader.paths.fonts\` | \`string\` | \`"[mathjax]"\` | 指向本地静态路径，禁止回退到 CDN | 离线必需 |
| \`output.fontPath\` | \`string\` | \`"[mathjax]/mathjax-newcm-font"\` | New Computer Modern 数学字体路径 | CHTML 字体 |
| \`tex.packages\` | \`object\` | \`{ "[+]": ["mhchem"] }\` | 启用化学方程式宏包 | 支持 \`\\ce{...}\` |
| \`options.enableMenu\` | \`boolean\` | \`true\` | 保留右键上下文菜单 | 刚需功能 |

## 4. 文本中带美元符号与转义

- 转义后的货币金额：这本教材售价 \\$49.90，打折后 \\$29.90。
- 单侧单独出现美元符号：预算上限是 $100 左右，不构成公式。
- 紧挨中文的行内公式：当温度升高到$T = 373.15\\,\\text{K}$时，水的饱和蒸气压等于$101.325\\,\\text{kPa}$。
`;

// 暂时模拟后端返回的对话列表与配置：
// 前 3 条用于渲染验收（同时覆盖 effort 可切换 / 锁定场景），第 4 条用于超长标题截断测试，其余为滚动占位。
export const mockSessions: MockSession[] = [
  {
    id: "1",
    title: "Markdown 常见语法测试",
    meta: createDefaultMeta({
      effort: "high",
      baseline_effort: "high",
      tools: ["read", "write", "edit", "pwsh"],
      system_prompt: mockAgents[1].system_prompt ?? "",
    }),
    messagesText: MARKDOWN_SHOWCASE,
  },
  {
    id: "2",
    title: "数学公式与化学方程式测试",
    meta: createDefaultMeta({
      effort: "",
      baseline_effort: "",
      workspace_dir: "/workspace/organic-chemistry",
      model: "example/model-study",
      tools: ["read", "write", "edit", "bash"],
      system_prompt: mockAgents[2].system_prompt ?? "",
    }),
    messagesText: MATH_AND_CHEM_SHOWCASE,
  },
  {
    id: "3",
    title: "溢出与边界情况测试",
    meta: createDefaultMeta({
      effort: "medium",
      baseline_effort: "medium",
      tools: ["read", "edit"],
    }),
    messagesText: EDGE_CASES_SHOWCASE,
  },
  {
    id: "4",
    title: "超级长长长长长长长长长长长长长长长长长长长长长长长长的标题截断测试",
    meta: createDefaultMeta(),
    messagesText: "Hello Messages!\n\n用于测试侧边栏与顶栏超长标题的省略号截断效果。",
  },
];

for (let i = mockSessions.length + 1; i <= 50; i++) {
  mockSessions.push({
    id: String(i),
    title: `模拟对话 ${i}`,
    meta: createDefaultMeta(),
    messagesText: `Hello Messages!\n\n模拟对话 ${i}`,
  });
}
