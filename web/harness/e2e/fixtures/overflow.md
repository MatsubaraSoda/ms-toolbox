# 边界与溢出行为测试

## 1. 超长单行代码（检查横向滚动而不撑破页面）

```ts
const extremelyLongConfigurationLine = "https://example.com/assets/mathjax/mathjax-newcm-font/chtml/woff2/MathJax_Main-Regular.woff2?cache=offline&mode=strict&verify=no-horizontal-page-overflow-in-shell-layout";
```

## 2. 超长块级公式（检查容器是否溢出）

$$
f(x) = a_0 + \sum_{n=1}^{\infty} \left( a_n \cos\frac{n\pi x}{L} + b_n \sin\frac{n\pi x}{L} \right) = \frac{1}{L}\int_{-L}^{L} f(t)\,dt + \sum_{n=1}^{\infty} \frac{1}{L}\int_{-L}^{L} f(t)\cos\frac{n\pi(x-t)}{L}\,dt
$$

## 3. 较宽表格测试

| 参数名 | 类型 | 默认值 | 说明 | 备注 |
| --- | --- | --- | --- | --- |
| `loader.paths.fonts` | `string` | `"[mathjax]"` | 指向本地静态路径，禁止回退到 CDN | 离线必需 |
| `output.fontPath` | `string` | `"[mathjax]/mathjax-newcm-font"` | New Computer Modern 数学字体路径 | CHTML 字体 |
| `tex.packages` | `object` | `{ "[+]": ["mhchem"] }` | 启用化学方程式宏包 | 支持 `\ce{...}` |
| `options.enableMenu` | `boolean` | `true` | 保留右键上下文菜单 | 刚需功能 |

## 4. 文本中带美元符号与转义

- 转义后的货币金额：这本教材售价 \$49.90，打折后 \$29.90。
- 单侧单独出现美元符号：预算上限是 $100 左右，不构成公式。
- 紧挨中文的行内公式：当温度升高到$T = 373.15\,\text{K}$时，水的饱和蒸气压等于$101.325\,\text{kPa}$。
