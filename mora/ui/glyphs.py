"""Icons of the tools bar: calculator, snippets, AI, translate and settings.
The magnifier only remains as an unused legacy icon for older previews.

Drawn by hand instead of using font glyphs: the bar is 22 to 26 pixels high,
and there a single pixel matters. A symbol glyph also depends on which font
Windows substitutes for it.

Black, white and grey connect the bar with the suggestion card. Green is
reserved for the "on" position of switches.

**One grid for all icons.** Drawn separately, the icons looked like four
different sources side by side - the gear weighed twice as much as the
calculator. So every icon follows the same rules:

* the same stroke width ``STROKE`` (share of the edge length),
* the same optical field ``BOX`` (no icon reaches beyond it),
* outline instead of fill, with round ends and corners,
* only what is a dot is filled (calculator keys).

Whoever adds an icon uses ``_stroke`` and stays within the field; it then
matches the others without further work.
"""
from __future__ import annotations

import math
from functools import lru_cache

from PIL import Image, ImageDraw

from mora.ui.brand import PAPER, INK, SAGE, MIST, LINE
from mora.ui.appearance import LIGHT

CARD = LIGHT.CARD
BORDER = LIGHT.BORDER
MUTED = LIGHT.MUTED
ACCENT = LIGHT.ACCENT
SELECTED = LIGHT.SELECTED
HOVER = LIGHT.HOVER
TEXT = LIGHT.TEXT

SS = 4              # supersampling; everything is drawn large and reduced
STROKE = 0.066      # thinner, to match the regular-weight text rows
BOX = (0.13, 0.87)  # Optical bounds shared by all glyphs.


def _canvas(size):
    im = Image.new("RGBA", (size * SS, size * SS), (0, 0, 0, 0))
    return im, ImageDraw.Draw(im)


def _done(im, size):
    return im.resize((size, size), Image.Resampling.LANCZOS)


def _rgba(color, alpha=255):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5)) + (alpha,)


def _width(size):
    """The shared stroke width, at the supersampled scale."""
    return max(SS, round(size * STROKE * SS))


def _stroke(d, points, w, ink, closed=False):
    """A polyline with round ends and corners.

    Pillow draws lines with square ends; at stroke width 2 that shows as a notch
    at every bend. ``joint="curve"`` rounds the corners, and both ends get a
    circle each.
    """
    points = list(points)
    if closed and points[0] != points[-1]:
        points.append(points[0])
    w = max(1, round(w))
    d.line(points, fill=ink, width=w, joint="curve")
    if not closed:
        r = w / 2
        for x, y in (points[0], points[-1]):
            d.ellipse((x - r, y - r, x + r, y + r), fill=ink)


def _dot(d, x, y, r, ink):
    d.ellipse((x - r, y - r, x + r, y + r), fill=ink)


@lru_cache(maxsize=256)
def _hard_mask(width, height, radius, inset=0):
    """Mask of a rounded area with a hard edge.

    Soft would be nicer but does not work here: the corners are made transparent
    via a colour key, and a half-transparent edge pixel gives a visible seam in
    the key colour. So the soft edge is cut off at half - smooth inside, clean
    outside.
    """
    big = Image.new("L", (width * SS, height * SS), 0)
    ImageDraw.Draw(big).rounded_rectangle(
        (inset * SS, inset * SS, (width - inset) * SS - 1, (height - inset) * SS - 1),
        radius=max(0, radius - inset) * SS, fill=255)
    small = big.resize((width, height), Image.Resampling.LANCZOS)
    return small.point(lambda v: 255 if v >= 128 else 0)


@lru_cache(maxsize=128)
def _card_image(width, height, radius, fill, border, key):
    im = Image.new("RGB", (width, height), _rgba(key)[:3])
    im.paste(_rgba(border)[:3], (0, 0), _hard_mask(width, height, radius))
    im.paste(_rgba(fill)[:3], (0, 0), _hard_mask(width, height, radius, inset=1))
    return im


def card_image(width, height, radius=None, fill=CARD, border=BORDER, key="#FF00FE"):
    """Rounded card on a colour key - the corners stay transparent."""
    radius = radius if radius is not None else min(width, height) // 2
    # PIL images are mutable. The cache therefore keeps its original; callers get
    # a cheap copy instead of a shared, mutated image.
    return _card_image(width, height, radius, fill, border, key).copy()


@lru_cache(maxsize=128)
def notch_mask(width, height, radius=None, inset=0):
    """Hard mask of a tab flush with the top, with rounded bottom corners.

    The rounding starts above the image. That keeps the top edge straight and
    lets it meet the screen edge without a visible gap.
    """
    radius = radius if radius is not None else max(1, height // 2)
    inset = max(0, inset)
    big = Image.new("L", (width * SS, height * SS), 0)
    ImageDraw.Draw(big).rounded_rectangle(
        (inset * SS, -radius * SS,
         (width - inset) * SS - 1, (height - inset) * SS - 1),
        radius=max(0, radius - inset) * SS, fill=255)
    small = big.resize((width, height), Image.Resampling.LANCZOS)
    return small.point(lambda v: 255 if v >= 128 else 0)


@lru_cache(maxsize=128)
def _notch_tab(width, height, fill, border, ink, key, mark_scale):
    """The resting island: a flat edge tab with a short status stroke."""
    radius = max(1, height // 2)
    scale = height / 8
    inset = max(1, round(scale))
    im = Image.new("RGB", (width, height), _rgba(key)[:3])
    im.paste(_rgba(border)[:3], (0, 0), notch_mask(width, height, radius))
    im.paste(_rgba(fill)[:3], (0, 0),
             notch_mask(width, height, radius, inset=inset))

    mark_w = min(width - 2 * inset, max(6, round(18 * scale * mark_scale)))
    mark_h = min(height, max(2, round(2 * scale)))
    mark = pill(mark_w, mark_h, ink)
    im.paste(mark.convert("RGB"), ((width - mark_w) // 2,
                                   (height - mark_h) // 2), mark.getchannel("A"))
    return im


def notch_tab(width, height, fill=HOVER, border=BORDER, ink=ACCENT,
              key="#FF00FE", mark_scale=1.0):
    """Prepared island picture; ``mark_scale`` only animates the status stroke."""
    return _notch_tab(width, height, fill, border, ink, key,
                      round(float(mark_scale), 3)).copy()


@lru_cache(maxsize=128)
def _notch_drawer(width, height, fill, border, key, radius):
    """Top-edge drawer: straight at the screen, softly rounded below."""
    # Panel height is content, not DPI. Scaling the border by height made
    # a tall settings panel grow an 8–12 px frame.
    inset = 1
    im = Image.new("RGB", (width, height), _rgba(key)[:3])
    im.paste(_rgba(border)[:3], (0, 0), notch_mask(width, height, radius))
    im.paste(_rgba(fill)[:3], (0, 0),
             notch_mask(width, height, radius, inset=inset))
    return im


def notch_drawer(width, height, fill=CARD, border=BORDER, key="#FF00FE",
                 radius=None):
    radius = radius if radius is not None else max(1, min(height // 3, 10))
    return _notch_drawer(width, height, fill, border, key, radius).copy()


def pill(width, height, fill=SELECTED, radius=None):
    """Soft backdrop for the currently selected icon of the bar.

    A rectangle over the full height of the bar had a hard edge that bumped into
    its neighbours. A rounded area with space around it reads as a selection
    rather than a box.
    """
    radius = radius if radius is not None else min(width, height) // 2
    big = Image.new("RGBA", (width * SS, height * SS), (0, 0, 0, 0))
    ImageDraw.Draw(big).rounded_rectangle(
        (0, 0, width * SS - 1, height * SS - 1), radius=radius * SS, fill=_rgba(fill))
    return big.resize((width, height), Image.Resampling.LANCZOS)


def on_pill(icon_image, width, height, fill=SELECTED, radius=None):
    """An icon on a soft backdrop, centred.

    ``fill=None`` means: no backdrop, only the space around it. Both states have
    the same image size so nothing jumps when switching.
    """
    if fill is None:
        base = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    else:
        base = pill(width, height, fill, radius)
    base.alpha_composite(icon_image, ((width - icon_image.width) // 2,
                                      (height - icon_image.height) // 2))
    return base


def dot(size, active=True, key=None):
    """The collapsed bubble: a cream circle with a green wave.

    Without ``key`` with a soft alpha channel - so the dot sits cleanly on a
    card. With ``key`` as a window of its own: hard edge, corners in the key
    colour.
    """
    if key is None:
        base = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        ring, _ = _canvas(size)
        d = ImageDraw.Draw(ring)
        d.ellipse((0, 0, size * SS - 1, size * SS - 1), fill=_rgba(CARD),
                  outline=_rgba(BORDER), width=max(1, SS))
        base.alpha_composite(_done(ring, size))
    else:
        base = card_image(size, size, size // 2, key=key).convert("RGBA")
    from mora.ui.brand import wave_image
    base.alpha_composite(wave_image(size, active))
    return base


def handle(width, height, edge=False, hover=False, key="#FF00FE", fill=CARD, ink=MUTED):
    """Quiet, logo-free grip with a larger opaque mouse target."""
    base = card_image(width, height, min(width, height) // 2,
                      fill=HOVER if hover else fill, border=fill, key=key).convert("RGBA")
    ink = ACCENT if hover else ink
    w, h = (3, min(22, height - 8)) if edge else (min(18, width - 8), 3)
    # Keep proportional stroke dimensions on scaled monitors.
    scale = height / 42 if edge else width / 32
    w, h = (max(2, round(3*scale)), round(22*scale)) if edge else (round(18*scale), max(2, round(3*scale)))
    mark = pill(w, h, ink)
    base.alpha_composite(mark, ((width-w)//2, (height-h)//2))
    return base


# --------------------------------------------------------------- the icons

def search(size, color=MUTED):
    """Magnifier: ring in the upper field, handle towards the lower corner."""
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    r = s * 0.235
    cx = cy = s * 0.415
    d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=ink, width=w)
    k = r * 0.72                                   # attachment on the ring, 45 degrees
    # The round end counts too: the handle ends half a stroke width before the
    # field edge, otherwise the magnifier would be the only icon sticking out.
    end = s * BOX[1] - w / 2
    _stroke(d, [(cx + k, cy + k), (end, end)], w, ink)
    return _done(im, size)


def calculator(size, color=MUTED):
    """Calculator: narrow device, filled display, six keys.

    The shape carries the distinction. The calculator sits right next to the
    snippets in the bar, and both used to be a frame with lines in it -
    impossible to tell apart. So: the calculator upright and narrow like a
    device, snippets square like a sheet; key dots inside against text lines.
    """
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    links, right = s * .245, s * .755
    top, bottom = s * .10, s * .90
    d.rounded_rectangle((links, top, right, bottom), radius=s * .11, outline=ink, width=w)
    d.rounded_rectangle((links + w * 1.4, top + w * 1.4, right - w * 1.4, s * .38),
                        radius=w * .8, fill=ink)
    for row in (0.56, 0.74):
        for col in (0.35, 0.50, 0.65):
            _dot(d, s * col, s * row, w * .52, ink)
    return _done(im, size)


def blocks(size, color=MUTED):
    """Snippets: a frame with three lines of text in it.

    A filled puzzle piece was a blob at 20 pixels and, as the only filled icon,
    twice as heavy as its neighbours. Two offset cards looked like the copy icon
    two places further. A frame with lines says what it is about: finished text
    to insert.
    """
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    lo, hi = s * BOX[0], s * BOX[1]
    d.rounded_rectangle((lo, lo, hi, hi), radius=s * .16, outline=ink, width=w)
    for y, right in ((0.36, 0.72), (0.52, 0.72), (0.68, 0.55)):
        _stroke(d, [(s * .28, s * y), (s * right, s * y)], w * .85, ink)
    return _done(im, size)


def gear(size, color=MUTED):
    """Outlined six-tooth gear, matching the reference toolbar."""
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    points = []
    for i in range(48):
        angle = math.tau * i / 48
        radius = s * (.36 if i % 8 in (1, 2, 3, 4) else .28)
        points.append((s / 2 + math.cos(angle) * radius,
                       s / 2 + math.sin(angle) * radius))
    _stroke(d, points, w * .8, ink, closed=True)
    d.ellipse((s*.39,s*.39,s*.61,s*.61),outline=ink,width=max(1,round(w*.8)))
    return _done(im, size)


def ai(size, color=MUTED):
    """A clear four-point sparkle with a smaller companion, crisp at 16px."""
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    def sparkle(cx, cy, radius):
        # Concave, gently curved sides read as a sparkle rather than a cross.
        points = []
        tips = [(cx, cy-radius), (cx+radius, cy),
                (cx, cy+radius), (cx-radius, cy)]
        for i, (x0, y0) in enumerate(tips):
            x1, y1 = tips[(i+1) % 4]
            for step in range(13):
                t = step / 12
                points.append((s*((1-t)**2*x0+2*(1-t)*t*cx+t*t*x1),
                               s*((1-t)**2*y0+2*(1-t)*t*cy+t*t*y1)))
        d.polygon(points, fill=ink)
    sparkle(.40, .57, .32)
    sparkle(.76, .25, .16)
    return _done(im, size)


def translate(size, color=MUTED):
    """Globe with two quiet latitude strokes: language, not internet access."""
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    lo, hi = s * .16, s * .84
    d.ellipse((lo, lo, hi, hi), outline=ink, width=w)
    d.arc((s * .34, lo, s * .66, hi), start=90, end=270, fill=ink, width=max(1, round(w * .75)))
    d.arc((s * .34, lo, s * .66, hi), start=-90, end=90, fill=ink, width=max(1, round(w * .75)))
    for y in (.39, .61):
        _stroke(d, [(s * .19, s * y), (s * .81, s * y)], w * .7, ink)
    return _done(im, size)


def sun(size, color=MUTED):
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    d.ellipse((s*.34,s*.34,s*.66,s*.66), outline=ink, width=w)
    for i in range(8):
        a = i * math.tau / 8
        _stroke(d, [(s*(.5+r*math.cos(a)), s*(.5+r*math.sin(a))) for r in (.28,.37)], w*.8, ink)
    return _done(im,size)


def moon(size, color=MUTED):
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    points = []
    for i in range(49):
        a = math.radians(55 + 250*i/48)
        points.append((s*(.5+.34*math.cos(a)), s*(.5+.34*math.sin(a))))
    for i in range(49):
        a = math.radians(270 - 180*i/48)
        points.append((s*.695+s*.26*math.cos(a), s*.5+s*.279*math.sin(a)))
    _stroke(d,points,w,ink,closed=True)
    return _done(im,size)


def action(size, color=MUTED, kind="copy"):
    """The small icons: navigation, actions, check mark, arrows and off."""
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    lo, hi = s * BOX[0], s * BOX[1]
    if kind == "close":
        _stroke(d, [(s*.28, s*.28), (s*.72, s*.72)], w, ink)
        _stroke(d, [(s*.72, s*.28), (s*.28, s*.72)], w, ink)
    elif kind == "back":
        _stroke(d, [(s*.68, s*.22), (s*.38, s*.50), (s*.68, s*.78)], w, ink)
    elif kind == "power":
        d.arc((s * .17, s * .20, s * .83, s * .86), start=-55, end=235, fill=ink, width=w)
        _stroke(d, [(s * .5, s * .10), (s * .5, s * .46)], w, ink)
    elif kind == "trash":
        _stroke(d, [(s * .20, s * .30), (s * .80, s * .30)], w, ink)
        _stroke(d, [(s * .41, s * .30), (s * .41, s * .19), (s * .59, s * .19), (s * .59, s * .30)], w, ink)
        _stroke(d, [(s * .29, s * .38), (s * .33, s * .84), (s * .67, s * .84), (s * .71, s * .38)], w, ink)
        for x in (.44, .56):
            _stroke(d, [(s * x, s * .47), (s * x, s * .73)], w * 0.8, ink)
    elif kind == "copy":
        d.rounded_rectangle((s * .36, s * .33, hi, hi), radius=s * .10, outline=ink, width=w)
        _stroke(d, [(s * .26, s * .64), (lo, s * .64), (lo, lo), (s * .64, lo), (s * .64, s * .23)], w, ink)
    elif kind == "insert":
        _stroke(d, [(lo, s * .20), (lo, s * .53), (hi, s * .53)], w, ink)
        _stroke(d, [(s * .60, s * .33), (hi, s * .53), (s * .60, s * .73)], w, ink)
    elif kind == "check":
        _stroke(d, [(s * .19, s * .51), (s * .40, s * .72), (s * .81, s * .26)], w, ink)
    else:
        y1, y2 = (.60, .38) if kind == "up" else (.38, .60)
        _stroke(d, [(s * .28, s * y1), (s * .5, s * y2), (s * .72, s * y1)], w, ink)
    return _done(im, size)


def plus(size, color=ACCENT):
    """Create new. A "+" font glyph at 18 pt had a different weight, size and
    baseline than everything next to it.
    """
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    lo, hi = s * 0.24, s * 0.76
    _stroke(d, [(lo, s / 2), (hi, s / 2)], w, ink)
    _stroke(d, [(s / 2, lo), (s / 2, hi)], w, ink)
    return _done(im, size)


def star(size, color=MUTED):
    """Pinned snippet: an open star, the same stroke as the tools."""
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    cx, cy, r_out, r_in = s * .5, s * .53, s * .34, s * .15
    points = []
    for i in range(10):
        r = r_out if i % 2 == 0 else r_in
        angle = math.radians(-90 + 36 * i)
        points.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    _stroke(d, points, w, ink, closed=True)
    return _done(im, size)


def pen(size, color=MUTED):
    """Writing: a slanted pen with a tip and a short writing line.

    The settings group "Writing" used to carry the snippets icon and looked like
    a second way to them.
    """
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    # shaft as a parallelogram from top right to bottom left.
    a, b = (s * .70, s * .14), (s * .86, s * .30)
    c, e = (s * .36, s * .80), (s * .20, s * .64)
    _stroke(d, [a, b, c, (s * .15, s * .85), e, a], w, ink, closed=True)
    _stroke(d, [(s * .60, s * .24), (s * .76, s * .40)], w * .85, ink)
    _stroke(d, [(s * .52, s * .86), (s * .86, s * .86)], w * .85, ink)
    return _done(im, size)


def tools(size, color=MUTED):
    """Tools: four small fields, like a toolbox seen from above."""
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    lo, hi, mid, gap = s * BOX[0], s * BOX[1], s * .5, s * .06
    for x0, x1 in ((lo, mid - gap), (mid + gap, hi)):
        for y0, y1 in ((lo, mid - gap), (mid + gap, hi)):
            d.rounded_rectangle((x0, y0, x1, y1), radius=s * .08, outline=ink, width=w)
    return _done(im, size)


def keyboard(size, color=MUTED):
    """App and shortcuts: flat keyboard with key dots and space bar."""
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    lo, hi = s * BOX[0], s * BOX[1]
    d.rounded_rectangle((lo, s * .25, hi, s * .75), radius=s * .10, outline=ink, width=w)
    for x in (.30, .43, .57, .70):
        _dot(d, s * x, s * .41, w * .5, ink)
    _stroke(d, [(s * .36, s * .59), (s * .64, s * .59)], w * .85, ink)
    return _done(im, size)


def book(size, color=MUTED):
    """Own words: an open book."""
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    lo, hi, mid = s * BOX[0], s * BOX[1], s * .5
    _stroke(d, [(mid, s * .30), (mid - s * .10, s * .24), (lo, s * .24), (lo, s * .76),
                (mid - s * .10, s * .76), (mid, s * .82)], w, ink)
    _stroke(d, [(mid, s * .30), (mid + s * .10, s * .24), (hi, s * .24), (hi, s * .76),
                (mid + s * .10, s * .76), (mid, s * .82)], w, ink)
    _stroke(d, [(mid, s * .30), (mid, s * .82)], w * .85, ink)
    return _done(im, size)


def undo(size, color=MUTED):
    """Undo: an arc with an arrow head pointing left."""
    im, d = _canvas(size)
    s, w, ink = size * SS, _width(size), _rgba(color)
    d.arc((s * .26, s * .30, s * .84, s * .80), start=-90, end=90, fill=ink, width=w)
    _stroke(d, [(s * .55, s * .80), (s * .30, s * .80)], w, ink)
    _stroke(d, [(s * .55, s * .30), (s * .20, s * .30)], w, ink)
    _stroke(d, [(s * .33, s * .17), (s * .20, s * .30), (s * .33, s * .43)], w, ink)
    return _done(im, size)


ICONS = {"search": search, "star": star, "undo": undo, "pen": pen, "tools": tools,
         "keyboard": keyboard, "book": book, "calc": calculator, "snippets": blocks, "settings": gear,
         "ai": ai, "translate": translate, "sun": sun, "moon": moon,
         "plus": plus}
for _name in ("trash", "copy", "insert", "check", "up", "down", "power", "close", "back"):
    ICONS[_name] = lambda size, color=MUTED, kind=_name: action(size, color, kind)
