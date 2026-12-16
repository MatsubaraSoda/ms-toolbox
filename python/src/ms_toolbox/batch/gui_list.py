import ctypes
from datetime import datetime
import os
from pathlib import Path
import sys
import threading


def _init_win32_dpi() -> float:
    """启用 Windows 每显示器 DPI 感知（V2），并返回当前系统缩放倍率"""
    if sys.platform != "win32":
        return 1.0
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
        return max(1.0, dpi / 96.0)
    except Exception:
        return 1.0


_init_win32_dpi()

import gooey  # noqa: E402
import requests  # noqa: E402
import wx  # noqa: E402
import wx.lib.scrolledpanel as scrolled  # noqa: E402

from ms_toolbox.batch.client import check, get_batch_items  # noqa: E402

# 对齐 Gooey 默认配色方案
COLOR_HEADER_BG = "#ffffff"
COLOR_BODY_BG = "#f0f0f0"
COLOR_FOOTER_BG = "#f0f0f0"
COLOR_ROW_BG = "#ffffff"
COLOR_BORDER = "#d9d9d9"
COLOR_TEXT_MAIN = "#111111"
COLOR_TEXT_SUB = "#555555"
COLOR_TEXT_TIME = "#888888"

STATUS_COLORS = {
    "completed": "#15803d",
    "in_progress": "#1d4ed8",
    "validating": "#b45309",
    "finalizing": "#1d4ed8",
    "cancelling": "#b45309",
    "failed": "#b91c1c",
    "expired": "#6b7280",
    "cancelled": "#6b7280",
}

DEFAULT_HEARTBEAT_MS = 15_000


def open_markdown(path: Path | None) -> None:
    """调用系统默认阅读器打开指定的 Markdown 文件"""
    if path is None or not path.exists():
        return

    # 测试隔离钩子：若设置了记录文件路径，仅记录打开目标而不唤起外部阅读器
    record_file = os.environ.get("MS_TOOLBOX_OPEN_MD_RECORD")
    if record_file:
        with Path(record_file).open("a", encoding="utf-8") as f:
            f.write(f"{path}\n")
        return

    if sys.platform == "win32":
        os.startfile(str(path))


def _format_short_time(custom_id: str) -> str:
    """从 20260416_201530_uuid 提取 04-16 20:15 辅助区分同名标题"""
    if len(custom_id) >= 15 and custom_id[8] == "_":
        return f"{custom_id[4:6]}-{custom_id[6:8]} {custom_id[9:11]}:{custom_id[11:13]}"
    return custom_id[:16]


def _items_signature(items: list[dict]) -> list[tuple[str, str, bool]]:
    return [(it["custom_id"], it["status"], it["answer_md"] is not None) for it in items]


class BatchListFrame(wx.Frame):
    def __init__(self, heartbeat_ms: int | None = None) -> None:
        super().__init__(None, title="Batch 列表")
        self.SetSize(self.FromDIP(wx.Size(740, 560)))
        self.SetMinSize(self.FromDIP(wx.Size(560, 380)))
        self.SetBackgroundColour(wx.Colour(COLOR_BODY_BG))

        self._closing = False
        self._refreshing = False
        self._items: list[dict] = []
        self._last_sig: list[tuple[str, str, bool]] = []

        if heartbeat_ms is None:
            env_ms = os.environ.get("MS_TOOLBOX_BATCH_HEARTBEAT_MS")
            heartbeat_ms = int(env_ms) if env_ms else DEFAULT_HEARTBEAT_MS
        self._heartbeat_ms = max(200, heartbeat_ms)

        self._load_gooey_icon()
        self._init_fonts()
        self._build_ui()

        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self.on_heartbeat, self.timer)
        self.Bind(wx.EVT_CLOSE, self.on_close)

        # 初次加载本地记录；若有未完成任务则立即在后台刷新一次
        self._reload_local_and_render(force=False)
        pending = [it["custom_id"] for it in self._items if not it["is_done"]]
        if pending:
            self._start_refresh(pending)

        self.timer.Start(self._heartbeat_ms)

    def _load_gooey_icon(self) -> None:
        icon_path = Path(gooey.__file__).parent / "images" / "program_icon.ico"
        if icon_path.exists():
            self.SetIcon(wx.Icon(str(icon_path), wx.BITMAP_TYPE_ICO))

    def _init_fonts(self) -> None:
        self.font_normal = wx.Font(
            10, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Microsoft YaHei UI"
        )
        self.font_header = wx.Font(
            12, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Microsoft YaHei UI"
        )
        self.font_section = wx.Font(
            10, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName="Microsoft YaHei UI"
        )
        self.font_mono = wx.Font(
            10, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName="Consolas"
        )
        self.SetFont(self.font_normal)

    def _build_ui(self) -> None:
        root_sizer = wx.BoxSizer(wx.VERTICAL)

        # 1. 顶部白色 Header 栏（对齐 Gooey 顶栏样式）
        header_panel = wx.Panel(self, size=wx.Size(-1, self.FromDIP(80)))
        header_panel.SetBackgroundColour(wx.Colour(COLOR_HEADER_BG))
        header_sizer = wx.BoxSizer(wx.HORIZONTAL)

        header_text_sizer = wx.BoxSizer(wx.VERTICAL)
        lbl_title = wx.StaticText(header_panel, label="Batch 列表")
        lbl_title.SetFont(self.font_header)
        lbl_title.SetForegroundColour(wx.Colour(COLOR_TEXT_MAIN))

        lbl_desc = wx.StaticText(
            header_panel,
            label="查看已提交的问答任务与状态（未完成任务自动定期查询，关闭本窗口即停止一切后台请求）。",
        )
        lbl_desc.SetForegroundColour(wx.Colour(COLOR_TEXT_SUB))

        header_text_sizer.Add(lbl_title, 0, wx.BOTTOM, self.FromDIP(4))
        header_text_sizer.Add(lbl_desc, 0)
        header_sizer.Add(header_text_sizer, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, self.FromDIP(18))

        cfg_img_path = Path(gooey.__file__).parent / "images" / "config_icon.png"
        if cfg_img_path.exists():
            img = wx.Image(str(cfg_img_path), wx.BITMAP_TYPE_PNG)
            target_px = self.FromDIP(52)
            img = img.Scale(target_px, target_px, wx.IMAGE_QUALITY_HIGH)
            bmp = wx.StaticBitmap(header_panel, bitmap=wx.Bitmap(img))
            header_sizer.Add(bmp, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, self.FromDIP(18))

        header_panel.SetSizer(header_sizer)
        root_sizer.Add(header_panel, 0, wx.EXPAND)
        root_sizer.Add(wx.StaticLine(self), 0, wx.EXPAND)

        # 2. 中间浅灰 Body 区（对齐 Gooey 分组标题 + 白色内容行）
        body_panel = wx.Panel(self)
        body_panel.SetBackgroundColour(wx.Colour(COLOR_BODY_BG))
        body_sizer = wx.BoxSizer(wx.VERTICAL)

        section_bar = wx.BoxSizer(wx.HORIZONTAL)
        lbl_section = wx.StaticText(body_panel, label="全部问题")
        lbl_section.SetFont(self.font_section)
        lbl_section.SetForegroundColour(wx.Colour(COLOR_TEXT_MAIN))

        self.summary_label = wx.StaticText(body_panel, label="")
        self.summary_label.SetForegroundColour(wx.Colour(COLOR_TEXT_SUB))

        section_bar.Add(lbl_section, 0, wx.ALIGN_CENTER_VERTICAL)
        section_bar.AddStretchSpacer(1)
        section_bar.Add(self.summary_label, 0, wx.ALIGN_CENTER_VERTICAL)

        body_sizer.Add(section_bar, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, self.FromDIP(18))
        body_sizer.Add(
            wx.StaticLine(body_panel),
            0,
            wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP | wx.BOTTOM,
            self.FromDIP(10),
        )

        self.scroll = scrolled.ScrolledPanel(body_panel)
        self.scroll.SetBackgroundColour(wx.Colour(COLOR_BODY_BG))
        self.list_sizer = wx.BoxSizer(wx.VERTICAL)
        self.scroll.SetSizer(self.list_sizer)
        self.scroll.SetupScrolling(scroll_x=False, scroll_y=True, rate_y=20)

        body_sizer.Add(self.scroll, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, self.FromDIP(14))
        body_panel.SetSizer(body_sizer)
        root_sizer.Add(body_panel, 1, wx.EXPAND)

        # 3. 底部 Footer 操作栏（对齐 Gooey 底栏布局）
        root_sizer.Add(wx.StaticLine(self), 0, wx.EXPAND)
        footer_panel = wx.Panel(self)
        footer_panel.SetBackgroundColour(wx.Colour(COLOR_FOOTER_BG))
        footer_sizer = wx.BoxSizer(wx.HORIZONTAL)

        self.status_hint = wx.StaticText(footer_panel, label="就绪")
        self.status_hint.SetForegroundColour(wx.Colour(COLOR_TEXT_SUB))

        self.btn_close = wx.Button(footer_panel, label="关闭", size=self.FromDIP(wx.Size(88, 30)))
        self.btn_close.Bind(wx.EVT_BUTTON, self.on_close)

        self.btn_refresh = wx.Button(footer_panel, label="刷新状态", size=self.FromDIP(wx.Size(96, 30)))
        self.btn_refresh.Bind(wx.EVT_BUTTON, self.on_manual_refresh)

        footer_sizer.Add(self.status_hint, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, self.FromDIP(18))
        footer_sizer.Add(self.btn_close, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, self.FromDIP(10))
        footer_sizer.Add(self.btn_refresh, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, self.FromDIP(18))

        footer_outer = wx.BoxSizer(wx.VERTICAL)
        footer_outer.Add(footer_sizer, 1, wx.EXPAND | wx.TOP | wx.BOTTOM, self.FromDIP(12))
        footer_panel.SetSizer(footer_outer)
        root_sizer.Add(footer_panel, 0, wx.EXPAND)

        self.SetSizer(root_sizer)

    def _reload_local_and_render(self, force: bool = False) -> None:
        items = get_batch_items(show_done=True)
        sig = _items_signature(items)
        self._items = items

        pending_count = sum(1 for it in items if not it["is_done"])
        if pending_count:
            self.summary_label.SetLabel(f"共 {len(items)} 条 · {pending_count} 条进行中")
        else:
            self.summary_label.SetLabel(f"共 {len(items)} 条")

        if not force and sig == self._last_sig:
            return

        self._last_sig = sig
        self._render_rows()

    def _render_rows(self) -> None:
        self.scroll.Freeze()
        try:
            self.list_sizer.Clear(delete_windows=True)

            if not self._items:
                empty = wx.StaticText(self.scroll, label="暂无提问记录，可先运行 batch-ask 提交新问题。")
                empty.SetForegroundColour(wx.Colour(COLOR_TEXT_SUB))
                self.list_sizer.Add(empty, 0, wx.ALIGN_CENTER | wx.TOP, self.FromDIP(40))
            else:
                for item in self._items:
                    row_border = wx.Panel(self.scroll)
                    row_border.SetBackgroundColour(wx.Colour(COLOR_BORDER))

                    row = wx.Panel(row_border)
                    row.SetBackgroundColour(wx.Colour(COLOR_ROW_BG))
                    row_sizer = wx.BoxSizer(wx.HORIZONTAL)

                    lbl_time = wx.StaticText(row, label=_format_short_time(item["custom_id"]))
                    lbl_time.SetFont(self.font_mono)
                    lbl_time.SetForegroundColour(wx.Colour(COLOR_TEXT_TIME))

                    lbl_title = wx.StaticText(row, label=item["title"], style=wx.ST_ELLIPSIZE_END)
                    lbl_title.SetForegroundColour(wx.Colour(COLOR_TEXT_MAIN))
                    lbl_title.SetMinSize(wx.Size(1, -1))

                    status = item["status"]
                    lbl_status = wx.StaticText(
                        row,
                        label=status,
                        size=wx.Size(self.FromDIP(105), -1),
                        style=wx.ALIGN_RIGHT | wx.ST_NO_AUTORESIZE,
                    )
                    lbl_status.SetFont(self.font_mono)
                    lbl_status.SetForegroundColour(wx.Colour(STATUS_COLORS.get(status, COLOR_TEXT_SUB)))

                    btn_q = wx.Button(row, label="提问", size=self.FromDIP(wx.Size(68, 26)))
                    btn_q.Enable(item["question_md"] is not None)
                    btn_q.Bind(wx.EVT_BUTTON, lambda _e, p=item["question_md"]: open_markdown(p))

                    btn_a = wx.Button(row, label="回答", size=self.FromDIP(wx.Size(68, 26)))
                    btn_a.Enable(item["answer_md"] is not None)
                    btn_a.Bind(wx.EVT_BUTTON, lambda _e, p=item["answer_md"]: open_markdown(p))

                    row_sizer.Add(lbl_time, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, self.FromDIP(12))
                    row_sizer.Add(lbl_title, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, self.FromDIP(12))
                    row_sizer.Add(lbl_status, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, self.FromDIP(10))
                    row_sizer.Add(btn_q, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, self.FromDIP(6))
                    row_sizer.Add(btn_a, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, self.FromDIP(10))

                    inner_v = wx.BoxSizer(wx.VERTICAL)
                    inner_v.Add(row_sizer, 1, wx.EXPAND | wx.TOP | wx.BOTTOM, self.FromDIP(7))
                    row.SetSizer(inner_v)

                    border_sizer = wx.BoxSizer(wx.VERTICAL)
                    border_sizer.Add(row, 1, wx.EXPAND | wx.ALL, 1)
                    row_border.SetSizer(border_sizer)

                    self.list_sizer.Add(
                        row_border,
                        0,
                        wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM,
                        self.FromDIP(6),
                    )

            self.scroll.SetupScrolling(scroll_x=False, scroll_y=True, rate_y=20)
            self.Layout()
        finally:
            self.scroll.Thaw()

    def on_heartbeat(self, _event: wx.TimerEvent) -> None:
        if self._closing or self._refreshing:
            return

        # 先检查本地是否有新提交的任务目录，按需刷新 UI
        self._reload_local_and_render(force=False)
        pending = [it["custom_id"] for it in self._items if not it["is_done"]]
        if not pending:
            # 全部处于终态时静默休眠，不发任何网络请求
            return

        self._start_refresh(pending)

    def on_manual_refresh(self, _event: wx.CommandEvent) -> None:
        if self._closing or self._refreshing:
            return

        self._reload_local_and_render(force=False)
        pending = [it["custom_id"] for it in self._items if not it["is_done"]]
        now_str = datetime.now().strftime("%H:%M:%S")
        if not pending:
            self.status_hint.SetLabel(f"已是最新状态，无未完成任务 ({now_str})")
            return

        self._start_refresh(pending)

    def _start_refresh(self, pending_ids: list[str]) -> None:
        self._refreshing = True
        self.btn_refresh.Disable()
        self.status_hint.SetLabel(f"正在查询 {len(pending_ids)} 条未完成任务...")

        worker = threading.Thread(
            target=self._refresh_worker,
            args=(pending_ids,),
            daemon=True,
        )
        worker.start()

    def _refresh_worker(self, pending_ids: list[str]) -> None:
        errors: list[str] = []
        for cid in pending_ids:
            if self._closing:
                return
            try:
                check(cid)
            except requests.RequestException as exc:
                errors.append(f"{cid[:15]}: {exc.__class__.__name__}")
            except Exception as exc:
                errors.append(f"{cid[:15]}: {exc}")

        if not self._closing:
            wx.CallAfter(self._on_refresh_finished, errors)

    def _on_refresh_finished(self, errors: list[str]) -> None:
        if self._closing:
            return
        self._refreshing = False
        self.btn_refresh.Enable()
        self._reload_local_and_render(force=False)

        now_str = datetime.now().strftime("%H:%M:%S")
        if errors:
            self.status_hint.SetLabel(f"刷新完成，但有 {len(errors)} 条网络异常 ({now_str})")
        else:
            self.status_hint.SetLabel(f"上次刷新: {now_str}")

    def on_close(self, _event: wx.Event) -> None:
        self._closing = True
        if self.timer.IsRunning():
            self.timer.Stop()
        self.Destroy()


def main() -> None:
    app = wx.App()
    frame = BatchListFrame()
    frame.Show()
    app.MainLoop()


if __name__ == "__main__":
    main()
