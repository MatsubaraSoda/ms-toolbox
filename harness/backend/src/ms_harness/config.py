import os
import tempfile
import threading
from pathlib import Path

from dotenv import dotenv_values
from platformdirs import user_config_path
from ruamel.yaml import YAML

APP_NAME = "ms-harness"
DEFAULT_HARNESS_DIR: Path = user_config_path(APP_NAME, appauthor=False)

# 配置读写会被工作线程并发调用：整段读写加锁，且每次使用独立的 YAML 实例（其内部状态非线程安全）
_config_lock = threading.RLock()


def sync_defaults(current: dict, default: dict) -> bool:
    """递归检查并补齐缺失的配置项，返回是否有新增"""
    updated = False
    for key, val in default.items():
        if key not in current:
            current[key] = val
            updated = True
        elif isinstance(val, dict) and isinstance(current[key], dict):
            if sync_defaults(current[key], val):
                updated = True
    return updated


def get_harness_dir() -> Path:
    """返回 Harness 数据根目录（支持环境变量 MSH_HOME 覆盖，默认使用 platformdirs 的 ms-harness 目录）"""
    msh_home = os.environ.get("MSH_HOME", "").strip()
    if msh_home:
        return Path(msh_home).expanduser()
    return DEFAULT_HARNESS_DIR


def get_sessions_dir() -> Path:
    """返回会话持久化根目录（sessions/），不存在时自动创建"""
    sessions_dir = get_harness_dir() / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    return sessions_dir


def get_env_file() -> Path:
    """返回敏感凭据 .env 文件路径（MSH_HOME/.env）"""
    return get_harness_dir() / ".env"


def get_mcp_json_path() -> Path:
    """返回标准 MCP 配置文件路径（MSH_HOME/mcp.json）"""
    return get_harness_dir() / "mcp.json"


def __getattr__(name: str) -> Path:
    if name == "HARNESS_DIR":
        return get_harness_dir()
    if name == "HARNESS_CONFIG_YAML":
        return get_harness_dir() / "config.yaml"
    if name == "ENV_FILE":
        return get_env_file()
    if name == "MCP_JSON":
        return get_mcp_json_path()
    if name == "AGENTS_YAML":
        return get_harness_dir() / "agents.yaml"
    if name == "SUBAGENTS_YAML":
        return get_harness_dir() / "subagents.yaml"
    if name == "SESSIONS_DIR":
        return get_sessions_dir()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

DEFAULT_HANDOFF_TOKENS = 256000

VALID_EFFORTS = (
    "max",
    "xhigh",
    "high",
    "medium",
    "low",
    "minimal",
    "none",
)
DEFAULT_EFFORT = "medium"

DEFAULT_ENV_CONTENT = "OPENROUTER_API_KEY=\n"

DEFAULT_HARNESS_CONFIG_YAML = """
port: 8000
max_steps: 0
handoff_tokens: 256000
stream: true
shell_max_output_chars: 50000
skills_dir:
url: https://openrouter.ai/api/v1/chat/completions
"""

TEXT_KEYS = ["effort", "workspace_dir", "model", "provider", "system_prompt"]


def _make_yaml() -> YAML:
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


def _load_yaml(path: Path):
    try:
        with path.open("r", encoding="utf-8") as f:
            return _make_yaml().load(f)
    except Exception as e:
        # 不串联原异常：ruamel 的报错会引用出错行原文，避免向外泄露敏感配置内容
        mark = getattr(e, "problem_mark", None)
        where = f"第 {mark.line + 1} 行，" if mark else ""
        raise RuntimeError(f"配置文件解析异常: {path}（{where}{type(e).__name__}）") from None


def _atomic_write(path: Path, write):
    """写入同目录临时文件后原子替换，避免中途失败留下半截配置"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            write(f)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _load_list(path: Path) -> list[dict]:
    """读取顶层为条目列表的 YAML；空文件与空条目忽略，结构不符抛 RuntimeError"""
    items = _load_yaml(path)
    if items is None:
        return []
    if not isinstance(items, list):
        raise RuntimeError(f"配置文件解析异常: {path}（顶层不是列表，每个条目应以 '- ' 开头）")
    items = [item for item in items if item is not None]
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise RuntimeError(f"配置文件解析异常: {path}（第 {index} 个条目不是键值映射）")
    return items


def _ensure_env_file() -> Path:
    """确保 MSH_HOME/.env 模板存在，绝不覆盖用户已有的 .env 文件"""
    env_file = get_env_file()
    if not env_file.exists():
        _atomic_write(env_file, lambda f: f.write(DEFAULT_ENV_CONTENT))
    return env_file


def get_openrouter_api_key() -> str:
    """读取 OpenRouter API Key：优先 MSH_HOME/.env，未设置或为空时回退进程环境变量"""
    env_file = get_env_file()
    if env_file.is_file():
        values = dotenv_values(env_file, encoding="utf-8")
        key = (values.get("OPENROUTER_API_KEY") or "").strip()
        if key:
            return key
    return os.environ.get("OPENROUTER_API_KEY", "").strip()


def get_harness_config() -> dict:
    """读取 config.yaml，不存在或为空时生成默认文件，并补齐缺失键。

    初始化 MSH_HOME 时若 .env 不存在则同步生成 OPENROUTER_API_KEY= 模板。
    非空文件解析失败时抛 RuntimeError，绝不用默认值覆盖用户已有配置。
    """
    with _config_lock:
        _ensure_env_file()
        config_yaml = get_harness_dir() / "config.yaml"
        default_text = DEFAULT_HARNESS_CONFIG_YAML.strip()
        default_cfg = _make_yaml().load(default_text)

        if not config_yaml.exists() or config_yaml.stat().st_size == 0:
            _atomic_write(config_yaml, lambda f: f.write(default_text))
            return default_cfg

        cfg = _load_yaml(config_yaml)
        if not isinstance(cfg, dict):
            raise RuntimeError(f"配置文件解析异常: {config_yaml}（顶层不是键值映射）")

        if sync_defaults(cfg, default_cfg):
            _atomic_write(config_yaml, lambda f: _make_yaml().dump(cfg, f))

        return cfg


def get_shell_max_output_chars() -> int:
    """获取 Shell 类工具单次返回的最大字符数（留空默认 50000）"""
    raw = get_harness_config().get("shell_max_output_chars")
    return 50000 if raw in (None, "") else int(raw)


def parse_handoff_tokens(raw) -> int:
    """安全解析 handoff_tokens：缺省或非法值回退默认 256000，<= 0 返回 0（关闭自动交接）"""
    if raw in (None, "") or isinstance(raw, bool):
        return DEFAULT_HANDOFF_TOKENS
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return DEFAULT_HANDOFF_TOKENS
        try:
            val = int(text)
        except ValueError:
            return DEFAULT_HANDOFF_TOKENS
    else:
        return DEFAULT_HANDOFF_TOKENS
    return 0 if val <= 0 else val


def get_handoff_tokens() -> int:
    """获取全局自动交接水位基线（默认 256000；<= 0 视为 0 关闭；非法值回退默认）"""
    return parse_handoff_tokens(get_harness_config().get("handoff_tokens"))


def get_agents() -> list[dict]:
    """读取 agents.yaml，仅保留各条目实际声明的字段以支持前端局部覆盖"""
    with _config_lock:
        agents_yaml = get_harness_dir() / "agents.yaml"

        if not agents_yaml.exists():
            _atomic_write(agents_yaml, lambda f: None)
            return []

        items = _load_list(agents_yaml)

    agents = []
    for item in items:
        if not item.get("name"):
            continue

        agent = {"name": str(item["name"])}
        for key in TEXT_KEYS:
            if key in item:
                val = "" if item[key] is None else str(item[key])
                if key == "effort":
                    candidate = val.strip()
                    val = candidate if candidate in VALID_EFFORTS else DEFAULT_EFFORT
                agent[key] = val
        if "tools" in item:
            tools = [] if item["tools"] is None else item["tools"]
            if not isinstance(tools, list):
                raise RuntimeError(f"配置文件解析异常: {agents_yaml}（{agent['name']} 的 tools 不是列表）")
            agent["tools"] = list(tools)
        if "skills" in item:
            skills = [] if item["skills"] is None else item["skills"]
            if not isinstance(skills, list):
                raise RuntimeError(f"配置文件解析异常: {agents_yaml}（{agent['name']} 的 skills 不是列表）")
            agent["skills"] = list(skills)
        if "mcp" in item:
            mcp = [] if item["mcp"] is None else item["mcp"]
            if not isinstance(mcp, list):
                raise RuntimeError(f"配置文件解析异常: {agents_yaml}（{agent['name']} 的 mcp 不是列表）")
            agent["mcp"] = list(mcp)
        agents.append(agent)

    return agents


def get_subagents() -> dict[str, dict]:
    """读取 subagents.yaml，返回以 model 为键的可用子会话模型配置表"""
    with _config_lock:
        subagents_yaml = get_harness_dir() / "subagents.yaml"

        if not subagents_yaml.exists():
            _atomic_write(subagents_yaml, lambda f: None)
            return {}

        items = _load_list(subagents_yaml)

    subagents = {}
    for item in items:
        if not item.get("model"):
            continue

        model_id = str(item["model"]).strip()
        if not model_id:
            continue

        raw_effort = item.get("effort")
        effort = ""
        if raw_effort is not None:
            candidate = str(raw_effort).strip()
            if candidate in VALID_EFFORTS:
                effort = candidate

        subagents[model_id] = {
            "model": model_id,
            "provider": "" if item.get("provider") is None else str(item["provider"]).strip(),
            "effort": effort,
            "note": "" if item.get("note") is None else str(item["note"]).strip(),
        }

    return subagents


def open_harness_dir():
    """确保 Harness 数据目录存在，并用系统资源管理器打开"""
    harness_dir = get_harness_dir()
    harness_dir.mkdir(parents=True, exist_ok=True)
    os.startfile(harness_dir)
