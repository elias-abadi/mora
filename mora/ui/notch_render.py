"""Pictures of the live island (notch_live.py), without Tk.

Every display is ONE picture: shape, glyph, text and glow are computed
together and swapped as a whole. A Tk label over a canvas would show an
intermediate state while switching - exactly the flicker this design rules
out.

Design:

* **One island.** The active island is almost black in both themes, like an
  extension of the screen edge. The resting tab keeps the colour of the UI;
  when opening, the colour blends into the black (`shape(..., fill=...)`).
* **Shoulders.** At the top the shape runs out of the edge with two inward
  curves instead of sticking to it like a box.
* **One glyph per state**, on the left, always in the same field: sparkles
  for the AI, a breathing equals sign for a calculation, a check mark for
  "done", the language code, pause.
* **The glow.** While the AI works, a calm colour gradient runs along the
  bottom edge. Text and glyph stay a calm white - colour lives only in the
  edge. No spinner, no jumping dots.

The font is Segoe UI Variable (Windows 11), otherwise Segoe UI.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
import os
from typing import Callable, Optional

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from mora.ui.appearance import DARK as _DARK
from mora.ui.notch_live import Display

HEIGHT = 28              # a little flatter than the expanded bar
RAND = 12               # padding left and right (inside the shoulders)
SHOULDER = 6            # inward curve at the screen edge
CHARS = 14            # field for the glyph on the left
GAP = 8
FONT = 11
CAP_FONT = 10
CAP_HEIGHT = 18
WIDTH_MIN = 112
WIDTH_MAX = 460
PULSE_FRAMES = 60        # frames per glow cycle (at 33 ms: 2 s, 30 frames per second)
SS = 4                  # supersampling for shape and glyph

# The island uses the dark palette in both themes. The values come from
# `appearance.DARK` so that the island and the UI match.
ISLAND = _DARK.CARD
HELL = _DARK.TEXT
QUIET = _DARK.MUTED
GREEN = _DARK.SWITCH_ON
ROT = "#FF6961"
CAP = _DARK.SELECTED
CAP_HOVER = "#3A3A3C"
# Glow gradient (warm - cool - warm, so the cycle is seamless).
GLIMMEN = ("#BC82F3", "#F5B9EA", "#8D9FFF", "#AA6EEE", "#FF6778", "#FFBA71", "#C686FF")

_FONTS = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")


def _rgb(value: str) -> tuple[int, int, int]:
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))


def mix(a: str, b: str, share: float) -> str:
    share = max(0.0, min(1.0, share))
    ra, rb = _rgb(a), _rgb(b)
    return "#" + "".join(f"{round(x + (y - x) * share):02X}" for x, y in zip(ra, rb))


@lru_cache(maxsize=32)
def _font(size: int, semibold: bool):
    try:
        font = ImageFont.truetype(os.path.join(_FONTS, "SegUIVar.ttf"), size)
        font.set_variation_by_name("Semibold Text" if semibold else "Regular")
        return font
    except Exception:
        pass
    for name in (("seguisb.ttf", "segoeuib.ttf") if semibold else ("segoeui.ttf",)):
        try:
            return ImageFont.truetype(os.path.join(_FONTS, name), size)
        except OSError:
            continue
    return ImageFont.load_default()


def _width(text: str, font) -> int:
    if not text:
        return 0
    return int(math.ceil(font.getlength(text)))


def base_line(top: float, height: float, font) -> int:
    """Baseline that centres the height of the capital letters in the field.

    Centring on "Hg" let the descender of the g pull the text up, so glyph and
    text did not stand at the same height. Now all pieces of a row share the
    same baseline.
    """
    cap = font.getbbox("H", anchor="ls")[1]          # negative: above the line
    return round(top + height / 2 - cap / 2)


def _shorten(text: str, font, width: int) -> str:
    if _width(text, font) <= width:
        return text
    while text and _width(text + "\u2026", font) > width:
        text = text[:-1]
    return text + "\u2026"


# ----------------------------------------------------------------- Content

@dataclass(frozen=True)
class Piece:
    text: str
    semibold: bool
    quiet: bool


def char_kind(picture: Display) -> str:
    """Which glyph sits on the left."""
    if picture.running:
        return "calc" if picture.kind == "calc" else "sparkle"
    if not picture.ok:
        return "fehler"
    if picture.kind == "calc":
        return "gleich"
    if picture.kind == "ai":
        return "haken" if not picture.text.startswith(("No ", "Already ")) else "haken_leise"
    if picture.kind == "language":
        return "language"
    if picture.kind == "hint":
        if "paused" in picture.text.lower():
            return "pause"
        return "an" if picture.text.lower().endswith(" on") else "punkt"
    return "punkt"


def _pieces(picture: Display) -> list[Piece]:
    if picture.kind == "calc" and picture.ok and not picture.running and picture.beside:
        # The calculation quiet, the result bright: "12 × 3,5 =  42".
        return [Piece(picture.beside + " =  ", False, True), Piece(picture.text, True, False)]
    if picture.kind == "correction" and " \u2192 " in picture.text:
        alt, new_value = picture.text.split(" \u2192 ", 1)
        return [Piece(alt, False, True), Piece("  \u2192  ", False, True),
                Piece(new_value, True, False)]
    out = [Piece(picture.text, True, False)]
    if picture.beside:
        out.append(Piece("  " + picture.beside, False, True))
    return out


@dataclass(frozen=True)
class DisplayMetrics:
    width: int
    height: int
    cap: Optional[tuple[int, int, int, int]]   # click area in the window


def _content_width(picture: Display, p) -> tuple[int, Optional[int]]:
    """Width of the content without margin; plus the width of the key cap."""
    x = p(CHARS) + p(GAP)
    for piece in _pieces(picture):
        x += _width(piece.text, _font(p(FONT), piece.semibold))
    kb = None
    if picture.key_cap:
        kb = _width(picture.key_cap, _font(p(CAP_FONT), False)) + 2 * p(6)
        x += p(GAP + 2) + kb
    return x, kb


def measure_display(picture: Display, p: Callable[[int], int]) -> DisplayMetrics:
    """Size of the display and position of the key cap, without drawing."""
    height = p(HEIGHT)
    content, kb = _content_width(picture, p)
    shoulder = p(SHOULDER)
    width = min(p(WIDTH_MAX), max(p(WIDTH_MIN), content + 2 * p(RAND) + 2 * shoulder))
    cap = None
    if kb is not None:
        right = (width + content) // 2
        ky = (height - p(CAP_HEIGHT)) // 2
        cap = (right - kb, ky, right, ky + p(CAP_HEIGHT))
    return DisplayMetrics(width, height, cap)


# -------------------------------------------------------------------- Form

@lru_cache(maxsize=64)
def _mask_large(width: int, height: int, shoulder: int) -> Image.Image:
    """Supersampled mask: body with rounded bottom corners + shoulders."""
    w, h, s = width * SS, height * SS, shoulder * SS
    body = max(2, w - 2 * s)
    radius = min(round(h * 0.62), body // 2)
    m = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(m)
    # The rounding starts above the image: the top edge stays straight.
    d.rounded_rectangle((s, -radius, s + body - 1, h - 1), radius=radius, fill=255)
    if s > 0:
        # Shoulders: a square at the edge with a quarter circle missing.
        for x0, cx in ((0, 0), (w - s, w)):
            d.rectangle((x0, 0, x0 + s - 1, s - 1), fill=255)
            d.ellipse((cx - s, 0, cx + s, 2 * s), fill=0)
        d.rectangle((s, 0, w - s - 1, min(h, s)), fill=255)
    return m


@lru_cache(maxsize=64)
def mask(width: int, height: int, shoulder: int) -> Image.Image:
    """Hard mask for the colour-key window (no translucency)."""
    lower_value = _mask_large(width, height, shoulder).resize((width, height), Image.Resampling.BOX)
    return lower_value.point(lambda v: 255 if v >= 128 else 0)


def form(width: int, height: int, colors, key: str, p, fill: Optional[str] = None,
         shoulder: Optional[int] = None) -> Image.Image:
    """Only the silhouette - for the motion frames."""
    shoulder = p(SHOULDER) if shoulder is None else shoulder
    shoulder = max(0, min(shoulder, width // 4))
    im = Image.new("RGB", (width, height), _rgb(key))
    im.paste(_rgb(fill or ISLAND), (0, 0), mask(width, height, shoulder))
    return im.convert("RGBA")


# ------------------------------------------------------------------ Glyphs

def _history(width: int, height: int, phase: float, colors=GLIMMEN) -> Image.Image:
    """Waagerechter, umlaufender Farbverlauf (RGB)."""
    n = len(colors)
    line = Image.new("RGB", (width, 1))
    px = line.load()
    for x in range(width):
        t = (x / max(1, width) * 1.4 + phase) % 1.0 * n
        i = int(t) % n
        a, b = _rgb(colors[i]), _rgb(colors[(i + 1) % n])
        f = t - int(t)
        f = f * f * (3 - 2 * f)
        px[x, 0] = tuple(round(a[k] + (b[k] - a[k]) * f) for k in range(3))
    return line.resize((width, height), Image.Resampling.NEAREST)


def _spark_mask(side: int, pulse: float) -> Image.Image:
    """Four-pointed sparkle with curved flanks, plus a small companion."""
    g = side * SS
    m = Image.new("L", (g, g), 0)
    d = ImageDraw.Draw(m)

    def star_glyph(cx, cy, r):
        pts = []
        for k in range(64):
            w = k / 64 * 2 * math.pi
            c, s = math.cos(w), math.sin(w)
            # astroid with a little more belly: |c|^2.4 instead of ^3
            pts.append((cx + r * math.copysign(abs(c) ** 2.4, c),
                        cy + r * math.copysign(abs(s) ** 2.4, s)))
        d.polygon(pts, fill=255)

    breathe = 0.92 + 0.08 * math.sin(pulse * 2 * math.pi)
    star_glyph(g * 0.42, g * 0.56, g * 0.42 * breathe)
    star_glyph(g * 0.82, g * 0.2, g * 0.17 * (2 - breathe))
    return m.resize((side, side), Image.Resampling.LANCZOS)


def _calc_mask(side: int, phase: float) -> Image.Image:
    """Equals sign whose bars breathe together - a calculation is running.

    Both bars always have the same length and grow and shrink together, one
    cycle per glow cycle (PULSE_FRAMES). Thickness and position are whole
    pixels, otherwise a bar blurs at a 14 px field size.
    """
    thickness = max(2, round(side * 0.15))
    gap = max(2, round(side * 0.2))
    gap += (side - 2 * thickness - gap) % 2      # otherwise half a pixel off centre
    top = (side - (2 * thickness + gap)) // 2
    g = side * SS
    m = Image.new("L", (g, g), 0)
    d = ImageDraw.Draw(m)
    half = g * (0.33 + 0.07 * math.sin(phase * 2 * math.pi))
    for y in (top, top + thickness + gap):
        d.rounded_rectangle((g / 2 - half, y * SS, g / 2 + half, (y + thickness) * SS - 1),
                            radius=thickness * SS / 2, fill=255)
    return m.resize((side, side), Image.Resampling.LANCZOS)


def _chars(kind: str, side: int, phase: float, coverage: float) -> Image.Image:
    """The glyph on the left, as RGBA in a square field."""
    g = side * SS
    layer = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    a = round(255 * coverage)
    if kind in ("sparkle", "calc"):
        m = (_spark_mask if kind == "sparkle" else _calc_mask)(side, phase)
        # White instead of a gradient: the colour belongs only to the edge.
        color = Image.new("RGBA", (side, side), _rgb(HELL) + (0,))
        color.putalpha(m.point(lambda v: round(v * coverage)))
        return color
    upper_value = Image.new("RGBA", (g, g), (0, 0, 0, 0))
    d = ImageDraw.Draw(upper_value)
    stroke = max(SS, round(g * 0.11))
    if kind in ("haken", "haken_leise", "fehler", "gleich"):
        reason = {"haken": GREEN, "haken_leise": "#48484A", "fehler": ROT,
                 "gleich": GREEN}[kind]
        d.ellipse((0, 0, g - 1, g - 1), fill=_rgb(reason) + (a,))
        ink = (255, 255, 255, a) if kind not in ("haken", "gleich") else _rgb(ISLAND) + (a,)
        if kind == "gleich":
            thickness = stroke * 0.95
            for y in (g * 0.39, g * 0.61):
                d.rounded_rectangle((g * 0.28, y - thickness / 2, g * 0.72, y + thickness / 2),
                                    radius=thickness / 2, fill=ink)
        elif kind == "fehler":
            d.line((g / 2, g * 0.26, g / 2, g * 0.56), fill=ink, width=stroke)
            r = stroke * 0.62
            d.ellipse((g / 2 - r, g * 0.72 - r, g / 2 + r, g * 0.72 + r), fill=ink)
        else:
            d.line(((g * 0.29, g * 0.52), (g * 0.44, g * 0.66), (g * 0.72, g * 0.36)),
                   fill=ink, width=stroke, joint="curve")
            for x, y in ((g * 0.29, g * 0.52), (g * 0.72, g * 0.36)):
                r = stroke / 2
                d.ellipse((x - r, y - r, x + r, y + r), fill=ink)
    elif kind == "pause":
        b = g * 0.18
        for x in (g * 0.3, g * 0.7 - b):
            d.rounded_rectangle((x, g * 0.2, x + b, g * 0.8), radius=b / 2,
                                fill=_rgb(QUIET) + (a,))
    elif kind == "an":
        r = g * 0.22
        d.ellipse((g / 2 - r, g / 2 - r, g / 2 + r, g / 2 + r), fill=_rgb(GREEN) + (a,))
    else:   # dot
        r = g * 0.16
        d.ellipse((g / 2 - r, g / 2 - r, g / 2 + r, g / 2 + r), fill=_rgb(QUIET) + (a,))
    return upper_value.resize((side, side), Image.Resampling.LANCZOS)


def _language_badge(shortcut: str, p, coverage: float) -> Image.Image:
    """Small "EN"/"DE" badge in place of the glyph."""
    font = _font(p(9), True)
    w = max(p(CHARS) + p(6), _width(shortcut, font) + p(8))
    h = p(CHARS)
    g = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    ImageDraw.Draw(g).rounded_rectangle((0, 0, w * SS - 1, h * SS - 1), radius=p(4) * SS,
                                        outline=_rgb(QUIET) + (round(255 * coverage),),
                                        width=max(SS, round(SS * p(1))))
    brand = g.resize((w, h), Image.Resampling.LANCZOS)
    ImageDraw.Draw(brand).text((w / 2, base_line(0, h, font)), shortcut, font=font,
                               fill=_rgb(HELL) + (round(255 * coverage),), anchor="ms")
    return brand


def _shift_up(m: Image.Image, by: int) -> Image.Image:
    out = Image.new("L", m.size, 0)
    out.paste(m.crop((0, by, m.width, m.height)), (0, 0))
    return out


def _glow(width: int, height: int, shoulder: int, phase: float, p) -> Image.Image:
    """Light rising from the bottom edge while the AI works (RGBA).

    Two layers in the same colours: a bright seam right at the edge and a soft
    bloom that climbs to about half the height, as if the island were lit from
    below. The light breathes (twice per colour cycle), and two gradients flow
    against each other so the colour moves like light, not like a ticker.
    """
    shape = _mask_large(width, height, shoulder).resize((width, height), Image.Resampling.BOX)
    hard = mask(width, height, shoulder)
    # seam = shape minus the shape shifted up: only the bottom edge
    seam = ImageChops.subtract(shape, _shift_up(shape, max(1, p(2))))
    soft = seam.filter(ImageFilter.GaussianBlur(p(3)))
    seam = ImageChops.lighter(seam, soft.point(lambda v: min(255, round(v * 1.7))))
    # bloom = the lower half of the shape, blurred far, kept faint behind the text
    bloom = ImageChops.subtract(shape, _shift_up(shape, max(2, round(height * 0.55))))
    bloom = bloom.filter(ImageFilter.GaussianBlur(p(7))).point(lambda v: round(v * 0.42))
    light = ImageChops.lighter(seam, bloom)
    breathe = 0.80 + 0.20 * (0.5 + 0.5 * math.sin(phase * 4 * math.pi))
    light = light.point(lambda v: round(v * breathe))
    light = ImageChops.multiply(light, hard)
    # Fade out left and right: the light belongs at the bottom, not at the shoulders.
    ramp = Image.linear_gradient("L").rotate(90, expand=True).resize((width, 1))
    ramp = ramp.point(lambda v: min(255, round(abs(v - 127.5) * -2.6 + 470)))
    light = ImageChops.multiply(light, ramp.resize((width, height)))
    # Nothing in the upper third: no coloured rim at the shoulders.
    vertical = Image.linear_gradient("L").resize((1, height))
    vertical = vertical.point(lambda v: max(0, min(255, round((v - 85) * 2.4))))
    light = ImageChops.multiply(light, vertical.resize((width, height)))
    color = Image.blend(_history(width, height, phase),
                        _history(width, height, (0.37 - phase * 0.6) % 1.0), 0.35).convert("RGBA")
    color.putalpha(light)
    return color


def _shimmer(text_mask: Image.Image, phase: float) -> Image.Image:
    """Bright stripe gliding through the text (alpha mask)."""
    w, h = text_mask.size
    band = Image.new("L", (w, 1), 0)
    px = band.load()
    middle = -0.3 * w + phase * 1.6 * w
    width = max(12, w * 0.28)
    for x in range(w):
        t = (x - middle) / width
        px[x, 0] = round(255 * math.exp(-t * t * 2.2))
    return ImageChops.multiply(text_mask, band.resize((w, h)))


# ------------------------------------------------------------------- Drawing

def draw(picture: Display, colors, key: str, p, *, coverage: float = 1.0,
            pulse: int = 0, cap_hover: bool = False,
            size: Optional[tuple[int, int]] = None) -> Image.Image:
    """The finished picture; `coverage` fades in the content for the motion.

    `size` draws the content centred into a different width - for the frames of
    the spring motion in which the shape is still settling.
    """
    m = measure_display(picture, p)
    width, height = size or (m.width, m.height)
    shoulder = max(0, min(p(SHOULDER), width // 4))
    reason = form(width, height, colors, key, p, shoulder=shoulder)
    phase = (pulse % PULSE_FRAMES) / PULSE_FRAMES
    if picture.running:
        reason.alpha_composite(_glow(width, height, shoulder, phase, p))
    if coverage <= 0:
        return reason.convert("RGB")
    coverage = max(0.0, min(1.0, coverage))
    content, _ = _content_width(picture, p)
    x = (width - content) // 2
    middle = height // 2
    kind = char_kind(picture)

    # glyph on the left
    if kind == "language":
        shortcut = "DE" if picture.text.lower().startswith(("german", "deutsch")) else "EN"
        brand = _language_badge(shortcut, p, coverage)
        reason.alpha_composite(brand, (x + (p(CHARS) - brand.width) // 2,
                                      middle - brand.height // 2))
    else:
        # The glyph pops in with the content: it grows from 55 % with the same damped
        # spring as the shape and settles at its size.
        side = p(CHARS)
        if coverage < 1.0:
            side = max(4, round(side * (0.55 + 0.45 * spring(coverage))))
        z = _chars(kind, side, phase, coverage)
        reason.alpha_composite(z, (x + (p(CHARS) - side) // 2, middle - z.height // 2))
    x += p(CHARS) + p(GAP)

    # Typography
    place = width - x - p(RAND) - p(SHOULDER)
    if m.cap:
        place -= (m.cap[2] - m.cap[0]) + p(GAP + 2)
    a = round(255 * coverage)
    text_layer = Image.new("L", reason.size, 0)
    quiet_layer = Image.new("L", reason.size, 0)
    line_ = base_line(0, height, _font(p(FONT), True))
    for piece in _pieces(picture):
        font = _font(p(FONT), piece.semibold)
        text = _shorten(piece.text, font, max(0, place))
        target = quiet_layer if piece.quiet else text_layer
        ImageDraw.Draw(target).text((x, line_), text, font=font, fill=255, anchor="ls")
        w = _width(text, font)
        x += w
        place -= w
    # Also calm white while running: no stripe through the text, the glow stays
    # at the edge. `_shimmer` stays available as an alternative.
    reason.alpha_composite(_area(reason.size, HELL, text_layer.point(lambda v: round(v * coverage))))
    reason.alpha_composite(_area(reason.size, QUIET, quiet_layer.point(lambda v: round(v * coverage))))

    if m.cap:
        kb = m.cap[2] - m.cap[0]
        x0 = x + p(GAP + 2)
        y0 = (height - p(CAP_HEIGHT)) // 2
        d = ImageDraw.Draw(reason)
        d.rounded_rectangle((x0, y0, x0 + kb - 1, y0 + p(CAP_HEIGHT) - 1), radius=p(5),
                            fill=_rgb(CAP_HOVER if cap_hover else CAP) + (a,))
        kfont = _font(p(CAP_FONT), False)
        d.text((x0 + kb / 2, base_line(y0, p(CAP_HEIGHT), kfont)), picture.key_cap,
               font=kfont, fill=_rgb(HELL if cap_hover else QUIET) + (a,), anchor="ms")
    return reason.convert("RGB")


def _area(size, color: str, alpha: Image.Image) -> Image.Image:
    layer = Image.new("RGBA", size, _rgb(color) + (0,))
    layer.putalpha(alpha)
    return layer


# ------------------------------------------------------------------- Motion

def spring(t: float) -> float:
    """Damped spring: overshoots slightly once and is still at t=1."""
    if t >= 1:
        return 1.0
    raw_value = 1 - math.exp(-6.2 * t) * math.cos(7.4 * t)
    end = 1 - math.exp(-6.2) * math.cos(7.4)
    return raw_value / end


def smooth(t: float) -> float:
    """Ease in and out without overshoot (for sliding in)."""
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)
