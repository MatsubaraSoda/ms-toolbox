---
name: tavily
description: 搜索互联网实时信息、提取指定网页 Markdown 正文与测绘站点目录结构（Tavily REST CLI）。
---

# Tavily

零依赖 Python 标准库 REST CLI，支持互联网搜索、网页正文提取、站点目录测绘与额度查询。

## 调用入口

将 `<skill_dir>` 替换为本技能目录绝对路径（仅依赖 Python 标准库，Windows UTF-8 安全）：

```powershell
python "<skill_dir>/scripts/tavily.py" <subcommand> [options]
```

## 子命令

### 1. `search` — 互联网搜索（默认起点）

```powershell
python "<skill_dir>/scripts/tavily.py" search "查询关键词"
python "<skill_dir>/scripts/tavily.py" search "查询关键词" --json
python "<skill_dir>/scripts/tavily.py" search "AI news" --topic news --time-range week --max-results 5
python "<skill_dir>/scripts/tavily.py" search "API docs" --include-domains docs.tavily.com --exclude-domains reddit.com
```

常用参数：`--max-results`（默认 `5`，范围 `0-20`）、`--depth`（默认 `basic`，可选 `basic`/`advanced`/`fast`/`ultra-fast`）、`--topic`（`general`/`news`/`finance`）、`--time-range`（`day`/`week`/`month`/`year`）、`--include-domains a,b`、`--exclude-domains a,b`、`--json`（输出 `[{"title","url","snippet"}]`）、`--dry-run`。

### 2. `extract` — 提取网页 Markdown 正文

```powershell
python "<skill_dir>/scripts/tavily.py" extract "https://example.com/page"
python "<skill_dir>/scripts/tavily.py" extract "https://a.com" "https://b.com" --query "pricing"
python "<skill_dir>/scripts/tavily.py" extract "https://example.com/page" --depth advanced --format text
```

参数：支持 1–20 个 URL；`--depth`（默认 `basic`，可选 `basic`/`advanced`）、`--format`（默认 `markdown`，可选 `markdown`/`text`）、`--query`（按意图重排片段）、`--json`、`--dry-run`。

### 3. `map` — 测绘站点 URL 结构

```powershell
python "<skill_dir>/scripts/tavily.py" map "https://docs.example.com" --max-depth 1 --limit 20
python "<skill_dir>/scripts/tavily.py" map "https://docs.example.com" --select-paths "/docs/.*"
```

参数：`--max-depth`（默认 `1`，范围 `1-5`）、`--limit`（默认 `20`，**硬上限 20** 防刷爆额度）、`--select-paths`（正则，可重复传入）、`--exclude-paths`（正则，可重复传入）、`--json`、`--dry-run`。只返回 URL 列表，不抓取正文。

### 4. `usage` — 查询剩余额度

```powershell
python "<skill_dir>/scripts/tavily.py" usage
```

限流 `10 次 / 10 分钟`。所有子命令均支持 `--dry-run`（仅打印 method、endpoint 与 JSON payload，不发网络请求、0 credit）。

## Credit 节约铁律

- **默认使用 `basic`（1 credit）**：仅在结果明显不足且确有必要时才改用 `--depth advanced`（2 credits）。
- **先 `map` 后定点 `extract`**：摸清站点结构时先用 `map`（1 credit/10 页，无正文噪音），再对目标 URL 单独 `extract`（1 credit/5 URL）。
- **物理不实现 `/research`**：且禁止/不暴露 `auto_parameters` 与 `include_raw_content`，防止隐性翻倍扣费或输出爆炸。
- 实际扣费通过 `stderr` 的 `[credits used: N]` 返回，不会污染 `stdout`。

## 输出与长正文约定

- 脚本保持无状态，将完整结果直接输出到 `stdout`，不做丢弃式硬截断。
- 超长网页输出将由终端工具自动头尾截断并将完整全文落盘至当前会话输出目录；可按终端提示的文件路径使用 `read` 工具分页查阅（`offset`/`limit`）。
- HTTP 200 下 `extract` 仍可能部分失败，失败 URL 会打印到 `stderr`（全部失败时返回非零退出码）。

## 密钥读取顺序

1. 环境变量 `TAVILY_API_KEY`
2. `<skill_dir>/.env` 中的 `TAVILY_API_KEY`
3. 过渡兜底：`$MSH_HOME/config.yaml`（或 `%LOCALAPPDATA%/ms-harness/config.yaml`）中的 `web_api_key`

切勿在命令参数、文件或输出中打印或硬编码真实 API Key。
