"""仿 Win+H 悬浮状态气泡、设置菜单、主控卡片与顶层无焦点工具浮窗（点击 [✕] 静默隐藏）。"""

from __future__ import annotations

import ctypes.wintypes

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget

from ms_toolbox.voicetype import win32
from ms_toolbox.voicetype.ui_widgets import (
    BORDER_COLOR,
    BUBBLE_BG,
    DIVIDER_COLOR,
    ERROR_RED,
    ICON_CLOSE,
    ICON_DISABLED,
    ICON_RESET,
    ICON_SEND,
    ICON_SETTINGS,
    SURFACE_BG,
    TEXT_PRIMARY,
    FluentIconButton,
    MicHeroButton,
    TitleBarButton,
    UIViewModel,
    draw_soft_shadow,
)


class CalloutBubble(QWidget):
    """头顶自适应宽度状态气泡（正常态严格单行胶囊，报错态带警示徽标多行左对齐）。"""

    SHADOW_MARGIN = 10
    BEAK_WIDTH = 14.0
    BEAK_HEIGHT = 7.0
    RADIUS = 8.0
    MAX_SINGLE_LINE_WIDTH = 224

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CalloutBubble")
        self.setAccessibleName("状态提示气泡")
        self._text = ""
        self._is_error = False
        self._multiline = False
        self._text_font = QFont("Microsoft YaHei UI", 9)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_content(self, text: str, is_error: bool = False) -> None:
        raw = text.strip()
        self._is_error = is_error
        self.setAccessibleDescription(raw)
        if not raw:
            self._text = ""
            self._multiline = False
            self.hide()
            return

        fm = QFontMetrics(self._text_font)
        if self._is_error or "\n" in raw:
            self._text = raw
            icon_extra = 24 if self._is_error else 0
            bound = fm.boundingRect(QRect(0, 0, 236 - icon_extra, 200), int(Qt.TextFlag.TextWordWrap), self._text)
            self._multiline = self._is_error or bound.height() > fm.lineSpacing() + 4
            box_w = max(84, bound.width() + icon_extra + 4) + 30
            box_h = max(20, bound.height() + 2) + 20
        else:
            self._text = fm.elidedText(raw, Qt.TextElideMode.ElideRight, self.MAX_SINGLE_LINE_WIDTH)
            self._multiline = False
            text_w = fm.horizontalAdvance(self._text)
            box_w = max(84, text_w + 4) + 30
            box_h = max(20, fm.height() + 2) + 20

        self.setFixedSize(box_w + self.SHADOW_MARGIN * 2, box_h + int(self.BEAK_HEIGHT) + self.SHADOW_MARGIN * 2)
        self.show()
        self.update()

    def _build_bubble_path(self, box: QRectF) -> QPainterPath:
        r, bw, bh = self.RADIUS, self.BEAK_WIDTH, self.BEAK_HEIGHT
        cx, left, top, right, bottom = box.center().x(), box.left(), box.top(), box.right(), box.bottom()
        path = QPainterPath()
        path.moveTo(left + r, top)
        path.lineTo(right - r, top)
        path.arcTo(QRectF(right - 2 * r, top, 2 * r, 2 * r), 90, -90)
        path.lineTo(right, bottom - r)
        path.arcTo(QRectF(right - 2 * r, bottom - 2 * r, 2 * r, 2 * r), 0, -90)
        path.lineTo(cx + bw / 2.0, bottom)
        path.lineTo(cx, bottom + bh)
        path.lineTo(cx - bw / 2.0, bottom)
        path.lineTo(left + r, bottom)
        path.arcTo(QRectF(left, bottom - 2 * r, 2 * r, 2 * r), -90, -90)
        path.lineTo(left, top + r)
        path.arcTo(QRectF(left, top, 2 * r, 2 * r), 180, -90)
        path.closeSubpath()
        return path

    def paintEvent(self, _event) -> None:
        if not self._text:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        m = float(self.SHADOW_MARGIN)
        box = QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m - self.BEAK_HEIGHT)
        draw_soft_shadow(p, box, self.RADIUS, spread=7, y_offset=2.0, max_alpha=18)

        bubble_path = self._build_bubble_path(box)
        p.save()
        p.translate(0.0, 1.8)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 16))
        p.drawPath(bubble_path)
        p.restore()

        p.setBrush(BUBBLE_BG)
        p.setPen(QPen(BORDER_COLOR, 1.0))
        p.drawPath(bubble_path)

        inner = box.adjusted(15, 10, -15, -10)
        if self._is_error:
            badge = QRectF(inner.left(), inner.top() + 2.0, 16.0, 16.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ERROR_RED)
            p.drawEllipse(badge)
            p.setPen(QPen(QColor("#FFFFFF"), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            c, d = badge.center(), 3.2
            p.drawLine(QPointF(c.x() - d, c.y() - d), QPointF(c.x() + d, c.y() + d))
            p.drawLine(QPointF(c.x() + d, c.y() - d), QPointF(c.x() - d, c.y() + d))
            text_rect = inner.adjusted(24, 0, 0, 0)
            align = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap)
        elif self._multiline:
            text_rect = inner
            align = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap)
        else:
            text_rect = inner
            align = int(Qt.AlignmentFlag.AlignCenter)

        p.setFont(self._text_font)
        p.setPen(TEXT_PRIMARY)
        p.drawText(text_rect, align, self._text)


class SettingsMenuPopup(QWidget):
    """锚定在左下角设置齿轮上方的 Fluent 圆角上下文菜单（提供重置缓存操作）。"""

    reset_triggered = Signal()

    SHADOW_MARGIN = 10
    RADIUS = 8.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SettingsMenuPopup")
        self.setAccessibleName("设置菜单")
        self._can_reset = True
        self._hover_reset = False
        self.setFixedSize(172 + self.SHADOW_MARGIN * 2, 46 + self.SHADOW_MARGIN * 2)
        self.setMouseTracking(True)

    def set_can_reset(self, enabled: bool) -> None:
        self._can_reset = enabled
        self.update()

    def _item_rect(self) -> QRectF:
        m = float(self.SHADOW_MARGIN)
        return QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m).adjusted(5, 5, -5, -5)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        hovered = self._item_rect().contains(event.position())
        if hovered != self._hover_reset:
            self._hover_reset = hovered
            cursor = Qt.CursorShape.PointingHandCursor if (hovered and self._can_reset) else Qt.CursorShape.ArrowCursor
            self.setCursor(cursor)
            self.update()

    def leaveEvent(self, _event) -> None:
        if self._hover_reset:
            self._hover_reset = False
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._can_reset:
            if self._item_rect().contains(event.position()):
                self.reset_triggered.emit()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        m = float(self.SHADOW_MARGIN)
        box = QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m)
        draw_soft_shadow(p, box, self.RADIUS, spread=8, y_offset=2.5, max_alpha=22)
        p.setBrush(BUBBLE_BG)
        p.setPen(QPen(BORDER_COLOR, 1.0))
        p.drawRoundedRect(box, self.RADIUS, self.RADIUS)

        item = self._item_rect()
        if self._hover_reset and self._can_reset:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 14))
            p.drawRoundedRect(item, 5.0, 5.0)

        p.setFont(QFont("Segoe Fluent Icons", 11))
        p.setPen(TEXT_PRIMARY if self._can_reset else ICON_DISABLED)
        align_left = int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        p.drawText(QRectF(item.left() + 10, item.top(), 20, item.height()), align_left, ICON_RESET)
        p.setFont(QFont("Microsoft YaHei UI", 9))
        label = "重置当前缓存" if self._can_reset else "重置 (当前为空)"
        p.drawText(QRectF(item.left() + 36, item.top(), item.width() - 44, item.height()), align_left, label)


class HeaderDragBar(QWidget):
    """顶部 28px 拖拽标题栏：严格仅此区域响应窗口拖动，右上角仅保留 [✕] 隐藏按钮。"""

    hide_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("HeaderDragBar")
        self.setAccessibleName("拖动标题栏")
        self.setFixedHeight(28)
        self._dragging = False
        self._drag_start_cursor = (0, 0)
        self._drag_start_win = (0, 0)
        self._hovered = False

        self.btn_hide = TitleBarButton(ICON_CLOSE, "BtnHide", "隐藏悬浮面板", self)
        self.btn_hide.clicked.connect(self.hide_clicked.emit)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.btn_hide.move(self.width() - self.btn_hide.width() - 5, 3)

    def enterEvent(self, _event) -> None:
        self._hovered = True
        self.update()

    def leaveEvent(self, _event) -> None:
        self._hovered = False
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            hwnd = int(self.window().winId())
            self._dragging = True
            self._drag_start_cursor = win32.get_cursor_physical_pos()
            self._drag_start_win = win32.get_window_physical_pos(hwnd)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            hwnd = int(self.window().winId())
            cx, cy = win32.get_cursor_physical_pos()
            win32.move_window_noactivate(
                hwnd,
                self._drag_start_win[0] + (cx - self._drag_start_cursor[0]),
                self._drag_start_win[1] + (cy - self._drag_start_cursor[1]),
            )
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pill_w, pill_h = 32.0, 4.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#686868") if self._hovered else QColor("#828282"))
        p.drawRoundedRect(QRectF((self.width() - pill_w) / 2.0, (self.height() - pill_h) / 2.0, pill_w, pill_h), 2.0, 2.0)
        p.setPen(QPen(DIVIDER_COLOR, 1.0))
        p.drawLine(QPointF(1.0, self.height() - 0.5), QPointF(self.width() - 1.0, self.height() - 0.5))


class MainControlCard(QWidget):
    """172x106 仿 Win+H 三键主控卡片（下部空白区防误触不响应拖动）。"""

    SHADOW_MARGIN = 10
    CARD_WIDTH = 172
    CARD_HEIGHT = 106
    RADIUS = 10.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("MainControlCard")
        self.setAccessibleName("语音输入主面板")
        self.setFixedSize(self.CARD_WIDTH + self.SHADOW_MARGIN * 2, self.CARD_HEIGHT + self.SHADOW_MARGIN * 2)

        self.header = HeaderDragBar(self)
        self.btn_settings = FluentIconButton(ICON_SETTINGS, "设置菜单", "BtnSettings", False, self)
        self.btn_mic = MicHeroButton(self)
        self.btn_send = FluentIconButton(ICON_SEND, "发送上屏", "BtnSend", True, self)

        m = self.SHADOW_MARGIN
        self.header.setGeometry(m, m, self.CARD_WIDTH, 28)
        body_top, body_h = m + 28, self.CARD_HEIGHT - 28
        self.btn_mic.move(m + (self.CARD_WIDTH - self.btn_mic.width()) // 2, body_top + (body_h - self.btn_mic.height()) // 2)
        side_y = body_top + (body_h - self.btn_settings.height()) // 2
        self.btn_settings.move(m + 16, side_y)
        self.btn_send.move(m + self.CARD_WIDTH - 16 - self.btn_send.width(), side_y)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        event.accept()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        m = float(self.SHADOW_MARGIN)
        box = QRectF(m, m, self.CARD_WIDTH, self.CARD_HEIGHT)
        draw_soft_shadow(p, box, self.RADIUS, spread=8, y_offset=3.0, max_alpha=22)
        p.setBrush(SURFACE_BG)
        p.setPen(QPen(BORDER_COLOR, 1.0))
        p.drawRoundedRect(box, self.RADIUS, self.RADIUS)


class VoiceTypeOverlay(QWidget):
    """顶层无边框、无焦点置顶、不占任务栏图标的 VoiceType 悬浮面板窗口。"""

    record_pause_requested = Signal()
    send_requested = Signal()
    reset_requested = Signal()
    hide_requested = Signal()

    CANVAS_WIDTH = 316
    CANVAS_HEIGHT = 224
    POPUP_GAP = 4

    def __init__(self) -> None:
        super().__init__(None)
        self.setObjectName("VoiceTypeOverlay")
        self.setWindowTitle("VoiceType")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedSize(self.CANVAS_WIDTH, self.CANVAS_HEIGHT)

        self.card = MainControlCard(self)
        self.bubble = CalloutBubble(self)
        self.settings_popup = SettingsMenuPopup(self)
        self.bubble.hide()
        self.settings_popup.hide()

        self._vm = UIViewModel()
        self._animate = True

        self.card.header.hide_clicked.connect(self.hide_panel)
        self.card.btn_mic.clicked.connect(self._on_mic_clicked)
        self.card.btn_send.clicked.connect(self._on_send_clicked)
        self.card.btn_settings.clicked.connect(self._on_settings_clicked)
        self.settings_popup.reset_triggered.connect(self._on_reset_clicked)

        self._reposition_elements()
        self.apply_view_model(self._vm)
        # 在首次 show() 前预先挂载 WS_EX_TOOLWINDOW，避免首帧在任务栏出现图标闪烁
        win32.apply_noactivate_toolwindow_topmost(int(self.winId()))

    def place_at_bottom_center(self) -> None:
        """将面板放置在主显示器工作区底部居中位置。"""
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.move(avail.center().x() - self.width() // 2, avail.bottom() - self.height() - 48)

    def hide_panel(self) -> None:
        """收起可能打开的设置菜单并静默隐藏悬浮面板，同时通知控制器处理状态联动。"""
        if self._vm.settings_open:
            self._vm.settings_open = False
            self.apply_view_model(self._vm, animate=self._animate)
        self.hide()
        self.hide_requested.emit()

    def ensure_shown_noactivate(self) -> None:
        """当面板处于隐藏态时，无焦点静默唤回桌面并恢复置顶（保护前台输入框光标）。"""
        if not self.isVisible():
            self.show()
        win32.show_noactivate(int(self.winId()))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        win32.apply_noactivate_toolwindow_topmost(int(self.winId()))

    def nativeEvent(self, event_type, message):
        if event_type in (b"windows_generic_MSG", "windows_generic_MSG"):
            msg = ctypes.wintypes.MSG.from_address(int(message))
            if msg.message == win32.WM_MOUSEACTIVATE:
                return True, win32.MA_NOACTIVATE
        return super().nativeEvent(event_type, message)

    def apply_view_model(self, vm: UIViewModel, animate: bool = True) -> None:
        self._vm = vm
        self._animate = animate
        self.card.btn_mic.set_ui_state(vm.state, animate=animate)
        self.card.btn_send.setEnabled(vm.can_send)
        self.card.btn_settings.set_toggled_active(vm.settings_open)
        self.settings_popup.set_can_reset(vm.can_reset)

        if vm.settings_open:
            self.bubble.hide()
            self.settings_popup.show()
        else:
            self.settings_popup.hide()
            self.bubble.set_content(vm.bubble_text, is_error=vm.is_error)

        self._reposition_elements()
        self.update()

    def _reposition_elements(self) -> None:
        card_x = (self.CANVAS_WIDTH - self.card.width()) // 2
        card_y = self.CANVAS_HEIGHT - self.card.height()
        self.card.move(card_x, card_y)
        top_y = card_y + self.card.SHADOW_MARGIN - self.POPUP_GAP

        if not self.bubble.isHidden():
            bx = (self.CANVAS_WIDTH - self.bubble.width()) // 2
            self.bubble.move(bx, max(0, top_y - (self.bubble.height() - self.bubble.SHADOW_MARGIN)))
        if not self.settings_popup.isHidden():
            sx = card_x + self.card.SHADOW_MARGIN - self.settings_popup.SHADOW_MARGIN
            self.settings_popup.move(sx, max(0, top_y - (self.settings_popup.height() - self.settings_popup.SHADOW_MARGIN)))

    def _on_mic_clicked(self) -> None:
        if self._vm.settings_open:
            self._vm.settings_open = False
            self.apply_view_model(self._vm, animate=self._animate)
        self.record_pause_requested.emit()

    def _on_send_clicked(self) -> None:
        if self._vm.settings_open:
            self._vm.settings_open = False
            self.apply_view_model(self._vm, animate=self._animate)
        self.send_requested.emit()

    def _on_settings_clicked(self) -> None:
        self._vm.settings_open = not self._vm.settings_open
        self.apply_view_model(self._vm, animate=self._animate)

    def _on_reset_clicked(self) -> None:
        self._vm.settings_open = False
        self.apply_view_model(self._vm, animate=self._animate)
        self.reset_requested.emit()
