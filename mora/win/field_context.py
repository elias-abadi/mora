"""Read focused-field geometry off the keyboard/UI threads. Never reads text."""
from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass

from mora.ui.screens import Rect, clamp


@dataclass(frozen=True)
class FieldContext:
    hwnd: int
    focus: int
    bounds: Rect | None = None
    editable: bool = False
    updated_at: float = 0.0


def anchor(context, area, scale=1.0, mode="context"):
    """Stable field corner, or monitor edge when field bounds are unavailable."""
    if context is None or not context.editable or mode == "keyboard":
        return None
    w, h = round(32 * scale), round(18 * scale)
    field = context.bounds
    if mode == "context" and field and field.width >= w + 24 and field.height >= h + 12:
        # Do not clamp an offscreen field into an unrelated visible location.
        if area.contains(field.right - 1, field.bottom - 1):
            x, y = field.right - w - round(8 * scale), field.bottom - h - round(5 * scale)
            return (*clamp(x, y, w, h, area, margin=4), w, h, "field")
    w, h = round(16 * scale), round(42 * scale)
    return area.right - w, area.top + (area.height - h) // 2, w, h, "edge"


def foreground():
    user = ctypes.windll.user32
    user.GetForegroundWindow.restype = ctypes.c_void_p
    return int(user.GetForegroundWindow() or 0)


def monitor_point(context):
    if context and context.bounds:
        r = context.bounds
        return (r.left + r.right) // 2, (r.top + r.bottom) // 2
    rect = wintypes.RECT()
    hwnd = context.hwnd if context else foreground()
    if ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
        return (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
    return 0, 0


class FieldTracker:
    """One daemon reader; stale or slow provider results expire automatically."""
    def __init__(self):
        self._state = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="type-field", daemon=True)
        self._thread.start()

    def latest(self):
        state = self._state
        if state and state.hwnd == foreground() and time.monotonic() - state.updated_at < 1.0:
            return state
        return None

    def stop(self, timeout=1.0):
        self._stop.set()
        if self._thread is not threading.current_thread():
            self._thread.join(timeout=max(0.0, float(timeout)))
        return not self._thread.is_alive()

    @staticmethod
    def _pattern(element, pattern_id):
        try:
            return element.GetCurrentPattern(pattern_id)
        except Exception:
            return None

    def _read(self, reader):
        from mora.win.caret_win import focus_hwnd, caret_via_win32
        hwnd, focus = foreground(), focus_hwnd()
        pid = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        if not hwnd or pid.value == os.getpid():
            return None
        bounds, editable = None, False
        try:
            element = reader._uia.GetFocusedElement() if reader.available else None
            if element:
                if element.CurrentIsPassword or element.CurrentIsOffscreen or not element.CurrentIsEnabled:
                    return None
                if not element.CurrentHasKeyboardFocus:
                    return None
                kind = element.CurrentControlType
                UIA = reader._UIA
                if kind not in (UIA.UIA_EditControlTypeId, UIA.UIA_DocumentControlTypeId):
                    return None
                # Read-only controls and web articles are not editing targets.
                raw = self._pattern(element, UIA.UIA_ValuePatternId)
                if raw:
                    editable = not raw.QueryInterface(UIA.IUIAutomationValuePattern).CurrentIsReadOnly
                else:
                    raw = self._pattern(element, UIA.UIA_TextPatternId)
                    if raw:
                        pattern = raw.QueryInterface(UIA.IUIAutomationTextPattern)
                        value = pattern.DocumentRange.GetAttributeValue(UIA.UIA_IsReadOnlyAttributeId)
                        editable = isinstance(value, (bool, int)) and not bool(value)
                    else:
                        editable = kind == UIA.UIA_EditControlTypeId
                if not editable:
                    return None
                r = element.CurrentBoundingRectangle
                bounds = Rect(int(r.left), int(r.top), int(r.right), int(r.bottom))
                if bounds.width <= 0 or bounds.height <= 0:
                    bounds = None
            else:
                editable = caret_via_win32() is not None
        except Exception:
            # A native caret confirms editing when geometry is unsupported.
            # No stale UIA rectangle survives an unavailable provider.
            bounds = None
            editable = caret_via_win32() is not None
        if hwnd != foreground() or focus != focus_hwnd():
            return None
        return FieldContext(hwnd, focus, bounds, editable, time.monotonic())

    def _run(self):
        from mora.win.caret_win import UiaCaret
        reader = UiaCaret()
        try:
            while not self._stop.is_set():
                started = time.monotonic()
                try:
                    result = self._read(reader)
                    # Do not publish a slow response as a fresh focus reading.
                    self._state = result if time.monotonic() - started < .8 else None
                except Exception:
                    self._state = None
                self._stop.wait(.2)
        finally:
            reader = None
