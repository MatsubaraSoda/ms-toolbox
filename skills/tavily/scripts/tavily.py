#!/usr/bin/env python3
"""Zero-dependency Tavily REST CLI (Python stdlib only)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

API_BASE = "https://api.tavily.com"
SKILL_DIR = Path(__file__).resolve().parent.parent
SEARCH_TIMEOUT = 30
EXTRACT_TIMEOUT = 30
MAP_TIMEOUT = 150
USAGE_TIMEOUT = 30
EXTRACT_MAX_URLS = 20
MAP_DEFAULT_LIMIT = 20
MAP_MAX_LIMIT = 20
USER_AGENT = "ms-toolbox-tavily-skill/1.0"

HTTP_ERROR_HINTS = {
    400: "请求参数错误",
    401: "API Key 无效或未授权",
    422: "请求参数校验失败",
    429: "请求触发限流",
    432: "套餐额度已用尽",
    433: "PayGo 上限已用尽",
    434: "Flex 容量暂不可用",
}


def _configure_stdio_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _unquote_value(raw: str) -> str:
    value = raw.strip()
    if not value:
        return ""
    if value[0] in {'"', "'"}:
        quote = value[0]
        chars: list[str] = []
        escaped = False
        for ch in value[1:]:
            if quote == '"' and escaped:
                chars.append(ch)
                escaped = False
            elif quote == '"' and ch == "\\":
                escaped = True
            elif ch == quote:
                return "".join(chars).strip()
            else:
                chars.append(ch)
        return value[1:].strip()
    for sep in (" #", "\t#"):
        idx = value.find(sep)
        if idx != -1:
            value = value[:idx].rstrip()
    return value.strip()


def _read_key_from_dotenv(env_path: Path) -> str | None:
    if not env_path.is_file():
        return None
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, rest = line.partition("=")
        if sep and key.strip() == "TAVILY_API_KEY":
            val = _unquote_value(rest)
            if val:
                return val
    return None


def _read_key_from_harness_config() -> str | None:
    msh_home = os.environ.get("MSH_HOME", "").strip()
    if msh_home:
        cfg_path = Path(msh_home) / "config.yaml"
    else:
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        cfg_path = base / "ms-harness" / "config.yaml"
    if not cfg_path.is_file():
        return None
    try:
        lines = cfg_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for raw_line in lines:
        if not raw_line or raw_line[0].isspace() or raw_line.lstrip().startswith("#"):
            continue
        key, sep, rest = raw_line.partition(":")
        if sep and key.strip() == "web_api_key":
            val = _unquote_value(rest)
            if val and val.lower() not in {"null", "~", "none"}:
                return val
    return None


def load_api_key() -> str | None:
    """Resolve Tavily API key: env -> skill .env -> harness config.yaml."""
    env_key = os.environ.get("TAVILY_API_KEY", "").strip()
    if env_key:
        return env_key
    dotenv_key = _read_key_from_dotenv(SKILL_DIR / ".env")
    if dotenv_key:
        return dotenv_key
    return _read_key_from_harness_config()


def _redact(text: str, secret: str | None) -> str:
    if secret and secret in text:
        return text.replace(secret, "***")
    return text


def _split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def _extract_error_detail(body: str) -> str:
    try:
        parsed = json.loads(body)
        if isinstance(parsed, dict):
            detail = parsed.get("detail")
            if isinstance(detail, dict) and detail.get("error"):
                return str(detail["error"])
            if isinstance(detail, str) and detail:
                return detail
            for field in ("error", "message"):
                if parsed.get(field):
                    return str(parsed[field])
    except Exception:
        pass
    return body.strip()[:500]


def request_json(
    method: str,
    path: str,
    payload: dict | None,
    api_key: str,
    timeout: int,
) -> dict:
    url = f"{API_BASE}{path}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        detail = _extract_error_detail(body)
        hint = HTTP_ERROR_HINTS.get(exc.code, "")
        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        parts = [f"Tavily {path} 失败：HTTP {exc.code}"]
        if hint:
            parts.append(hint)
        if retry_after:
            parts.append(f"Retry-After={retry_after}s")
        if detail:
            parts.append(detail)
        raise RuntimeError(_redact(" | ".join(parts), api_key)) from None
    except urllib.error.URLError as exc:
        raise RuntimeError(_redact(f"Tavily {path} 网络错误：{exc.reason}", api_key)) from None
    except TimeoutError:
        raise RuntimeError(f"Tavily {path} 请求超时（>{timeout}s）") from None
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Tavily {path} 响应 JSON 解析失败：{exc}") from None


def report_usage(data: dict) -> None:
    usage = data.get("usage")
    if isinstance(usage, dict) and usage.get("credits") is not None:
        print(f"[credits used: {usage['credits']}]", file=sys.stderr)


def emit_dry_run(method: str, path: str, payload: dict | None) -> int:
    preview = {
        "method": method,
        "endpoint": f"{API_BASE}{path}",
        "payload": payload,
    }
    print(json.dumps(preview, ensure_ascii=False, indent=2))
    return 0


def _require_key() -> str:
    api_key = load_api_key()
    if not api_key:
        raise RuntimeError(
            "未找到 Tavily API Key。请按以下任一方式配置：\n"
            "  1. 环境变量 TAVILY_API_KEY\n"
            f"  2. {SKILL_DIR / '.env'} 中的 TAVILY_API_KEY=...\n"
            "  3. $MSH_HOME/config.yaml（或 %LOCALAPPDATA%/ms-harness/config.yaml）中的 web_api_key"
        )
    return api_key


def _bounded_int(name: str, minimum: int, maximum: int):
    def _parse(raw: str) -> int:
        try:
            value = int(raw)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} 必须是整数") from None
        if not (minimum <= value <= maximum):
            raise argparse.ArgumentTypeError(f"{name} 必须在 {minimum}..{maximum} 之间（收到 {value}）")
        return value

    return _parse


def _validate_http_url(url: str) -> str:
    cleaned = url.strip()
    if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
        raise ValueError(f"URL 必须以 http:// 或 https:// 开头：{url!r}")
    return cleaned


def _format_search_text(results: list[dict[str, str]]) -> str:
    if not results:
        return "未找到相关结果。"
    blocks = []
    for idx, item in enumerate(results, start=1):
        blocks.append(f"[{idx}] {item['title']}\n    {item['url']}\n    {item['snippet']}")
    return "\n\n".join(blocks)


def cmd_search(args: argparse.Namespace) -> int:
    query = args.query.strip()
    if not query:
        raise ValueError("search 查询词不能为空")
    payload: dict = {
        "query": query,
        "max_results": args.max_results,
        "search_depth": args.depth,
        "include_usage": True,
    }
    if args.topic:
        payload["topic"] = args.topic
    if args.time_range:
        payload["time_range"] = args.time_range
    include_domains = _split_csv(args.include_domains)
    if include_domains:
        payload["include_domains"] = include_domains
    exclude_domains = _split_csv(args.exclude_domains)
    if exclude_domains:
        payload["exclude_domains"] = exclude_domains

    if getattr(args, "dry_run", False):
        return emit_dry_run("POST", "/search", payload)

    api_key = _require_key()
    data = request_json("POST", "/search", payload, api_key, SEARCH_TIMEOUT)
    report_usage(data)

    raw_results = data.get("results") or []
    normalized = [
        {
            "title": str(item.get("title", "")),
            "url": str(item.get("url", "")),
            "snippet": str(item.get("content", "")),
        }
        for item in raw_results
        if isinstance(item, dict)
    ]
    if args.json:
        print(json.dumps(normalized, ensure_ascii=False))
    else:
        print(_format_search_text(normalized))
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    if len(args.urls) > EXTRACT_MAX_URLS:
        raise ValueError(f"单次 extract 最多支持 {EXTRACT_MAX_URLS} 个 URL（收到 {len(args.urls)} 个）")
    urls = [_validate_http_url(u) for u in args.urls]
    payload: dict = {
        "urls": urls,
        "format": args.format,
        "extract_depth": args.depth,
        "include_usage": True,
    }
    if args.query and args.query.strip():
        payload["query"] = args.query.strip()

    if getattr(args, "dry_run", False):
        return emit_dry_run("POST", "/extract", payload)

    api_key = _require_key()
    data = request_json("POST", "/extract", payload, api_key, EXTRACT_TIMEOUT)
    report_usage(data)

    results = [item for item in (data.get("results") or []) if isinstance(item, dict)]
    failed_results = [item for item in (data.get("failed_results") or []) if isinstance(item, dict)]
    if not results:
        first_error = (failed_results[0].get("error") if failed_results else None) or "未提取到网页正文"
        raise RuntimeError(str(first_error))

    for failed in failed_results:
        failed_url = failed.get("url", "<unknown>")
        failed_err = failed.get("error", "未知错误")
        print(f"[failed: {failed_url}] {failed_err}", file=sys.stderr)

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    if len(urls) == 1 and len(results) == 1:
        content = results[0].get("raw_content") or ""
        if not content:
            raise RuntimeError("未提取到网页正文（返回内容为空）。")
        print(str(content))
        return 0

    sections: list[str] = []
    for item in results:
        content = item.get("raw_content") or ""
        if not content:
            print(f"[failed: {item.get('url', '<unknown>')}] 返回内容为空", file=sys.stderr)
            continue
        sections.append(f"## {item.get('url', '')}\n\n{content}")
    if not sections:
        raise RuntimeError("未提取到网页正文（返回内容为空）。")
    print("\n\n---\n\n".join(sections))
    return 0


def cmd_map(args: argparse.Namespace) -> int:
    url = args.url.strip()
    if not url:
        raise ValueError("map 目标 URL 不能为空")
    payload: dict = {
        "url": url,
        "max_depth": args.max_depth,
        "limit": args.limit,
        "include_usage": True,
    }
    if args.select_paths:
        payload["select_paths"] = [p for p in args.select_paths if p.strip()]
    if args.exclude_paths:
        payload["exclude_paths"] = [p for p in args.exclude_paths if p.strip()]

    if getattr(args, "dry_run", False):
        return emit_dry_run("POST", "/map", payload)

    api_key = _require_key()
    data = request_json("POST", "/map", payload, api_key, MAP_TIMEOUT)
    report_usage(data)

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    base_url = data.get("base_url") or url
    urls = [str(u) for u in (data.get("results") or [])]
    header = f"站点：{base_url}（共 {len(urls)} 个 URL）"
    body = "\n".join(urls) if urls else "未发现 URL。"
    print(f"{header}\n{body}")
    return 0


def cmd_usage(args: argparse.Namespace) -> int:
    if getattr(args, "dry_run", False):
        return emit_dry_run("GET", "/usage", None)

    api_key = _require_key()
    data = request_json("GET", "/usage", None, api_key, USAGE_TIMEOUT)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tavily.py",
        description="零依赖 Tavily REST CLI（支持 search / extract / map / usage；不实现 /research）。",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="不发网络请求，仅打印将发送的 method、endpoint 与 JSON payload。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="不发网络请求，仅打印将发送的 method、endpoint 与 JSON payload。",
    )

    p_search = subparsers.add_parser(
        "search",
        parents=[common],
        help="搜索互联网实时信息（默认 5 条，basic 1 credit）。",
    )
    p_search.add_argument("query", help="搜索关键词。")
    p_search.add_argument(
        "--max-results",
        type=_bounded_int("max-results", 0, 20),
        default=5,
        help="返回结果数，默认 5，范围 0-20。",
    )
    p_search.add_argument(
        "--depth",
        choices=("basic", "advanced", "fast", "ultra-fast"),
        default="basic",
        help="搜索深度，默认 basic（1 credit）；advanced 为 2 credits。",
    )
    p_search.add_argument(
        "--topic",
        choices=("general", "news", "finance"),
        default=None,
        help="搜索主题过滤。",
    )
    p_search.add_argument(
        "--time-range",
        choices=("day", "week", "month", "year", "d", "w", "m", "y"),
        default=None,
        help="时间范围过滤。",
    )
    p_search.add_argument(
        "--include-domains",
        default=None,
        help="仅包含指定域名（逗号分隔）。",
    )
    p_search.add_argument(
        "--exclude-domains",
        default=None,
        help="排除指定域名（逗号分隔）。",
    )
    p_search.add_argument(
        "--json",
        action="store_true",
        help='输出兼容 JSON 数组：[{"title", "url", "snippet"}]。',
    )
    p_search.set_defaults(func=cmd_search)

    p_extract = subparsers.add_parser(
        "extract",
        parents=[common],
        help="提取 1-20 个网页的正文（默认 markdown）。",
    )
    p_extract.add_argument("urls", nargs="+", help="待提取网页 URL（最多 20 个）。")
    p_extract.add_argument(
        "--depth",
        choices=("basic", "advanced"),
        default="basic",
        help="提取深度，默认 basic（1 credit/5 URL）；advanced 为 2 credits/5 URL。",
    )
    p_extract.add_argument(
        "--format",
        choices=("markdown", "text"),
        default="markdown",
        help="输出格式，默认 markdown。",
    )
    p_extract.add_argument(
        "--query",
        default=None,
        help="可选：按该意图重排内容片段。",
    )
    p_extract.add_argument(
        "--json",
        action="store_true",
        help="输出完整 JSON 响应。",
    )
    p_extract.set_defaults(func=cmd_extract)

    p_map = subparsers.add_parser(
        "map",
        parents=[common],
        help="测绘站点 URL 结构（仅 URL 无正文；limit 硬上限 20）。",
    )
    p_map.add_argument("url", help="目标站点根 URL（如 https://docs.tavily.com）。")
    p_map.add_argument(
        "--max-depth",
        type=_bounded_int("max-depth", 1, 5),
        default=1,
        help="最大遍历深度，默认 1，范围 1-5。",
    )
    p_map.add_argument(
        "--limit",
        type=_bounded_int("limit", 1, MAP_MAX_LIMIT),
        default=MAP_DEFAULT_LIMIT,
        help=f"最多返回的 URL 数，默认 {MAP_DEFAULT_LIMIT}，硬上限 {MAP_MAX_LIMIT}。",
    )
    p_map.add_argument(
        "--select-paths",
        action="append",
        default=None,
        help="仅匹配指定正则路径（可重复传入）。",
    )
    p_map.add_argument(
        "--exclude-paths",
        action="append",
        default=None,
        help="排除指定正则路径（可重复传入）。",
    )
    p_map.add_argument(
        "--json",
        action="store_true",
        help="输出原始 JSON 响应。",
    )
    p_map.set_defaults(func=cmd_map)

    p_usage = subparsers.add_parser(
        "usage",
        parents=[common],
        help="查询账户与当前 Key 的剩余额度（限流 10 次 / 10 分钟）。",
    )
    p_usage.set_defaults(func=cmd_usage)

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
