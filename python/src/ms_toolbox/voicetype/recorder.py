"""按需开关的系统默认麦克风 PCM 内存录音器（零 numpy 依赖、零磁盘临时文件）。"""

from __future__ import annotations

import io
import threading
import wave

import sounddevice as sd

SAMPLE_RATE = 16000
CHANNELS = 1
DTYPE = "int16"
SAMPLE_WIDTH = 2  # int16 = 2 bytes
BYTES_PER_SECOND = SAMPLE_RATE * CHANNELS * SAMPLE_WIDTH


class RecorderError(RuntimeError):
    """麦克风音频流开启或采集异常。"""


def get_default_mic_name() -> str:
    """查询当前系统默认 MME 输入设备名称（仅用于终端启动状态展示）。"""
    try:
        idx = sd.default.device[0]
        if idx is None or idx < 0:
            return "(未检测到默认麦克风)"
        dev = sd.query_devices(idx)
        return str(dev.get("name") or f"Device #{idx}")
    except Exception as exc:
        return f"(设备查询异常: {exc})"


class AudioRecorder:
    """支持按需开麦、暂停关麦、尾部续录拼接与内存 WAV 导出的单槽音频缓冲器。"""

    def __init__(
        self,
        samplerate: int = SAMPLE_RATE,
        channels: int = CHANNELS,
    ) -> None:
        self.samplerate = samplerate
        self.channels = channels
        self._bytes_per_sec = samplerate * channels * SAMPLE_WIDTH
        self._stream: sd.RawInputStream | None = None
        self._lock = threading.Lock()
        self._chunks: list[bytes] = []
        self._total_bytes = 0

    @property
    def is_recording(self) -> bool:
        """麦克风音频流当前是否处于开启采集中。"""
        return self._stream is not None

    @property
    def has_audio(self) -> bool:
        """内存单槽中是否持有未清空的音频数据。"""
        with self._lock:
            return self._total_bytes > 0

    @property
    def duration_seconds(self) -> float:
        """当前已累计录制的音频秒数（O(1) 实时计算）。"""
        with self._lock:
            return self._total_bytes / self._bytes_per_sec if self._bytes_per_sec else 0.0

    def start(self) -> None:
        """开启默认麦克风并向当前音频缓冲尾部追加 PCM 数据（支持从暂停态无缝续录）。"""
        if self._stream is not None:
            return

        def _callback(indata, frames: int, time_info, status: sd.CallbackFlags) -> None:
            chunk = bytes(indata)
            if chunk:
                with self._lock:
                    self._chunks.append(chunk)
                    self._total_bytes += len(chunk)

        try:
            stream = sd.RawInputStream(
                samplerate=self.samplerate,
                channels=self.channels,
                dtype=DTYPE,
                callback=_callback,
            )
            stream.start()
        except Exception as exc:
            raise RecorderError(f"无法开启系统默认麦克风: {exc}") from exc

        self._stream = stream

    def pause(self) -> None:
        """立即关闭麦克风流释放硬件设备，保留内存中已录制的音频数据。"""
        if self._stream is None:
            return
        stream = self._stream
        self._stream = None
        try:
            stream.stop()
        finally:
            stream.close()

    def clear(self) -> None:
        """确保停麦并彻底清空内存中的音频数据归零。"""
        self.pause()
        with self._lock:
            self._chunks.clear()
            self._total_bytes = 0

    def export_wav_bytes(self) -> bytes:
        """将当前累计的 PCM 数据封装为内存 WAV 字节流（不自动清空缓冲，以便网络失败时重试）。"""
        with self._lock:
            if self._total_bytes == 0:
                return b""
            pcm_bytes = b"".join(self._chunks)

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(self.channels)
            wf.setsampwidth(SAMPLE_WIDTH)
            wf.setframerate(self.samplerate)
            wf.writeframes(pcm_bytes)
        return buf.getvalue()
