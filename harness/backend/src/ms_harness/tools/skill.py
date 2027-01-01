from collections.abc import Callable
import re
from pathlib import Path

from ruamel.yaml import YAML

from ms_harness.tools.utils import ERROR_PREFIX, ToolError

_FRONTMATTER_RE = re.compile(r"^---[ \t]*\n((?:.*\n)*?)---[ \t]*(?:\n|$)")
_FALLBACK_DESC_MAX_CHARS = 200
_MISSING_DIR_ERROR = f"{ERROR_PREFIX}config.yaml 未配置有效的 skills_dir，技能扩展不可用。"
_STANDARD_SUBDIRS = ("scripts", "references", "assets")
_STANDARD_SUBDIR_SET = frozenset(_STANDARD_SUBDIRS)
SKILL_MAX_CHARS = 50000


def _resolve_skills_root(cfg: dict | None = None) -> Path | None:
    """解析单一全局 skills_dir 根目录；未配置、非字符串、不存在、非目录或读取异常返回 None。"""
    if cfg is None:
        from ms_harness.config import get_harness_config

        try:
            cfg = get_harness_config()
        except (RuntimeError, OSError):
            return None
    if not isinstance(cfg, dict):
        return None
    raw = cfg.get("skills_dir")
    if not isinstance(raw, str):
        return None
    skills_dir = raw.strip()
    if not skills_dir:
        return None
    try:
        root = Path(skills_dir).expanduser()
        if not root.is_dir():
            return None
        return root
    except OSError:
        return None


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


def _scan_skills(root: Path) -> list[tuple[str, str]]:
    """实时扫描一级子目录（兼容目录软链接与 Windows Junction），按目录名升序返回。"""
    entries: list[Path] = []
    try:
        children = list(root.iterdir())
    except OSError:
        return []

    for child in children:
        if not _is_valid_skill_name(child.name):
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


def discover_skills(cfg: dict | None = None) -> list[dict[str, str]]:
    """扫描单一全局 skills_dir 下含 SKILL.md 的一级非隐藏合法子目录，返回按 name 升序的清单。"""
    root = _resolve_skills_root(cfg)
    if root is None:
        return []
    return [
        {"name": name, "description": desc}
        for name, desc in _scan_skills(root)
    ]


def _extract_available_map(available: list[dict] | list[str]) -> dict[str, str]:
    if not isinstance(available, list):
        raise ValueError("available 必须是列表")
    desc_map: dict[str, str] = {}
    for entry in available:
        if isinstance(entry, str):
            desc_map[entry] = ""
        elif isinstance(entry, dict) and isinstance(entry.get("name"), str):
            raw_desc = entry.get("description")
            desc_map[entry["name"]] = (
                _collapse_inline(raw_desc) if isinstance(raw_desc, str) else ""
            )
        else:
            raise ValueError("available 的每一项必须是字符串或包含 name 字段的字典")
    return desc_map


def validate_skill_names(
    skills: object,
    available: list[dict] | list[str] | None = None,
) -> list[str]:
    """严格 Fail-closed 校验会话级 skills 列表，返回保序独立拷贝。"""
    if not isinstance(skills, list):
        raise ValueError("skills 必须是字符串列表")

    seen: set[str] = set()
    for item in skills:
        if not isinstance(item, str) or not item:
            raise ValueError("skills 的每一项必须是非空字符串")
        if item != item.strip():
            raise ValueError(f"skill 名称不能包含首尾空白: {item!r}")
        if not _is_valid_skill_name(item):
            raise ValueError(f"非法 skill 名称: {item!r}")
        if item in seen:
            raise ValueError(f"skills 中存在重复项: {item}")
        seen.add(item)

    if available is not None:
        available_map = _extract_available_map(available)
    elif not skills:
        return []
    else:
        available_map = _extract_available_map(discover_skills())

    if not skills:
        return []

    for item in skills:
        if item not in available_map:
            raise ValueError(f"不可用的 skill: {item}")

    return list(skills)


def build_skill_schema(
    selected_skills: list[str],
    available: list[dict] | list[str] | None = None,
) -> dict:
    """为本会话已启用的非空 skills 动态生成专属 OpenAI Tool Schema（供编译期静态冻结）。"""
    avail = discover_skills() if available is None else available
    validated = validate_skill_names(selected_skills, avail)
    if not validated:
        raise ValueError("selected_skills 不能为空；空选择不应注册 skill schema")

    desc_map = _extract_available_map(avail)
    skill_lines = [
        f"- {name}: {desc_map[name]}" if desc_map.get(name) else f"- {name}"
        for name in validated
    ]
    description = (
        "遵循 agentskills.io 开放标准的只读技能知识加载工具（零代码执行入口，不依赖 read 或 shell）。\n\n"
        "已启用技能：\n"
        + "\n".join(skill_lines)
        + "\n\n"
        "仅传 `name` 读取对应技能的 `SKILL.md` 全文、`skill_dir` 与标准附属目录（`scripts/`、`references/`、`assets/`）文件清单；"
        "同时传入 `name` 与 `path` 直接读取 `SKILL.md` 或上述标准子目录下的非隐藏 UTF-8 纯文本文件（超出 50000 字符会截断）。"
    )

    return {
        "type": "function",
        "function": {
            "name": "skill",
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "enum": list(validated),
                        "description": "目标技能名称（必填，须为已启用技能之一）。",
                    },
                    "path": {
                        "type": "string",
                        "description": (
                            "技能包内相对路径（可选），仅允许 `SKILL.md` 或 `scripts/`、`references/`、`assets/` "
                            "下的非隐藏 UTF-8 纯文本文件；留空时返回 `SKILL.md` 与附属文件清单。"
                        ),
                    },
                },
                "required": ["name"],
            },
        },
    }


def format_skills_doc(
    skills: list[dict] | list[str] | None = None,
    indent: str = "",
) -> str:
    """格式化当前可用 skills 简表（供 subagent 委派手册动态拼接；空时返回空串）。"""
    items = discover_skills() if skills is None else skills
    if not items:
        return ""
    lines: list[str] = []
    for entry in items:
        if isinstance(entry, dict):
            name = str(entry.get("name") or "")
            raw_desc = entry.get("description")
            desc = _collapse_inline(raw_desc) if isinstance(raw_desc, str) else ""
        else:
            name = str(entry)
            desc = ""
        if not name:
            continue
        if desc:
            lines.append(f'{indent}- `"{name}"`: {desc}')
        else:
            lines.append(f'{indent}- `"{name}"`')
    return "\n".join(lines)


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


def create_skill_tool(
    selected_skills: list[str],
    *,
    available: list[dict] | list[str] | None = None,
) -> Callable[[str, str], str]:
    """为本会话已启用的非空 skills 构建带运行期白名单硬拦截的只读 skill 工具闭包。"""
    validated = validate_skill_names(selected_skills, available)
    if not validated:
        raise ValueError("selected_skills 不能为空")

    allowed_tuple = tuple(validated)
    allowed_set = frozenset(allowed_tuple)

    def skill(name: str = "", path: str = "") -> str:
        if (
            not isinstance(name, str)
            or not name
            or name != name.strip()
            or name not in allowed_set
        ):
            return ToolError(
                f"{ERROR_PREFIX}skill 名称无效或未在本会话启用: {name!r}"
                f"（已启用：{', '.join(allowed_tuple)}）。"
            )

        root = _resolve_skills_root()
        if root is None:
            return ToolError(_MISSING_DIR_ERROR)

        if path is None:
            rel_raw = ""
        elif not isinstance(path, str):
            return ToolError(f"{ERROR_PREFIX}非法或不允许的 skill 文件路径: {path!r}")
        else:
            rel_raw = path.strip()

        try:
            root_resolved = root.resolve()
            logical_dir = root_resolved / name
            if logical_dir.parent != root_resolved:
                return ToolError(f"{ERROR_PREFIX}skill 名称无效或未在本会话启用: {name!r}")
            if not logical_dir.is_dir():
                return ToolError(f"{ERROR_PREFIX}skill 不存在或缺少 SKILL.md: {name}")
            skill_file = logical_dir / "SKILL.md"
            if not skill_file.is_file():
                return ToolError(f"{ERROR_PREFIX}skill 不存在或缺少 SKILL.md: {name}")
            skill_dir = logical_dir.resolve()
        except OSError as e:
            return ToolError(f"{ERROR_PREFIX}读取技能 '{name}' 失败：{e}")

        if rel_raw:
            norm_path = _normalize_skill_rel_path(rel_raw)
            if norm_path is None:
                return ToolError(
                    f"{ERROR_PREFIX}非法或不允许的 skill 文件路径: {rel_raw!r}。"
                    "遵循 agentskills.io 开放标准，仅允许读取 SKILL.md 或 scripts/、references/、assets/ 下的非隐藏文本文件。"
                )
            try:
                target_file = (skill_dir / norm_path).resolve()
            except OSError as e:
                return ToolError(f"{ERROR_PREFIX}读取技能 '{name}' 文件 '{norm_path}' 失败：{e}")
            if not target_file.is_relative_to(skill_dir):
                return ToolError(
                    f"{ERROR_PREFIX}非法或不允许的 skill 文件路径: {rel_raw!r}（路径越界，已拒绝读取）。"
                )
            if not target_file.is_file():
                return ToolError(
                    f"{ERROR_PREFIX}技能 '{name}' 中未找到文件 '{norm_path}'。"
                )
            return _read_utf8_text_file(target_file, f"{name}/{norm_path}")

        try:
            # 允许 skill_dir 本身为目录软链接 / Junction，但禁止 SKILL.md 单独越出所在技能目录
            if skill_file.resolve().parent != skill_dir:
                return ToolError(f"{ERROR_PREFIX}技能 '{name}' 的 SKILL.md 路径越界，已拒绝加载。")
        except OSError as e:
            return ToolError(f"{ERROR_PREFIX}读取技能 '{name}' 失败：{e}")

        content = _read_utf8_text_file(skill_file, f"{name}/SKILL.md")
        if isinstance(content, ToolError):
            return content

        parts = [
            f"# Skill: {name}\nskill_dir: {skill_dir.as_posix()}\n\n{content}"
        ]
        extra_files = _scan_standard_files(skill_dir)
        if extra_files:
            file_lines = [
                f'## 包内附属文件（可通过 skill(name="{name}", path="<rel_path>") 读取纯文本）',
                *(f"- `{rel}`" for rel in extra_files),
            ]
            parts.append("\n".join(file_lines))

        return "\n\n".join(parts)

    skill.__name__ = "skill"
    return skill
