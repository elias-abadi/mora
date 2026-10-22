"""Windows 11 integration for the tray flyout and the app window.

Everything here is a thin ctypes call with a safe fallback: on Windows 10 (or
when a call fails) the windows simply keep square corners and the default
light/dark guess. Nothing in this module may raise into the UI.

``anchor_flyout`` is pure and therefore testable without a screen: it places a
flyout at the taskbar edge the way Windows places its own flyouts (Quick
Settings, the Bluetooth/USB flyouts) - a small gap above the taskbar, never
outside the work area of the monitor the tray icon is on.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging

from mora.ui.screens import Rect

__all__ = [
    "system_theme", "apps_theme", "accent_colors", "anchor_flyout", "taskbar",
    "monitor_and_work_area", "notify_icon_rect", "toplevel_hwnd", "style_window",
    "foreground_window", "bring_to_front", "set_app_id", "allow_dark_menus",
    "cursor_pos", "mouse_button_down", "window_rect", "show_quietly", "APP_ID",
]

# One id for the process and the Start menu shortcut (packaging/mora.iss):
# taskbar button, pinning and the Start menu entry then belong together.
APP_ID = "EliasAbadi.mora"

ABE_LEFT, ABE_TOP, ABE_RIGHT, ABE_BOTTOM = 0, 1, 2, 3
_EDGES = {ABE_LEFT: "left", ABE_TOP: "top", ABE_RIGHT: "right", ABE_BOTTOM: "bottom"}

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMWCP_ROUND = 2
DWMWCP_ROUNDSMALL = 3


# -- theme -------------------------------------------------------------------

def _personalize_value(name: str):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def system_theme() -> str:
    """Theme of the taskbar and its flyouts ("Choose your Windows mode")."""
    value = _personalize_value("SystemUsesLightTheme")
    return "light" if value == 1 else "dark" if value == 0 else "dark"


def apps_theme() -> str:
    """Theme Windows asks applications to use ("Choose your app mode")."""
    value = _personalize_value("AppsUseLightTheme")
    return "dark" if value == 0 else "light"


def _hex(r: int, g: int, b: int) -> str:
    return f"#{r:02X}{g:02X}{b:02X}"


def accent_colors() -> tuple[str, str]:
    """(accent for light surfaces, accent for dark surfaces) from the system.

    Windows itself uses the darker shade "AccentDark1" on light backgrounds and
    the lighter "AccentLight2" on dark ones (AccentPalette holds eight RGBA
    shades from Light3 to Dark3). The default blue is the fallback.
    """
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent") as key:
            data = bytes(winreg.QueryValueEx(key, "AccentPalette")[0])
        if len(data) >= 32:
            shade = [data[i * 4:i * 4 + 3] for i in range(8)]
            light2, dark1 = shade[1], shade[4]
            return _hex(*dark1), _hex(*light2)
    except (OSError, ValueError, TypeError):
        pass
    return "#005FB8", "#60CDFF"


# -- placement ---------------------------------------------------------------

def anchor_flyout(anchor: tuple[int, int], size: tuple[int, int], monitor: Rect, work: Rect,
                  edge: str | None = None, bar: Rect | None = None, margin: int = 12) -> tuple[int, int]:
    """Top-left corner of a flyout of ``size`` opened from ``anchor`` (icon centre).

    ``edge`` is the taskbar edge ("bottom", "top", "left", "right"); without it
    the edge follows from where the work area is smaller than the monitor. An
    auto-hidden taskbar does not shrink the work area: ``bar`` (its rectangle)
    keeps the flyout clear of it when it pops up.
    """
    width, height = size
    ax, ay = anchor
    if edge is None:
        if work.bottom < monitor.bottom:
            edge = "bottom"
        elif work.top > monitor.top:
            edge = "top"
        elif work.left > monitor.left:
            edge = "left"
        elif work.right < monitor.right:
            edge = "right"
        else:
            edge = "bottom"
    area = work
    if bar is not None and work == monitor:
        # Auto-hide: keep out of the strip the taskbar slides into.
        if edge == "bottom":
            area = Rect(work.left, work.top, work.right, min(work.bottom, bar.top))
        elif edge == "top":
            area = Rect(work.left, max(work.top, bar.bottom), work.right, work.bottom)
        elif edge == "left":
            area = Rect(max(work.left, bar.right), work.top, work.right, work.bottom)
        elif edge == "right":
            area = Rect(work.left, work.top, min(work.right, bar.left), work.bottom)
    if edge in ("bottom", "top"):
        x = ax - width // 2
        y = area.bottom - height - margin if edge == "bottom" else area.top + margin
    else:
        y = ay - height // 2
        x = area.left + margin if edge == "left" else area.right - width - margin
    x = min(max(x, area.left + margin), area.right - width - margin)
    y = min(max(y, area.top + margin), area.bottom - height - margin)
    return int(max(x, area.left)), int(max(y, area.top))


class _APPBARDATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
                ("uCallbackMessage", wintypes.UINT), ("uEdge", wintypes.UINT),
                ("rc", wintypes.RECT), ("lParam", wintypes.LPARAM)]


def taskbar() -> tuple[str | None, Rect | None]:
    """Edge and rectangle of the primary taskbar (SHAppBarMessage)."""
    try:
        data = _APPBARDATA()
        data.cbSize = ctypes.sizeof(_APPBARDATA)
        shell = ctypes.windll.shell32
        shell.SHAppBarMessage.argtypes = [wintypes.DWORD, ctypes.POINTER(_APPBARDATA)]
        shell.SHAppBarMessage.restype = ctypes.c_size_t
        if shell.SHAppBarMessage(5, ctypes.byref(data)):         # ABM_GETTASKBARPOS
            r = data.rc
            return _EDGES.get(data.uEdge), Rect(r.left, r.top, r.right, r.bottom)
    except Exception:
        pass
    return None, None


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


def monitor_and_work_area(x: int, y: int) -> tuple[Rect, Rect]:
    try:
        user = ctypes.windll.user32
        user.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        user.MonitorFromPoint.restype = wintypes.HMONITOR
        monitor = user.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if monitor and user.GetMonitorInfoW(monitor, ctypes.byref(info)):
            m, w = info.rcMonitor, info.rcWork
            return Rect(m.left, m.top, m.right, m.bottom), Rect(w.left, w.top, w.right, w.bottom)
    except Exception:
        pass
    fallback = Rect(0, 0, 1920, 1080)
    return fallback, Rect(0, 0, 1920, 1032)


class _NOTIFYICONIDENTIFIER(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT), ("guidItem", ctypes.c_byte * 16)]


def notify_icon_rect(hwnd, uid) -> Rect | None:
    """Screen rectangle of a tray icon (None when it sits in the overflow menu)."""
    if not hwnd:
        return None
    try:
        ident = _NOTIFYICONIDENTIFIER()
        ident.cbSize = ctypes.sizeof(_NOTIFYICONIDENTIFIER)
        ident.hWnd = hwnd
        ident.uID = int(uid) & 0xFFFFFFFF
        rect = wintypes.RECT()
        shell = ctypes.windll.shell32
        shell.Shell_NotifyIconGetRect.argtypes = [ctypes.POINTER(_NOTIFYICONIDENTIFIER),
                                                  ctypes.POINTER(wintypes.RECT)]
        if shell.Shell_NotifyIconGetRect(ctypes.byref(ident), ctypes.byref(rect)) == 0:
            if rect.right > rect.left and rect.bottom > rect.top:
                return Rect(rect.left, rect.top, rect.right, rect.bottom)
    except Exception:
        pass
    return None


# -- windows -----------------------------------------------------------------

def toplevel_hwnd(widget) -> int:
    """The real top-level HWND of a Tk toplevel (Tk wraps it in a frame)."""
    try:
        user = ctypes.windll.user32
        user.GetParent.argtypes = [wintypes.HWND]
        user.GetParent.restype = wintypes.HWND
        own = widget.winfo_id()
        return int(user.GetParent(own) or own)
    except Exception:
        return 0


def _colorref(color: str) -> ctypes.c_uint32:
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return ctypes.c_uint32(r | g << 8 | b << 16)


def style_window(hwnd, *, dark: bool, corners: str | None = "round", border: str | None = None,
                 caption: str | None = None, text: str | None = None, backdrop: int | None = None) -> bool:
    """Dark title bar, rounded corners, border/caption colours (Windows 11)."""
    if not hwnd:
        return False
    try:
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long

        def put(attribute, value):
            return dwm.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)) == 0

        ok = put(DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.c_int(1 if dark else 0))
        if corners is not None:
            ok = put(DWMWA_WINDOW_CORNER_PREFERENCE,
                     ctypes.c_int(DWMWCP_ROUNDSMALL if corners == "small" else DWMWCP_ROUND)) and ok
        if border is not None:
            put(DWMWA_BORDER_COLOR, _colorref(border))
        if caption is not None:
            put(DWMWA_CAPTION_COLOR, _colorref(caption))
        if text is not None:
            put(DWMWA_TEXT_COLOR, _colorref(text))
        if backdrop is not None:
            put(DWMWA_SYSTEMBACKDROP_TYPE, ctypes.c_int(backdrop))
        return bool(ok)
    except (AttributeError, OSError):
        return False


def foreground_window() -> int:
    try:
        user = ctypes.windll.user32
        user.GetForegroundWindow.restype = wintypes.HWND
        return int(user.GetForegroundWindow() or 0)
    except Exception:
        return 0


def bring_to_front(hwnd) -> bool:
    """Make ``hwnd`` the foreground window.

    Windows only lets a process take the foreground while it holds the right to
    (the tray click hands it to us; ``app_lifecycle.request`` grants it to the
    running instance). If it is refused, the window still appears on top.
    """
    if not hwnd:
        return False
    try:
        user = ctypes.windll.user32
        user.SetForegroundWindow.argtypes = [wintypes.HWND]
        user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user.IsIconic.argtypes = [wintypes.HWND]
        if user.IsIconic(hwnd):
            user.ShowWindow(hwnd, 9)                        # SW_RESTORE
        return bool(user.SetForegroundWindow(hwnd))
    except Exception:
        return False


def show_quietly(window) -> None:
    """Map a Tk toplevel without taking the focus (previews, screenshots).

    Tk only draws canvases of windows it considers mapped, so a bare
    ShowWindow is not enough. ``wm state normal`` maps without Tk's own
    focus call (``wm deiconify`` forces the focus); WS_EX_NOACTIVATE keeps
    Windows from activating it, and if it happens anyway the focus goes back
    to where it was - the same guard as the island's (control_center).
    """
    hwnd = toplevel_hwnd(window)
    before = foreground_window()
    try:
        user = ctypes.windll.user32
        user.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        style = user.GetWindowLongPtrW(hwnd, -20)
        user.SetWindowLongPtrW(hwnd, -20, style | 0x08000000)       # WS_EX_NOACTIVATE
    except Exception:
        pass
    window.wm_state("normal")
    window.update_idletasks()
    now = foreground_window()
    if before and now != before and now == toplevel_hwnd(window):
        bring_to_front(before)


def window_rect(hwnd) -> Rect | None:
    try:
        rect = wintypes.RECT()
        user = ctypes.windll.user32
        user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        if user.GetWindowRect(hwnd, ctypes.byref(rect)):
            return Rect(rect.left, rect.top, rect.right, rect.bottom)
    except Exception:
        pass
    return None


def cursor_pos() -> tuple[int, int]:
    try:
        point = wintypes.POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(point))
        return point.x, point.y
    except Exception:
        return 0, 0


def mouse_button_down() -> bool:
    try:
        state = ctypes.windll.user32.GetAsyncKeyState
        return bool(state(0x01) & 0x8000 or state(0x02) & 0x8000 or state(0x04) & 0x8000)
    except Exception:
        return False


def set_app_id(app_id: str = APP_ID) -> bool:
    """Own taskbar group and icon instead of python.exe's."""
    try:
        return ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(app_id)) == 0
    except Exception:
        return False


def allow_dark_menus(dark: bool) -> None:
    """Let native popup menus follow the dark theme (uxtheme ordinals 135/136).

    Undocumented but stable since Windows 10 1903; every failure is ignored and
    menus stay light.
    """
    try:
        uxtheme = ctypes.WinDLL("uxtheme")
        set_mode = uxtheme[135]
        set_mode.argtypes = [ctypes.c_int]
        set_mode(2 if dark else 3)                          # ForceDark / ForceLight
        flush = uxtheme[136]
        flush()
    except Exception:
        logging.debug("dark menus unavailable", exc_info=True)
