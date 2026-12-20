"""VoiceType 配置加载、默认值同步与运行时热读取校验模块。"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path

from ruamel.yaml import YAMLError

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


class ConfigError(RuntimeError):
    """配置文件读取或字段校验异常（运行期捕获后应保留已录音频并退回 PAUSED 态允许重试）。"""


@dataclass(frozen=True, slots=True)
class ASRRequestConfig:
    """单次语音转写请求的运行时配置快照。"""

    api_key: str
    url: str
    model: str
    timeout_connect: float = 10.0
    timeout_read: float = 45.0


def get_voicetype_config(*, sync_disk: bool = True) -> dict:
    """读取 voicetype/config.yaml。

    Args:
        sync_disk: 为 True（默认，用于启动阶段）时，若文件不存在则生成默认文件，且自动将缺失键补齐回写磁盘；
            为 False（用于每次转录前热读取）时，仅在内存中合并缺省键，绝不反向改写磁盘文件以免干扰外部编辑器。
    """
    default_cfg = yaml.load(DEFAULT_VOICETYPE_CONFIG_YAML.strip())

    if not VOICETYPE_CONFIG_YAML.exists():
        if sync_disk:
            VOICETYPE_DIR.mkdir(parents=True, exist_ok=True)
            VOICETYPE_CONFIG_YAML.write_text(
                DEFAULT_VOICETYPE_CONFIG_YAML.strip() + "\n",
                encoding="utf-8",
            )
        return dict(default_cfg)

    try:
        with VOICETYPE_CONFIG_YAML.open("r", encoding="utf-8") as f:
            cfg = yaml.load(f)
    except YAMLError as exc:
        raise ConfigError("config.yaml YAML 语法格式错误，请检查缩进与冒号") from exc
    except OSError as exc:
        raise ConfigError(f"无法读取 config.yaml ({exc})") from exc

    if cfg is None:
        cfg = {}
    elif not isinstance(cfg, dict):
        raise ConfigError("config.yaml 顶层结构必须为键值对映射")

    if sync_defaults(cfg, default_cfg) and sync_disk:
        with VOICETYPE_CONFIG_YAML.open("w", encoding="utf-8") as f:
            yaml.dump(cfg, f)

    return dict(cfg)


def load_asr_request_config() -> ASRRequestConfig:
    """在发起转录前无副作用热读取 config.yaml 并校验单次 ASR 请求所需字段。"""
    cfg = get_voicetype_config(sync_disk=False)

    api_key = str(cfg.get("api_key") or "").strip()
    if not api_key:
        raise ConfigError("未配置 API Key，请在 config.yaml 中填写 api_key")

    url = str(cfg.get("url") or "").strip()
    if not url:
        raise ConfigError("未配置接口地址，请在 config.yaml 中填写 url")

    model = str(cfg.get("model") or "").strip()
    if not model:
        raise ConfigError("未配置模型标识，请在 config.yaml 中填写 model")

    try:
        timeout_connect = float(cfg.get("timeout_connect"))
        timeout_read = float(cfg.get("timeout_read"))
    except (TypeError, ValueError) as exc:
        raise ConfigError("超时配置无效，timeout_connect 与 timeout_read 必须为正数") from exc

    if (
        not math.isfinite(timeout_connect)
        or not math.isfinite(timeout_read)
        or timeout_connect <= 0
        or timeout_read <= 0
    ):
        raise ConfigError("超时配置无效，timeout_connect 与 timeout_read 必须为正数")

    return ASRRequestConfig(
        api_key=api_key,
        url=url,
        model=model,
        timeout_connect=timeout_connect,
        timeout_read=timeout_read,
    )
