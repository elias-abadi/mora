"""The preview of the shortcut revision: before -> after, Enter replaces, Esc keeps.

It looks and sits like the suggestion card (overlay.py, the capsule): a dark
layered window above the line of text, drawn with Pillow, that never takes the
focus. The revision runs for a few seconds on the CPU, so a small capsule
appears the moment the shortcut is pressed - "Thinking" with a pulsing sparkle
and the seconds - and becomes the revised text when the model is done, the
changes marked in place (new words green, removed ones struck through), with
the key caps that take it: enter replaces, esc keeps the original.

Enter/Esc reach it through the keyboard hook while it is open
(hook.TypingAssistant.modal_keys); any other key closes it and goes on to the
application. A click on the card replaces too: the window does not activate
(WM_MOUSEACTIVATE), and the hook does not count a click inside it as input
(the copied selection stays valid - tool_bridge._replace_copy).
"""
from __future__ import annotations

import ctypes
import difflib
import logging
import math
import re
import time
from typing import Callable, Optional

from PIL import Image, ImageDraw, ImageFilter

from mora.ui import overlay

__all__ = ["RevisionPreview", "diff_runs", "render_revision"]

MAX_TEXT_W = 440          # px at 100 %: the text column of the result card
MAX_LINES = 8
THINKING = "Thinking"
_TOKEN = re.compile(r"\s+|[^\W_]+(?:['’][^\W_]+)*|[^\w\s]|_")
NEW_RGB = overlay.FIX_RGB                 # the island's green
GONE_RGB = (255, 105, 97)                 # a soft red, struck through
CLASS_NAME = "MoraRevision"


def diff_runs(before: str, after: str) -> list[tuple[str, str]]:
    """`after` with `before`'s removed words in it: [(text, "same"|"new"|"gone")].

    Word level, spaces kept as they are in `after`; a replaced word shows the old
    one struck through right before the new one, as an editor would mark it.
    """
    a, b = _TOKEN.findall(before), _TOKEN.findall(after)
    runs: list[tuple[str, str]] = []

    def add(text: str, kind: str) -> None:
        if not text:
            return
        if runs and runs[-1][1] == kind:
            runs[-1] = (runs[-1][0] + text, kind)
        else:
            runs.append((text, kind))

    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag == "equal":
            add("".join(b[j1:j2]), "same")
            continue
        gone = "".join(a[i1:i2]).strip()
        new = "".join(b[j1:j2])
        if gone and gone != new.strip():
            # the space after a struck word belongs to it: without the struck runs
            # the card reads exactly as the revised text
            add(gone + (" " if new.strip() else ""), "gone")
        if new.strip() or not gone:
            add(new, "new" if new.strip() else "same")
        elif new:
            add(new, "same")
    return runs


def wrapped_lines(text: str, measure: Callable[[str], int], width: int) -> int:
    """Lines `text` takes when wrapped at word boundaries to `width` pixels."""
    total = 0
    for para in text.split("\n"):
        line, lines = "", 1
        for word in re.findall(r"\S+\s*", para):
            if line and measure((line + word).rstrip()) > width:
                lines, line = lines + 1, word
            else:
                line += word
        total += lines
    return total


# ---------------------------------------------------------------- pictures

def _layout_runs(runs, font, width: int) -> list[list[tuple[str, str, float]]]:
    """The runs wrapped to `width`: lines of (text, kind, x)."""
    lines: list[list[tuple[str, str, float]]] = [[]]
    x = 0.0
    for text, kind in runs:
        for part in re.findall(r"\n|\S+\s*|\s+", text):
            if part == "\n":
                lines.append([])
                x = 0.0
                continue
            w = font.getlength(part.rstrip())
            if x > 0 and x + w > width:
                lines.append([])
                x = 0.0
                if not part.strip():
                    continue
            lines[-1].append((part, kind, x))
            x += font.getlength(part)
    return lines


def _cap_size(label: str, font) -> tuple[int, int]:
    h = max(13, round(font.size * 1.36))
    return int(font.getlength(label)) + max(10, h // 2 + 4), h


def _cap(draw, x: float, middle: float, label: str, font, colors) -> None:
    """A key cap like the card's "tab"."""
    from mora.ui.notch_render import base_line
    w, h = _cap_size(label, font)
    y = round(middle - h / 2)
    draw.rounded_rectangle((x, y, x + w, y + h), radius=h // 2, fill=colors["cap"] + (255,))
    draw.text((x + w / 2, base_line(y, h, font)), label, font=font, fill=colors["cap_text"] + (255,), anchor="ms")


def _frame(w: int, h: int, radius: int, colors) -> Image.Image:
    """The capsule surface with its shadow (overlay._card_image's recipe)."""
    pad = overlay.SHADOW_PAD
    canvas = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    mask = overlay._rounded_mask((w, h), radius)
    shadow = Image.new("L", canvas.size, 0)
    shadow.paste(mask, (pad, pad + overlay.SHADOW_DROP))
    k = colors["shadow"]
    shadow = shadow.filter(ImageFilter.GaussianBlur(overlay.SHADOW_BLUR)).point(lambda v: int(v * k))
    canvas.paste(Image.new("RGBA", canvas.size, (0, 0, 0, 255)), (0, 0), shadow)
    canvas.paste(Image.new("RGBA", (w, h), colors["surface"] + (255,)), (pad, pad), mask)
    if colors["rim"]:
        rim = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        ImageDraw.Draw(rim).rounded_rectangle((pad, pad, pad + w - 1, pad + h - 1), radius=radius,
                                              outline=(255, 255, 255, colors["rim"]), width=1)
        canvas.alpha_composite(rim)
    return canvas


def _sparkle(size: int, rgb, strength: float) -> Image.Image:
    """A four-pointed star (the AI's sign), drawn as a polygon, 4x supersampled."""
    s = 4
    big = Image.new("L", (size * s, size * s), 0)
    c, r, k = size * s / 2, size * s / 2, size * s * 0.13
    pts = [(c, c - r), (c + k, c - k), (c + r, c), (c + k, c + k),
           (c, c + r), (c - k, c + k), (c - r, c), (c - k, c - k)]
    ImageDraw.Draw(big).polygon(pts, fill=int(255 * strength))
    mask = big.resize((size, size), Image.LANCZOS)
    return Image.merge("RGBA", tuple(Image.new("L", mask.size, v) for v in rgb) + (mask,))


def render_revision(state: str, *, font_px: int, background_dark: Optional[bool] = None,
                    title: str = "", detail: str = "", runs=(), seconds: int = 0,
                    phase: float = 0.0, scale: float = 1.0) -> tuple[Image.Image, int]:
    """The card for `state` ("working", "result" or "message") and the x of its text
    start in the picture (placement flushes it with the selection, as the suggestion
    card flushes its word with the word typed below it).

    working: one capsule line "✦ Thinking… 3 s  esc", the sparkle pulsing with
    `phase` (0..1). result: the revised text with the changes marked, wrapped, and
    the key caps "enter" and "esc" below it. message: one capsule line."""
    from mora.ui.notch_render import base_line
    regular, bold = overlay._bubble_fonts(font_px)
    small = overlay._bubble_fonts(max(9, font_px - 4))[0]
    C = overlay._card_colors(background_dark)
    ascent, descent = bold.getmetrics()
    text_h = ascent + descent
    pad_y = max(3, int(font_px * 0.24))
    line_h = text_h + 2 * pad_y                      # the suggestion card's height
    pad_x = max(9, line_h // 2)
    star = max(9, round(font_px * 0.8))
    gap = max(6, round(font_px * 0.45))
    inset = max(2, pad_x // 3)
    pad = overlay.SHADOW_PAD

    if state in ("working", "message"):
        dots = "." * (int(phase * 4) % 4) if state == "working" else ""
        base = title or THINKING
        label_w = bold.getlength(base + ("..." if state == "working" else ""))   # no jitter with the dots
        note = f"{seconds} s" if state == "working" and seconds else (detail if state == "message" else "")
        note_w = regular.getlength(note) + gap if note else 0
        cap_w = _cap_size("esc", small)[0] if state == "working" else 0
        w = int(pad_x + star + gap + label_w + note_w + (gap + cap_w - inset if cap_w else 0) + pad_x)
        canvas = _frame(w, line_h, line_h // 2, C)
        d = ImageDraw.Draw(canvas)
        middle = pad + line_h / 2
        x = pad + pad_x
        pulse = 0.45 + 0.55 * (0.5 + 0.5 * math.cos(2 * math.pi * phase)) if state == "working" else 1.0
        canvas.alpha_composite(_sparkle(star, NEW_RGB, pulse), (int(x), int(round(middle - star / 2))))
        x += star + gap
        text_x = x
        line_ = base_line(pad, line_h, bold)
        d.text((x, line_), base + dots, font=bold, fill=C["add"] + (255,), anchor="ls")
        if note:
            d.text((x + label_w + gap, line_), note, font=regular, fill=C["alt"] + (255,), anchor="ls")
        if cap_w:
            _cap(d, pad + w - pad_x + inset - cap_w, middle, "esc", small, C)
        return canvas, int(round(text_x))

    # result: the revised text, the changes marked
    lines = _layout_runs(list(runs), regular, round(MAX_TEXT_W * scale))[:MAX_LINES]
    used = max((x + regular.getlength(t.rstrip()) for line in lines for t, _k, x in line), default=0)
    leading = max(2, round(font_px * 0.3))
    caps = ("enter", "esc")
    cap_ws = [_cap_size(c, small)[0] for c in caps]
    caps_w = sum(cap_ws) + gap * (len(caps) - 1)
    hint = "replace"
    hint_w = small.getlength(hint)
    body_w = max(int(used), int(star + gap + hint_w + 2 * gap + caps_w - inset))
    pad_top = max(6, round(font_px * 0.5))
    rows_h = len(lines) * (text_h + leading) - leading
    h = pad_top + rows_h + max(2, round(font_px * 0.2)) + line_h
    w = int(pad_x + body_w + pad_x)
    radius = min(line_h // 2, max(10, round(font_px * 0.9)))
    canvas = _frame(w, h, radius, C)
    d = ImageDraw.Draw(canvas)
    x0, y = pad + pad_x, pad + pad_top
    for line in lines:
        base = y + ascent
        for text, kind, x in line:
            if kind == "gone":
                shown = text.rstrip()
                d.text((x0 + x, base), shown, font=regular, fill=GONE_RGB + (210,), anchor="ls")
                sy = base - ascent * 0.32
                d.line((x0 + x, sy, x0 + x + regular.getlength(shown), sy), fill=GONE_RGB + (210,),
                       width=max(1, font_px // 12))
            else:
                d.text((x0 + x, base), text, font=regular,
                       fill=(NEW_RGB if kind == "new" else C["add"]) + (255,), anchor="ls")
        y += text_h + leading
    # footer: the sparkle and "replace" left, the key caps right
    middle = pad + h - line_h / 2
    canvas.alpha_composite(_sparkle(star, NEW_RGB, 1.0), (int(x0), int(round(middle - star / 2))))
    d.text((x0 + star + gap, base_line(int(middle - line_h / 2), line_h, small)), hint, font=small,
           fill=C["alt"] + (255,), anchor="ls")
    cx = pad + w - pad_x + inset - caps_w
    for label, cw in zip(caps, cap_ws):
        _cap(d, cx, middle, label, small, C)
        cx += cw + gap
    return canvas, int(x0)


# ---------------------------------------------------------------- window

WM_MOUSEACTIVATE = 0x0021
WM_LBUTTONUP = 0x0202
MA_NOACTIVATE = 3
IDC_HAND = 32649


class RevisionPreview:
    """The card's states for control_center, on a layered window that the Tk thread
    owns (its message loop runs the window procedure)."""

    TICK_MS = 40            # animation frame while working
    PULSE_MS = 1400         # one breath of the sparkle

    def __init__(self, root, tk_module=None) -> None:
        self.root = root
        self.hwnd = None
        self.visible = False
        self.state = "hidden"            # hidden | working | result | message
        self.on_visible: Optional[Callable[[bool], None]] = None
        self.rect: Optional[tuple[int, int, int, int]] = None     # on screen, read by the hook
        self.anchor, self.below = (0, 0), 20
        self._accept: Optional[Callable[[], None]] = None
        self._cancel: Optional[Callable[[], None]] = None
        self._started = 0.0
        self._ticking = False
        self._surfaces: dict = {}
        self._proc = None
        self._msg = ("", "")
        self._runs: list = []

    # -- the window ----------------------------------------------------------------

    def _window(self):
        if self.hwnd:
            return self.hwnd
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        user32.LoadCursorW.restype = ctypes.c_void_p
        user32.LoadCursorW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self._proc = overlay.WNDPROC(self._wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        wc = overlay.WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(overlay.WNDCLASSEXW)
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = CLASS_NAME
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(IDC_HAND))     # it is clickable
        user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(
            overlay.WS_EX_LAYERED | overlay.WS_EX_TOOLWINDOW | overlay.WS_EX_NOACTIVATE | overlay.WS_EX_TOPMOST,
            CLASS_NAME, "mora revision", overlay.WS_POPUP, 0, 0, 1, 1, None, None, hinst, None)
        return self.hwnd

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE            # a click never takes the focus from the editor
        if msg == WM_LBUTTONUP:
            try:
                self.root.after_idle(self._clicked)
            except Exception:
                pass
            return 0
        return ctypes.windll.user32.DefWindowProcW(ctypes.c_void_p(hwnd), msg, wparam, lparam)

    def _clicked(self) -> None:
        if self.state == "result":
            self.accept()
        elif self.state == "message":
            self.hide()

    def picture(self) -> tuple[Image.Image, int, int]:
        """The current card and where it goes: (image, left, top)."""
        x, y = self.anchor
        area, scale = overlay.monitor_area(x, y)
        line = max(12, int(self.below))
        font_px = overlay.card_font_px(line, scale)
        elapsed = time.monotonic() - self._started
        if self.state == "result":
            img, text_x = render_revision("result", font_px=font_px, runs=self._runs, scale=scale)
        elif self.state == "message":
            img, text_x = render_revision("message", font_px=font_px, title=self._msg[0], detail=self._msg[1])
        else:
            img, text_x = render_revision("working", font_px=font_px, seconds=int(elapsed),
                                          phase=(elapsed * 1000 % self.PULSE_MS) / self.PULSE_MS)
        left, top, _below = overlay.place_card(x, y, line, img.size, text_x, area)
        return img, left, top

    def _paint(self) -> None:
        img, left, top = self.picture()
        hwnd = self._window()
        if not hwnd:
            return
        overlay.blit(hwnd, img, left, top, 255, self._surfaces)
        pad = overlay.SHADOW_PAD
        self.rect = (left + pad, top + pad, left + img.size[0] - pad, top + img.size[1] - pad)
        if not self.visible:
            self.visible = True
            if self.on_visible:
                self.on_visible(True)

    def _tick(self) -> None:
        if self.state != "working":
            self._ticking = False
            return
        try:
            self._paint()
        except Exception:
            logging.debug("revision card frame failed", exc_info=True)
        self.root.after(self.TICK_MS, self._tick)

    # -- the three states --------------------------------------------------------

    def working(self, original: str, anchor: tuple[int, int], below: int, on_cancel: Callable[[], None]) -> None:
        """Shown the moment the shortcut is pressed; `original` may still be empty."""
        self.anchor, self.below = anchor, below
        self._accept, self._cancel = None, on_cancel
        self.state = "working"
        self._started = time.monotonic()
        self._paint()
        if not self._ticking:
            self._ticking = True
            self.root.after(self.TICK_MS, self._tick)

    def reading(self, original: str) -> None:
        """The selection arrived while the card already works: the capsule stays as it is."""

    def result(self, original: str, revised: str, on_accept: Callable[[], None],
               on_cancel: Callable[[], None], changed: str = "") -> None:
        if self.state == "hidden":
            return
        self._accept, self._cancel = on_accept, on_cancel
        self.state = "result"
        self._runs = diff_runs(original, revised)
        self._paint()

    def message(self, title: str, detail: str = "") -> None:
        """Nothing to replace (no change needed, refused, failed): shown briefly."""
        self._accept, self._cancel = None, None
        self.state = "message"
        self._msg = (title, detail)
        self._paint()
        self.root.after(2600, lambda: self.state == "message" and self.hide())

    # -- keys and clicks -----------------------------------------------------------

    def key(self, what: str) -> None:
        """From the hook (through the UI thread): "accept", "cancel" or "other"."""
        if what == "accept" and self.state == "result":
            self.accept()
        elif what == "accept" and self.state == "message":
            self.hide()
        elif what in ("cancel", "other"):
            self.cancel()

    def accept(self) -> None:
        action = self._accept
        self.hide()
        if action:
            action()

    def cancel(self) -> None:
        action = self._cancel
        self.hide()
        if action:
            action()

    def hide(self) -> None:
        self._accept = self._cancel = None
        self.state = "hidden"
        self.rect = None
        if self.hwnd:
            ctypes.windll.user32.ShowWindow(ctypes.c_void_p(self.hwnd), overlay.SW_HIDE)
            self._surfaces.pop(self.hwnd, None)
        if self.visible:
            self.visible = False
            if self.on_visible:
                self.on_visible(False)
