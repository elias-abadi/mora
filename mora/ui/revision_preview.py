"""The preview of the shortcut revision: before -> after, Enter replaces, Esc keeps.

It looks like the suggestion card (overlay.py, the capsule): a dark layered
window drawn with Pillow that never takes the focus. The revision runs for a
few seconds on the CPU, so a small capsule appears the moment the shortcut is
pressed, right behind the last character of the selection - "Thinking" with a
pulsing sparkle. When the model is done the capsule grows out of its place
upwards into the revised text, which stands just above the line - the selected
sentence stays readable (below the line when there is no room above): the new text white, the old words dark grey and struck
through where they changed (user, 24 October), and a round button at the
bottom right that replaces - as Enter does; Esc keeps the original.

Enter/Esc reach it through the keyboard hook while it is open
(hook.TypingAssistant.modal_keys); any other key closes it and goes on to the
application. The window lives in a thread of its own (a ctypes window procedure
dispatched from Tk's event loop crashed the interpreter, GIL released) and
never activates on a click (WM_MOUSEACTIVATE). The keyboard
hook's mouse hook sees the click instead: on the round button it replaces, and
no click on the card counts as input (the copied selection stays valid -
tool_bridge._replace_copy).
"""
from __future__ import annotations

import ctypes
import difflib
import logging
import math
import re
import threading
import time
from ctypes import wintypes
from typing import Callable, Optional

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from mora.ui import overlay

__all__ = ["RevisionPreview", "diff_runs", "render_revision"]

MAX_TEXT_W = 440          # px at 100 %: the text column of the result card
MAX_LINES = 8
THINKING = "Thinking"
_TOKEN = re.compile(r"\s+|[^\W_]+(?:['’][^\W_]+)*|[^\w\s]|_")
SPARKLE_RGB = overlay.FIX_RGB             # the island's green, the AI's sign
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


def _return_arrow(size: int, rgb) -> Image.Image:
    """The return key's arrow, centred in a `size` square (4x supersampled)."""
    s = 4
    big = Image.new("L", (size * s, size * s), 0)
    d = ImageDraw.Draw(big)
    u = size * s
    w = max(1, round(u * 0.075))
    right, top, low, left = 0.68 * u, 0.30 * u, 0.60 * u, 0.30 * u
    d.line([(right, top), (right, low), (left, low)], fill=255, width=w, joint="curve")
    head = 0.13 * u
    d.line([(left + head, low - head), (left, low), (left + head, low + head)], fill=255, width=w, joint="curve")
    for x, y in ((right, top), (left + head, low - head), (left + head, low + head)):
        d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=255)
    mask = big.resize((size, size), Image.LANCZOS)
    return Image.merge("RGBA", tuple(Image.new("L", mask.size, v) for v in rgb) + (mask,))


def render_revision(state: str, *, font_px: int, background_dark: Optional[bool] = None,
                    title: str = "", detail: str = "", runs=(), seconds: int = 0,
                    phase: float = 0.0, scale: float = 1.0, style=None):
    """(picture, x of the text start in it, the round button's box in it or None)
    for `state` ("working", "result" or "message").

    working: one capsule line "✦ Thinking…  esc", the sparkle pulsing with
    `phase` (0..1). result: the revised text with the changes marked, wrapped, and
    the round replace button at the bottom right. message: one capsule line."""
    from mora.ui.notch_render import base_line
    if style is not None and style is not overlay.CAPSULE:
        return _render_quiet(state, style, font_px=font_px, background_dark=background_dark,
                             title=title, detail=detail, runs=runs, phase=phase, scale=scale)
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
        # no seconds (user, 24 October): the pulse and the dots say it works
        note = detail if state == "message" else ""
        note_w = regular.getlength(note) + gap if note else 0
        cap_w = _cap_size("esc", small)[0] if state == "working" else 0
        w = int(pad_x + star + gap + label_w + note_w + (gap + cap_w - inset if cap_w else 0) + pad_x)
        canvas = _frame(w, line_h, line_h // 2, C)
        d = ImageDraw.Draw(canvas)
        middle = pad + line_h / 2
        x = pad + pad_x
        pulse = 0.45 + 0.55 * (0.5 + 0.5 * math.cos(2 * math.pi * phase)) if state == "working" else 1.0
        canvas.alpha_composite(_sparkle(star, SPARKLE_RGB, pulse), (int(x), int(round(middle - star / 2))))
        x += star + gap
        text_x = x
        line_ = base_line(pad, line_h, bold)
        d.text((x, line_), base + dots, font=bold, fill=C["add"] + (255,), anchor="ls")
        if note:
            d.text((x + label_w + gap, line_), note, font=regular, fill=C["alt"] + (255,), anchor="ls")
        if cap_w:
            _cap(d, pad + w - pad_x + inset - cap_w, middle, "esc", small, C)
        return canvas, int(round(text_x)), None

    # result: the revised text; where it changed, the old words dark grey and struck
    # through right before the new ones, all new text white
    lines = _layout_runs(list(runs), regular, round(MAX_TEXT_W * scale))[:MAX_LINES]
    used = max((x + regular.getlength(t.rstrip()) for line in lines for t, _k, x in line), default=0)
    leading = max(2, round(font_px * 0.3))
    cap_w, cap_h = _cap_size("enter", small)
    button = max(cap_h + 6, round(line_h * 0.92))           # the round replace button
    body_w = max(int(used), int(cap_w + gap + button))
    pad_top = max(6, round(font_px * 0.5))
    rows_h = len(lines) * (text_h + leading) - leading
    foot = button + max(4, round(font_px * 0.3))
    h = pad_top + rows_h + max(4, round(font_px * 0.35)) + foot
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
                d.text((x0 + x, base), shown, font=regular, fill=C["typed"] + (255,), anchor="ls")
                sy = round(base - ascent * 0.32)
                d.line((x0 + x, sy, x0 + x + regular.getlength(shown), sy), fill=C["typed"] + (255,),
                       width=max(1, font_px // 12))
            else:
                d.text((x0 + x, base), text, font=regular, fill=C["add"] + (255,), anchor="ls")
        y += text_h + leading
    # the round button at the bottom right, the "enter" cap beside it
    margin = max(6, round(pad_x * 0.55))
    bx1, by1 = pad + w - margin, pad + h - margin
    box = (bx1 - button, by1 - button, bx1, by1)
    big = Image.new("L", (button * 4, button * 4), 0)
    ImageDraw.Draw(big).ellipse((0, 0, button * 4 - 1, button * 4 - 1), fill=255)
    disc = big.resize((button, button), Image.LANCZOS)
    canvas.paste(Image.new("RGBA", (button, button), C["add"] + (255,)), box[:2], disc)
    # the return key's arrow, not a check mark (user, 24 October: no checks anywhere)
    canvas.alpha_composite(_return_arrow(button, C["surface"]), box[:2])
    _cap(d, box[0] - gap - cap_w, (box[1] + box[3]) / 2, "enter", small, C)
    return canvas, int(x0), box


# The quiet look (user, 13 November: renew the thinking capsule and the suggestion it
# makes, smaller, fewer elements). It follows the suggestion card's style
# (overlay.CardStyle): its text size, its padding and, for "paper", the tone of the
# page. Working is only the pulsing sparkle and three dots - no word, no "esc" cap.
# The result is the revised text and ONE thing to press, a small return key at the
# end of the last line; a row of its own only when the line is full.
SPARKLE_ON_LIGHT = (26, 152, 66)        # the same green, dark enough for a light sheet


def _quiet_metrics(style, font_px: int, regular):
    ascent, descent = regular.getmetrics()
    text_h = ascent + descent
    pad_y = max(2, round(font_px * style.pad_y))
    line_h = text_h + 2 * pad_y
    pad_x = max(6, round(line_h * style.pad_x))
    return ascent, text_h, line_h, pad_x


def _render_quiet(state: str, style, *, font_px: int, background_dark, title: str, detail: str,
                  runs, phase: float, scale: float):
    from mora.ui.notch_render import base_line
    regular, bold = overlay._bubble_fonts(font_px)
    C = overlay._card_colors(background_dark, style)
    light = C["surface"][0] > 128
    green = SPARKLE_ON_LIGHT if light else SPARKLE_RGB
    ascent, text_h, line_h, pad_x = _quiet_metrics(style, font_px, regular)
    star = max(8, round(font_px * 0.78))
    gap = max(4, round(font_px * 0.38))
    pad = overlay.SHADOW_PAD

    if state == "working":
        # sparkle and three dots that light up one after the other
        dot = max(2, round(font_px * 0.17))
        step = dot + max(2, round(font_px * 0.2))
        dots_w = 2 * step + dot
        w = int(pad_x + star + gap + dots_w + pad_x)
        canvas = _frame(w, line_h, line_h // 2, C)
        middle = pad + line_h / 2
        x = pad + pad_x
        pulse = 0.45 + 0.55 * (0.5 + 0.5 * math.cos(2 * math.pi * phase))
        canvas.alpha_composite(_sparkle(star, green, pulse), (int(x), int(round(middle - star / 2))))
        x += star + gap
        d = ImageDraw.Draw(canvas)
        lit = int(phase * 3) % 3
        for i in range(3):
            shade = C["add"] if i == lit else C["typed"]
            cx = x + i * step
            d.ellipse((cx, middle - dot / 2, cx + dot, middle + dot / 2), fill=shade + (255,))
        return canvas, int(round(x)), None

    if state == "message":
        label_w = bold.getlength(title)
        note_w = regular.getlength(detail) + gap if detail else 0
        w = int(pad_x + star + gap + label_w + note_w + pad_x)
        canvas = _frame(w, line_h, line_h // 2, C)
        d = ImageDraw.Draw(canvas)
        middle = pad + line_h / 2
        x = pad + pad_x
        canvas.alpha_composite(_sparkle(star, green, 1.0), (int(x), int(round(middle - star / 2))))
        x += star + gap
        line_ = base_line(pad, line_h, bold)
        d.text((x, line_), title, font=bold, fill=C["add"] + (255,), anchor="ls")
        if detail:
            d.text((x + label_w + gap, line_), detail, font=regular, fill=C["alt"] + (255,), anchor="ls")
        return canvas, int(round(x)), None

    # result
    max_w = round(MAX_TEXT_W * scale * (style.text_ratio / overlay.CAPSULE.text_ratio))
    lines = _layout_runs(list(runs), regular, max_w)[:MAX_LINES]
    widths = [max((x + regular.getlength(t.rstrip()) for t, _k, x in line), default=0) for line in lines]
    leading = max(2, round(font_px * 0.26))
    key = max(13, round(text_h * 0.92))                 # the return key, a small rounded square
    key_w = round(key * 1.25)
    last_w = widths[-1] if widths else 0
    inline = last_w + gap * 2 + key_w <= max_w          # room at the end of the last line
    body_w = max(max(widths, default=0), last_w + gap * 2 + key_w if inline else key_w)
    pad_top = max(4, round(font_px * 0.36))
    rows = len(lines) + (0 if inline else 1)
    h = int(2 * pad_top + rows * (text_h + leading) - leading)
    w = int(pad_x + body_w + pad_x)
    radius = min(line_h // 2, max(7, round(font_px * 0.62)))
    canvas = _frame(w, h, radius, C)
    d = ImageDraw.Draw(canvas)
    x0, y = pad + pad_x, pad + pad_top
    for line in lines:
        base = y + ascent
        for text, kind, x in line:
            if kind == "gone":
                shown = text.rstrip()
                d.text((x0 + x, base), shown, font=regular, fill=C["typed"] + (255,), anchor="ls")
                sy = round(base - ascent * 0.32)
                d.line((x0 + x, sy, x0 + x + regular.getlength(shown), sy), fill=C["typed"] + (255,),
                       width=max(1, font_px // 12))
            else:
                d.text((x0 + x, base), text, font=regular, fill=C["add"] + (255,), anchor="ls")
        y += text_h + leading
    row_top = y - (text_h + leading) if inline else y
    ky = round(row_top + (text_h - key) / 2)
    kx = pad + w - pad_x - key_w
    box = (int(kx), int(ky), int(kx + key_w), int(ky + key))
    d.rounded_rectangle(box, radius=max(3, key // 3), fill=C["add"] + (255,))
    arrow = _return_arrow(key, C["surface"])
    canvas.alpha_composite(arrow, (box[0] + (key_w - key) // 2, box[1]))
    return canvas, int(x0), box


# ---------------------------------------------------------------- placement

def place_inline(x: int, y: int, line: int, size: tuple[int, int],
                 area: tuple[int, int, int, int]) -> tuple[int, int]:
    """The working capsule right behind the last character: its left edge a small gap
    after the caret at `x`, centred on the line that starts at `y`; pushed back into
    the work area at its edges."""
    w, h = size
    pad = overlay.SHADOW_PAD
    left = x + max(4, line // 4) - pad
    top = y + line // 2 - h // 2
    left = max(area[0] - pad, min(left, area[2] - w + pad))
    top = max(area[1] - pad, min(top, area[3] - h + pad))
    return int(left), int(top)


def place_result(x: int, y: int, line: int, size: tuple[int, int],
                 area: tuple[int, int, int, int]) -> tuple[int, int]:
    """The result card above the line, its right edge at the end of the selection
    (the caret at `x`); below the line when there is no room above."""
    w, h = size
    pad = overlay.SHADOW_PAD
    gap = max(3, line // 5)
    top = y - h - gap + pad
    if top + pad < area[1]:
        top = y + line + gap - pad
    left = x + max(4, line // 4) + pad - w
    left = max(area[0] - pad, min(left, area[2] - w + pad))
    return int(left), int(top)


def place_from_capsule(capsule: tuple[int, int, int, int], size: tuple[int, int],
                       area: tuple[int, int, int, int]) -> tuple[int, int]:
    """The result card grown out of the working capsule (`capsule` = its card on
    screen, without the shadow): its left edge where the capsule's is, its bottom
    just above the capsule - the line with the selection stays readable; just below
    it when there is no room above. Pushed back into the work area sideways."""
    w, h = size
    pad = overlay.SHADOW_PAD
    gap = max(3, (capsule[3] - capsule[1]) // 6)
    left = capsule[0] - pad
    top = capsule[1] - gap - (h - pad)
    if top + pad < area[1]:
        top = capsule[3] + gap - pad
    left = max(area[0] - pad, min(left, area[2] - w + pad))
    return int(left), int(top)


def grow_frame(final: Image.Image, final_box: tuple[int, int, int, int],
               start_box: tuple[int, int, int, int], e: float, colors,
               r0: int, r1: int, capsule: Optional[Image.Image] = None) -> tuple[Image.Image, int, int]:
    """One frame of the capsule growing into the result card, `e` = 0..1 (eased).

    The card's edges move from `start_box` to `final_box` (screen, without the
    shadow); the result's content stays where it will be and the growing card
    uncovers it, fading in over the last third; the capsule's own content fades
    out over the first third. Returns (picture, left, top) of the window."""
    pad = overlay.SHADOW_PAD
    box = tuple(round(a + (b - a) * e) for a, b in zip(start_box, final_box))
    w, h = max(2, box[2] - box[0]), max(2, box[3] - box[1])
    radius = max(1, min(h // 2, round(r0 + (r1 - r0) * e)))
    canvas = _frame(w, h, radius, colors)
    mask = overlay._rounded_mask((w, h), radius)
    inner = final.crop((pad, pad, final.width - pad, final.height - pad))
    piece = inner.crop((box[0] - final_box[0], box[1] - final_box[1],
                        box[0] - final_box[0] + w, box[1] - final_box[1] + h))
    fade = max(0.0, min(1.0, (e - 0.65) / 0.35))
    if fade > 0:
        # laid over the surface, not pasted: where the growing card still reaches
        # beyond the result, the crop is empty and the surface must stay
        piece.putalpha(ImageChops.multiply(piece.getchannel("A"), mask.point(lambda v: int(v * fade))))
        layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        layer.paste(piece, (pad, pad))
        canvas.alpha_composite(layer)
    out = max(0.0, 1.0 - e * 3.0)
    if capsule is not None and out > 0:
        cap = capsule.crop((pad, pad, capsule.width - pad, capsule.height - pad))
        layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        layer.paste(cap, (pad + start_box[0] - box[0], pad + start_box[1] - box[1]))
        a = layer.getchannel("A").point(lambda v: int(v * out))
        layer.putalpha(ImageChops.multiply(a, _inside(canvas.size, pad, w, h, radius)))
        canvas.alpha_composite(layer)
    return canvas, box[0] - pad, box[1] - pad


def _inside(size, pad, w, h, radius) -> Image.Image:
    """The card's own area in a picture of `size` (the shadow margin excluded)."""
    m = Image.new("L", size, 0)
    m.paste(overlay._rounded_mask((w, h), radius), (pad, pad))
    return m


# ---------------------------------------------------------------- window

IDC_HAND = 32649
WM_MOUSEACTIVATE = 0x0021
MA_NOACTIVATE = 3


class RevisionPreview:
    """The card's states for control_center (Tk thread), on a layered window owned by
    a thread of its own."""

    TICK_MS = 40            # animation frame while working
    PULSE_MS = 1400         # one breath of the sparkle

    def __init__(self, root, tk_module=None) -> None:
        self.root = root
        self.hwnd = None
        self.visible = False
        self.state = "hidden"            # hidden | working | result | message
        # The suggestion card's style (control_center sets it from "card_style") and the
        # tone of the page under the selection, for the "paper" look.
        self.style_name: Optional[str] = None
        self.background_dark: Optional[bool] = None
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
        self._from: Optional[tuple[int, int, int, int]] = None
        self._grow: Optional[tuple] = None                             # the opening motion
        self._capsule: Optional[Image.Image] = None                    # its last picture
        self._button: Optional[tuple[int, int, int, int]] = None     # in the picture
        self._origin: Optional[tuple[int, int]] = None                # the picture on screen

    # -- the window ----------------------------------------------------------------

    def _window(self):
        """The layered window, made once in its own thread with its own message loop
        (as the suggestion card's): its window procedure is a ctypes callback, and
        dispatched from Tk's event loop that crashed the interpreter (GIL released).
        Painting from the Tk thread is fine - UpdateLayeredWindow works across
        threads, and this thread answers the messages it sends."""
        if self.hwnd:
            return self.hwnd
        ready = threading.Event()
        threading.Thread(target=self._loop, args=(ready,), name="mora-revision-card", daemon=True).start()
        ready.wait(2.0)
        return self.hwnd

    def _loop(self, ready) -> None:
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        try:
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
        finally:
            ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    @staticmethod
    def _wndproc(hwnd, msg, wparam, lparam):
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE        # a click never takes the focus from the editor
        return ctypes.windll.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def on_button(self, x: int, y: int) -> bool:
        """Whether the screen point (x, y) is on the round button (read in the hook
        thread: plain attributes only)."""
        box, origin = self._button, self._origin
        if self.state != "result" or box is None or origin is None:
            return False
        slack = 4               # a little room around the small target
        bx, by = x - origin[0], y - origin[1]
        return box[0] - slack <= bx <= box[2] + slack and box[1] - slack <= by <= box[3] + slack

    def picture(self) -> tuple[Image.Image, int, int]:
        """The current card and where it goes: (image, left, top)."""
        x, y = self.anchor
        area, scale = overlay.monitor_area(x, y)
        line = max(12, int(self.below))
        style = self._style()
        look = dict(style=style, background_dark=self.background_dark if style.tone == "page" else None)
        font_px = overlay.card_font_px(line, scale, style)
        elapsed = time.monotonic() - self._started
        if self.state == "result":
            img, _text_x, self._button = render_revision("result", font_px=font_px, runs=self._runs,
                                                         scale=scale, **look)
            if self._from is not None:
                return (img,) + place_from_capsule(self._from, img.size, area)
            return (img,) + place_result(x, y, line, img.size, area)
        self._button = None
        if self.state == "message":
            img, _text_x, _ = render_revision("message", font_px=font_px, title=self._msg[0],
                                              detail=self._msg[1], **look)
        else:
            img, _text_x, _ = render_revision("working", font_px=font_px, seconds=int(elapsed),
                                              phase=(elapsed * 1000 % self.PULSE_MS) / self.PULSE_MS, **look)
        return (img,) + place_inline(x, y, line, img.size, area)

    def _style(self):
        """The suggestion card's style (setting "card_style"); the capsule without one."""
        return overlay.CARD_STYLES.get(str(self.style_name or ""), overlay.CAPSULE)

    def _page_tone(self) -> Optional[bool]:
        """Is the page under the selection dark? Read once, before the capsule covers
        it; None when the page is not one colour or cannot be read."""
        try:
            from mora.win.caret_win import CaretRect, sample_background
            x, y = self.anchor
            rgb = sample_background(CaretRect(int(x), int(y), max(12, int(self.below)), "uia"))
        except Exception:
            return None
        if rgb is None:
            return None
        return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2] < 128

    GROW_MS = 260           # the capsule opening into the result

    def _paint(self) -> None:
        img, left, top = self.picture()
        if self.state == "working":
            self._capsule = img
        hwnd = self._window()
        if not hwnd:
            return
        overlay.blit(hwnd, img, left, top, 255, self._surfaces)
        self._origin = (left, top)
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
        if self.state == "hidden":
            self.background_dark = self._page_tone() if self._style().tone == "page" else None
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
        self._from = self.rect if self.state == "working" else None
        self.state = "result"
        self._runs = diff_runs(original, revised)
        if self._from is None or self.hwnd is None:
            self._paint()
            return
        final, left, top = self.picture()
        pad = overlay.SHADOW_PAD
        final_box = (left + pad, top + pad, left + final.width - pad, top + final.height - pad)
        start = time.monotonic()
        style = self._style()
        colors = overlay._card_colors(self.background_dark if style.tone == "page" else None, style)
        r0 = (self._from[3] - self._from[1]) // 2
        corner = (10, 0.9) if style is overlay.CAPSULE else (7, 0.62)
        r1 = min(r0, max(corner[0], round(overlay.card_font_px(
            max(12, int(self.below)), overlay.monitor_area(*self.anchor)[1], style) * corner[1])))
        capsule = self._capsule

        def frame():
            if self.state != "result":
                return
            p = min(1.0, (time.monotonic() - start) * 1000.0 / self.GROW_MS)
            if p >= 1.0:
                self._paint()           # the final card: its button and rectangle count now
                return
            e = 1 - (1 - p) ** 3       # ease out
            img, x, y = grow_frame(final, final_box, self._from, e, colors, r0, r1, capsule)
            overlay.blit(self.hwnd, img, x, y, 255, self._surfaces)
            self.rect = (x + pad, y + pad, x + img.width - pad, y + img.height - pad)
            self.root.after(12, frame)
        self._origin = None             # no button until the card stands
        frame()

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
        self._origin = None
        if self.hwnd:
            ctypes.windll.user32.ShowWindow(ctypes.c_void_p(self.hwnd), overlay.SW_HIDE)
            self._surfaces.pop(self.hwnd, None)
        if self.visible:
            self.visible = False
            if self.on_visible:
                self.on_visible(False)
