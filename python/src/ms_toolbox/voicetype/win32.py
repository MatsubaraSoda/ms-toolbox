"""Win32 系统底层交互隔离层（64 位 ctypes 安全封装）。

集中封装四大系统能力，其余业务模块零 ctypes 接触：
1. 单实例命名互斥锁（SingleInstanceLock）
2. 无焦点置顶任务栏窗口样式、静默最小化与唤醒、跨屏物理坐标拖动
3. YAML 快捷键字符串解析与独立后台线程全局热键监听（GlobalHotkeyListener）
4. 无剪贴板污染的 Unicode 瞬时上屏（SendInput + 0xE8 MenuMaskKey 三明治屏蔽）
"""

from __future__ import annotations

import array
from collections.abc import Callable
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import sys
import threading
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# ============================================================================
# Win32 常量与 64 位类型声明
# ============================================================================

LONG_PTR = ctypes.c_ssize_t
ULONG_PTR = wintypes.WPARAM

ERROR_ACCESS_DENIED = 5
ERROR_ALREADY_EXISTS = 183
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

# 窗口样式与位置常量
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000

HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

SW_SHOWNOACTIVATE = 4
SW_SHOWMINNOACTIVE = 7

WM_QUIT = 0x0012
WM_MOUSEACTIVATE = 0x0021
WM_HOTKEY = 0x0312
MA_NOACTIVATE = 3
PM_NOREMOVE = 0x0000

# 热键修饰符
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

# SendInput 常量
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MAPVK_VK_TO_VSC = 0

# AutoHotkey 同款未分配虚拟键码，用于打断“单按 Alt 激活窗口菜单栏”
VK_MENU_MASK = 0xE8
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5

_SPECIFIC_MODIFIERS: tuple[tuple[int, bool], ...] = (
    (VK_LMENU, False),
    (VK_RMENU, True),
    (VK_LCONTROL, False),
    (VK_RCONTROL, True),
    (VK_LWIN, True),
    (VK_RWIN, True),
)


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    # 必须完整声明三个分支以确保 64 位 Windows 下 sizeof(INPUT) == 40 字节对齐
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", _INPUT_UNION),
    ]


if ctypes.sizeof(ctypes.c_void_p) == 8:
    assert ctypes.sizeof(INPUT) == 40, f"sizeof(INPUT) 必须为 40，实际为 {ctypes.sizeof(INPUT)}"

# ============================================================================
# Win32 API 函数签名绑定
# ============================================================================

kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD

user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = LONG_PTR
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, LONG_PTR]
user32.SetWindowLongPtrW.restype = LONG_PTR
user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
user32.SetWindowPos.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND

user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
]
user32.GetMessageW.restype = ctypes.c_int
user32.PeekMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.UINT,
]
user32.PeekMessageW.restype = wintypes.BOOL
user32.PostThreadMessageW.argtypes = [
    wintypes.DWORD,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
user32.PostThreadMessageW.restype = wintypes.BOOL

user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = wintypes.SHORT
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT

# ============================================================================
# 1. 单实例命名互斥锁
# ============================================================================


class SingleInstanceLock:
    """基于 Win32 内核命名 Mutex 的单实例运行锁（进程退出或崩溃时系统自动回收）。"""

    def __init__(self, name: str = r"Local\ms_toolbox_voicetype_single_instance") -> None:
        self._name = name
        self._handle: wintypes.HANDLE | None = None

    def acquire(self) -> bool:
        """尝试获取单实例锁；若已有实例运行则返回 False。"""
        if self._handle is not None:
            return True
        ctypes.set_last_error(0)
        handle = kernel32.CreateMutexW(None, False, self._name)
        if not handle:
            return False
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        """释放单实例锁。"""
        if self._handle is not None:
            kernel32.CloseHandle(self._handle)
            self._handle = None

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


# ============================================================================
# 2. 无焦点任务栏窗口、静默最小化/唤醒与物理坐标拖动
# ============================================================================


def apply_noactivate_taskbar_topmost(hwnd: int) -> None:
    """设置窗口置顶、在任务栏显示图标，且鼠标点击绝不抢夺前台输入框焦点。"""
    if not hwnd:
        return
    h = wintypes.HWND(hwnd)
    ex_style = user32.GetWindowLongPtrW(h, GWL_EXSTYLE)
    target = (ex_style & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST
    if target != ex_style:
        user32.SetWindowLongPtrW(h, GWL_EXSTYLE, LONG_PTR(target))
    user32.SetWindowPos(
        h,
        HWND_TOPMOST,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )


def is_window_minimized(hwnd: int) -> bool:
    """判断窗口当前是否处于任务栏最小化状态。"""
    return bool(hwnd and user32.IsIconic(wintypes.HWND(hwnd)))


def minimize_noactivate(hwnd: int) -> None:
    """将窗口静默最小化收进任务栏，不干扰当前活动窗口焦点。"""
    if hwnd:
        user32.ShowWindow(wintypes.HWND(hwnd), SW_SHOWMINNOACTIVE)


def restore_noactivate(hwnd: int) -> None:
    """当窗口处于最小化或隐藏态时，无焦点将其弹回桌面并恢复置顶（保护输入框光标）。"""
    if not hwnd:
        return
    h = wintypes.HWND(hwnd)
    if user32.IsIconic(h) or not user32.IsWindowVisible(h):
        user32.ShowWindow(h, SW_SHOWNOACTIVATE)
        apply_noactivate_taskbar_topmost(hwnd)


def get_cursor_physical_pos() -> tuple[int, int]:
    """读取物理虚拟桌面鼠标坐标（免疫混合 DPI 屏幕逻辑缩放跳变）。"""
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def get_window_physical_pos(hwnd: int) -> tuple[int, int]:
    """读取窗口左上角物理虚拟桌面坐标。"""
    rc = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rc))
    return rc.left, rc.top


def move_window_noactivate(hwnd: int, phys_x: int, phys_y: int) -> None:
    """在物理坐标系下无激活移动窗口，保持原有大小与 Z 序。"""
    user32.SetWindowPos(
        wintypes.HWND(hwnd),
        wintypes.HWND(0),
        int(phys_x),
        int(phys_y),
        0,
        0,
        SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
    )


def get_foreground_hwnd() -> int:
    """读取当前系统焦点所在前台窗口句柄。"""
    h = user32.GetForegroundWindow()
    return int(h) if h else 0


# ============================================================================
# 3. 可配置全局热键解析与后台监听线程
# ============================================================================

_MODIFIER_MAP: dict[str, tuple[int, str]] = {
    "alt": (MOD_ALT, "Alt"),
    "ctrl": (MOD_CONTROL, "Ctrl"),
    "control": (MOD_CONTROL, "Ctrl"),
    "shift": (MOD_SHIFT, "Shift"),
    "win": (MOD_WIN, "Win"),
    "super": (MOD_WIN, "Win"),
}

_SPECIAL_VK_MAP: dict[str, tuple[int, str]] = {
    "space": (0x20, "Space"),
    "tab": (0x09, "Tab"),
    "enter": (0x0D, "Enter"),
    "return": (0x0D, "Enter"),
    "esc": (0x1B, "Esc"),
    "escape": (0x1B, "Esc"),
    "backspace": (0x08, "Backspace"),
    "delete": (0x2E, "Delete"),
    "del": (0x2E, "Delete"),
    "insert": (0x2D, "Insert"),
    "ins": (0x2D, "Insert"),
    "home": (0x24, "Home"),
    "end": (0x23, "End"),
    "pageup": (0x21, "PageUp"),
    "pgup": (0x21, "PageUp"),
    "pagedown": (0x22, "PageDown"),
    "pgdn": (0x22, "PageDown"),
    "up": (0x26, "Up"),
    "down": (0x28, "Down"),
    "left": (0x25, "Left"),
    "right": (0x27, "Right"),
    "`": (0xC0, "`"),
    "grave": (0xC0, "`"),
    "-": (0xBD, "-"),
    "minus": (0xBD, "-"),
    "=": (0xBB, "="),
    "equal": (0xBB, "="),
    "[": (0xDB, "["),
    "]": (0xDD, "]"),
    "\\": (0xDC, "\\"),
    ";": (0xBA, ";"),
    "'": (0xDE, "'"),
    ",": (0xBC, ","),
    ".": (0xBE, "."),
    "/": (0xBF, "/"),
}


def parse_hotkey(spec: str) -> tuple[int, int, str]:
    """将 YAML 热键字符串（如 'alt+q'）解析为 (modifiers, vk, normalized_label)。"""
    tokens = [t.strip().lower() for t in spec.split("+") if t.strip()]
    if not tokens:
        raise ValueError(f"快捷键配置不能为空: {spec!r}")

    modifiers = 0
    mod_labels: list[str] = []
    vk: int | None = None
    key_label = ""

    for token in tokens:
        if token in _MODIFIER_MAP:
            bit, label = _MODIFIER_MAP[token]
            if not (modifiers & bit):
                modifiers |= bit
                mod_labels.append(label)
            continue

        if vk is not None:
            raise ValueError(f"快捷键包含多个主键: {spec!r}")

        if len(token) == 1 and "a" <= token <= "z":
            key_label = token.upper()
            vk = ord(key_label)
        elif len(token) == 1 and "0" <= token <= "9":
            key_label = token
            vk = ord(token)
        elif token.startswith("f") and token[1:].isdigit() and 1 <= int(token[1:]) <= 24:
            fn = int(token[1:])
            vk = 0x70 + (fn - 1)
            key_label = f"F{fn}"
        elif token in _SPECIAL_VK_MAP:
            vk, key_label = _SPECIAL_VK_MAP[token]
        else:
            raise ValueError(f"无法识别的按键名称 {token!r} (来自 {spec!r})")

    if vk is None:
        raise ValueError(f"快捷键缺少主键（仅包含修饰键）: {spec!r}")

    full_label = "+".join([*mod_labels, key_label])
    return modifiers, vk, full_label


@dataclass(frozen=True, slots=True)
class HotkeyBinding:
    """单个全局热键绑定定义。"""

    hotkey_id: int
    modifiers: int
    vk: int
    label: str
    action: str

    @classmethod
    def from_spec(cls, hotkey_id: int, spec: str, action: str) -> HotkeyBinding:
        modifiers, vk, label = parse_hotkey(spec)
        return cls(hotkey_id=hotkey_id, modifiers=modifiers, vk=vk, label=label, action=action)


class HotkeyRegistrationError(RuntimeError):
    """全局热键注册冲突或失败异常。"""


class GlobalHotkeyListener:
    """在独立后台线程运行 Win32 消息循环监听全局热键，触发时调用 on_action(action)。"""

    def __init__(
        self,
        bindings: list[HotkeyBinding],
        on_action: Callable[[str], None],
    ) -> None:
        self._bindings = bindings
        self._id_to_binding = {b.hotkey_id: b for b in bindings}
        self._on_action = on_action
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready_event = threading.Event()
        self._startup_error: BaseException | None = None

    @property
    def thread_id(self) -> int | None:
        return self._thread_id

    def start(self) -> None:
        """启动后台热键线程并阻塞等待注册完成（注册冲突时立即在调用方抛出异常）。"""
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready_event.clear()
        self._startup_error = None
        self._thread = threading.Thread(
            target=self._thread_main,
            name="Win32HotkeyThread",
            daemon=True,
        )
        self._thread.start()
        self._ready_event.wait()
        if self._startup_error is not None:
            raise self._startup_error

    def stop(self) -> None:
        """向后台线程发送 WM_QUIT 并等待其注销热键安全退出。"""
        if self._thread is None or not self._thread.is_alive():
            return
        if self._thread_id is not None:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._thread.join(timeout=2.0)
        self._thread = None
        self._thread_id = None

    def _thread_main(self) -> None:
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)
        self._thread_id = int(kernel32.GetCurrentThreadId())

        registered_ids: list[int] = []
        try:
            for b in self._bindings:
                if not user32.RegisterHotKey(None, b.hotkey_id, b.modifiers | MOD_NOREPEAT, b.vk):
                    err = ctypes.get_last_error()
                    if err == ERROR_HOTKEY_ALREADY_REGISTERED:
                        raise HotkeyRegistrationError(
                            f"全局快捷键 {b.label} 已被其他运行中的程序占用 (Error 1409)"
                        )
                    raise HotkeyRegistrationError(f"注册全局快捷键 {b.label} 失败 (Error {err})")
                registered_ids.append(b.hotkey_id)

            self._ready_event.set()

            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == WM_HOTKEY:
                    binding = self._id_to_binding.get(int(msg.wParam))
                    if binding is not None:
                        mask_hotkey_modifiers(binding.modifiers)
                        self._on_action(binding.action)
        except BaseException as exc:
            self._startup_error = exc
            self._ready_event.set()
        finally:
            for hk_id in registered_ids:
                user32.UnregisterHotKey(None, hk_id)


# ============================================================================
# 4. 无剪贴板污染的 Unicode 瞬时打字上屏（0xE8 三明治修饰键屏蔽）
# ============================================================================


class SendInputError(RuntimeError):
    """Win32 SendInput 注入被拦截（如 UIPI 管理员权限隔离）异常。"""


@dataclass(frozen=True, slots=True)
class TypingResult:
    cleaned_text: str
    events_sent: int
    inject_ms: float


def sanitize_text_for_typing(raw_text: str) -> str:
    """剔除所有回车与换行符（严防误触发聊天框发送或终端回车执行），并去除首尾空白。"""
    return raw_text.replace("\r", "").replace("\n", "").strip()


def _encode_utf16_units(text: str) -> list[int]:
    if not text:
        return []
    units = array.array("H")
    units.frombytes(text.encode("utf-16-le"))
    if sys.byteorder != "little":
        units.byteswap()
    return units.tolist()


def _fill_vk_event(inp: INPUT, vk: int, *, key_up: bool, extended: bool = False) -> None:
    inp.type = INPUT_KEYBOARD
    inp.u.ki.wVk = vk
    inp.u.ki.wScan = int(user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC))
    flags = KEYEVENTF_KEYUP if key_up else 0
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    inp.u.ki.dwFlags = flags
    inp.u.ki.time = 0
    inp.u.ki.dwExtraInfo = 0


def mask_hotkey_modifiers(modifiers: int) -> None:
    """触发含 Alt/Win 的全局热键瞬间注入一对 0xE8 掩护键，防止松开 Alt 时激活窗口菜单栏抢走输入框焦点。"""
    if not (modifiers & (MOD_ALT | MOD_WIN)):
        return
    arr = (INPUT * 2)()
    _fill_vk_event(arr[0], VK_MENU_MASK, key_up=False)
    _fill_vk_event(arr[1], VK_MENU_MASK, key_up=True)
    user32.SendInput(2, arr, ctypes.sizeof(INPUT))


def _fill_unicode_event(inp: INPUT, code_unit: int, *, key_up: bool) -> None:
    inp.type = INPUT_KEYBOARD
    inp.u.ki.wVk = 0
    inp.u.ki.wScan = code_unit
    inp.u.ki.dwFlags = (KEYEVENTF_UNICODE | KEYEVENTF_KEYUP) if key_up else KEYEVENTF_UNICODE
    inp.u.ki.time = 0
    inp.u.ki.dwExtraInfo = 0


def _detect_active_modifiers() -> list[tuple[int, bool]]:
    active: list[tuple[int, bool]] = []
    alt_found = False
    ctrl_found = False
    for vk, is_ext in _SPECIFIC_MODIFIERS:
        if user32.GetAsyncKeyState(vk) & 0x8000:
            active.append((vk, is_ext))
            if vk in (VK_LMENU, VK_RMENU):
                alt_found = True
            elif vk in (VK_LCONTROL, VK_RCONTROL):
                ctrl_found = True
    if not alt_found and (user32.GetAsyncKeyState(VK_MENU) & 0x8000):
        active.append((VK_LMENU, False))
    if not ctrl_found and (user32.GetAsyncKeyState(VK_CONTROL) & 0x8000):
        active.append((VK_LCONTROL, False))
    return active


def _dispatch_input_array(arr: ctypes.Array[INPUT]) -> int:
    expected = len(arr)
    if expected == 0:
        return 0
    ctypes.set_last_error(0)
    sent = int(user32.SendInput(expected, arr, ctypes.sizeof(INPUT)))
    if sent != expected:
        err = ctypes.get_last_error()
        if err == ERROR_ACCESS_DENIED or sent == 0:
            raise SendInputError(
                f"键盘注入被系统拦截 ({sent}/{expected}, Error {err})，"
                "若目标窗口以管理员身份运行，请同样以管理员权限启动 msvt。"
            )
        raise SendInputError(f"SendInput 仅部分注入 ({sent}/{expected}, Error {err})")
    return sent


def send_unicode_text(
    raw_text: str,
    *,
    atomic_unit_limit: int = 512,
    chunk_units: int = 128,
) -> TypingResult:
    """使用 KEYEVENTF_UNICODE + 0xE8 三明治瞬时屏蔽修饰键，零剪贴板污染将文本打入当前焦点。"""
    cleaned = sanitize_text_for_typing(raw_text)
    if not cleaned:
        return TypingResult(cleaned_text="", events_sent=0, inject_ms=0.0)

    t0 = time.perf_counter()
    units = _encode_utf16_units(cleaned)
    active_mods = _detect_active_modifiers()

    prefix_ops: list[tuple[int, bool, bool]] = []
    suffix_ops: list[tuple[int, bool, bool]] = []
    if active_mods:
        prefix_ops = [(VK_MENU_MASK, False, False), (VK_MENU_MASK, True, False)]
        prefix_ops.extend((vk, True, is_ext) for vk, is_ext in active_mods)
        suffix_ops = [(vk, False, is_ext) for vk, is_ext in active_mods]
        suffix_ops.extend([(VK_MENU_MASK, False, False), (VK_MENU_MASK, True, False)])

    total_sent = 0
    if len(units) <= atomic_unit_limit:
        arr = (INPUT * (len(prefix_ops) + len(units) * 2 + len(suffix_ops)))()
        idx = 0
        for vk, key_up, is_ext in prefix_ops:
            _fill_vk_event(arr[idx], vk, key_up=key_up, extended=is_ext)
            idx += 1
        for cu in units:
            _fill_unicode_event(arr[idx], cu, key_up=False)
            _fill_unicode_event(arr[idx + 1], cu, key_up=True)
            idx += 2
        for vk, key_up, is_ext in suffix_ops:
            _fill_vk_event(arr[idx], vk, key_up=key_up, extended=is_ext)
            idx += 1
        total_sent += _dispatch_input_array(arr)
    else:
        if prefix_ops:
            p_arr = (INPUT * len(prefix_ops))()
            for i, (vk, key_up, is_ext) in enumerate(prefix_ops):
                _fill_vk_event(p_arr[i], vk, key_up=key_up, extended=is_ext)
            total_sent += _dispatch_input_array(p_arr)
        try:
            for start in range(0, len(units), chunk_units):
                batch = units[start : start + chunk_units]
                b_arr = (INPUT * (len(batch) * 2))()
                for j, cu in enumerate(batch):
                    _fill_unicode_event(b_arr[j * 2], cu, key_up=False)
                    _fill_unicode_event(b_arr[j * 2 + 1], cu, key_up=True)
                total_sent += _dispatch_input_array(b_arr)
        finally:
            if suffix_ops:
                s_arr = (INPUT * len(suffix_ops))()
                for i, (vk, key_up, is_ext) in enumerate(suffix_ops):
                    _fill_vk_event(s_arr[i], vk, key_up=key_up, extended=is_ext)
                total_sent += _dispatch_input_array(s_arr)

    return TypingResult(
        cleaned_text=cleaned,
        events_sent=total_sent,
        inject_ms=(time.perf_counter() - t0) * 1000.0,
    )
