"""Screen areas and scaling for the compact UI.

Two things that often go wrong on a Windows desktop with several monitors: a
window opens half outside the visible area, and it is drawn on the second
monitor with the scaling of the first.

``work_area`` and ``dpi_scale`` ask Windows about the monitor under a point;
``clamp`` computes without Windows and is therefore testable without a
screen.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

__all__ = ["Rect", "clamp", "work_area", "dpi_scale", "FALLBACK"]

MONITOR_DEFAULTTONEAREST = 2
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


FALLBACK = Rect(0, 0, 1920, 1040)


def clamp(x: int, y: int, width: int, height: int, area: Rect, margin: int = 8) -> tuple[int, int]:
    """Move a window just far enough that it lies completely inside ``area``.

    If the window is larger than the area, the top-left corner wins - that is
    where our controls are.
    """
    max_x = area.right - width - margin
    min_x = area.left + margin
    max_y = area.bottom - height - margin
    min_y = area.top + margin
    x = min(max(int(x), min_x), max_x) if max_x >= min_x else min_x
    y = min(max(int(y), min_y), max_y) if max_y >= min_y else min_y
    return x, y


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


def _virtual_screen() -> Rect:
    try:
        user32 = ctypes.windll.user32
        x = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        y = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        w = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
        h = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
        if w > 0 and h > 0:
            return Rect(x, y, x + w, y + h)
    except Exception:
        pass
    return FALLBACK


def _monitor_from_point(x: int, y: int):
    user32 = ctypes.windll.user32
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    user32.MonitorFromPoint.restype = wintypes.HMONITOR
    return user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), MONITOR_DEFAULTTONEAREST)


def work_area(x: int = 0, y: int = 0) -> Rect:
    """Usable area of the monitor under (x, y) - without the taskbar."""
    try:
        monitor = _monitor_from_point(x, y)
        if monitor:
            info = _MonitorInfo()
            info.cbSize = ctypes.sizeof(_MonitorInfo)
            if ctypes.windll.user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                r = info.rcWork
                if r.right > r.left and r.bottom > r.top:
                    return Rect(r.left, r.top, r.right, r.bottom)
    except Exception:
        pass
    return _virtual_screen()


def dpi_scale(x: int = 0, y: int = 0) -> float:
    """Scale of the monitor under (x, y): 1.0 at 96 dpi, 1.5 at 144 dpi."""
    try:
        monitor = _monitor_from_point(x, y)
        if monitor:
            dpi_x, dpi_y = ctypes.c_uint(), ctypes.c_uint()
            # MDT_EFFECTIVE_DPI = 0
            if ctypes.windll.shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0:
                if dpi_x.value:
                    return dpi_x.value / 96.0
    except Exception:
        pass
    try:
        dc = ctypes.windll.user32.GetDC(None)
        try:
            return max(ctypes.windll.gdi32.GetDeviceCaps(dc, 88), 96) / 96.0  # LOGPIXELSX
        finally:
            ctypes.windll.user32.ReleaseDC(None, dc)
    except Exception:
        return 1.0
