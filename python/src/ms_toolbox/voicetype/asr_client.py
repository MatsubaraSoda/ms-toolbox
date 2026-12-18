"""OpenRouter 统一语音转写（STT）客户端（原生 Auto 多语种识别）。"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import time
from typing import Any

import requests


class ASRError(RuntimeError):
    """云端语音转写异常（状态机捕获后应保留音频缓冲并退回 PAUSED 态允许重试）。"""


@dataclass(frozen=True, slots=True)
class TranscriptionResult:
    """单次语音转写结果摘要。"""

    text: str
    model: str
    elapsed_ms: float
    cost_usd: float | None = None


class OpenRouterASRClient:
    """基于 requests.Session 连接池的 OpenRouter STT 客户端。"""

    def __init__(
        self,
        *,
        api_key: str,
        url: str,
        model: str,
        timeout_connect: float = 10.0,
        timeout_read: float = 45.0,
        session: requests.Session | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        self._url = url.strip()
        self._model = model.strip()
        self._timeout = (float(timeout_connect), float(timeout_read))
        self._owns_session = session is None
        self._session = session if session is not None else requests.Session()

    def close(self) -> None:
        """关闭底层 HTTP 连接池。"""
        if self._owns_session:
            self._session.close()

    def transcribe_wav(self, wav_bytes: bytes) -> TranscriptionResult:
        """将内存 WAV 字节流发往 OpenRouter 转录为纯文本（不传 language，启用原生 Auto 检测）。"""
        if not self._api_key:
            raise ASRError("未配置 API Key，请在 config.yaml 中填写 api_key")
        if not wav_bytes:
            raise ASRError("待转录的音频数据为空")

        b64_audio = base64.b64encode(wav_bytes).decode("ascii")
        payload: dict[str, Any] = {
            "model": self._model,
            "input_audio": {
                "data": b64_audio,
                "format": "wav",
            },
            "response_format": "json",
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "HTTP-Referer": "https://github.com/MatsubaraSoda/ms-toolbox",
            "X-OpenRouter-Title": "ms-toolbox",
        }

        t0 = time.perf_counter()
        try:
            resp = self._session.post(
                self._url,
                json=payload,
                headers=headers,
                timeout=self._timeout,
            )
        except requests.Timeout as exc:
            raise ASRError("云端请求超时，音频已保留可按发送键重试") from exc
        except requests.RequestException as exc:
            raise ASRError(f"网络连接异常 ({type(exc).__name__})") from exc

        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        if resp.status_code != 200:
            detail = self._extract_error_detail(resp)
            raise ASRError(f"云端接口报错 (HTTP {resp.status_code}): {detail}")

        try:
            body = resp.json()
        except ValueError as exc:
            raise ASRError("云端返回了非 JSON 响应") from exc

        if isinstance(body, dict) and "error" in body and "text" not in body:
            raise ASRError(f"网关返回错误: {body.get('error')}")

        raw_text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise ASRError("未识别到有效语音文本（返回结果为空）")

        usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        raw_cost = usage.get("cost")
        cost_usd: float | None = None
        if raw_cost is not None:
            try:
                cost_usd = float(raw_cost)
            except (TypeError, ValueError):
                cost_usd = None

        return TranscriptionResult(
            text=raw_text.strip(),
            model=self._model,
            elapsed_ms=elapsed_ms,
            cost_usd=cost_usd,
        )

    @staticmethod
    def _extract_error_detail(resp: requests.Response) -> str:
        try:
            data = resp.json()
        except ValueError:
            return resp.text.strip()[:160] or (resp.reason or "Unknown Error")

        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err)[:160]
        return str(data)[:160]
