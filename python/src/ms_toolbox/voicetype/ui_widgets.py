"""仿 Win+H 悬浮面板的 Windows 11 Fluent 配色、应用图标与自绘按钮零件集。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math

from PySide6.QtCore import QEasingCurve, QRect, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QIcon, QMouseEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QPushButton, QWidget

ICON_MIC_OUTLINE = "\uE720"
ICON_MIC_SOLID = "\uEC71"
ICON_PAUSE = "\uF8AE"
ICON_SETTINGS = "\uE713"
ICON_SEND = "\uE724"
ICON_MINIMIZE = "\uE921"
ICON_CLOSE = "\uE711"
ICON_RESET = "\uE777"

ACCENT_BLUE = QColor("#0067C0")
ACCENT_BLUE_HOVER = QColor("#005BA8")
ACCENT_BLUE_PRESSED = QColor("#004F93")
SURFACE_BG = QColor("#F6F6F6")
BUBBLE_BG = QColor("#FAFAFA")
BORDER_COLOR = QColor("#CFCFCF")
DIVIDER_COLOR = QColor(0, 0, 0, 16)
TEXT_PRIMARY = QColor("#1F1F1F")
ICON_NORMAL = QColor("#333333")
ICON_DISABLED = QColor("#B8B8B8")
ERROR_RED = QColor("#C42B1C")


class UIState(str, Enum):
    IDLE = "idle"
    RECORDING = "recording"
    PAUSED = "paused"
    TRANSCRIBING = "transcribing"


@dataclass
class UIViewModel:
    """驱动悬浮面板渲染的纯视觉状态快照。"""

    state: UIState = UIState.IDLE
    bubble_text: str = ""
    is_error: bool = False
    has_audio: bool = False
    has_text: bool = False
    settings_open: bool = False

    @property
    def can_send(self) -> bool:
        if self.state == UIState.TRANSCRIBING:
            return False
        return self.state in (UIState.RECORDING, UIState.PAUSED) or self.has_audio or self.has_text

    @property
    def can_reset(self) -> bool:
        return self.can_send


def draw_soft_shadow(
    painter: QPainter,
    rect: QRectF,
    radius: float,
    spread: int = 7,
    y_offset: float = 2.5,
    max_alpha: int = 20,
) -> None:
    """纯矢量逐层环境软阴影（规避离屏位图阴影在高分屏发虚）。"""
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    for i in range(spread, 0, -1):
        ratio = (spread - i + 1) / spread
        alpha = int(max_alpha * (ratio**2.1) * 0.42)
        if alpha > 0:
            painter.setBrush(QColor(0, 0, 0, alpha))
            painter.drawRoundedRect(
                rect.adjusted(-i, -i + y_offset, i, i + y_offset),
                radius + i * 0.65,
                radius + i * 0.65,
            )
    painter.restore()


def build_app_icon() -> QIcon:
    """动态绘制任务栏 Fluent 圆角蓝底麦克风图标（零外部 .ico 文件依赖）。"""
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ACCENT_BLUE)
    p.drawRoundedRect(QRectF(4, 4, 56, 56), 14.0, 14.0)
    p.setFont(QFont("Segoe Fluent Icons", 24))
    p.setPen(QColor("#FFFFFF"))
    p.drawText(QRect(0, 0, 64, 64), int(Qt.AlignmentFlag.AlignCenter), ICON_MIC_SOLID)
    p.end()
    return QIcon(pix)


class _HoverButton(QPushButton):
    """无焦点自绘按钮公共基类（统一维护悬停与按下重绘状态）。"""

    def __init__(self, object_name: str, accessible_name: str, w: int, h: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hovered = False
        self._pressed = False
        self.setObjectName(object_name)
        self.setAccessibleName(accessible_name)
        self.setFixedSize(w, h)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def enterEvent(self, _event) -> None:
        self._hovered = True
        self.update()

    def leaveEvent(self, _event) -> None:
        self._hovered = False
        self._pressed = False
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)


class TitleBarButton(_HoverButton):
    """28px 标题栏右上角小图标按钮（复用于 [—] 最小化与 [✕] 关闭退出）。"""

    def __init__(self, glyph: str, object_name: str, accessible_name: str, is_close: bool, parent: QWidget) -> None:
        super().__init__(object_name, accessible_name, 24, 22, parent)
        self._glyph = glyph
        self._is_close = is_close

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        fg = QColor("#3B3B3B")
        if self._pressed or self._hovered:
            p.setPen(Qt.PenStyle.NoPen)
            if self._is_close:
                p.setBrush(QColor("#B12618") if self._pressed else ERROR_RED)
                fg = QColor("#FFFFFF")
            else:
                p.setBrush(QColor(0, 0, 0, 22 if self._pressed else 13))
            p.drawRoundedRect(QRectF(1, 1, self.width() - 2, self.height() - 2), 4.0, 4.0)
        p.setFont(QFont("Segoe Fluent Icons", 8))
        p.setPen(fg)
        p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), self._glyph)


class FluentIconButton(_HoverButton):
    """主控卡片左右两侧 32x32 辅助图标按钮（设置齿轮 / 发送纸飞机）。"""

    def __init__(
        self,
        icon_glyph: str,
        accessible_name: str,
        object_name: str,
        accent_when_enabled: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(object_name, accessible_name, 32, 32, parent)
        self._glyph = icon_glyph
        self._active_toggled = False
        self._accent_when_enabled = accent_when_enabled

    def set_toggled_active(self, active: bool) -> None:
        if self._active_toggled != active:
            self._active_toggled = active
            self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)

        if self._active_toggled:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ACCENT_BLUE)
            p.drawRoundedRect(rect, 5.0, 5.0)
            icon_color = QColor("#FFFFFF")
        elif self.isEnabled():
            if self._pressed or self._hovered:
                p.setPen(Qt.PenStyle.NoPen)
                bg = QColor(0, 0, 0, 22) if self._pressed else (
                    QColor(0, 103, 192, 18) if self._accent_when_enabled else QColor(0, 0, 0, 14)
                )
                p.setBrush(bg)
                p.drawRoundedRect(rect, 5.0, 5.0)
            icon_color = ACCENT_BLUE if self._accent_when_enabled else ICON_NORMAL
        else:
            icon_color = ICON_DISABLED

        p.setFont(QFont("Segoe Fluent Icons", 12))
        p.setPen(icon_color)
        p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), self._glyph)


class MicHeroButton(_HoverButton):
    """中央 46px 主麦克风圆钮（62x62 画布，承载匀速呼吸光晕与旋转圆弧 Spinner）。"""

    CORE_DIAMETER = 46.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("BtnMic", "录音与暂停", 62, 62, parent)
        self._state = UIState.IDLE
        self._halo_progress = 0.65
        self._spinner_angle = 45.0

        self._halo_anim = QVariantAnimation(self)
        self._halo_anim.setStartValue(0.0)
        self._halo_anim.setEndValue(1.0)
        self._halo_anim.setDuration(1400)
        self._halo_anim.setLoopCount(-1)
        self._halo_anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._halo_anim.valueChanged.connect(self._on_halo_tick)

        self._spinner_timer = QTimer(self)
        self._spinner_timer.setInterval(30)
        self._spinner_timer.timeout.connect(self._on_spinner_tick)

    def _on_halo_tick(self, value: float) -> None:
        self._halo_progress = 0.5 - 0.5 * math.cos(float(value) * 2.0 * math.pi)
        self.update()

    def _on_spinner_tick(self) -> None:
        self._spinner_angle = (self._spinner_angle + 12.0) % 360.0
        self.update()

    def set_ui_state(self, state: UIState, animate: bool = True) -> None:
        self._state = state
        self.setEnabled(state != UIState.TRANSCRIBING)
        if state == UIState.RECORDING and animate:
            if self._halo_anim.state() != QVariantAnimation.State.Running:
                self._halo_anim.start()
        else:
            self._halo_anim.stop()
            self._halo_progress = 0.65

        if state == UIState.TRANSCRIBING and animate:
            if not self._spinner_timer.isActive():
                self._spinner_timer.start()
        else:
            self._spinner_timer.stop()
            self._spinner_angle = 45.0
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        r = self.CORE_DIAMETER / 2.0
        core = QRectF(self.width() / 2.0 - r, self.height() / 2.0 - r, self.CORE_DIAMETER, self.CORE_DIAMETER)

        if self._state == UIState.RECORDING:
            outer_exp, mid_exp = 3.5 + 4.5 * self._halo_progress, 2.0 + 2.2 * self._halo_progress
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 103, 192, int(42 - 14 * self._halo_progress)))
            p.drawEllipse(core.adjusted(-outer_exp, -outer_exp, outer_exp, outer_exp))
            p.setBrush(QColor(0, 103, 192, 68))
            p.drawEllipse(core.adjusted(-mid_exp, -mid_exp, mid_exp, mid_exp))
            p.setBrush(ACCENT_BLUE_PRESSED if self._pressed else (ACCENT_BLUE_HOVER if self._hovered else ACCENT_BLUE))
            p.drawEllipse(core)
            glyph, glyph_color, font_pt = ICON_MIC_SOLID, QColor("#FFFFFF"), 15
        elif self._state == UIState.PAUSED:
            draw_soft_shadow(p, core, r, spread=4, y_offset=1.5, max_alpha=14)
            p.setBrush(QColor("#E5F1FB") if self._hovered else QColor("#F0F6FC"))
            p.setPen(QPen(ACCENT_BLUE, 1.6))
            p.drawEllipse(core)
            glyph, glyph_color, font_pt = ICON_PAUSE, ACCENT_BLUE, 11
        elif self._state == UIState.TRANSCRIBING:
            arc_rect = core.adjusted(-4.0, -4.0, 4.0, 4.0)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(0, 103, 192, 38), 2.4))
            p.drawEllipse(arc_rect)
            p.setPen(QPen(ACCENT_BLUE, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(arc_rect, int(-self._spinner_angle * 16), int(-105 * 16))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#3B8AD9"))
            p.drawEllipse(core)
            glyph, glyph_color, font_pt = ICON_MIC_SOLID, QColor("#FFFFFF"), 15
        else:
            draw_soft_shadow(p, core, r, spread=4, y_offset=1.5, max_alpha=15)
            p.setBrush(QColor("#F3F3F3") if self._pressed else (QColor("#FAFAFA") if self._hovered else QColor("#FFFFFF")))
            p.setPen(QPen(QColor("#E3E3E3"), 1.0))
            p.drawEllipse(core)
            glyph, glyph_color, font_pt = ICON_MIC_OUTLINE, ACCENT_BLUE, 15

        p.setFont(QFont("Segoe Fluent Icons", font_pt))
        p.setPen(glyph_color)
        p.drawText(core, int(Qt.AlignmentFlag.AlignCenter), glyph)
