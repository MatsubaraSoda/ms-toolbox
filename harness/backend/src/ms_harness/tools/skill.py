import re
from pathlib import Path

from ruamel.yaml import YAML

from ms_harness.config import get_harness_config
from ms_harness.tools.utils import ERROR_PREFIX, ToolError

_FRONTMATTER_RE = re.compile(r"^---[ \t]*\n((?:.*\n)*?)---[ \t]*(?:\n|$)")
_FALLBACK_DESC_MAX_CHARS = 200
_MISSING_DIR_ERROR = f"{ERROR_PREFIX}config.yaml 未配置有效的 skills_dir，技能扩展不可用。"


def _get_skill_roots(cfg: dict | None = None) -> list[Path]:
    """返回配置的单一全局技能根目录（不扫描工作区下的隐式 .skills）。"""
    if cfg is None:
        cfg = get_harness_config()
    skills_dir = str(cfg.get("skills_dir") or "").strip()
    if not skills_dir:
        return []
    return [Path(skills_dir).expanduser()]


def _collapse_inline(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _extract_body_fallback(body: str) -> str:
    """无有效 frontmatter description 时，从正文首段非空文本提取单行简述。"""
    paragraph: list[str] = []
    first_heading = ""
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            if paragraph:
                break
            continue
        if not paragraph and line.startswith("#"):
            if not first_heading:
                first_heading = line.lstrip("#").strip()
            continue
        paragraph.append(line)

    text = _collapse_inline(" ".join(paragraph)) if paragraph else _collapse_inline(first_heading)
    if len(text) > _FALLBACK_DESC_MAX_CHARS:
        return f"{text[:_FALLBACK_DESC_MAX_CHARS]}…"
    return text


def _parse_skill_description(skill_file: Path) -> str:
    """解析 SKILL.md 顶部 YAML frontmatter 的 description；容错回退正文首段。"""
    try:
        raw = skill_file.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return ""

    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    body = normalized
    match = _FRONTMATTER_RE.match(normalized)
    if match:
        frontmatter_text = match.group(1)
        body = normalized[match.end():]
        try:
            # 每次新建安全 YAML 实例，避免工作线程并发共享内部状态
            data = YAML(typ="safe").load(frontmatter_text)
        except Exception:
            data = None
        if isinstance(data, dict):
            desc = data.get("description")
            if isinstance(desc, str):
                flat = _collapse_inline(desc)
                if flat:
                    return flat
            elif desc is not None and not isinstance(desc, (dict, list)):
                flat = _collapse_inline(str(desc))
                if flat:
                    return flat

    return _extract_body_fallback(body)


def _scan_skills(root: Path) -> list[tuple[str, str]]:
    """实时扫描一级子目录（兼容目录软链接与 Windows Junction），按目录名排序。"""
    entries: list[Path] = []
    try:
        children = list(root.iterdir())
    except OSError:
        return []

    for child in children:
        if child.name.startswith("."):
            continue
        try:
            if not child.is_dir():
                continue
            skill_file = child / "SKILL.md"
            if not skill_file.is_file():
                continue
        except OSError:
            continue
        entries.append(child)

    entries.sort(key=lambda p: p.name)
    return [(entry.name, _parse_skill_description(entry / "SKILL.md")) for entry in entries]


def _is_valid_skill_name(target: str) -> bool:
    """仅允许单纯一级子目录名，拦截路径分隔符、..、隐藏前缀与绝对路径。"""
    return (
        bool(target)
        and "/" not in target
        and "\\" not in target
        and ".." not in target
        and "\x00" not in target
        and ":" not in target
        and not target.startswith(".")
        and not Path(target).is_absolute()
        and Path(target).name == target
    )


def _missing_skill_error(target: str, root: Path) -> ToolError:
    available = [dir_name for dir_name, _ in _scan_skills(root)]
    if available:
        return ToolError(
            f"{ERROR_PREFIX}未找到技能 '{target}'。当前可用技能：{', '.join(available)}。"
        )
    return ToolError(f"{ERROR_PREFIX}未找到技能 '{target}'。当前 skills_dir 下暂无已安装的技能包。")


def skill(name: str = "") -> str:
    """发现并加载外部技能扩展包（涵盖联网搜索与网页抓取、领域知识库、批处理与专用工作流等）。

    无参调用列出当前已安装的技能名称与简介；传入技能名加载目标 SKILL.md 完整操作指南与技能目录绝对路径，随后按指南借用终端或 read 工具执行。

    Args:
        name (str, optional): 目标技能名称；留空（默认 ""）时列出全部可用技能清单。
    """
    roots = _get_skill_roots()
    if not roots:
        return ToolError(_MISSING_DIR_ERROR)

    root = roots[0]
    try:
        if not root.is_dir():
            return ToolError(_MISSING_DIR_ERROR)
    except OSError:
        return ToolError(_MISSING_DIR_ERROR)

    target = name.strip()
    if not target:
        items = _scan_skills(root)
        if not items:
            return "当前 skills_dir 下暂无已安装的技能包。"
        lines = ["# 可用技能清单", ""]
        for dir_name, desc in items:
            if desc:
                lines.append(f"- `{dir_name}`: {desc}")
            else:
                lines.append(f"- `{dir_name}`")
        lines.extend([
            "",
            '提示：调用 `skill(name="<dir_name>")` 加载对应技能的完整操作指南。',
        ])
        return "\n".join(lines)

    if not _is_valid_skill_name(target):
        return ToolError(f"{ERROR_PREFIX}非法的技能名称 '{target}'，仅允许单一一级子目录名。")

    try:
        root_resolved = root.resolve()
        logical_dir = root_resolved / target
        if logical_dir.parent != root_resolved:
            return ToolError(f"{ERROR_PREFIX}非法的技能名称 '{target}'，仅允许单一一级子目录名。")
        if not logical_dir.is_dir():
            return _missing_skill_error(target, root)
        skill_file = logical_dir / "SKILL.md"
        if not skill_file.is_file():
            return _missing_skill_error(target, root)
        skill_dir = logical_dir.resolve()
        # 允许 skill_dir 本身为目录软链接 / Junction，但禁止 SKILL.md 单独越出所在技能目录
        if skill_file.resolve().parent != skill_dir:
            return ToolError(f"{ERROR_PREFIX}技能 '{target}' 的 SKILL.md 路径越界，已拒绝加载。")
        content = skill_file.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        return ToolError(f"{ERROR_PREFIX}读取技能 '{target}' 失败：{e}")

    return (
        f"# Skill: {target}\n"
        f"skill_dir: {skill_dir.as_posix()}\n\n"
        f"{content}"
    )
