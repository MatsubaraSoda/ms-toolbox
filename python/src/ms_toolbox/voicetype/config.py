"""VoiceType 配置加载与默认值同步模块。"""

from pathlib import Path

from ms_toolbox.config import CONFIG_DIR, sync_defaults, yaml

# VoiceType 专属配置目录：%LOCALAPPDATA%/ms-toolbox/voicetype/
VOICETYPE_DIR: Path = CONFIG_DIR / "voicetype"
VOICETYPE_CONFIG_YAML: Path = VOICETYPE_DIR / "config.yaml"

DEFAULT_VOICETYPE_CONFIG_YAML = """
api_key:
url: https://openrouter.ai/api/v1/audio/transcriptions
model: qwen/qwen3-asr-0.6b
timeout_connect: 10.0
timeout_read: 45.0
hotkey_record: alt+q
hotkey_send: alt+w
"""


def get_voicetype_config() -> dict:
    """读取 voicetype/config.yaml，不存在时自动生成默认文件并补齐缺失键。"""
    default_cfg = yaml.load(DEFAULT_VOICETYPE_CONFIG_YAML.strip())

    if not VOICETYPE_CONFIG_YAML.exists():
        VOICETYPE_DIR.mkdir(parents=True, exist_ok=True)
        VOICETYPE_CONFIG_YAML.write_text(
            DEFAULT_VOICETYPE_CONFIG_YAML.strip() + "\n",
            encoding="utf-8",
        )
        return dict(default_cfg)

    with VOICETYPE_CONFIG_YAML.open("r", encoding="utf-8") as f:
        cfg = yaml.load(f) or {}

    if sync_defaults(cfg, default_cfg):
        with VOICETYPE_CONFIG_YAML.open("w", encoding="utf-8") as f:
            yaml.dump(cfg, f)

    return dict(cfg)
