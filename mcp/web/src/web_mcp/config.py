"""环境变量配置加载与校验（不做任何服务商回退）。"""

from __future__ import annotations

import os
from pathlib import Path
from types import ModuleType

from dotenv import load_dotenv

from . import deepseek, tavily

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = PROJECT_ROOT / ".env"

_CLIENTS: dict[str, ModuleType] = {
    "tavily": tavily,
    "deepseek": deepseek,
}


class ConfigError(Exception):
    """配置缺失或非法；异常文本可直接作为面向调用方的工具错误。

    文案说明：本文件内全部错误文本均为项目自定义文案，非 DeepSeek / MCP 官方原文。
    """


def load_environment() -> None:
    """服务启动时从项目根目录的 .env 加载一次配置，已有环境变量优先。"""
    load_dotenv(dotenv_path=ENV_PATH, override=False)


def get_client() -> tuple[ModuleType, str]:
    """按 PROVIDER 返回唯一对应的客户端和 Key；缺失或非法时直接报错。"""
    provider = os.environ.get("PROVIDER", "").strip()
    if not provider:
        raise ConfigError(
            "网页工具服务暂不可用：当前服务未配置服务提供商（缺少 PROVIDER），"
            "因此无法执行搜索或网页抓取。请在 .env 中将 PROVIDER 设置为 "
            "tavily 或 deepseek 后重试。"
        )
    if provider not in _CLIENTS:
        raise ConfigError(
            "网页工具服务暂不可用：配置的服务提供商（PROVIDER）不受支持，"
            f"当前值为 {provider!r}，目前仅支持 tavily 或 deepseek。"
            "请修正 .env 中的 PROVIDER 后重试。"
        )

    key_field = f"{provider.upper()}_API_KEY"
    api_key = os.environ.get(key_field, "").strip()
    if not api_key:
        raise ConfigError(
            f"网页工具服务暂不可用：当前服务提供商为 {provider}，但缺少 "
            f"{key_field}，因此无法完成请求。请在 .env 中填写 {key_field} 后重试。"
        )

    return _CLIENTS[provider], api_key
