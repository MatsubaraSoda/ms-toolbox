import re
from pathlib import Path

from ruamel.yaml import YAML

from ms_harness.config import get_harness_config
from ms_harness.tools.utils import ERROR_PREFIX, ToolError

_FRONTMATTER_RE = re.compile(r"^---[ \t]*\n((?:.*\n)*?)---[ \t]*(?:\n|$)")
_FALLBACK_DESC_MAX_CHARS = 200
_MISSING_DIR_ERROR = f"{ERROR_PREFIX}config.yaml 未配置有效的 skills_dir，技能扩展不可用。"
_STANDARD_SUBDIRS = ("scripts", "references", "assets")
_STANDARD_SUBDIR_SET = frozenset(_STANDARD_SUBDIRS)
SKILL_MAX_CHARS = 50000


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


def _scan_standard_files(skill_dir: Path) -> list[str]:
    """扫描 agentskills.io 标准的 scripts/、references/、assets/ 下的非隐藏常规文件。"""
    results: list[str] = []
    base = skill_dir.resolve()

    def walk(directory: Path, rel_parts: tuple[str, ...]):
        try:
            children = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for child in children:
            name = child.name
            if name.startswith(".") or name == "__pycache__":
                continue
            try:
                resolved = child.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(base):
                continue
            child_parts = (*rel_parts, name)
            try:
                if child.is_dir():
                    walk(child, child_parts)
                elif child.is_file():
                    results.append("/".join(child_parts))
            except OSError:
                continue

    for subdir_name in _STANDARD_SUBDIRS:
        subdir = base / subdir_name
        try:
            if not subdir.is_dir():
                continue
            if not subdir.resolve().is_relative_to(base):
                continue
        except OSError:
            continue
        walk(subdir, (subdir_name,))

    return results


def _normalize_skill_rel_path(raw_path: str) -> str | None:
    """归一化并按 agentskills.io 白名单校验技能包内相对路径。"""
    norm = raw_path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm or norm.startswith("/") or "\x00" in norm or ":" in norm:
        return None
    parts = norm.split("/")
    for part in parts:
        if not part or part in (".", "..") or part.startswith("."):
            return None
    if norm == "SKILL.md":
        return norm
    if len(parts) >= 2 and parts[0] in _STANDARD_SUBDIR_SET:
        return norm
    return None


def _read_utf8_text_file(file_path: Path, label: str) -> str | ToolError:
    """读取 UTF-8 纯文本文件（拒绝含 \\x00 二进制内容，超 50000 字符截断）。"""
    try:
        raw_bytes = file_path.read_bytes()
    except OSError as e:
        return ToolError(f"{ERROR_PREFIX}读取 '{label}' 失败：{e}")

    if b"\x00" in raw_bytes:
        return ToolError(
            f"{ERROR_PREFIX}文件 '{label}' 为二进制文件，skill 仅支持读取 UTF-8 纯文本文件。"
        )
    try:
        text = raw_bytes.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        return ToolError(
            f"{ERROR_PREFIX}文件 '{label}' 不是有效的 UTF-8 纯文本文件，无法读取。"
        )

    if len(text) > SKILL_MAX_CHARS:
        return (
            f"{text[:SKILL_MAX_CHARS]}\n\n"
            f"[文件共 {len(text)} 字符，超出 {SKILL_MAX_CHARS} 字符上限，仅展示前 {SKILL_MAX_CHARS} 字符]"
        )
    return text


def skill(name: str = "", path: str = "") -> str:
    """遵循 agentskills.io 开放标准的只读技能知识加载工具（零代码执行入口，不依赖 read 或 shell）。

    无参调用列出当前已安装的技能清单；仅传 `name` 读取对应 `SKILL.md` 全文、`skill_dir` 与标准附属目录（`scripts/`、`references/`、`assets/`）文件列表；同时传入 `name` 与 `path` 直接读取 `SKILL.md` 或上述标准子目录下的非隐藏 UTF-8 纯文本文件。

    Args:
        name (str, optional): 目标技能名称；留空（默认 ""）时列出全部可用技能清单。
        path (str, optional): 技能包内相对路径，仅允许 `SKILL.md` 或 `scripts/`、`references/`、`assets/` 下的非隐藏文本文件；须与 `name` 同时传入。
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
    rel_raw = path.strip()

    if not target:
        if rel_raw:
            return ToolError(
                f"{ERROR_PREFIX}读取技能包内文件时必须同时指定技能名称 name。"
            )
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
    except OSError as e:
        return ToolError(f"{ERROR_PREFIX}读取技能 '{target}' 失败：{e}")

    if rel_raw:
        norm_path = _normalize_skill_rel_path(rel_raw)
        if norm_path is None:
            return ToolError(
                f"{ERROR_PREFIX}非法的技能包内路径 '{rel_raw}'。"
                "遵循 agentskills.io 开放标准，仅允许读取 SKILL.md 或 scripts/、references/、assets/ 下的非隐藏文本文件。"
            )
        try:
            target_file = (skill_dir / norm_path).resolve()
        except OSError as e:
            return ToolError(f"{ERROR_PREFIX}读取技能 '{target}' 文件 '{norm_path}' 失败：{e}")
        if not target_file.is_relative_to(skill_dir):
            return ToolError(
                f"{ERROR_PREFIX}技能 '{target}' 的文件 '{norm_path}' 路径越界，已拒绝读取。"
            )
        if not target_file.is_file():
            return ToolError(
                f"{ERROR_PREFIX}技能 '{target}' 中未找到文件 '{norm_path}'。"
            )
        return _read_utf8_text_file(target_file, f"{target}/{norm_path}")

    # 仅传 name：读取 SKILL.md 全文 + skill_dir + 标准子目录文件清单
    try:
        # 允许 skill_dir 本身为目录软链接 / Junction，但禁止 SKILL.md 单独越出所在技能目录
        if skill_file.resolve().parent != skill_dir:
            return ToolError(f"{ERROR_PREFIX}技能 '{target}' 的 SKILL.md 路径越界，已拒绝加载。")
    except OSError as e:
        return ToolError(f"{ERROR_PREFIX}读取技能 '{target}' 失败：{e}")

    content = _read_utf8_text_file(skill_file, f"{target}/SKILL.md")
    if isinstance(content, ToolError):
        return content

    parts = [
        f"# Skill: {target}\nskill_dir: {skill_dir.as_posix()}\n\n{content}"
    ]
    extra_files = _scan_standard_files(skill_dir)
    if extra_files:
        file_lines = [
            f'## 包内附属文件（可通过 skill(name="{target}", path="<rel_path>") 读取纯文本）',
            *(f"- `{rel}`" for rel in extra_files),
        ]
        parts.append("\n".join(file_lines))

    return "\n\n".join(parts)
