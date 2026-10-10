"""Quiet mode: while gaming, typing assistance should get out of the way.

In quiet mode NO key passes through mora any more: the keyboard hook is
removed (hook.TypingAssistant.set_quiet) and the island disappears. Two ways
lead into it:

- Pause (setting "enabled" off) - via shortcut, island or tray.
- A full-screen application in front (setting "quiet_fullscreen", on by
  default): games, presentations, full-screen video. `fullscreen_active`
  asks the shell.

The pause shortcut leads out of it. Without a hook mora sees no keys, so
Windows reports the shortcut itself (RegisterHotKey, `WakeHotkey`) - that
costs no key anything and touches no game.
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from ctypes import wintypes
from typing import Callable, Optional

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32")

# SHQueryUserNotificationState: 2 = full-screen app, 3 = Direct3D full screen,
# 4 = presentation mode.
_QUNS_FULLSCREEN = {2, 3, 4}

user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.MonitorFromWindow.restype = wintypes.HANDLE
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.GetAsyncKeyState.restype = wintypes.SHORT
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)]

# Desktop and taskbar also cover the whole screen.
_NOT_FULLSCREEN = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


def _covers_screen(hwnd) -> bool:
    """Borderless full screen: the window covers the whole monitor including the
    taskbar.

    Many games run "borderless windowed" - the shell then reports no full-screen
    state. A maximised window leaves the taskbar free and does not count.
    """
    category = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(hwnd, category, 64)
    if category.value in _NOT_FULLSCREEN:
        return False
    r = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return False
    info = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
    mon = user32.MonitorFromWindow(hwnd, 2)          # MONITOR_DEFAULTTONEAREST
    if not mon or not user32.GetMonitorInfoW(mon, ctypes.byref(info)):
        return False
    m = info.rcMonitor
    return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom


def fullscreen_active(own_windows: Callable[[int], bool] = lambda _h: False) -> bool:
    """Is a full-screen application (game, presentation, video) in front?"""
    try:
        state = ctypes.c_int(0)
        if shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0 \
                and state.value in _QUNS_FULLSCREEN:
            return True
        hwnd = user32.GetForegroundWindow()
        return bool(hwnd) and not own_windows(hwnd) and _covers_screen(hwnd)
    except Exception:
        log.debug("Vollbild-Abfrage", exc_info=True)
        return False


_MOD_ALT, _MOD_CONTROL, _MOD_SHIFT, _MOD_WIN, _MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
_WM_HOTKEY = 0x0312
_WM_NEW = 0x0400 + 71          # WM_USER: re-register the hotkey
_WM_QUIT = 0x0012
_HOTKEY_ID = 0x6D6F           # "mo"


class WakeHotkey:
    """The pause shortcut via Windows (RegisterHotKey), independent of the hook.

    While the hook runs it swallows the shortcut itself
    (hook._configured_hotkey) and Windows never sees it - so there is no double
    toggle. Only in quiet mode, without the hook, does it arrive here.
    """

    def __init__(self, get_shortcut: Callable[[], object], on_press: Callable[[], None]):
        self.get_shortcut = get_shortcut
        self.on_press = on_press
        self._tid = 0
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="weck-kuerzel", daemon=True)

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(2.0)

    def new_value(self) -> None:
        """The shortcut changed in the settings."""
        if self._tid:
            user32.PostThreadMessageW(self._tid, _WM_NEW, 0, 0)

    def stop(self) -> None:
        if self._tid:
            user32.PostThreadMessageW(self._tid, _WM_QUIT, 0, 0)

    def _register(self) -> Optional[object]:
        user32.UnregisterHotKey(None, _HOTKEY_ID)
        k = self.get_shortcut()
        if k is None:
            return None
        mods = ((_MOD_CONTROL if k.ctrl else 0) | (_MOD_ALT if k.alt else 0)
                | (_MOD_SHIFT if k.shift else 0) | (_MOD_WIN if k.win else 0) | _MOD_NOREPEAT)
        if not user32.RegisterHotKey(None, _HOTKEY_ID, mods, k.vk):
            log.warning("pause shortcut could not be registered with Windows (error %d) - "
                        "leave quiet mode via the tray icon instead",
                        ctypes.get_last_error())
            return None
        return k

    def _run(self) -> None:
        self._tid = ctypes.windll.kernel32.GetCurrentThreadId()
        msg = wintypes.MSG()
        # Create the thread's message queue before anyone posts to it.
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        shortcut = self._register()
        self._ready.set()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == _WM_NEW:
                shortcut = self._register()
            elif msg.message == _WM_HOTKEY and msg.wParam == _HOTKEY_ID:
                # Only once the keys are released: the hook comes back right away and would
                # otherwise see the repeat of the held shortcut - and pause again immediately.
                if shortcut is not None:
                    _wait_released(shortcut)
                try:
                    self.on_press()
                except Exception:
                    log.exception("Pause-Kuerzel")
        user32.UnregisterHotKey(None, _HOTKEY_ID)


def _wait_released(k, deadline: float = 3.0) -> None:
    keys = [k.vk] + [vk for vk, on_value in ((0x11, k.ctrl), (0x12, k.alt), (0x10, k.shift),
                                         (0x5B, k.win), (0x5C, k.win)) if on_value]
    end = time.monotonic() + deadline
    while time.monotonic() < end and any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in keys):
        time.sleep(0.02)
