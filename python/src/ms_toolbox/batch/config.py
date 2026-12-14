from ms_toolbox.config import CONFIG_DIR, sync_defaults, yaml

# Batch 模块的配置与数据目录
BATCH_DIR = CONFIG_DIR / "batch"
BATCH_CONFIG_YAML = BATCH_DIR / "config.yaml"

DEFAULT_BATCH_CONFIG_YAML = """
model: "google/gemini-4-hydrogen"
url: "https://openrouter.ai/api/v1/batches"
api_key: sk-xx
"""

def get_batch_config() -> dict:
    """读取 batch/config.yaml，不存在时自动生成默认文件并补齐缺失键"""
    default_cfg = yaml.load(DEFAULT_BATCH_CONFIG_YAML.strip())

    if not BATCH_CONFIG_YAML.exists():
        BATCH_DIR.mkdir(parents=True, exist_ok=True)
        BATCH_CONFIG_YAML.write_text(DEFAULT_BATCH_CONFIG_YAML.strip(), encoding="utf-8")
        return default_cfg

    with BATCH_CONFIG_YAML.open("r", encoding="utf-8") as f:
        cfg = yaml.load(f) or {}

    if sync_defaults(cfg, default_cfg):
        with BATCH_CONFIG_YAML.open("w", encoding="utf-8") as f:
            yaml.dump(cfg, f)

    return cfg