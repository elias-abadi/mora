"""The floating window with the suggestion.

A layered window with per-pixel alpha (WS_EX_LAYERED + UpdateLayeredWindow),
without Tk and without a colour key: text is rendered as a greyscale mask (no
ClearType colour fringes) and laid over the real background with alpha -
images, gradients and line highlights do not matter. Only the class of the
background (light/dark) is needed for the text colour.

The window never takes the focus (WS_EX_NOACTIVATE), lets mouse clicks
through (WS_EX_TRANSPARENT) and does not appear in the taskbar.

Aesthetics: alpha 0.55, fade in over 60 ms, hide immediately, 1 px dotted
underline for open words.
"""
from __future__ import annotations

import ctypes
import logging
import queue
import time
from ctypes import wintypes
from functools import lru_cache
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from mora.win.target import font_metrics
from mora.ui.appearance import palette as appearance_palette

log = logging.getLogger(__name__)

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008
SW_SHOWNOACTIVATE = 4
SW_HIDE = 0
ULW_ALPHA = 0x02
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
HWND_TOPMOST = -1
SWP_NOACTIVATE = 0x0010
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_SHOWWINDOW = 0x0040
PM_REMOVE = 0x0001
WM_QUIT = 0x0012
QS_ALLINPUT = 0x04FF

GHOST_ALPHA = 0.55
FADE_MS = 60.0
CLASS_NAME = "MoraSuggestion"

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_void_p, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", ctypes.c_void_p),
                ("hIcon", ctypes.c_void_p), ("hCursor", ctypes.c_void_p), ("hbrBackground", ctypes.c_void_p),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", ctypes.c_void_p)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


for fn, res, args in (
    (user32.DefWindowProcW, LRESULT, [ctypes.c_void_p, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]),
    (user32.RegisterClassExW, wintypes.ATOM, [ctypes.POINTER(WNDCLASSEXW)]),
    (user32.CreateWindowExW, ctypes.c_void_p, [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                               ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                               ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]),
    (user32.ShowWindow, wintypes.BOOL, [ctypes.c_void_p, ctypes.c_int]),
    (user32.SetWindowPos, wintypes.BOOL, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                          ctypes.c_int, ctypes.c_int, wintypes.UINT]),
    (user32.UpdateLayeredWindow, wintypes.BOOL, [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.POINT),
                                                 ctypes.POINTER(wintypes.SIZE), ctypes.c_void_p,
                                                 ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
                                                 ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]),
    (user32.GetDC, ctypes.c_void_p, [ctypes.c_void_p]),
    (user32.ReleaseDC, ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p]),
    (user32.DestroyWindow, wintypes.BOOL, [ctypes.c_void_p]),
    (user32.MsgWaitForMultipleObjects, wintypes.DWORD, [wintypes.DWORD, ctypes.c_void_p, wintypes.BOOL,
                                                        wintypes.DWORD, wintypes.DWORD]),
    (gdi32.CreateCompatibleDC, ctypes.c_void_p, [ctypes.c_void_p]),
    (gdi32.CreateDIBSection, ctypes.c_void_p, [ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
                                               ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, wintypes.DWORD]),
    (gdi32.SelectObject, ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_void_p]),
    (gdi32.DeleteObject, wintypes.BOOL, [ctypes.c_void_p]),
    (gdi32.DeleteDC, wintypes.BOOL, [ctypes.c_void_p]),
    (kernel32.GetModuleHandleW, ctypes.c_void_p, [wintypes.LPCWSTR]),
):
    fn.restype = res
    fn.argtypes = args


# ---------------------------------------------------------------------------
# Rendering (Pillow only, testable without a window)
# ---------------------------------------------------------------------------

def ghost_rgb(background_dark: Optional[bool]) -> tuple[int, int, int]:
    """Text colour: light on dark, dark on light, mid grey when unknown."""
    if background_dark is True:
        return (236, 236, 236)
    if background_dark is False:
        return (76, 76, 76)
    return (150, 150, 150)


@lru_cache(maxsize=256)
def _render_ghost_base(text: str, family: str, font_px: int,
                       background_dark: Optional[bool], underline_px: int) -> Image.Image:
    """RGBA image of the ghost text: greyscale mask (no colour fringes) times colour
    times alpha. `underline_px` > 0 draws a dotted line of that length left of
    the text (open word before it).
    """
    m = font_metrics(family) or font_metrics("Segoe UI") or font_metrics("Arial")
    font = ImageFont.truetype(m.path, max(6, font_px)) if m else ImageFont.load_default()
    probe = ImageDraw.Draw(Image.new("L", (1, 1)))
    left, top, right, bottom = probe.textbbox((0, 0), text, font=font)
    ascent, descent = font.getmetrics() if hasattr(font, "getmetrics") else (font_px, 2)
    width = max(1, right - min(0, left) + 2 + underline_px)
    height = max(1, ascent + descent, bottom - min(0, top))
    mask = Image.new("L", (width, height), 0)
    d = ImageDraw.Draw(mask)
    d.text((underline_px - min(0, left), 0), text, font=font, fill=255)
    if underline_px > 0:
        y = min(height - 1, ascent + 1)
        for x in range(0, underline_px - 2, 3):
            d.point((x, y), fill=200)
    r, g, b = ghost_rgb(background_dark)
    return Image.merge("RGBA", (Image.new("L", mask.size, r), Image.new("L", mask.size, g),
                                Image.new("L", mask.size, b), mask))


def render_ghost(text: str, family: str, font_px: int, background_dark: Optional[bool],
                 alpha: float = GHOST_ALPHA, underline_px: int = 0) -> Image.Image:
    """Cached glyph geometry with only the inexpensive alpha step per frame."""
    base = _render_ghost_base(text, family, font_px, background_dark, underline_px)
    r, g, b, a = base.split()
    alpha = min(1.0, max(0.0, float(alpha)))
    return Image.merge("RGBA", (r, g, b, a.point(lambda value: int(value * alpha))))


@lru_cache(maxsize=128)
def _rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    """Soft mask of a rounded rectangle (4x supersampled, then reduced)."""
    w, h = size
    big = Image.new("L", (w * 4, h * 4), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, w * 4 - 1, h * 4 - 1), radius=radius * 4, fill=255)
    return big.resize((w, h), Image.LANCZOS)


def _bubble_fonts(font_px: int):
    """Segoe UI Variable (Text / Semibold Text) like the island and the UI."""
    from mora.ui import notch_render
    return notch_render._font(font_px, False), notch_render._font(font_px, True)


def _neutral(hex_color: str) -> tuple[int, int, int]:
    """Neutral grey (the system greys are slightly bluish)."""
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    v = round(0.2126 * r + 0.7152 * g + 0.0722 * b)
    return (v, v, v)


@lru_cache(maxsize=256)
def _render_bubble_base(word: str, typed_len: int, font_px: int,
                        background_dark: Optional[bool], next_word: bool) -> tuple[Image.Image, int]:
    """Suggestion as a small island above the line: the whole word, with the
    missing part emphasised. Returns (image, x offset of the text start) so the
    text sits flush above the typed word.

    Same language as the island: always the dark capsule (also on light
    backgrounds, like the editing menu on iOS), semibold rather than bold, the
    key cap as in the island. A light rim at 9 % opacity draws the edge on dark
    backgrounds, a soft shadow lifts it on light ones. Everything colour-neutral.
    """
    font_px = max(12, min(22, font_px))
    font, bold = _bubble_fonts(font_px)
    head, tail = word[:typed_len], word[typed_len:]
    probe = ImageDraw.Draw(Image.new("L", (1, 1)))
    # The typed part in the same weight as the rest, only quieter: with a lighter
    # weight the card got a pixel narrower on every key and its right edge shimmered.
    font = bold
    w_head = probe.textlength(head, font=font) if head else 0.0
    w_tail = probe.textlength(tail, font=bold) if tail else 0.0
    ascent, descent = font.getmetrics()
    text_h = ascent + descent
    pad_y = max(3, int(font_px * 0.24))
    height = text_h + 2 * pad_y
    pad_x = max(9, height // 2)                 # capsule: padding equal to the radius
    badge_font, _ = _bubble_fonts(max(9, font_px - 4))
    badge_height = max(13, round(font_px * 0.95))
    badge_width = int(probe.textlength("tab", font=badge_font)) + max(10, badge_height // 2 + 4)
    badge_gap = max(8, font_px // 2)
    marker_w = max(2, round(font_px * .16)) if next_word else 0
    marker_gap = max(5, round(font_px * .35)) if next_word else 0
    marker_space = marker_w + marker_gap
    width = int(round(w_head + w_tail)) + 2 * pad_x + badge_gap + badge_width + marker_space
    radius = height // 2
    island = appearance_palette("dark")
    bg, fg_head, fg_tail = map(_neutral, (island.CARD, island.MUTED, island.TEXT))
    cap = _neutral(island.SELECTED)
    shadow_pad = 8
    canvas = Image.new("RGBA", (width + 2 * shadow_pad, height + 2 * shadow_pad), (0, 0, 0, 0))
    # shadow: soft, slightly offset downwards
    from PIL import ImageFilter
    shadow = Image.new("L", canvas.size, 0)
    shadow.paste(_rounded_mask((width, height), radius), (shadow_pad, shadow_pad + 3))
    shadow = shadow.filter(ImageFilter.GaussianBlur(5)).point(lambda v: int(v * 0.26))
    canvas.paste(Image.new("RGBA", canvas.size, (0, 0, 0, 255)), (0, 0), shadow)
    # capsule with a fine light rim
    mask = _rounded_mask((width, height), radius)
    canvas.paste(Image.new("RGBA", (width, height), bg + (255,)), (shadow_pad, shadow_pad), mask)
    rand = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(rand).rounded_rectangle(
        (shadow_pad, shadow_pad, shadow_pad + width - 1, shadow_pad + height - 1),
        radius=radius, outline=(255, 255, 255, 23), width=1)
    canvas.alpha_composite(rand)
    d = ImageDraw.Draw(canvas)
    x = shadow_pad + pad_x
    # One baseline for word and key cap, centred on the capital letters
    # (notch_render.base_line). Otherwise the descender pushes the word one pixel
    # below the centre, and "tab" centred on its own sits on a different line.
    from mora.ui.notch_render import base_line
    line_ = base_line(shadow_pad, height, bold)
    middle = shadow_pad + height / 2
    if next_word:
        marker_h = max(8, round(text_h * .62))
        marker_y = round(middle - marker_h / 2)
        d.rounded_rectangle((x, marker_y, x + marker_w - 1, marker_y + marker_h),
                            radius=max(1, marker_w // 2), fill=fg_head + (255,))
        x += marker_space
    if head:
        d.text((x, line_), head, font=font, fill=fg_head + (255,), anchor="ls")
    d.text((x + w_head, line_), tail, font=bold, fill=fg_tail + (255,), anchor="ls")
    badge_x = shadow_pad + width - pad_x + max(2, pad_x // 3) - badge_width
    badge_y = round(middle - badge_height / 2)
    d.rounded_rectangle((badge_x, badge_y, badge_x + badge_width, badge_y + badge_height),
                        radius=badge_height // 2, fill=cap + (255,))
    d.text((badge_x + badge_width / 2, base_line(badge_y, badge_height, badge_font)), "tab",
           font=badge_font, fill=fg_head + (255,), anchor="ms")
    return canvas, shadow_pad + pad_x


def render_bubble(word: str, typed_len: int, font_px: int, background_dark: Optional[bool],
                  fade: float = 1.0, next_word: bool = False) -> tuple[Image.Image, int]:
    """Return a cached card; animation changes alpha without redrawing it."""
    font_px = max(12, min(22, font_px))
    canvas, text_x = _render_bubble_base(
        word, typed_len, font_px, background_dark, next_word)
    marker_space = (max(2, round(font_px * .16)) +
                    max(5, round(font_px * .35))) if next_word else 0
    if fade >= 1.0:
        return canvas.copy(), text_x + marker_space
    r, g, b, a = canvas.split()
    fade = min(1.0, max(0.0, float(fade)))
    faded = Image.merge("RGBA", (r, g, b, a.point(lambda value: int(value * fade))))
    return faded, text_x + marker_space


MARK_RGB = (48, 209, 88)        # the island's green (appearance.DARK)
MARK_HOLD_MS = 350
MARK_FADE_MS = 1150


@lru_cache(maxsize=64)
def render_mark(width: int, line_height: int) -> Image.Image:
    """The correction mark: a rounded line, 2 px (3 px on large text), soft ends."""
    thick = 2 if line_height < 28 else 3
    w = max(4, int(width))
    big = Image.new("L", (w * 4, thick * 4), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, w * 4 - 1, thick * 4 - 1), radius=thick * 2, fill=235)
    mask = big.resize((w, thick), Image.LANCZOS)
    r, g, b = MARK_RGB
    return Image.merge("RGBA", (Image.new("L", mask.size, r), Image.new("L", mask.size, g),
                                Image.new("L", mask.size, b), mask))


def premultiplied_bgra(img: Image.Image) -> bytes:
    """Bytes for a 32-bit DIB section: BGRA, colour premultiplied with alpha, top-down."""
    r, g, b, a = img.split()
    # Pillow performs this in C; a Python pixel loop held the GIL long enough
    # to delay the keyboard hook on every overlay redraw.
    from PIL import ImageChops
    return Image.merge("RGBA", (ImageChops.multiply(b, a), ImageChops.multiply(g, a),
                                 ImageChops.multiply(r, a), a)).tobytes()


# ---------------------------------------------------------------------------
# Window
# ---------------------------------------------------------------------------

# Motion of the suggestion card (bubble). Calm while typing: the card fades in only
# after a real pause in writing, otherwise it appears at once; it disappears at once,
# and a Tab gives one short dip. 250 ms counted every gap between two words as a
# pause, so nearly every word faded in.
BUBBLE_IN_MS = 90
ACCEPT_MS = 70
ACCEPT_DROP_PX = 3
CALM_MS = 1500          # hidden at least this long -> fade in; otherwise appear at once


def _ease_out(p: float) -> float:
    p = max(0.0, min(1.0, p))
    return 1 - (1 - p) ** 3


class GhostOverlay:
    def __init__(self) -> None:
        self.offer_guard = lambda s: True
        self.on_present = lambda s: None
        self._painted_offer = None
        self._proc = WNDPROC(self._wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = CLASS_NAME
        user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST,
            CLASS_NAME, "mora", WS_POPUP, 0, 0, 1, 1, None, None, hinst, None)
        if not self.hwnd:
            raise OSError(f"CreateWindowEx: {ctypes.get_last_error()}")
        # The correction mark: a fine line under a corrected word that fades out.
        self.mark_hwnd = user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST,
            CLASS_NAME, "mora mark", WS_POPUP, 0, 0, 1, 1, None, None, hinst, None)
        self._mark: Optional[tuple] = None          # (image, x, y, start)
        self._visible = False
        self._shown_at = 0.0
        self._last_args: Optional[tuple] = None
        self._fading = False
        self._motion: Optional[tuple[str, float]] = None     # ("in"|"accept", start)
        self._dy = 0
        self._hidden_at = 0.0

    @staticmethod
    def _wndproc(hwnd, msg, wparam, lparam):
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    # ------------------------------------------------------------- Display

    def show(self, text: str, x: int, y: int, line_height: int, font_px: int, family: str,
             background_dark: Optional[bool], underline_px: int = 0) -> None:
        if not text:
            self.hide()
            return
        args = (text, x, y, line_height, font_px, family, background_dark, underline_px)
        if not self._visible:
            self._shown_at = time.perf_counter()
        fade = min(1.0, (time.perf_counter() - self._shown_at) * 1000.0 / FADE_MS) if self._visible else 0.15
        self._last_args = args
        self._fading = fade < 1.0
        self._paint(args, fade)

    def _paint(self, args: tuple, fade: float) -> None:
        if args[0] == "bubble":
            _, word, typed_len, x, y, line_height, background_dark, next_word = args
            theme = self.get_theme() if callable(getattr(self, "get_theme", None)) else None
            if theme in ("light", "dark"):
                background_dark = theme == "dark"
            img, text_x = render_bubble(word, typed_len, int(round(line_height * 0.72)), background_dark, fade, next_word)
            w, h = img.size
            # Above the line, text start flush with the word start; if it does not fit
            # above, below the line. A small gap lets the card float instead of sticking to
            # the text.
            gap = max(3, line_height // 5)
            top = y - h - gap
            if top < 0:
                top = y + line_height + gap
            top += self._dy
            x = x - text_x
            underline_px = 0
        elif args[0] == "underline":
            _, x, top, w, background_dark = args
            h, underline_px = 2, 0
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            for dot in range(0, w, 4):
                draw.line((dot, 0, min(dot + 1, w - 1), 0), fill=ghost_rgb(background_dark) + (110,))
        else:
            text, x, y, line_height, font_px, family, background_dark, underline_px = args
            img = render_ghost(text, family, font_px, background_dark, GHOST_ALPHA * fade, underline_px)
            w, h = img.size
            top = y + (line_height - h) // 2
        if not self._visible:
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
            self._visible = True
        self._blit(self.hwnd, img, int(x - underline_px), int(top))

    def _blit(self, hwnd, img: Image.Image, x: int, y: int, alpha: int = 255) -> None:
        """Put a premultiplied RGBA image on a layered window at (x, y)."""
        w, h = img.size
        data = premultiplied_bgra(img)
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bits = ctypes.c_void_p()
        hbm = gdi32.CreateDIBSection(screen, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        try:
            if not hbm or not bits:
                return
            ctypes.memmove(bits, data, len(data))
            old = gdi32.SelectObject(mem, hbm)
            blend = BLENDFUNCTION(AC_SRC_OVER, 0, max(0, min(255, int(alpha))), AC_SRC_ALPHA)
            dst = wintypes.POINT(int(x), int(y))
            size = wintypes.SIZE(w, h)
            src = wintypes.POINT(0, 0)
            user32.SetWindowPos(hwnd, ctypes.c_void_p(HWND_TOPMOST), 0, 0, 0, 0,
                                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
            if not user32.UpdateLayeredWindow(hwnd, None, ctypes.byref(dst), ctypes.byref(size), mem,
                                              ctypes.byref(src), 0, ctypes.byref(blend), ULW_ALPHA):
                log.debug("UpdateLayeredWindow: %d", ctypes.get_last_error())
            gdi32.SelectObject(mem, old)
        finally:
            if hbm:
                gdi32.DeleteObject(hbm)
            gdi32.DeleteDC(mem)
            user32.ReleaseDC(None, screen)

    def show_bubble(self, word: str, typed_len: int, x: int, y: int, line_height: int,
                    background_dark: Optional[bool], next_word: bool = False) -> None:
        """Suggestion as a card above the word: x = left edge of the typed word."""
        if not word:
            self.hide()
            return
        args = ("bubble", word, typed_len, x, y, line_height, background_dark, next_word)
        if self._motion is not None and self._motion[0] == "accept":
            self._motion = None         # a new card cuts the dip short
            self._dy = 0
        if args == self._last_args and not self._fading and self._visible:
            return          # nothing changed - do not redraw
        now = time.perf_counter()
        calm = not self._visible and (now - self._hidden_at) * 1000.0 >= CALM_MS
        if not self._visible:
            self._shown_at = now
        self._last_args = args
        self._fading = False
        if calm:
            self._motion = ("in", now)
            self._paint(args, 0.0)
            return
        if self._motion is None:
            self._paint(args, 1.0)

    def show_mark(self, x: int, y: int, width: int, line_height: int) -> None:
        """A fine green line under a corrected word; it holds briefly, then fades."""
        if not self.mark_hwnd or width < 4:
            return
        self._mark = (render_mark(width, line_height), int(x), int(y), time.perf_counter())
        img, mx, my, _ = self._mark
        user32.ShowWindow(self.mark_hwnd, SW_SHOWNOACTIVATE)
        self._blit(self.mark_hwnd, img, mx, my, 255)

    def hide_mark(self) -> None:
        if self._mark is not None and self.mark_hwnd:
            user32.ShowWindow(self.mark_hwnd, SW_HIDE)
        self._mark = None

    def _tick_mark(self) -> None:
        if self._mark is None:
            return
        img, x, y, start = self._mark
        ms = (time.perf_counter() - start) * 1000.0
        if ms >= MARK_HOLD_MS + MARK_FADE_MS:
            self.hide_mark()
        elif ms > MARK_HOLD_MS:
            # a 2 px image, only its alpha changes per frame
            self._blit(self.mark_hwnd, img, x, y, 255 * (1.0 - _ease_out((ms - MARK_HOLD_MS) / MARK_FADE_MS)))

    def accept(self) -> None:
        """Tab took the suggestion: the card settles down into the text and dissolves."""
        if self._visible and self._last_args is not None and self._last_args[0] == "bubble":
            self._motion = ("accept", time.perf_counter())

    def hide(self, now: bool = False) -> None:
        if not now and self._visible and self._motion is not None and self._motion[0] == "accept":
            return              # the dip hides the window when it is done
        self._motion = None
        self._dy = 0
        if self._visible:
            user32.ShowWindow(self.hwnd, SW_HIDE)
            self._visible = False
            self._hidden_at = time.perf_counter()
        self._last_args = None
        self._fading = False

    def tick(self) -> None:
        """Continue fading in, and the card's motions."""
        self._tick_mark()
        if self._motion is not None and self._visible and self._last_args is not None:
            kind, start = self._motion
            ms = (time.perf_counter() - start) * 1000.0
            if kind == "in":
                p = ms / BUBBLE_IN_MS
                if p >= 1.0:
                    self._motion = None
                self._paint(self._last_args, _ease_out(p))
            else:
                p = ms / ACCEPT_MS
                if p >= 1.0:
                    self.hide(now=True)
                    return
                e = _ease_out(p)
                self._dy = round(ACCEPT_DROP_PX * e)
                self._paint(self._last_args, 1.0 - e)
            return
        if self._visible and self._fading and self._last_args is not None:
            fade = min(1.0, (time.perf_counter() - self._shown_at) * 1000.0 / FADE_MS)
            self._fading = fade < 1.0
            self._paint(self._last_args, fade)

    # -------------------------------------------------------- Hauptschleife

    def run(self, cmd_queue: "queue.Queue", interval_ms: int = 15) -> None:
        """Message loop of the main thread; processes commands from the queue."""
        msg = wintypes.MSG()
        while True:
            user32.MsgWaitForMultipleObjects(0, None, False, interval_ms, QS_ALLINPUT)
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                if msg.message == WM_QUIT:
                    return
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            if self._painted_offer is not None and not self.offer_guard(self._painted_offer):
                self.hide()
                self._painted_offer = None
                self.on_present(None)
            pending = None
            try:
                # Bound each drain so continuous updates cannot starve
                # window messages, pointer interaction or animations.
                for _ in range(256):
                    cmd, payload = cmd_queue.get_nowait()
                    if cmd == "quit":
                        self.hide(now=True)
                        return
                    if cmd == "accept":
                        self.accept()       # a motion, not a state: never dropped by a later command
                        continue
                    if cmd in ("mark", "hide_mark"):
                        (self.show_mark(*payload) if cmd == "mark" else self.hide_mark())
                        continue
                    pending = (cmd, payload)
            except queue.Empty:
                pass
            try:
                if pending is not None:
                    cmd, payload = pending
                    if cmd == "offer":
                        mode, args, suggestion = payload
                        if self.offer_guard(suggestion):
                            (self.show_bubble if mode == "bubble" else self.show)(*args)
                            self._painted_offer = suggestion
                            self.on_present(suggestion)
                        else:
                            self.hide()
                            self.on_present(None)
                    elif cmd == "show":
                        self.show(*payload)
                    elif cmd == "bubble":
                        self.show_bubble(*payload)
                    elif cmd == "mark":
                        self.show_mark(*payload)
                    elif cmd == "hide_mark":
                        self.hide_mark()
                    elif cmd == "hide":
                        self.hide()
                        self._painted_offer = None
                        self.on_present(None)
            except Exception:
                log.exception("Overlay-Befehl")
            self.tick()
            if callable(getattr(self, "on_tick", None)):
                self.on_tick()

    def destroy(self) -> None:
        if getattr(self, "mark_hwnd", None):
            user32.DestroyWindow(self.mark_hwnd)
            self.mark_hwnd = None
        if self.hwnd:
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None
