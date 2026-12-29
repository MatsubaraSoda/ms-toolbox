"""外部原生工具加载器：从 config.yaml 的 tools_dir 动态发现并编译零 SDK 依赖的 Python 工具。"""

from collections.abc import Callable, Collection
from dataclasses import dataclass
import importlib
import importlib.util
import inspect
from pathlib import Path
import sys
import threading
import types

from docstring_parser import parse

from ms_harness.config import get_harness_config
from ms_harness.tools.utils import function_to_tool

_NAMESPACE_PKG = "msh_ext_tools"

_cache_lock = threading.RLock()
_cache_key: tuple | None = None
_cache_entries: dict[str, "ExternalToolEntry"] = {}


@dataclass(frozen=True)
class ExternalToolEntry:
    name: str
    func: Callable
    schema: dict
    description: str
    source: Path


def clear_external_tools_cache() -> None:
    """清空外部工具模块热缓存（测试或手动重置时使用）。"""
    global _cache_key, _cache_entries
    with _cache_lock:
        _cache_key = None
        _cache_entries = {}
        _purge_namespace_modules()


def _purge_namespace_modules() -> None:
    prefix = f"{_NAMESPACE_PKG}."
    for mod_name in list(sys.modules):
        if mod_name == _NAMESPACE_PKG or mod_name.startswith(prefix):
            sys.modules.pop(mod_name, None)


def _iter_pkg_py_files(pkg_dir: Path) -> list[Path]:
    files: list[Path] = []

    def walk(directory: Path):
        for child in sorted(directory.iterdir(), key=lambda p: p.name):
            name = child.name
            if name.startswith(".") or name == "__pycache__":
                continue
            if child.is_dir():
                walk(child)
            elif child.is_file() and child.suffix == ".py":
                files.append(child)

    walk(pkg_dir)
    return files


def _discover_candidates(root: Path) -> list[tuple[str, Path, bool]]:
    """按字典序扫描 tools_dir 下一级非隐藏包目录与顶层 *.py 模块。

    返回列表元素为 (module_short_name, entry_file, is_package)。
    """
    candidates: list[tuple[str, Path, bool]] = []
    seen_names: dict[str, Path] = {}

    for child in sorted(root.iterdir(), key=lambda p: p.name):
        name = child.name
        if name.startswith(".") or name.startswith("_"):
            continue
        if child.is_dir():
            init_file = child / "__init__.py"
            if not init_file.is_file():
                continue
            short_name = name
            entry_file = init_file
            is_pkg = True
        elif child.is_file() and child.suffix == ".py":
            short_name = child.stem
            entry_file = child
            is_pkg = False
        else:
            continue

        if not short_name.isidentifier():
            raise ValueError(f"外部工具模块名非法（不是合法 Python 标识符）: {child}")
        if short_name in seen_names:
            raise ValueError(
                f"外部工具模块名冲突: {short_name!r}（{seen_names[short_name]} 与 {child}）"
            )
        seen_names[short_name] = child
        candidates.append((short_name, entry_file, is_pkg))

    return candidates


def _compute_fingerprint(
    root: Path,
    candidates: list[tuple[str, Path, bool]],
    builtin_names: tuple[str, ...],
) -> tuple:
    entry_sigs = []
    for short_name, entry_file, is_pkg in candidates:
        if is_pkg:
            pkg_dir = entry_file.parent
            py_sigs = tuple(
                (
                    f.relative_to(pkg_dir).as_posix(),
                    st.st_mtime_ns,
                    st.st_size,
                )
                for f in _iter_pkg_py_files(pkg_dir)
                for st in (f.stat(),)
            )
        else:
            st = entry_file.stat()
            py_sigs = ((entry_file.name, st.st_mtime_ns, st.st_size),)
        entry_sigs.append((short_name, is_pkg, py_sigs))
    return (str(root.resolve()), builtin_names, tuple(entry_sigs))


def _compile_external_tool(
    func: object,
    source: Path,
    builtin_set: frozenset[str],
    existing: dict[str, ExternalToolEntry],
) -> ExternalToolEntry:
    if not callable(func):
        raise ValueError(f"外部工具模块 {source} 的 TOOLS 包含不可调用对象: {func!r}")

    name = getattr(func, "__name__", "")
    if not isinstance(name, str) or not name.isidentifier():
        raise ValueError(f"外部工具模块 {source} 的 TOOLS 包含非法函数名: {name!r}")

    if name in builtin_set:
        raise ValueError(f"外部工具 {name!r} 不得覆盖同名内置工具（来源：{source}）")
    if name in existing:
        raise ValueError(
            f"外部工具重名冲突: {name!r}（{existing[name].source} 与 {source}）"
        )

    raw_doc = getattr(func, "__doc__", None)
    if not isinstance(raw_doc, str) or not raw_doc.strip():
        raise ValueError(f"外部工具 {name!r} 缺少有效的 Google 风格 Docstring（来源：{source}）")

    try:
        parsed_doc = parse(raw_doc)
        schema = function_to_tool(func)
    except Exception as e:
        raise ValueError(f"外部工具 {name!r} Schema 生成失败（来源：{source}）：{e}") from e

    short_desc = (parsed_doc.short_description or "").strip().rstrip("。")
    full_desc = (schema.get("function", {}).get("description") or "").strip()
    if not short_desc or not full_desc:
        raise ValueError(f"外部工具 {name!r} 的 Docstring 缺少有效简介描述（来源：{source}）")

    # 校验签名参数均已在 Docstring Args 中声明，避免生成残缺 Schema
    props = schema["function"]["parameters"]["properties"]
    sig = inspect.signature(func)
    missing_params = [
        p.name
        for p in sig.parameters.values()
        if p.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
        and p.name not in props
    ]
    if missing_params:
        raise ValueError(
            f"外部工具 {name!r} Schema 生成失败（来源：{source}）：Docstring 缺少参数说明 {missing_params}"
        )

    return ExternalToolEntry(
        name=name,
        func=func,
        schema=schema,
        description=short_desc,
        source=source,
    )


def _load_module(short_name: str, entry_file: Path, is_pkg: bool):
    full_name = f"{_NAMESPACE_PKG}.{short_name}"
    search_locations = [str(entry_file.parent.resolve())] if is_pkg else None
    spec = importlib.util.spec_from_file_location(
        full_name,
        str(entry_file.resolve()),
        submodule_search_locations=search_locations,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法为外部工具模块创建加载规范: {entry_file}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as e:
        raise RuntimeError(f"加载外部工具模块失败 ({entry_file}): {e}") from e
    return module


def load_external_tools(
    tools_dir: str | Path | None = None,
    *,
    builtin_names: Collection[str] = (),
) -> dict[str, ExternalToolEntry]:
    """扫描并加载 tools_dir 下的外部原生工具，返回保序 dict[name, ExternalToolEntry]。

    - tools_dir 未配置或目录不存在时返回空字典；
    - 目录存在时按字典序加载所有非隐藏包目录 (<pkg>/__init__.py) 与顶层非隐藏 *.py；
    - 校验显式 TOOLS、禁止覆盖内置工具、禁止重名、校验 Docstring 与 Schema；失败直接抛错；
    - 基于文件 mtime/size 做轻量热缓存。
    """
    global _cache_key, _cache_entries

    if tools_dir is None:
        raw_dir = str(get_harness_config().get("tools_dir") or "").strip()
    else:
        raw_dir = str(tools_dir).strip()

    if not raw_dir:
        return {}

    root = Path(raw_dir).expanduser()
    try:
        if not root.exists() or not root.is_dir():
            return {}
    except OSError:
        return {}

    builtin_tuple = tuple(sorted(set(builtin_names)))
    builtin_set = frozenset(builtin_tuple)

    with _cache_lock:
        candidates = _discover_candidates(root)
        fingerprint = _compute_fingerprint(root, candidates, builtin_tuple)
        if _cache_key == fingerprint:
            return dict(_cache_entries)

        _purge_namespace_modules()
        importlib.invalidate_caches()

        ns_pkg = types.ModuleType(_NAMESPACE_PKG)
        ns_pkg.__path__ = []
        sys.modules[_NAMESPACE_PKG] = ns_pkg

        entries: dict[str, ExternalToolEntry] = {}
        try:
            for short_name, entry_file, is_pkg in candidates:
                module = _load_module(short_name, entry_file, is_pkg)
                if not hasattr(module, "TOOLS"):
                    raise ValueError(
                        f"外部工具模块 {entry_file} 必须显式定义顶层 TOOLS 列表或元组"
                    )
                raw_tools = getattr(module, "TOOLS")
                if not isinstance(raw_tools, (list, tuple)):
                    raise ValueError(
                        f"外部工具模块 {entry_file} 的 TOOLS 必须是 list 或 tuple，实际为 {type(raw_tools).__name__}"
                    )
                for func in raw_tools:
                    entry = _compile_external_tool(func, entry_file, builtin_set, entries)
                    entries[entry.name] = entry
        except Exception:
            _purge_namespace_modules()
            _cache_key = None
            _cache_entries = {}
            raise

        _cache_key = fingerprint
        _cache_entries = entries
        return dict(entries)
