"""VoiceType (msvt) 主程序入口与 4 状态 × 3 动作单槽互斥控制器。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import signal
import sys
import threading

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import QApplication

from ms_toolbox.voicetype import win32
from ms_toolbox.voicetype.asr_client import ASRError, OpenRouterASRClient, TranscriptionResult
from ms_toolbox.voicetype.config import (
    ASRRequestConfig,
    ConfigError,
    VOICETYPE_CONFIG_YAML,
    get_voicetype_config,
    load_asr_request_config,
)
from ms_toolbox.voicetype.recorder import AudioRecorder, RecorderError, get_default_mic_name
from ms_toolbox.voicetype.ui_overlay import VoiceTypeOverlay
from ms_toolbox.voicetype.ui_widgets import UIState, UIViewModel

ACTION_RECORD = "record_or_pause"
ACTION_SEND = "send"


def _ts() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _format_mmss(seconds: float) -> str:
    sec = max(0, int(seconds))
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _preview_text(text: str, limit: int = 40) -> str:
    return (text[:limit] + "…") if len(text) > limit else text


class VoiceTypeController(QObject):
    """Qt 主线程状态机所有者：协调全局热键、按需录音、异步云端 ASR、UI 视图与模拟打字。"""

    hotkey_triggered = Signal(str)
    _asr_succeeded = Signal(object)
    _asr_failed = Signal(str)

    def __init__(
        self,
        overlay: VoiceTypeOverlay,
        recorder: AudioRecorder,
        asr_client: OpenRouterASRClient,
        *,
        config_loader: Callable[[], ASRRequestConfig] = load_asr_request_config,
    ) -> None:
        super().__init__()
        self._overlay = overlay
        self._recorder = recorder
        self._asr_client = asr_client
        self._config_loader = config_loader

        self._state: UIState = UIState.IDLE
        self._text_cache: str = ""
        self._error_msg: str = ""
        self._last_mmss: str = ""
        self._suppress_auto_type: bool = False

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(250)
        self._tick_timer.timeout.connect(self._on_recording_tick)

        self.hotkey_triggered.connect(self._on_hotkey)
        self._asr_succeeded.connect(self._on_asr_succeeded)
        self._asr_failed.connect(self._on_asr_failed)

        self._overlay.record_pause_requested.connect(self.handle_record_or_pause)
        self._overlay.send_requested.connect(self.handle_send)
        self._overlay.reset_requested.connect(self.handle_reset)
        self._overlay.hide_requested.connect(self.handle_hide_requested)

        self._sync_ui()

    @property
    def state(self) -> UIState:
        return self._state

    @property
    def text_cache(self) -> str:
        return self._text_cache

    def shutdown(self) -> None:
        """退出前确保停麦、停止计时器并关闭网络连接池。"""
        self._tick_timer.stop()
        self._recorder.clear()
        self._asr_client.close()

    def _on_hotkey(self, action: str) -> None:
        # 无论面板是否已点击 [✕] 隐藏，按下任意全局热键均无焦点将其唤回桌面并立即执行动作
        self._overlay.ensure_shown_noactivate()
        if action == ACTION_RECORD:
            self.handle_record_or_pause()
        elif action == ACTION_SEND:
            self.handle_send()

    def handle_hide_requested(self) -> None:
        """右上角 [✕] 隐藏联动：录音态自动暂停保音，转录态拦截本次自动打字仅入缓存。"""
        if self._state == UIState.RECORDING:
            self._recorder.pause()
            self._tick_timer.stop()
            self._state = UIState.PAUSED
            dur = self._recorder.duration_seconds
            print(f"[{_ts()}] [Hide] 面板已隐藏，自动暂停录音 (累计 {dur:.1f}s)")
            self._sync_ui()
        elif self._state == UIState.TRANSCRIBING:
            self._suppress_auto_type = True
            print(f"[{_ts()}] [Hide] 面板已隐藏，本次转录结果将仅存入缓存（跳过自动上屏）")

    def handle_record_or_pause(self) -> None:
        """动作 1 (Alt+Q / 中间主圆钮)：开启新录音、暂停录音或从暂停态尾部续录。"""
        if self._state == UIState.TRANSCRIBING:
            return

        self._error_msg = ""

        if self._state == UIState.IDLE:
            # 严格遵守单槽互斥不变量：开启新录音前清空旧 text_cache 与残留音频
            self._text_cache = ""
            self._recorder.clear()
            try:
                self._recorder.start()
            except RecorderError as exc:
                self._error_msg = str(exc)
                print(f"[{_ts()}] [Error] {exc}")
                self._sync_ui()
                return
            self._state = UIState.RECORDING
            self._last_mmss = "00:00"
            self._tick_timer.start()
            print(f"[{_ts()}] [Record] 开始新录音...")
            self._sync_ui()

        elif self._state == UIState.RECORDING:
            self._recorder.pause()
            self._tick_timer.stop()
            self._state = UIState.PAUSED
            dur = self._recorder.duration_seconds
            print(f"[{_ts()}] [Pause] 已暂停录音 (累计 {dur:.1f}s)")
            self._sync_ui()

        elif self._state == UIState.PAUSED:
            try:
                self._recorder.start()
            except RecorderError as exc:
                self._error_msg = str(exc)
                print(f"[{_ts()}] [Error] {exc}")
                self._sync_ui()
                return
            self._state = UIState.RECORDING
            self._last_mmss = _format_mmss(self._recorder.duration_seconds)
            self._tick_timer.start()
            print(f"[{_ts()}] [Resume] 继续追加录音...")
            self._sync_ui()

    def handle_send(self) -> None:
        """动作 2 (Alt+W / 右侧纸飞机)：停麦请求云端转录并上屏，或零请求重打缓存文本。"""
        if self._state == UIState.TRANSCRIBING:
            return

        if self._state in (UIState.RECORDING, UIState.PAUSED):
            if self._state == UIState.RECORDING:
                self._recorder.pause()
                self._tick_timer.stop()

            wav_bytes = self._recorder.export_wav_bytes()
            dur = self._recorder.duration_seconds
            if not wav_bytes or dur < 0.05:
                self._recorder.clear()
                self._state = UIState.IDLE
                self._error_msg = ""
                print(f"[{_ts()}] [Send] 录音时长过短，已忽略并归零")
                self._sync_ui()
                return

            self._suppress_auto_type = False
            try:
                asr_cfg = self._config_loader()
            except ConfigError as exc:
                self._state = UIState.PAUSED
                self._error_msg = str(exc)
                print(f"[{_ts()}] [Config Error] {exc} (音频已保留在内存，修改配置后可按发送键重试)")
                self._sync_ui()
                return

            self._error_msg = ""
            self._state = UIState.TRANSCRIBING
            self._sync_ui()
            print(
                f"[{_ts()}] [ASR] 正在提交 {dur:.1f}s 音频 ({len(wav_bytes) // 1024} KB) "
                f"-> {asr_cfg.model} (ZDR)..."
            )

            worker = threading.Thread(
                target=self._run_asr_worker,
                args=(wav_bytes, asr_cfg),
                name="VoiceTypeASRWorker",
                daemon=True,
            )
            worker.start()
            return

        # IDLE 态：若持有 text_cache 则不发网络请求，直接再次模拟打字上屏
        if self._state == UIState.IDLE and self._text_cache:
            self._error_msg = ""
            self._type_to_active_window(self._text_cache, is_retype=True)
            self._sync_ui()

    def handle_reset(self) -> None:
        """动作 3 (设置菜单 -> 重置)：停麦并将音频与文本双双清空归零。"""
        if self._state == UIState.TRANSCRIBING:
            return
        self._tick_timer.stop()
        self._recorder.clear()
        self._text_cache = ""
        self._error_msg = ""
        self._state = UIState.IDLE
        print(f"[{_ts()}] [Reset] 已清空当前缓存，回到初始待命态")
        self._sync_ui()

    def _run_asr_worker(self, wav_bytes: bytes, asr_cfg: ASRRequestConfig) -> None:
        try:
            result = self._asr_client.transcribe_wav(wav_bytes, asr_cfg)
        except ASRError as exc:
            self._asr_failed.emit(str(exc))
        except Exception as exc:
            self._asr_failed.emit(f"转录发生未知异常: {exc}")
        else:
            self._asr_succeeded.emit(result)

    def _on_asr_succeeded(self, result_obj: object) -> None:
        if self._state != UIState.TRANSCRIBING:
            return
        assert isinstance(result_obj, TranscriptionResult)
        cleaned = win32.sanitize_text_for_typing(result_obj.text)
        if not cleaned:
            self._on_asr_failed("转录结果清洗后为空文本")
            return

        # 单槽状态切换：清空 audio_buffer -> 写入 text_cache -> 回到 IDLE
        suppress = self._suppress_auto_type
        self._suppress_auto_type = False
        self._recorder.clear()
        self._text_cache = cleaned
        self._error_msg = ""
        self._state = UIState.IDLE

        cost_info = f" | 费用: ${result_obj.cost_usd:.6f}" if result_obj.cost_usd is not None else ""
        print(
            f"[{_ts()}] [ASR] 转录成功 ({result_obj.model}, {result_obj.elapsed_ms:.0f}ms{cost_info}, "
            f"{len(cleaned)}字): {cleaned}"
        )
        if suppress:
            print(f"[{_ts()}] [Type] 面板在转录期间已隐藏，文本已存入缓存（未自动打字上屏）")
        else:
            self._type_to_active_window(cleaned, is_retype=False)
        self._sync_ui()

    def _on_asr_failed(self, err_msg: str) -> None:
        if self._state != UIState.TRANSCRIBING:
            return
        self._suppress_auto_type = False
        # 网络或接口异常时绝不丢失已录音频，退回 PAUSED 允许一键重试
        self._state = UIState.PAUSED
        self._error_msg = err_msg
        print(f"[{_ts()}] [ASR Error] {err_msg} (音频已保留在内存，可按发送键重试)")
        self._sync_ui()

    def _type_to_active_window(self, text: str, *, is_retype: bool) -> None:
        tag = "重打上屏" if is_retype else "打字上屏"
        try:
            res = win32.send_unicode_text(text)
            print(f"[{_ts()}] [Type] {tag}完成 ({len(res.cleaned_text)}字, {res.inject_ms:.1f}ms)")
        except win32.SendInputError as exc:
            self._error_msg = f"{exc}（文本已缓存，切换窗口后可重发）"
            print(f"[{_ts()}] [Type Error] {exc}")

    def _on_recording_tick(self) -> None:
        if self._state != UIState.RECORDING:
            self._tick_timer.stop()
            return
        mmss = _format_mmss(self._recorder.duration_seconds)
        if mmss != self._last_mmss:
            self._last_mmss = mmss
            self._sync_ui()

    def _build_bubble_text(self) -> tuple[str, bool]:
        if self._error_msg:
            return self._error_msg, True
        if self._state == UIState.RECORDING:
            return f"正在录音 {_format_mmss(self._recorder.duration_seconds)}", False
        if self._state == UIState.PAUSED:
            return f"已暂停 {_format_mmss(self._recorder.duration_seconds)}", False
        if self._state == UIState.TRANSCRIBING:
            return "正在转录...", False
        if self._text_cache:
            return f"已缓存 ({len(self._text_cache)}字): {_preview_text(self._text_cache)}", False
        return "", False

    def _sync_ui(self) -> None:
        bubble_text, is_error = self._build_bubble_text()
        has_audio = self._recorder.has_audio
        has_text = bool(self._text_cache)
        assert not (has_audio and has_text), "单槽互斥不变量违例：audio_buffer 与 text_cache 不可同时非空"

        vm = UIViewModel(
            state=self._state,
            bubble_text=bubble_text,
            is_error=is_error,
            has_audio=has_audio,
            has_text=has_text,
            settings_open=False,
        )
        self._overlay.apply_view_model(vm)


def run() -> None:
    """msvt 命令行主入口。"""
    instance_lock = win32.SingleInstanceLock()
    if not instance_lock.acquire():
        print("[VoiceType] 检测到已有 msvt 实例正在运行，本次启动已取消。")
        sys.exit(1)

    hotkey_listener: win32.GlobalHotkeyListener | None = None
    controller: VoiceTypeController | None = None

    try:
        try:
            cfg = get_voicetype_config()
        except ConfigError as exc:
            print(f"[VoiceType] 配置文件错误 ({VOICETYPE_CONFIG_YAML}): {exc}")
            sys.exit(1)

        try:
            b_rec = win32.HotkeyBinding.from_spec(1, str(cfg["hotkey_record"]), ACTION_RECORD)
            b_send = win32.HotkeyBinding.from_spec(2, str(cfg["hotkey_send"]), ACTION_SEND)
            if (b_rec.modifiers, b_rec.vk) == (b_send.modifiers, b_send.vk):
                raise ValueError("录音键与发送键不能配置为同一个快捷键")
        except ValueError as exc:
            print(f"[VoiceType] 快捷键配置错误 ({VOICETYPE_CONFIG_YAML}): {exc}")
            sys.exit(1)

        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
        app = QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(False)

        api_key = str(cfg.get("api_key") or "").strip()
        key_status = "已就绪" if api_key else "未配置（发送时将提示填写 api_key）"
        print(f"[VoiceType] 配置文件: {VOICETYPE_CONFIG_YAML} (发送转录时支持热读取)")
        print(f"[VoiceType] 默认麦克风: {get_default_mic_name()}")
        print(f"[VoiceType] 当前模型: {cfg['model']} | API Key: {key_status} | 隐私硬锁: ZDR + 拒绝数据收集")
        print(f"[VoiceType] 快捷键: [{b_rec.label}] 录音/暂停 | [{b_send.label}] 发送/重打")

        overlay = VoiceTypeOverlay()
        recorder = AudioRecorder()
        asr_client = OpenRouterASRClient()
        controller = VoiceTypeController(overlay, recorder, asr_client)

        hotkey_listener = win32.GlobalHotkeyListener(
            [b_rec, b_send],
            on_action=controller.hotkey_triggered.emit,
        )
        try:
            hotkey_listener.start()
        except win32.HotkeyRegistrationError as exc:
            print(f"[VoiceType] 启动失败: {exc}")
            controller.shutdown()
            sys.exit(1)


        # 允许终端 Ctrl+C (SIGINT) 立即平滑唤醒 Qt 主循环并触发退出清理
        sigint_timer = QTimer()
        sigint_timer.setInterval(200)
        sigint_timer.timeout.connect(lambda: None)
        sigint_timer.start()
        signal.signal(signal.SIGINT, lambda *_: (print("\n[VoiceType] 收到 Ctrl+C，正在退出..."), app.quit()))

        overlay.place_at_bottom_center()
        overlay.show()
        print("[VoiceType] 悬浮面板已就绪（点击右上角 [✕] 隐藏面板，按快捷键自动唤出，按 Ctrl+C 退出）。")

        exit_code = app.exec()
    finally:
        if hotkey_listener is not None:
            hotkey_listener.stop()
        if controller is not None:
            controller.shutdown()
        instance_lock.release()
        print("[VoiceType] 已安全释放麦克风与全局热键，进程退出。")

    sys.exit(exit_code)


if __name__ == "__main__":
    run()
