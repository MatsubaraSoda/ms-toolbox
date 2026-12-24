import os
from pathlib import Path

from ms_toolbox.config import CONFIG_DIR, sync_defaults, yaml


def get_harness_dir() -> Path:
    """返回 Harness 数据根目录（支持环境变量 MSH_HOME 覆盖，未设置时沿用 CONFIG_DIR / 'harness'）"""
    msh_home = os.environ.get("MSH_HOME", "").strip()
    if msh_home:
        return Path(msh_home).expanduser()
    return CONFIG_DIR / "harness"


def get_sessions_dir() -> Path:
    """返回会话持久化根目录（sessions/），不存在时自动创建"""
    sessions_dir = get_harness_dir() / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    return sessions_dir


def __getattr__(name: str) -> Path:
    if name == "HARNESS_DIR":
        return get_harness_dir()
    if name == "HARNESS_CONFIG_YAML":
        return get_harness_dir() / "config.yaml"
    if name == "AGENTS_YAML":
        return get_harness_dir() / "agents.yaml"
    if name == "SUBAGENTS_YAML":
        return get_harness_dir() / "subagents.yaml"
    if name == "SESSIONS_DIR":
        return get_sessions_dir()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

DEFAULT_HARNESS_CONFIG_YAML = """
port: 8000
max_steps: 5
stream: true
shell_max_output_chars: 50000
docker_image:
skills_dir:
api_key: sk-xx
url: https://openrouter.ai/api/v1/chat/completions
web_provider: tavily
web_api_key:
"""

TEXT_KEYS = ["effort", "workspace_dir", "model", "provider", "system_prompt"]


def get_harness_config() -> dict:
    """读取 harness/config.yaml，不存在时自动生成默认文件并补齐缺失键"""
    harness_dir = get_harness_dir()
    config_yaml = harness_dir / "config.yaml"
    default_cfg = yaml.load(DEFAULT_HARNESS_CONFIG_YAML.strip())

    if not config_yaml.exists():
        harness_dir.mkdir(parents=True, exist_ok=True)
        config_yaml.write_text(DEFAULT_HARNESS_CONFIG_YAML.strip(), encoding="utf-8")
        return default_cfg

    with config_yaml.open("r", encoding="utf-8") as f:
        cfg = yaml.load(f) or {}

    if sync_defaults(cfg, default_cfg):
        with config_yaml.open("w", encoding="utf-8") as f:
            yaml.dump(cfg, f)

    return cfg


def get_shell_max_output_chars() -> int:
    """获取 Shell 类工具单次返回的最大字符数（留空默认 50000）"""
    raw = get_harness_config().get("shell_max_output_chars")
    return 50000 if raw in (None, "") else int(raw)


def get_agents() -> list[dict]:
    """读取 harness/agents.yaml，仅保留各条目实际声明的字段以支持前端局部覆盖"""
    harness_dir = get_harness_dir()
    agents_yaml = harness_dir / "agents.yaml"

    if not agents_yaml.exists():
        harness_dir.mkdir(parents=True, exist_ok=True)
        agents_yaml.write_text("", encoding="utf-8")
        return []

    with agents_yaml.open("r", encoding="utf-8") as f:
        items = yaml.load(f) or []

    agents = []
    for item in items:
        if not item or not item.get("name"):
            continue

        agent = {"name": str(item["name"])}
        for key in TEXT_KEYS:
            if key in item:
                val = "" if item[key] is None else str(item[key])
                if key == "effort" and val == "default":
                    val = ""
                agent[key] = val
        if "tools" in item:
            agent["tools"] = list(item["tools"] or [])
        agents.append(agent)

    return agents


def get_subagents() -> dict[str, dict]:
    """读取 harness/subagents.yaml，返回以 model 为键的可用子会话模型配置表"""
    harness_dir = get_harness_dir()
    subagents_yaml = harness_dir / "subagents.yaml"

    if not subagents_yaml.exists():
        harness_dir.mkdir(parents=True, exist_ok=True)
        subagents_yaml.write_text("", encoding="utf-8")
        return {}

    with subagents_yaml.open("r", encoding="utf-8") as f:
        items = yaml.load(f) or []

    subagents = {}
    for item in items:
        if not item or not item.get("model"):
            continue

        model_id = str(item["model"]).strip()
        if not model_id:
            continue

        subagents[model_id] = {
            "model": model_id,
            "provider": "" if item.get("provider") is None else str(item["provider"]),
            "effort": "" if item.get("effort") in (None, "default") else str(item["effort"]),
        }

    return subagents


def open_config():
    """确保 harness/config.yaml 存在并使用系统默认程序打开"""
    get_harness_config()
    os.startfile(get_harness_dir() / "config.yaml")


def open_agents():
    """确保 harness/agents.yaml 存在并使用系统默认程序打开"""
    get_agents()
    os.startfile(get_harness_dir() / "agents.yaml")
