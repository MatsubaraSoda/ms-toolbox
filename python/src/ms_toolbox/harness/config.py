import os

from ms_toolbox.config import CONFIG_DIR, sync_defaults, yaml

# Harness 专属配置与会话数据目录：%LOCALAPPDATA%/ms-toolbox/harness/
HARNESS_DIR = CONFIG_DIR / "harness"
HARNESS_CONFIG_YAML = HARNESS_DIR / "config.yaml"
AGENTS_YAML = HARNESS_DIR / "agents.yaml"
SUBAGENTS_YAML = HARNESS_DIR / "subagents.yaml"
SESSIONS_DIR = HARNESS_DIR / "sessions"
SESSIONS_DIR.mkdir(parents=True, exist_ok=True)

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
    default_cfg = yaml.load(DEFAULT_HARNESS_CONFIG_YAML.strip())

    if not HARNESS_CONFIG_YAML.exists():
        HARNESS_DIR.mkdir(parents=True, exist_ok=True)
        HARNESS_CONFIG_YAML.write_text(DEFAULT_HARNESS_CONFIG_YAML.strip(), encoding="utf-8")
        return default_cfg

    with HARNESS_CONFIG_YAML.open("r", encoding="utf-8") as f:
        cfg = yaml.load(f) or {}

    if sync_defaults(cfg, default_cfg):
        with HARNESS_CONFIG_YAML.open("w", encoding="utf-8") as f:
            yaml.dump(cfg, f)

    return cfg


def get_shell_max_output_chars() -> int:
    """获取 Shell 类工具单次返回的最大字符数（留空默认 50000）"""
    raw = get_harness_config().get("shell_max_output_chars")
    return 50000 if raw in (None, "") else int(raw)


def get_agents() -> list[dict]:
    """读取 harness/agents.yaml，仅保留各条目实际声明的字段以支持前端局部覆盖"""
    if not AGENTS_YAML.exists():
        HARNESS_DIR.mkdir(parents=True, exist_ok=True)
        AGENTS_YAML.write_text("", encoding="utf-8")
        return []

    with AGENTS_YAML.open("r", encoding="utf-8") as f:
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
    if not SUBAGENTS_YAML.exists():
        HARNESS_DIR.mkdir(parents=True, exist_ok=True)
        SUBAGENTS_YAML.write_text("", encoding="utf-8")
        return {}

    with SUBAGENTS_YAML.open("r", encoding="utf-8") as f:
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
    os.startfile(HARNESS_CONFIG_YAML)


def open_agents():
    """确保 harness/agents.yaml 存在并使用系统默认程序打开"""
    get_agents()
    os.startfile(AGENTS_YAML)
