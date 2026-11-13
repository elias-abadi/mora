"""The floating windows: the suggestion card and the correction mark.

Layered windows with per-pixel alpha (WS_EX_LAYERED + UpdateLayeredWindow),
without Tk and without a colour key. Pillow renders each picture once
(greyscale-antialiased, no ClearType colour fringes); DWM composes it over the
real background, so images, gradients and line highlights do not matter.

Every motion after the first picture is the cheap kind: a fade only changes
the window's constant alpha (UpdateLayeredWindow without a new surface, no
new DIB, no new picture), and an unchanged picture is never sent twice. A new
picture costs about a millisecond - fine on any PC, but not 66 times a second.

The windows never take the focus (WS_EX_NOACTIVATE), let mouse clicks through
(WS_EX_TRANSPARENT) and do not appear in the taskbar.

The card (decided 2026-10-19 in the feel lab, variant A "capsule"):

* one place per word, above the line, text start flush with the word start;
  below the line only when there is no room above on that monitor; never
  outside the monitor's work area;
* the word exactly as Tab inserts it, casing included; already typed letters
  quiet, what Tab adds bright, a phrase's later words in between (no check mark
  on a typo repair any more - user, 24 October: no checks);
* the "tab" key cap on the right says how to take it; ignoring it is just
  typing on - nothing to dismiss;
* a new suggestion for the same word replaces the card in place; if its width
  changes, the right edge glides there in 90 ms instead of jumping;
* fade in (90 ms) only after a real pause (CALM_MS), otherwise there at once;
  gone at once; Tab gives one short dip into the text.
"""
from __future__ import annotations

import ctypes
import logging
import queue
import time
from ctypes import wintypes
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from mora.feel import FEEL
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
WM_APP = 0x8000
QS_ALLINPUT = 0x04FF
MONITOR_DEFAULTTONEAREST = 2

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


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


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
    (user32.PostThreadMessageW, wintypes.BOOL, [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]),
    (user32.MonitorFromPoint, ctypes.c_void_p, [wintypes.POINT, wintypes.DWORD]),
    (user32.GetMonitorInfoW, wintypes.BOOL, [ctypes.c_void_p, ctypes.POINTER(MONITORINFO)]),
    (gdi32.CreateCompatibleDC, ctypes.c_void_p, [ctypes.c_void_p]),
    (gdi32.CreateDIBSection, ctypes.c_void_p, [ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
                                               ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, wintypes.DWORD]),
    (gdi32.SelectObject, ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_void_p]),
    (gdi32.DeleteObject, wintypes.BOOL, [ctypes.c_void_p]),
    (gdi32.DeleteDC, wintypes.BOOL, [ctypes.c_void_p]),
    (kernel32.GetModuleHandleW, ctypes.c_void_p, [wintypes.LPCWSTR]),
    (kernel32.GetCurrentThreadId, wintypes.DWORD, []),
):
    fn.restype = res
    fn.argtypes = args


# ---------------------------------------------------------------------------
# Screen geometry: which monitor, its work area, its scale
# ---------------------------------------------------------------------------

def monitor_area(x: int, y: int) -> tuple[tuple[int, int, int, int], float]:
    """((left, top, right, bottom) of the work area, scale) of the monitor at (x, y).

    The process is per-monitor DPI aware (caret_win.enable_dpi_awareness), so all
    coordinates are physical pixels and the scale is that monitor's own (1.0 at
    96 dpi). The work area leaves out the taskbar. Falls back to the primary
    screen at scale 1.0 if Windows does not answer.
    """
    try:
        mon = user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), MONITOR_DEFAULTTONEAREST)
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if mon and user32.GetMonitorInfoW(mon, ctypes.byref(info)):
            r = info.rcWork
            scale = 1.0
            try:
                dx, dy = ctypes.c_uint(), ctypes.c_uint()
                if ctypes.windll.shcore.GetDpiForMonitor(ctypes.c_void_p(mon), 0, ctypes.byref(dx),
                                                         ctypes.byref(dy)) == 0 and dx.value:
                    scale = dx.value / 96.0
            except Exception:
                pass
            return (r.left, r.top, r.right, r.bottom), scale
    except Exception:
        pass
    return (0, 0, user32.GetSystemMetrics(0) or 1920, user32.GetSystemMetrics(1) or 1080), 1.0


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


@lru_cache(maxsize=1)
def _ghost_at_rest(text: str, family: str, font_px: int, background_dark: Optional[bool],
                   underline_px: int) -> Image.Image:
    """The ghost text at its resting alpha; fades go through the window's alpha."""
    return render_ghost(text, family, font_px, background_dark, GHOST_ALPHA, underline_px)


@lru_cache(maxsize=128)
def _rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    """Soft mask of a rounded rectangle (4x supersampled, then reduced)."""
    w, h = size
    big = Image.new("L", (w * 4, h * 4), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, w * 4 - 1, h * 4 - 1), radius=radius * 4, fill=255)
    return big.resize((w, h), Image.LANCZOS)


@lru_cache(maxsize=32)
def _bubble_fonts(font_px: int):
    """Segoe UI Variable (Text / Semibold Text) like the island and the UI. Loading a
    variable font costs more than drawing the card, hence the cache."""
    from mora.ui import notch_render
    return notch_render._font(font_px, False), notch_render._font(font_px, True)


def _neutral(hex_color: str) -> tuple[int, int, int]:
    """Neutral grey (the system greys are slightly bluish)."""
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    v = round(0.2126 * r + 0.7152 * g + 0.0722 * b)
    return (v, v, v)


def _grey(v: float) -> tuple[int, int, int]:
    v = max(0, min(255, round(v)))
    return (v, v, v)


# Card surfaces. Always the dark capsule (like the island and the iOS edit menu),
# in two shades: on a light page the deep one with a soft shadow; on a dark page
# a raised grey with a fine light rim - the deep one disappeared into dark editors
# (#1C1C1E capsule on a #1E1E1E VS Code background). Unknown background: the deep
# one with a faint rim, which reads on both.
SHADOW_PAD = 6              # transparent margin for the shadow around the capsule
SHADOW_BLUR = 3.5
SHADOW_DROP = 2


@dataclass(frozen=True)
class CardStyle:
    """How much the suggestion card says. The revision card keeps the capsule."""
    name: str = "capsule"
    text_ratio: float = 0.72    # card text height / line height of the text below
    min_px: int = 12            # at 100 % scaling
    max_px: int = 18
    pad_y: float = 0.24         # vertical padding / font size
    pad_x: float = 0.50         # horizontal padding / card height (0.5 = the radius)
    cap: str = "key"            # how Tab is named: "key" (pill with "tab"), "arrow", "none"
    alts: bool = True           # other candidates behind the word
    shadow: float = 1.0         # strength of the shadow
    tone: str = "dark"          # "dark": always the dark capsule; "page": follows the page


CARD_STYLES = {
    # 19 October, feel lab variant A.
    "capsule": CardStyle(),
    # Quieter (user, 12 November: too many elements, smaller, more discreet): smaller
    # text, tighter, a small arrow instead of the key cap, one word only.
    "slim": CardStyle("slim", text_ratio=0.64, min_px=11, max_px=15, pad_y=0.17, pad_x=0.42,
                      cap="arrow", alts=False, shadow=0.7),
    # Only the word.
    "minimal": CardStyle("minimal", text_ratio=0.64, min_px=11, max_px=15, pad_y=0.17, pad_x=0.42,
                         cap="none", alts=False, shadow=0.7),
    # Only the word, in the tone of the page it stands on (light on light, dark on dark).
    "paper": CardStyle("paper", text_ratio=0.64, min_px=11, max_px=15, pad_y=0.17, pad_x=0.42,
                       cap="none", alts=False, shadow=0.5, tone="page"),
}
CAPSULE = CARD_STYLES["capsule"]
_style = CAPSULE
# Any thread may name the wanted style here (main.Presenter, from the setting, whose
# default is "paper"); the overlay thread applies it before it draws the next card.
# Without the app (tests, tools) the capsule stays.
requested_style = "capsule"


def card_style() -> CardStyle:
    return _style


def set_card_style(name) -> CardStyle:
    """Choose the suggestion card's style (setting "card_style"). Unknown names keep
    the capsule. Clears the picture caches: they do not carry the style in their keys."""
    global _style
    style = name if isinstance(name, CardStyle) else CARD_STYLES.get(str(name or ""), CAPSULE)
    if style != _style:
        _style = style
        _layout.cache_clear()
        _card_image.cache_clear()
    return _style


def _card_colors(background_dark: Optional[bool], style: Optional[CardStyle] = None) -> dict:
    style = style or CAPSULE
    island = appearance_palette("dark")
    deep = _neutral(island.CARD)[0]
    text, muted = _neutral(island.TEXT)[0], _neutral(island.MUTED)[0]
    if style.tone == "page" and background_dark is False:
        # A light card on a light page: a sheet with a hairline, dark text.
        return {
            "surface": _grey(250), "rim": 30, "rim_rgb": (0, 0, 0), "shadow": 0.16 * style.shadow,
            "add": _grey(24), "typed": _grey(150), "later": _grey(96), "alt": _grey(130),
            "divider": _grey(214), "cap": _grey(232), "cap_text": _grey(120),
        }
    if background_dark is True:
        surface, rim, shadow = max(deep, 44), 34, 0.50
    elif background_dark is False:
        surface, rim, shadow = max(deep, 26), 0, 0.30
    else:
        surface, rim, shadow = max(deep, 30), 22, 0.36
    return {
        "surface": _grey(surface), "rim": rim, "rim_rgb": (255, 255, 255), "shadow": shadow * style.shadow,
        "add": _grey(text),                                   # what Tab adds now
        "typed": _grey(muted - 22),                           # already typed letters
        "later": _grey((text + muted) / 2),                   # a phrase's later words
        "alt": _grey(muted - 8),
        "divider": _grey(surface + 34),
        "cap": _grey(surface + 26), "cap_text": _grey(muted - 8),
    }


FIX_RGB = (48, 209, 88)         # the island's green (appearance.DARK)


class _Layout:
    """Geometry of one card, computed once per content (cached)."""
    __slots__ = ("font", "small", "badge_font", "pieces", "alts", "text_h", "height", "pad_x",
                 "radius", "lead", "content_w", "badge_w", "badge_h", "badge_gap", "natural",
                 "alt_gap", "alt_ws", "word_w")


@lru_cache(maxsize=512)
def _layout(word: str, keep: int, take: int, fix: bool, next_word: bool,
            alts: tuple, font_px: int) -> _Layout:
    L = _Layout()
    regular, bold = _bubble_fonts(font_px)
    L.font, L.small = bold, regular
    probe = ImageDraw.Draw(Image.new("L", (1, 1)))
    keep = max(0, min(keep, len(word)))
    take = len(word) if take <= 0 else max(keep, min(take, len(word)))
    # One weight for the whole word: with a lighter weight for the typed letters the
    # card got a pixel narrower on every key and its right edge shimmered. Pieces
    # are measured as running prefixes so kerning inside the word stays intact.
    cuts = [0, keep, take, len(word)]
    pieces = []
    for kind, a, b in (("typed", cuts[0], cuts[1]), ("add", cuts[1], cuts[2]), ("later", cuts[2], cuts[3])):
        if b > a:
            pieces.append((kind, word[a:b], probe.textlength(word[:a], font=bold) if a else 0.0))
    L.pieces = tuple(pieces)
    L.word_w = probe.textlength(word, font=bold)
    ascent, descent = bold.getmetrics()
    L.text_h = ascent + descent
    S = _style
    pad_y = max(3, int(font_px * S.pad_y)) if S is CAPSULE else max(1, round(font_px * S.pad_y))
    L.height = L.text_h + 2 * pad_y
    L.radius = L.height // 2
    # capsule: padding equal to the radius
    L.pad_x = max(9, L.height // 2) if S is CAPSULE else max(6, round(L.height * S.pad_x))
    lead = 0
    if next_word:
        lead += max(2, round(font_px * .16)) + max(5, round(font_px * .35))
    L.lead = lead
    L.alts = tuple(alts[:3]) if S.alts else ()
    L.alt_gap = max(10, round(font_px * 0.7))
    L.alt_ws = tuple(probe.textlength(a, font=regular) for a in L.alts)
    alt_w = (L.alt_gap + sum(L.alt_ws) + L.alt_gap * (len(L.alts) - 1)) if L.alts else 0
    L.content_w = lead + L.word_w + alt_w
    L.badge_font = _bubble_fonts(max(9, font_px - 4))[0]
    L.badge_h = max(13, round(font_px * 0.95))
    L.badge_w = int(probe.textlength("tab", font=L.badge_font)) + max(10, L.badge_h // 2 + 4)
    L.badge_gap = max(8, font_px // 2)
    # The cap sits a little into the right padding, the same distance from the edge
    # as from top and bottom - like the island's key cap.
    inset = max(2, L.pad_x // 3)
    if S.cap == "none":
        L.badge_w = L.badge_gap = 0
        L.natural = int(round(L.content_w)) + 2 * L.pad_x
    elif S.cap == "arrow":
        L.badge_w = max(7, round(font_px * 0.62))
        L.badge_gap = max(5, round(font_px * 0.42))
        L.natural = int(round(L.content_w)) + 2 * L.pad_x + L.badge_gap + L.badge_w
    else:
        L.natural = int(round(L.content_w)) + 2 * L.pad_x + L.badge_gap + L.badge_w - inset
    return L


@lru_cache(maxsize=16)
def _tab_arrow(size: int, rgb: tuple) -> Image.Image:
    """The Tab key's sign, an arrow running into a bar, `size` px square (4x supersampled)."""
    n = size * 4
    big = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(big)
    t = max(4, round(n * 0.11))                      # stroke
    mid, right = n / 2, n - t / 2
    tip = right - t * 1.6                            # the arrow stops short of the bar
    head = n * 0.24
    d.line((t / 2, mid, tip, mid), fill=255, width=t)
    d.line((tip - head, mid - head, tip, mid), fill=255, width=t)
    d.line((tip - head, mid + head, tip, mid), fill=255, width=t)
    d.line((right, mid - n * 0.30, right, mid + n * 0.30), fill=255, width=t)
    out = Image.new("RGBA", (size, size), tuple(rgb) + (0,))
    out.putalpha(big.resize((size, size), Image.LANCZOS))
    return out


@lru_cache(maxsize=64)
def _card_image(word: str, keep: int, take: int, fix: bool, next_word: bool, alts: tuple,
                font_px: int, background_dark: Optional[bool],
                width: int = 0) -> tuple[Image.Image, int]:
    """The card as one picture. Returns (image, x of the word start in it).

    `width` > 0 draws the capsule at that width instead of its natural one (the
    glide between two widths): the key cap rides on the right edge and text that
    does not fit yet fades out under it. Callers must not modify the image.
    """
    from mora.ui.notch_render import base_line
    L = _layout(word, keep, take, fix, next_word, alts, font_px)
    S = _style
    C = _card_colors(background_dark, S)
    w = L.natural if width <= 0 else max(L.height, int(width))
    h = L.height
    pad = SHADOW_PAD
    canvas = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    mask = _rounded_mask((w, h), L.radius)
    # shadow: soft, slightly offset downwards
    shadow = Image.new("L", canvas.size, 0)
    shadow.paste(mask, (pad, pad + SHADOW_DROP))
    k = C["shadow"]
    shadow = shadow.filter(ImageFilter.GaussianBlur(SHADOW_BLUR)).point(lambda v: int(v * k))
    canvas.paste(Image.new("RGBA", canvas.size, (0, 0, 0, 255)), (0, 0), shadow)
    canvas.paste(Image.new("RGBA", (w, h), C["surface"] + (255,)), (pad, pad), mask)
    if C["rim"]:
        rim = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        ImageDraw.Draw(rim).rounded_rectangle((pad, pad, pad + w - 1, pad + h - 1), radius=L.radius,
                                              outline=C["rim_rgb"] + (C["rim"],), width=1)
        canvas.alpha_composite(rim)
    # One baseline for word and key cap, centred on the capital letters
    # (notch_render.base_line). Otherwise the descender pushes the word one pixel
    # below the centre, and "tab" centred on its own sits on a different line.
    line_ = base_line(pad, h, L.font)
    middle = pad + h / 2
    text = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(text)
    x = pad + L.pad_x
    if next_word:
        marker_w = max(2, round(font_px * .16))
        marker_h = max(8, round(L.text_h * .62))
        marker_y = round(middle - marker_h / 2)
        d.rounded_rectangle((x, marker_y, x + marker_w - 1, marker_y + marker_h),
                            radius=max(1, marker_w // 2), fill=C["typed"] + (255,))
        x += marker_w + max(5, round(font_px * .35))
    word_x = x
    for kind, piece, offset in L.pieces:
        d.text((word_x + offset, line_), piece, font=L.font, fill=C[kind] + (255,), anchor="ls")
    if L.alts:
        ax = word_x + L.word_w + L.alt_gap / 2
        dh = max(6, round(L.text_h * 0.55))
        d.line((round(ax), round(middle - dh / 2), round(ax), round(middle + dh / 2)), fill=C["divider"] + (255,))
        ax += L.alt_gap / 2
        for alt, aw in zip(L.alts, L.alt_ws):
            d.text((ax, line_), alt, font=L.small, fill=C["alt"] + (255,), anchor="ls")
            ax += aw + L.alt_gap
    inset = max(2, L.pad_x // 3) if S.cap == "key" else 0
    badge_x = pad + w - L.pad_x + inset - L.badge_w
    if w < L.natural:
        # gliding: text that does not fit yet fades out before the key cap
        edge = badge_x - L.badge_gap // 2
        ramp = 8
        clip = Image.new("L", canvas.size, 0)
        cd = ImageDraw.Draw(clip)
        cd.rectangle((0, 0, max(0, edge - ramp), canvas.height), fill=255)
        for i in range(ramp):
            cd.line((edge - ramp + i, 0, edge - ramp + i, canvas.height), fill=255 - (i + 1) * 255 // ramp)
        text.putalpha(ImageChops.multiply(text.getchannel("A"), clip))
    canvas.alpha_composite(text)
    d = ImageDraw.Draw(canvas)
    if S.cap == "key":
        badge_y = round(middle - L.badge_h / 2)
        d.rounded_rectangle((badge_x, badge_y, badge_x + L.badge_w, badge_y + L.badge_h),
                            radius=L.badge_h // 2, fill=C["cap"] + (255,))
        d.text((badge_x + L.badge_w / 2, base_line(badge_y, L.badge_h, L.badge_font)), "tab",
               font=L.badge_font, fill=C["cap_text"] + (255,), anchor="ms")
    elif S.cap == "arrow":
        canvas.alpha_composite(_tab_arrow(L.badge_w, C["cap_text"]),
                               (int(badge_x), int(round(middle - L.badge_w / 2))))
    return canvas, int(round(word_x))


_render_bubble_base = _card_image       # the cached picture under its earlier name


def card_width(word: str, keep: int, take: int, fix: bool, next_word: bool, alts: tuple,
               font_px: int) -> int:
    """Natural width of the capsule (without the shadow margin)."""
    return _layout(word, keep, take, fix, next_word, tuple(alts), font_px).natural


def render_card(word: str, keep: int, font_px: int, background_dark: Optional[bool], *,
                take: int = 0, fix: bool = False, next_word: bool = False, alts: tuple = (),
                width: int = 0, fade: float = 1.0) -> tuple[Image.Image, int]:
    """A copy of the card (callers may paint on it) and the x of the word start."""
    img, word_x = _card_image(word, keep, take, bool(fix), bool(next_word), tuple(alts),
                              int(font_px), background_dark, int(width))
    if fade >= 1.0:
        return img.copy(), word_x
    fade = min(1.0, max(0.0, float(fade)))
    r, g, b, a = img.split()
    return Image.merge("RGBA", (r, g, b, a.point(lambda value: int(value * fade)))), word_x


def render_bubble(word: str, typed_len: int, font_px: int, background_dark: Optional[bool],
                  fade: float = 1.0, next_word: bool = False) -> tuple[Image.Image, int]:
    """The plain card: typed letters quiet, the rest bright (compatibility)."""
    return render_card(word, typed_len, font_px, background_dark, next_word=next_word, fade=fade)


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
    return Image.merge("RGBA", (ImageChops.multiply(b, a), ImageChops.multiply(g, a),
                                 ImageChops.multiply(r, a), a)).tobytes()


# ---------------------------------------------------------------------------
# Placement (pure, testable)
# ---------------------------------------------------------------------------

def card_font_px(line_height: int, scale: float = 1.0, style: Optional[CardStyle] = None) -> int:
    """Card text size from the line: a little smaller than the text it belongs to,
    within 12-18 px at 100 % (scaled with the monitor). The old 22 px ceiling made
    the card shout next to large document text."""
    style = style or CAPSULE
    lo, hi = round(style.min_px * scale), round(style.max_px * scale)
    return max(lo, min(hi, int(round(line_height * style.text_ratio))))


def place_card(x_word: int, y: int, line_height: int, size: tuple[int, int], word_x: int,
               area: tuple[int, int, int, int]) -> tuple[int, int, bool]:
    """Window position (left, top) for a card picture of `size` whose word starts at
    `word_x` in the picture, and whether it went below the line.

    Above the line, the word flush with the word typed below it. The window's
    bottom stays at least 3 px above the line: caret_win.sample_background reads
    the page colour there. Below the line only when the capsule would leave the
    work area at the top. Sideways it is pushed back into the work area.
    """
    w, h = size
    left_a, top_a, right_a, bottom_a = area
    gap = max(3, line_height // 5)
    top = y - h - gap
    under = y + line_height + gap - SHADOW_PAD // 2
    # Below only if it fits there: never pushed back up over the line it belongs to.
    below = top + SHADOW_PAD < top_a and under + h - SHADOW_PAD <= bottom_a
    if below:
        top = under
    left = x_word - word_x
    left = max(left_a - SHADOW_PAD, min(left, right_a - w + SHADOW_PAD))
    return int(left), int(top), below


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
GLIDE_MS = 90           # a new width for the same card: the right edge glides there
KEEP_MAX_S = 0.5        # an outdated card stands at most this long (the presenter decides sooner)


def _ease_out(p: float) -> float:
    p = max(0.0, min(1.0, p))
    return 1 - (1 - p) ** 3


def blit(hwnd, img: Image.Image, x: int, y: int, alpha: float, surfaces: dict) -> None:
    """Put a premultiplied RGBA image on a layered window at (x, y).

    The same picture at the same place again: nothing is sent, or - if only the
    alpha changed (fades) - only the new constant alpha, without a new surface."""
    alpha = max(0, min(255, int(alpha)))
    last = surfaces.get(hwnd)
    if last is not None and last[0] is img and last[1] == x and last[2] == y:
        if last[3] == alpha:
            return
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, alpha, AC_SRC_ALPHA)
        if user32.UpdateLayeredWindow(hwnd, None, None, None, None, None, 0,
                                      ctypes.byref(blend), ULW_ALPHA):
            surfaces[hwnd] = (img, x, y, alpha)
            return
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
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, alpha, AC_SRC_ALPHA)
        dst = wintypes.POINT(int(x), int(y))
        size = wintypes.SIZE(w, h)
        src = wintypes.POINT(0, 0)
        if user32.UpdateLayeredWindow(hwnd, None, ctypes.byref(dst), ctypes.byref(size), mem,
                                      ctypes.byref(src), 0, ctypes.byref(blend), ULW_ALPHA):
            surfaces[hwnd] = (img, x, y, alpha)
            if last is None:
                # once per appearance, after the picture is in: shown, and above other
                # topmost windows that came since
                user32.SetWindowPos(hwnd, ctypes.c_void_p(HWND_TOPMOST), 0, 0, 0, 0,
                                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        else:
            log.debug("UpdateLayeredWindow: %d", ctypes.get_last_error())
        gdi32.SelectObject(mem, old)
    finally:
        if hbm:
            gdi32.DeleteObject(hbm)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(None, screen)


class GhostOverlay:
    def __init__(self) -> None:
        self.offer_guard = lambda s: True
        self.keep_guard = lambda s: False
        self.on_present = lambda s: None
        self._painted_offer = None
        self._kept_since = None          # when the card on screen stopped being current
        self._proc = WNDPROC(self._wndproc)
        self._hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._proc
        wc.hInstance = self._hinst
        wc.lpszClassName = CLASS_NAME
        user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = self._new_window("mora")
        if not self.hwnd:
            raise OSError(f"CreateWindowEx: {ctypes.get_last_error()}")
        # The correction mark: a fine line under a corrected word that fades out. Made
        # on first use - the underline layer creates one overlay per underline.
        self.mark_hwnd = None
        self._mark: Optional[tuple] = None          # (image, x, y, start)
        self._visible = False
        self._shown_at = 0.0
        self._last_args: Optional[tuple] = None
        self._fading = False
        self._motion: Optional[tuple[str, float]] = None     # ("in"|"accept", start)
        self._dy = 0
        self._hidden_at = 0.0
        self._glide: Optional[tuple[int, float]] = None      # (width it starts from, start)
        self._card_w = 0                                     # capsule width on screen
        self._surfaces: dict = {}                            # hwnd -> (image, x, y, alpha)

    def _new_window(self, title: str):
        return user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST,
            CLASS_NAME, title, WS_POPUP, 0, 0, 1, 1, None, None, self._hinst, None)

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

    def _bubble_picture(self, args: tuple):
        """(image, window x, window y, capsule width) of a card."""
        _, word, keep, x, y, line_height, background_dark, next_word, *more = args
        fix, take, alts = (list(more) + [False, 0, ()])[:3]
        theme = self.get_theme() if callable(getattr(self, "get_theme", None)) else None
        if theme in ("light", "dark"):
            background_dark = theme == "dark"
        area, scale = monitor_area(x, y)
        font_px = card_font_px(line_height, scale, _style)
        natural = card_width(word, keep, take, fix, next_word, tuple(alts), font_px)
        width = natural
        if self._glide is not None:
            start_w, start = self._glide
            p = (time.perf_counter() - start) * 1000.0 / GLIDE_MS
            if p >= 1.0 or start_w == natural:
                self._glide = None
            else:
                width = int(round(start_w + (natural - start_w) * _ease_out(p)))
        img, word_x = _card_image(word, keep, take, bool(fix), bool(next_word), tuple(alts),
                                  font_px, background_dark, 0 if width == natural else width)
        left, top, below = place_card(x, y, line_height, img.size, word_x, area)
        # Tab: the card settles into the text - down from above, up from below
        top += -self._dy if below else self._dy
        return img, left, top, width

    def _paint(self, args: tuple, fade: float) -> None:
        if args[0] == "bubble":
            img, x, top, self._card_w = self._bubble_picture(args)
        elif args[0] == "underline":
            _, x, top, w, background_dark = args
            img = _dotted_line(int(w), background_dark)
        else:
            text, x, y, line_height, font_px, family, background_dark, underline_px = args
            img = _ghost_at_rest(text, family, font_px, background_dark, underline_px)
            top = y + (line_height - img.size[1]) // 2
            x -= underline_px
        # The picture goes in first, then the window is shown (inside _blit): shown first,
        # a hidden window flashed its previous card at the previous place for a frame.
        self._blit(self.hwnd, img, int(x), int(top), 255 * min(1.0, max(0.0, fade)))
        self._visible = True

    def _blit(self, hwnd, img: Image.Image, x: int, y: int, alpha: float = 255) -> None:
        blit(hwnd, img, x, y, alpha, self._surfaces)

    def _withdraw(self, hwnd) -> None:
        user32.ShowWindow(hwnd, SW_HIDE)
        self._surfaces.pop(hwnd, None)

    def show_bubble(self, word: str, typed_len: int, x: int, y: int, line_height: int,
                    background_dark: Optional[bool], next_word: bool = False, fix: bool = False,
                    take: int = 0, alts: tuple = ()) -> None:
        """Suggestion as a card above the word: x = left edge of the typed word.

        `typed_len` letters of `word` are already typed exactly as shown (quiet);
        `take` > 0 is how much of `word` one Tab inserts (the rest of a phrase comes
        with the next Tab); `fix` marks a typo repair; `alts` are up to three other
        candidates, shown quietly after the word."""
        if not word:
            self.hide()
            return
        set_card_style(requested_style)
        args = ("bubble", word, typed_len, x, y, line_height, background_dark, next_word,
                bool(fix), int(take), tuple(alts or ())[:3])
        if self._motion is not None and self._motion[0] == "accept":
            self._motion = None         # a new card cuts the dip short
            self._dy = 0
        if args == self._last_args and not self._fading and self._visible:
            return          # nothing changed - do not redraw
        now = time.perf_counter()
        calm = not self._visible and (now - self._hidden_at) * 1000.0 >= CALM_MS
        last = self._last_args
        if (self._visible and self._motion is None and last is not None and last[0] == "bubble"
                and last[3:6] == args[3:6] and self._card_w):
            # the same place: the card is updated in place, its edge glides
            self._glide = (self._card_w, now)
        else:
            self._glide = None
        if not self._visible:
            self._shown_at = now
        FEEL.card(not self._visible or last is None or last[0] != "bubble" or last[1] != word)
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
        if width < 4:
            return
        if not self.mark_hwnd:
            self.mark_hwnd = self._new_window("mora mark")
            if not self.mark_hwnd:
                return
        self._mark = (render_mark(width, line_height), int(x), int(y), time.perf_counter())
        img, mx, my, _ = self._mark
        self._blit(self.mark_hwnd, img, mx, my, 255)

    def hide_mark(self) -> None:
        if self._mark is not None and self.mark_hwnd:
            self._withdraw(self.mark_hwnd)
        self._mark = None

    def _tick_mark(self) -> None:
        if self._mark is None:
            return
        img, x, y, start = self._mark
        ms = (time.perf_counter() - start) * 1000.0
        if ms >= MARK_HOLD_MS + MARK_FADE_MS:
            self.hide_mark()
        elif ms > MARK_HOLD_MS:
            # the same picture: only the window's alpha changes per frame
            self._blit(self.mark_hwnd, img, x, y, 255 * (1.0 - _ease_out((ms - MARK_HOLD_MS) / MARK_FADE_MS)))

    def accept(self) -> None:
        """Tab took the suggestion: the card settles down into the text and dissolves."""
        if self._visible and self._last_args is not None and self._last_args[0] == "bubble":
            self._motion = ("accept", time.perf_counter())
            self._glide = None
        FEEL.card_gone(accepted=True)

    def hide(self, now: bool = False) -> None:
        if not now and self._visible and self._motion is not None and self._motion[0] == "accept":
            return              # the dip hides the window when it is done
        self._motion = None
        self._glide = None
        self._dy = 0
        FEEL.card_gone()
        if self._visible:
            self._withdraw(self.hwnd)
            self._visible = False
            self._hidden_at = time.perf_counter()
        self._last_args = None
        self._fading = False
        self._card_w = 0

    @property
    def animating(self) -> bool:
        return (self._mark is not None or self._glide is not None or self._fading
                or (self._motion is not None and self._visible))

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
        if self._glide is not None and self._visible and self._last_args is not None:
            self._paint(self._last_args, 1.0)
            return
        if self._visible and self._fading and self._last_args is not None:
            fade = min(1.0, (time.perf_counter() - self._shown_at) * 1000.0 / FADE_MS)
            self._fading = fade < 1.0
            self._paint(self._last_args, fade)

    # -------------------------------------------------------- Hauptschleife

    def run(self, cmd_queue: "queue.Queue", interval_ms: int = 15) -> None:
        """Message loop of the main thread; processes commands from the queue.

        A command wakes the loop at once (a thread message posted by `put`): waiting
        for the next 15 ms tick put up to 15 ms between the caret measurement and the
        card on every key."""
        _wake_on_put(cmd_queue, kernel32.GetCurrentThreadId())
        msg = wintypes.MSG()
        while True:
            user32.MsgWaitForMultipleObjects(0, None, False, interval_ms, QS_ALLINPUT)
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                if msg.message == WM_QUIT:
                    return
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            if self._painted_offer is not None and not self.offer_guard(self._painted_offer):
                # A key passed since this card was drawn. Withdrawing it here, a few ms
                # before its successor arrived, made the card pop up anew on every key:
                # it may stand (the presenter replaces or hides it) - but Tab no longer
                # takes it, and another window or a pause ends it at once.
                now = time.perf_counter()
                if self._kept_since is None:
                    self._kept_since = now
                    self.on_present(None)
                if not self.keep_guard(self._painted_offer) or now - self._kept_since > KEEP_MAX_S:
                    self.hide()
                    self._painted_offer = None
                    self._kept_since = None
            elif self._painted_offer is not None and self._kept_since is not None:
                # the key confirmed the same suggestion: current again, Tab takes it
                self._kept_since = None
                self.on_present(self._painted_offer)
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
                            self._kept_since = None
                            self.on_present(suggestion)
                        elif self._painted_offer is not None and self.keep_guard(suggestion):
                            pass    # already outdated by the next key: the card stays, its successor follows
                        else:
                            self.hide()
                            self._painted_offer = None
                            self._kept_since = None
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
                        self._kept_since = None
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


@lru_cache(maxsize=64)
def _dotted_line(w: int, background_dark: Optional[bool]) -> Image.Image:
    """Dotted underline of an uncertain word (uncertainty_ui.UnderlineLayer). Cached:
    the layer repaints every tick, and the same picture is then not sent again."""
    w = max(1, w)
    img = Image.new("RGBA", (w, 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for dot in range(0, w, 4):
        draw.line((dot, 0, min(dot + 1, w - 1), 0), fill=ghost_rgb(background_dark) + (110,))
    return img


def _wake_on_put(cmd_queue, thread_id: int) -> None:
    """Make `cmd_queue.put` also post a thread message to the overlay loop."""
    if getattr(cmd_queue, "_mora_wakes", None) == thread_id:
        return
    plain = type(cmd_queue).put

    def put(item, block=True, timeout=None):
        plain(cmd_queue, item, block, timeout)
        user32.PostThreadMessageW(thread_id, WM_APP + 0x31, 0, 0)

    cmd_queue.put = put
    cmd_queue._mora_wakes = thread_id
