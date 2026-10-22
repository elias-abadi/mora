"""Finds the text caret on screen, so that a suggestion continues EXACTLY on the
text line instead of somewhere next to it.

Windows has no single API that does this in every application. This module
tries three ways, in this order - measured on real applications, not
guessed:

1. **MSAA `OBJID_CARET`** (the way screen readers do it). The best
   compromise: 0.1-1 ms, follows the caret letter by letter, and works in
   Chrome and VS Code/Electron - exactly where the other two return nothing.
2. **`GetGUIThreadInfo`** - the classic Win32 method for older native
   programs.
3. **UI Automation TextPattern** - slow (10-60 ms), but some applications
   (e.g. Notepad on Windows 11) only answer here.

On font size: the caret height is the only reliable clue. Measured in real
applications the ratio of font to caret height is remarkably stable:

    Chrome, 16 px font   -> caret 21 px   (0.76)
    VS Code, 14 px font  -> caret 19 px   (0.74)
    Notepad, ~15 px font -> caret 18 px   (0.82)

Hence FONT_TO_CARET_RATIO = 0.78. The UIA caret height, however, is the whole
LINE BOX (34 px instead of 18 px in Notepad) and needs a different
conversion. Asking UIA for the font size directly does not help - Notepad
answers "not supported".
"""
from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Optional

log = logging.getLogger(__name__)

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

# Without these declarations ctypes assumes 32-bit int return values. Window
# handles and device contexts are 64 bits wide on 64-bit Windows - they would
# be truncated silently, and GetPixel, for example, would only return
# "invalid".
user32.GetDC.restype = ctypes.c_void_p
user32.GetDC.argtypes = [ctypes.c_void_p]
user32.ReleaseDC.restype = ctypes.c_int
user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.GetForegroundWindow.argtypes = []
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
gdi32.GetPixel.restype = wintypes.COLORREF
gdi32.GetPixel.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
gdi32.SelectObject.restype = ctypes.c_void_p
gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
gdi32.BitBlt.restype = wintypes.BOOL
gdi32.BitBlt.argtypes = [
    ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_void_p, ctypes.c_int, ctypes.c_int, wintypes.DWORD
]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.DeleteObject.argtypes = [ctypes.c_void_p]



# font height = caret height * this factor (see measurements above).
FONT_TO_CARET_RATIO = 0.78
# With UIA the "height" is the line box including line spacing.
FONT_TO_LINEBOX_RATIO = 0.55

_OBJID_CARET = 0xFFFFFFF8
_IID_IACCESSIBLE = "{618736E0-3C3D-11CF-810C-00AA00389B71}"


# ---------------------------------------------------------------------------
# DPI. MUST happen before the first window, otherwise Windows rescales our
# coordinates on scaled screens and the overlay lands next to the text.
# ---------------------------------------------------------------------------

def enable_dpi_awareness() -> None:
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_V2
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CaretRect:
    """Where the text continues."""
    x: int          # left edge of the next character
    y: int          # top edge of the line
    height: int     # caret height (line height for source="uia")
    source: str     # "msaa" | "win32" | "uia"

    @property
    def font_px(self) -> int:
        ratio = FONT_TO_LINEBOX_RATIO if self.source == "uia" else FONT_TO_CARET_RATIO
        return max(8, int(round(self.height * ratio)))


def _plausible(height: float) -> bool:
    """Guards against nonsense: 1-pixel carets and whole windows as 'caret'."""
    return 8 <= height <= 200


class _RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", _RECT),
    ]


def _gui_thread_info() -> Optional[_GUITHREADINFO]:
    fg = user32.GetForegroundWindow()
    if not fg:
        return None
    thread_id = user32.GetWindowThreadProcessId(fg, None)
    info = _GUITHREADINFO()
    info.cbSize = ctypes.sizeof(_GUITHREADINFO)
    if not user32.GetGUIThreadInfo(thread_id, ctypes.byref(info)):
        return None
    return info


# ---------------------------------------------------------------------------
# Path 2: GetGUIThreadInfo
# ---------------------------------------------------------------------------

def caret_via_win32() -> Optional[CaretRect]:
    try:
        info = _gui_thread_info()
        if info is None or not info.hwndCaret:
            return None
        rc = info.rcCaret
        height = rc.bottom - rc.top
        if not _plausible(height):
            return None
        pt = wintypes.POINT(rc.right, rc.top)
        if not user32.ClientToScreen(info.hwndCaret, ctypes.byref(pt)):
            return None
        return CaretRect(x=pt.x, y=pt.y, height=height, source="win32")
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Path 1: MSAA OBJID_CARET
# ---------------------------------------------------------------------------

class MsaaCaret:
    """Queries the caret object of the accessibility interface.

    Side effect on purpose: the query sends WM_GETOBJECT to the application -
    which is what makes Chromium switch on its accessibility tree in the first
    place. The very first query after a focus change may therefore come back
    empty; the next one hits.
    """

    def __init__(self) -> None:
        self.available = False
        self.error: Optional[str] = None
        try:
            import comtypes
            import comtypes.client

            comtypes.client.GetModule("oleacc.dll")
            from comtypes.gen.Accessibility import IAccessible

            self._IAccessible = IAccessible
            self._guid = comtypes.GUID(_IID_IACCESSIBLE)
            self.available = True
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"

    def get(self) -> Optional[CaretRect]:
        if not self.available:
            return None
        try:
            info = _gui_thread_info()
            if info is None:
                return None
            candidates = [info.hwndFocus, info.hwndActive, user32.GetForegroundWindow()]
            for hwnd in candidates:
                if not hwnd:
                    continue
                acc = ctypes.POINTER(self._IAccessible)()
                if ctypes.oledll.oleacc.AccessibleObjectFromWindow(
                    wintypes.HWND(hwnd),
                    ctypes.c_ulong(_OBJID_CARET),
                    ctypes.byref(self._guid),
                    ctypes.byref(acc),
                ) != 0:
                    continue
                left, top, _width, height = acc.accLocation(0)
                if _plausible(height):
                    return CaretRect(x=int(left), y=int(top), height=int(height), source="msaa")
            return None
        except Exception:
            return None


# ---------------------------------------------------------------------------
# Path 3: UI Automation
# ---------------------------------------------------------------------------

_UIA_TextPatternId = 10014
_UIA_TextPattern2Id = 10024
_ENDPOINT_START = 0
_ENDPOINT_END = 1
_UNIT_CHARACTER = 0


def _plain(text: str) -> str:
    return text.replace(" ", " ").replace("\r\n", "\n").replace("\r", "\n")


def _rfind_plain(text: str, needle: str) -> int:
    """Last occurrence of `needle` in `text`; soft wraps and non-breaking spaces
    count as spaces. Same length on both sides, so the index is a position."""
    return text.replace(" ", " ").replace("\r", "\n").rfind(needle.replace(" ", " "))


_EM_GETSEL = 0x00B0
_EM_POSFROMCHAR = 0x00D6
_WM_GETTEXT = 0x000D
_WM_GETTEXTLENGTH = 0x000E


def word_rects_win32(needle: str, length: int, reach: int = 80, hwnd: int = 0) -> Optional[list]:
    """Like UiaCaret.word_rects, for the classic Edit control: exact character
    positions via EM_POSFROMCHAR. None if the focus is no such control.

    Rich Edit (Windows 11 Notepad) is left to UI Automation: its EM_POSFROMCHAR
    takes a POINTL pointer, which Windows does not marshal into another process,
    and it probes even an index as a pointer first (measured: an access
    violation inside the control, caught there - in someone else's process
    that is no risk to take for a line)."""
    try:
        from mora.win.text_win import _edit_text, _native_slice, send_msg
        if not hwnd:
            info = _gui_thread_info()
            hwnd = info.hwndFocus if info is not None else 0
        if not hwnd or not needle:
            return None
        buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(wintypes.HWND(hwnd), buf, 64)
        cls = buf.value.lower()
        if cls != "edit":
            return None
        start, end = wintypes.DWORD(), wintypes.DWORD()
        send_msg(hwnd, _EM_GETSEL, ctypes.byref(start), ctypes.byref(end))
        caret = end.value
        n = send_msg(hwnd, _WM_GETTEXTLENGTH, 0, 0)
        if n <= 0 or n > 500_000:
            return None
        text_buf = ctypes.create_unicode_buffer(n + 1)
        send_msg(hwnd, _WM_GETTEXT, n + 1, text_buf)
        full = _edit_text(text_buf.value, cls)
        if caret > len(full.encode("utf-16-le")) // 2:
            return None
        first = max(0, caret - reach)
        window = _native_slice(full, first, caret)
        if any(ord(c) > 0xFFFF for c in window):
            return None                 # surrogates: positions and indices differ
        at = _rfind_plain(window, needle)
        if at < 0:
            return []

        def pos(index: int):
            packed = send_msg(hwnd, _EM_POSFROMCHAR, index, 0)
            if packed == -1:
                return None
            return ctypes.c_short(packed & 0xFFFF).value, ctypes.c_short((packed >> 16) & 0xFFFF).value

        s = first + at
        points = [pos(i) for i in range(s, s + length)]
        if not points or any(p is None for p in points):
            return None
        behind = pos(s + length)
        # One rectangle per text line (x of each letter on it).
        lines: list[tuple[int, list[int]]] = []
        for x, y in points:
            if lines and lines[-1][0] == y:
                lines[-1][1].append(x)
            else:
                lines.append((y, [x]))
        rects = []
        for i, (y, xs) in enumerate(lines):
            if i == len(lines) - 1 and behind is not None and behind[1] == y and behind[0] > xs[-1]:
                x1 = behind[0]          # the next character starts where the word ends
            else:
                # at a wrap: the last letter as wide as the average of the others
                x1 = xs[-1] + ((xs[-1] - xs[0]) / (len(xs) - 1) if len(xs) > 1 else 8)
            tl = wintypes.POINT(int(xs[0]), int(y))
            if not user32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(tl)):
                return None
            rects.append((tl.x, tl.y, int(round(x1 - xs[0])), 0))
        return rects
    except Exception:
        return None
_COINIT_MULTITHREADED = 0x0


class UiaCaret:
    """Wraps the COM side. Use only from the tracker thread."""

    def __init__(self) -> None:
        self.available = False
        self.error: Optional[str] = None
        self._uia = None
        try:
            # UI Automation belongs in an MTA thread: from an STA thread without a message
            # loop, calls into other processes - exactly the target applications - can
            # hang. comtypes fixes the apartment on its FIRST import and reads
            # sys.coinit_flags for that, so it must be set before.
            import sys

            sys.coinit_flags = _COINIT_MULTITHREADED

            import comtypes
            import comtypes.client

            try:
                ctypes.oledll.ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
            except OSError:
                pass  # apartment already set - that is fine

            comtypes.client.GetModule("UIAutomationCore.dll")
            from comtypes.gen import UIAutomationClient as UIA  # noqa: N814

            self._UIA = UIA
            self._uia = comtypes.CoCreateInstance(
                UIA.CUIAutomation._reg_clsid_,
                interface=UIA.IUIAutomation,
                clsctx=comtypes.CLSCTX_INPROC_SERVER,
            )
            self.available = True
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"

    def _caret_range(self, element):
        UIA = self._UIA
        try:
            raw = element.GetCurrentPattern(_UIA_TextPattern2Id)
            if raw:
                tp2 = raw.QueryInterface(UIA.IUIAutomationTextPattern2)
                result = tp2.GetCaretRange()
                rng = result[-1] if isinstance(result, tuple) else result
                if rng:
                    return rng
        except Exception:
            pass
        try:
            raw = element.GetCurrentPattern(_UIA_TextPatternId)
            if not raw:
                return None
            tp = raw.QueryInterface(UIA.IUIAutomationTextPattern)
            selection = tp.GetSelection()
            if not selection or selection.Length < 1:
                return None
            return selection.GetElement(0)
        except Exception:
            return None

    @staticmethod
    def _rects(rng) -> list[tuple[float, float, float, float]]:
        try:
            flat = list(rng.GetBoundingRectangles())
        except Exception:
            return []
        return [tuple(flat[i:i + 4]) for i in range(0, len(flat) - 3, 4)]

    # Control type "Pane": a shell that only passes the focus on.
    _UIA_PaneControlTypeId = 50033
    _UIA_HasKeyboardFocusPropertyId = 30008
    _TreeScope_Descendants = 4

    def _focused_text_element(self):
        """The focused element - or the text field inside its shell.

        WhatsApp (WinUI 3 + WebView2 in visual hosting): GetFocusedElement ends at
        the shell "DesktopChildSiteBridge" (pane, no text pattern). The Chromium
        input field below it has the keyboard focus and a TextPattern. The search
        only runs below a shell without a text pattern; the field found last is
        reused while it keeps the focus (search ~20 ms, reuse ~1 ms, in the caret
        thread).
        """
        element = self._uia.GetFocusedElement()
        if not element:
            return None
        try:
            if element.CurrentControlType != self._UIA_PaneControlTypeId:
                return element
        except Exception:
            return element
        cached = getattr(self, "_inner", None)
        if cached is not None:
            try:
                if cached.CurrentHasKeyboardFocus:
                    return cached
            except Exception:
                pass
            self._inner = None
        try:
            if not hasattr(self, "_focus_condition"):
                self._focus_condition = self._uia.CreatePropertyCondition(
                    self._UIA_HasKeyboardFocusPropertyId, True)
            inner = element.FindFirst(self._TreeScope_Descendants, self._focus_condition)
        except Exception:
            inner = None
        if inner:
            self._inner = inner
            return inner
        return element

    # How far back from the caret a corrected word is searched (the user may have
    # typed on since the correction).
    WORD_REACH = 80

    def word_rects(self, needle: str, length: int) -> Optional[list]:
        """Screen rectangles of the first `length` characters of the LAST occurrence
        of `needle` in the text just before the caret (one per line).

        None: the application exposes no text here - the caller may estimate.
        []:   text is there, but `needle` is not (yet): the edit has not arrived,
              or the text changed.
        """
        if not self.available or not needle:
            return None
        try:
            element = self._focused_text_element()
            if not element:
                return None
            rng = self._caret_range(element)
            if rng is None:
                return None
            window = rng.Clone()
            window.MoveEndpointByRange(_ENDPOINT_START, rng, _ENDPOINT_END)   # collapse
            moved = -window.MoveEndpointByUnit(_ENDPOINT_START, _UNIT_CHARACTER, -self.WORD_REACH)
            text = window.GetText(-1) or ""
            if len(text) != moved:
                return None             # characters and positions disagree: no measuring
            at = _rfind_plain(text, needle)
            if at < 0:
                return []
            word = window.Clone()
            word.MoveEndpointByUnit(_ENDPOINT_START, _UNIT_CHARACTER, at)
            word.MoveEndpointByRange(_ENDPOINT_END, word, _ENDPOINT_START)
            word.MoveEndpointByUnit(_ENDPOINT_END, _UNIT_CHARACTER, length)
            if _plain(word.GetText(-1) or "") != _plain(needle[:length]):
                return []
            rects = [r for r in self._rects(word) if r[2] > 0 and r[3] > 0]
            return [tuple(int(round(v)) for v in r) for r in rects] or None
        except Exception:
            return None

    def get(self) -> Optional[CaretRect]:
        if not self.available:
            return None
        try:
            element = self._focused_text_element()
            if not element:
                return None
            rng = self._caret_range(element)
            if rng is None:
                return None

            # An empty caret range in Chromium sometimes returns a rectangle without
            # height at (0, 0) - that is no position.
            rects = [r for r in self._rects(rng) if r[3] > 0]
            if rects:
                left, top, width, height = rects[-1]
                # A caret without selection is a 1-pixel line - already exactly where the
                # next letter goes. A wide rectangle, however, is a whole text field and
                # therefore useless.
                if width > 4:
                    return None
                x = left
            else:
                back = rng.Clone()
                if abs(back.MoveEndpointByUnit(_ENDPOINT_START, _UNIT_CHARACTER, -1)) != 1:
                    return None
                rects = self._rects(back)
                if not rects:
                    return None
                left, top, width, height = rects[-1]
                x = left + width

            if not _plausible(height):
                return None
            return CaretRect(x=int(round(x)), y=int(round(top)),
                             height=int(round(height)), source="uia")
        except Exception:
            return None


# ---------------------------------------------------------------------------
# Background colour at the caret position
# ---------------------------------------------------------------------------

def _pixel(x: int, y: int, hdc: Optional[int] = None) -> Optional[tuple[int, int, int]]:
    owns_dc = False
    if hdc is None:
        hdc = user32.GetDC(None)
        owns_dc = True
    if not hdc:
        return None
    hdc_ptr = ctypes.c_void_p(hdc)
    try:
        value = gdi32.GetPixel(hdc_ptr, x, y)
        if value not in (-1, 0xFFFFFFFF):
            return (value & 0xFF, (value >> 8) & 0xFF, (value >> 16) & 0xFF)
        # Under DWM, GetPixel on the desktop DC often returns CLR_INVALID. BitBlt into
        # a 1x1 compatible bitmap reads the screen pixel reliably.
        hdc_mem = gdi32.CreateCompatibleDC(hdc_ptr)
        if not hdc_mem:
            return None
        hbm = gdi32.CreateCompatibleBitmap(hdc_ptr, 1, 1)
        if not hbm:
            gdi32.DeleteDC(ctypes.c_void_p(hdc_mem))
            return None
        hbm_old = gdi32.SelectObject(ctypes.c_void_p(hdc_mem), ctypes.c_void_p(hbm))
        try:
            SRCCOPY = 0x00CC0020
            if gdi32.BitBlt(ctypes.c_void_p(hdc_mem), 0, 0, 1, 1, hdc_ptr, x, y, SRCCOPY):
                value = gdi32.GetPixel(ctypes.c_void_p(hdc_mem), 0, 0)
                if value not in (-1, 0xFFFFFFFF):
                    return (value & 0xFF, (value >> 8) & 0xFF, (value >> 16) & 0xFF)
        finally:
            if hbm_old:
                gdi32.SelectObject(ctypes.c_void_p(hdc_mem), ctypes.c_void_p(hbm_old))
            gdi32.DeleteDC(ctypes.c_void_p(hdc_mem))
            gdi32.DeleteObject(ctypes.c_void_p(hbm))
        return None
    except Exception:
        return None
    finally:
        if owns_dc:
            user32.ReleaseDC(None, hdc_ptr)




def sample_background(caret: CaretRect) -> Optional[tuple[int, int, int]]:
    """Reads the background colour just ABOVE the text line.

    Above the line because neither the application's text nor our own overlay is
    there - otherwise the measurement would pick up itself. The result only
    counts if all sample points show the same colour; on a non-uniform
    background (image, gradient) better claim nothing.
    """
    above = max(0, caret.y - 3)
    below = caret.y + caret.height + 2
    middle = caret.y + caret.height // 2
    points = [
        (caret.x + 6, above),       # above the line - there is never text there
        (caret.x + 22, above),
        (caret.x + 6, below),       # below the line
        (caret.x + 22, below),
        (caret.x + 34, middle),     # right of the caret
    ]
    samples = [_pixel(x, y) for x, y in points]
    samples = [s for s in samples if s is not None]
    if not samples:
        return None

    # The most frequent colour wins, but it must occur at least twice. A single
    # outlier (a letter, a border, the caret itself) does not tip the result. If
    # all values differ, an image or gradient lies underneath - then better claim
    # nothing.
    best = max(set(samples), key=samples.count)
    return best if samples.count(best) >= 2 else None


# ---------------------------------------------------------------------------
# Tracker-Thread
# ---------------------------------------------------------------------------

@dataclass
class CaretState:
    rect: Optional[CaretRect] = None
    background: Optional[tuple[int, int, int]] = None
    updated_at: float = 0.0
    app_name: str = ""


def focus_hwnd() -> int:
    """Window with keyboard focus (0 if unknown) - key for the target model."""
    try:
        info = _gui_thread_info()
        if info is None:
            return int(user32.GetForegroundWindow() or 0)
        return int(info.hwndFocus or info.hwndActive or user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def foreground_process_name() -> str:
    """File name of the application with keyboard focus, without further process data."""
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid.value)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buffer = ctypes.create_unicode_buffer(size.value)
            query = ctypes.windll.kernel32.QueryFullProcessImageNameW
            if not query(handle, 0, buffer, ctypes.byref(size)):
                return ""
            return os.path.basename(buffer.value).lower()
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        return ""


class CaretTracker:
    """Finds the caret in the background. `request()` triggers a measurement,
    `latest()` returns the last result immediately - and never blocks. Typing
    must never have to wait for a COM query.
    """

    def __init__(
        self,
        max_age: float = 1.5,
        settle: float = 0.025,
        on_update: Optional[Callable[[CaretState], None]] = None,
    ):
        self.max_age = max_age
        # Called after every measurement. This way the suggestion can only be drawn
        # once the position is really fresh - otherwise it lands where the caret was
        # BEFORE the last letter and overlaps the typed text.
        self.on_update = on_update
        # Wait briefly before measuring: the key has reached us, but the target
        # application has not drawn the letter yet. Without this pause one measures the
        # position from BEFORE the letter and the suggestion overlaps what was just
        # typed.
        self.settle = settle

        self._state = CaretState()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._settle_due = False        # a request that must wait for the application to draw
        self._running = True
        self._msaa: Optional[MsaaCaret] = None
        self._uia: Optional[UiaCaret] = None
        # Called as soon as another window has the focus (even without a key).
        self.on_focus_change: Optional[Callable[[int], None]] = None
        self._focus = 0
        self._thread = threading.Thread(target=self._loop, daemon=True, name="caret")
        self._thread.start()

    def _measure(self) -> Optional[CaretRect]:
        for finder in (
            self._msaa.get if self._msaa else None,
            caret_via_win32,
            self._uia.get if self._uia else None,
        ):
            if finder is None:
                continue
            rect = finder()
            if rect is not None:
                return rect
        return None

    def _loop(self) -> None:
        # Order matters: UiaCaret sets this thread's COM apartment.
        self._uia = UiaCaret()
        self._msaa = MsaaCaret()
        while self._running:
            self._wake.wait(timeout=0.25)
            if not self._running:
                return
            hwnd = focus_hwnd()
            if hwnd != self._focus:
                self._focus = hwnd
                if self.on_focus_change is not None:
                    try:
                        self.on_focus_change(hwnd)
                    except Exception:
                        log.exception("focus change could not be processed")
            if not self._wake.is_set():
                continue
            self._wake.clear()
            if self._settle_due:
                self._settle_due = False
                time.sleep(self.settle)
                if self._wake.is_set() and self._settle_due:
                    continue  # already the next key - the measurement would be stale
                # only a quick request came meanwhile: this measurement answers it too
                self._wake.clear()

            rect = self._measure()
            background = sample_background(rect) if rect else None
            app_name = foreground_process_name()
            with self._lock:
                if rect is not None:
                    self._state = CaretState(rect, background, time.time(), app_name)
                else:
                    self._state = CaretState(None, self._state.background, time.time(), app_name)
                state = self._state

            if self.on_update is not None:
                try:
                    self.on_update(state)
                except Exception:
                    log.exception("caret update could not be processed")

    def word_rects(self, needle: str, length: int) -> Optional[list]:
        """Where the word before the caret really stands on screen (see
        UiaCaret.word_rects). Only from the caret thread, i.e. inside on_update."""
        rects = word_rects_win32(needle, length)
        if rects is None and self._uia is not None:
            rects = self._uia.word_rects(needle, length)
        return rects

    def request(self) -> None:
        self._settle_due = True
        self._wake.set()

    def request_quick(self) -> None:
        """Measure without the settle pause: nothing was typed since the last
        measurement (a suggestion arriving late), so the application has nothing
        left to draw. A quick request during a pending settle does not restart it -
        before, every late suggestion pushed the measurement back by another 25 ms."""
        self._wake.set()

    def latest(self) -> CaretState:
        with self._lock:
            state = self._state
        if state.rect is not None and time.time() - state.updated_at > self.max_age:
            return CaretState(None, state.background, state.updated_at, state.app_name)
        return state

    def diagnosis(self) -> str:
        state = self.latest()
        if state.rect is not None:
            return f"Cursor gefunden ({state.rect.source})"
        if self._msaa is not None and not self._msaa.available:
            return "Caret: accessibility not available"
        return "Caret: currently not found"

    def stop(self, timeout: float = 1.0) -> None:
        self._running = False
        self._wake.set()
        if self._thread is not threading.current_thread():
            self._thread.join(timeout=max(0.0, float(timeout)))
