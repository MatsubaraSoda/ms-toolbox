import os
from pathlib import Path

from ms_toolbox.config import CONFIG_DIR, sync_defaults, yaml

# Batch 模块的配置与数据目录（支持通过环境变量覆盖，便于 GUI 子进程测试隔离）
_env_dir = os.environ.get("MS_TOOLBOX_BATCH_DIR")
BATCH_DIR = Path(_env_dir) if _env_dir else (CONFIG_DIR / "batch")
BATCH_CONFIG_YAML = BATCH_DIR / "config.yaml"

DEFAULT_BATCH_CONFIG_YAML = """
model: "google/gemini-4-hydrogen"
url: "https://openrouter.ai/api/v1/batches"
api_key: sk-xx
"""


def get_batch_config() -> dict:
    """读取 batch/config.yaml，不存在时自动生成默认文件并补齐缺失键"""
    config_yaml = BATCH_DIR / "config.yaml"
    default_cfg = yaml.load(DEFAULT_BATCH_CONFIG_YAML.strip())

    if not config_yaml.exists():
        BATCH_DIR.mkdir(parents=True, exist_ok=True)
        config_yaml.write_text(DEFAULT_BATCH_CONFIG_YAML.strip(), encoding="utf-8")
        return default_cfg

    with config_yaml.open("r", encoding="utf-8") as f:
        cfg = yaml.load(f) or {}

    if sync_defaults(cfg, default_cfg):
        with config_yaml.open("w", encoding="utf-8") as f:
            yaml.dump(cfg, f)

    return cfg
