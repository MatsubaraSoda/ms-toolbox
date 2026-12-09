import argparse
import json
import sys
from pathlib import Path

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"


def list_books():
    files = sorted(ASSETS_DIR.glob("*.json"))
    if not files:
        print("当前尚未收录任何教材目录。")
        return
    print("已收录教材目录：")
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        meta = data.get("meta", {})
        slug = meta.get("slug", f.stem)
        title = meta.get("title", f.stem)
        edition = meta.get("edition", "")
        year = meta.get("year", "")
        authors = meta.get("authors", "")
        ed_info = ", ".join(str(x) for x in (edition, year) if x)
        ed_str = f" ({ed_info})" if ed_info else ""
        author_str = f" — {authors}" if authors else ""
        print(f"  {slug}: {title}{ed_str}{author_str}")


def load_book(slug: str):
    path = ASSETS_DIR / f"{slug}.json"
    if not path.exists():
        print(f'未找到教材 "{slug}"。', file=sys.stderr)
        list_books()
        sys.exit(1)
    return json.loads(path.read_text(encoding="utf-8"))


def build_page_labels(contents: dict) -> dict:
    items = list(contents.items())
    labels = {}
    for i, (key, (_, page)) in enumerate(items):
        if "." in key and i + 1 < len(items):
            ch = key.split(".")[0]
            next_key, (_, next_page) = items[i + 1]
            if next_key.split(".")[0] == ch:
                labels[key] = f"p. {page}" if page == next_page else f"pp. {page}-{next_page}"
                continue
        labels[key] = f"p. {page}"
    return labels


def format_header(meta: dict) -> str:
    title = meta.get("title", "")
    edition = meta.get("edition", "")
    year = meta.get("year", "")
    authors = meta.get("authors", "")
    parts = [p for p in (edition, str(year) if year else "") if p]
    ed_str = f" ({', '.join(parts)})" if parts else ""
    author_str = f" — {authors}" if authors else ""
    return f"[{meta.get('slug', '')}] {title}{ed_str}{author_str}"


def print_entries(keys, contents, page_labels):
    if not keys:
        print("未找到匹配的章节条目。")
        return
    width = max(len(k) for k in keys)
    for k in keys:
        title, _ = contents[k]
        print(f"  {k.ljust(width)}  {title} ({page_labels[k]})")


def main():
    parser = argparse.ArgumentParser(
        description="查询知名教材目录与页码定位工具"
    )
    parser.add_argument(
        "slug",
        nargs="?",
        help="教材的 kebab-case slug（如 organic-chemistry）；不传则列出所有已收录教材",
    )
    parser.add_argument(
        "targets",
        nargs="*",
        help="要展开的一个或多个章号/节号（如 8 9 11 或 8.11）；不传则列出全书一级章大纲",
    )
    parser.add_argument(
        "-s",
        "--search",
        nargs="+",
        metavar="KEYWORD",
        help="按一个或多个关键词（忽略大小写，OR 匹配）搜索章节标题",
    )
    args = parser.parse_args()

    if not args.slug:
        list_books()
        return

    data = load_book(args.slug)
    meta = data.get("meta", {})
    contents = data.get("contents", {})
    page_labels = build_page_labels(contents)

    print(format_header(meta))

    # 1. Search mode
    if args.search:
        kws = [kw.lower() for kw in args.search]
        matched = [
            k for k, (title, _) in contents.items()
            if any(kw in title.lower() for kw in kws)
        ]
        print_entries(matched, contents, page_labels)
        return

    # 2. Target chapters / sections mode
    if args.targets:
        matched = []
        seen = set()
        for t in args.targets:
            prefix = f"{t}."
            for k in contents:
                if (k == t or k.startswith(prefix)) and k not in seen:
                    matched.append(k)
                    seen.add(k)
        print_entries(matched, contents, page_labels)
        return

    # 3. Top-level chapters overview
    top_chapters = [k for k in contents if "." not in k]
    print_entries(top_chapters, contents, page_labels)


if __name__ == "__main__":
    main()
