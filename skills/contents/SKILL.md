---
name: contents
description: 查询个人知名教材目录与精确页码定位工具。当用户遇到不会做的教材习题、遗忘某个知识点，或询问某概念在教材中的具体章节与页码位置时使用。
---

# 教材目录与知识定位（Contents）

用于在知名教科书中精准定位章节号与页码，消除教材版本差异带来的页码或章节偏移。

## 数据约定

- 每本教材对应 `assets/<slug>.json`，文件名统一采用 `kebab-case`（如 `organic-chemistry.json`）。
- 每个 JSON 文件自包含顶层 `meta`（书名、作者、版本、年份）与扁平字典 `contents`（键为章节号如 `"8"`、`"8.11"`，值为 `[标题纯文本, 起始页字符串]`）。

## 可用脚本

脚本仅使用 Python 标准库，相对于当前 Skill 根目录执行：

### 1. 查看已收录教材列表

```bash
python3 scripts/query.py
```

### 2. 查看全书一级章大纲

```bash
python3 scripts/query.py organic-chemistry
```

### 3. 展开指定章或节（支持多章/多节联查）

传入一个或多个章号（展开整章小节）或具体小节号，脚本会自动推算同章相邻小节的起止页码范围：

```bash
python3 scripts/query.py organic-chemistry 8 9 11
python3 scripts/query.py organic-chemistry 8.11 13.8
```

### 4. 按关键词搜索标题（快捷辅助）

支持传入一个或多个关键词（忽略大小写，多词之间为 OR 匹配）：

```bash
python3 scripts/query.py organic-chemistry -s "epoxide" "alkyne"
```

## 检索策略（Agent 工作流）

1. **概念纠偏与学科映射**：用户的提问可能包含术语口误，或询问的具体细节（如微观机理名词）未必直接出现在小节标题中。切勿仅依赖关键词死搜，应先结合学科知识判断其所属的知识模块。
2. **两步定位法**：
   - 第一步：执行 `python3 scripts/query.py <slug>` 浏览一级章大纲（仅数十行），锁定相关的 1～N 个章号。
   - 第二步：执行 `python3 scripts/query.py <slug> <ch1> <ch2> ...` 一次性展开相关章的全部小节，精准锁定小节号与页码范围。
3. **贴合教材进度**：若题目带有章节题号（例如 `11.9` 表示第 11 章习题），应优先定位**第 11 章及之前章节**已引入的对应知识点；若后续章节有更系统的专题讲解，可作为“超前/扩展参考”补充说明。
