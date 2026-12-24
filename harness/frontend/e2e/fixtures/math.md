# 数学公式与化学方程式测试（MathJax 4 + mhchem）

> 提示：在下方任意行内公式、块级公式或化学方程式上**点击鼠标右键**，都应能正常打开 MathJax 4 的上下文菜单（查看 / 复制 TeX、缩放设置等）。

## 1. 行内公式与 Markdown 符号保护测试

1. 欧拉恒等式：$e^{i\pi} + 1 = 0$，质能方程：$E = mc^2$。
2. 含多个下划线与星号的表达式（测试不被 Markdown 误解析为斜体）：$a_{i,j}^* \cdot b_{j,k}^* = c_{i,k}$。
3. 偏微分与热力学关系：$\left(\frac{\partial G}{\partial T}\right)_P = -S$，其中 $G = H - TS$。

## 2. 块级数学公式

高斯积分与带编号公式测试：

$$
\int_{-\infty}^{+\infty} e^{-x^2}\,dx = \sqrt{\pi}
$$ (1)

多行对齐推导（`aligned` 环境）：

$$
\begin{aligned}
\nabla \cdot \mathbf{E} &= \frac{\rho}{\varepsilon_0} \\
\nabla \cdot \mathbf{B} &= 0 \\
\nabla \times \mathbf{E} &= -\frac{\partial \mathbf{B}}{\partial t} \\
\nabla \times \mathbf{B} &= \mu_0 \mathbf{J} + \mu_0 \varepsilon_0 \frac{\partial \mathbf{E}}{\partial t}
\end{aligned}
$$

线性代数矩阵与特征值：

$$
A = \begin{pmatrix}
\lambda_1 & 1 & 0 \\
0 & \lambda_1 & 0 \\
0 & 0 & \lambda_2
\end{pmatrix}, \quad \det(A - \lambda I) = (\lambda_1 - \lambda)^2(\lambda_2 - \lambda)
$$

## 3. 有机化学与 `mhchem` 专项测试

行内化学式与离子：浓硫酸 $\ce{H2SO4}$、乙酸 $\ce{CH3COOH}$、三价铁离子 $\ce{Fe^3+}$、重铬酸根 $\ce{Cr2O7^2-}$、碳-14 同位素 $\ce{^{14}_{6}C}$。

### 酯化反应（可逆平衡与反应条件）

$$
\ce{CH3COOH + CH3CH2OH <=>[\text{浓 } H2SO4][\Delta] CH3COOCH2CH3 + H2O}
$$

### 苯的硝化反应

$$
\ce{C6H6 + HNO3 ->[\text{浓 } H2SO4][50\text{--}60\,^\circ\text{C}] C6H5NO2 + H2O}
$$

### 氧化还原反应配平（酸性重铬酸钾氧化乙醇）

$$
\ce{3 CH3CH2OH + 2 Cr2O7^2- + 16 H+ -> 3 CH3COOH + 4 Cr^3+ + 11 H2O}
$$

### 沉淀与气体符号

$$
\ce{CaCO3(s) + 2 HCl(aq) -> CaCl2(aq) + H2O(l) + CO2 ^}
$$
