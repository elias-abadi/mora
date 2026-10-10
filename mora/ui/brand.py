"""mora identity. One silhouette, from the 16 px tray to the brand sheet."""
from functools import lru_cache
from PIL import Image, ImageDraw

NAME = "mora"
PAPER = "#FAFAFC"
INK = "#202024"
MUTED = "#606068"
LINE = "#DEDEE5"
GREEN = "#636363"  # Legacy name retained for existing imports.
SAGE = "#BDBDBD"
MIST = "#EEEEF2"
BLUE = GREEN  # Compatibility with existing consumers.
NIGHT = "#111113"


@lru_cache(maxsize=64)
def _mark(size, color):
    """Vector construction of the approved two-lobe silhouette.

    Shared geometry with branding/mora-mark.svg; no reference-image background.
    """
    s = size * 4
    im = Image.new("RGBA", (s, s))
    d = ImageDraw.Draw(im)
    def box(values):
        return tuple(round(v * s) for v in values)
    # Each drop has one square inner corner. Keep a real transparent gap,
    # including one full pixel at small tray sizes.
    left = box((.08, .28, .52, .72))
    right = list(box((.55, .39, .88, .72)))
    right[0] = max(right[0], left[2] + 5)
    d.rounded_rectangle(left, radius=round(.22*s), fill=color)
    d.rectangle((round(.30*s), round(.50*s), left[2], left[3]), fill=color)
    d.rounded_rectangle(right, radius=round(.165*s), fill=color)
    d.rectangle((right[0], round(.555*s), round(.715*s), right[3]), fill=color)
    return im.resize((size, size), Image.Resampling.LANCZOS)


def mark_image(size=64, color=INK):
    return _mark(size, color).copy()


def wave_image(size=64, active=True):
    """Compatibility entry point for existing callers of the old mark."""
    return mark_image(size, INK if active else MUTED)


@lru_cache(maxsize=32)
def _icon(active, size):
    # Draw at export resolution: the gentle graphite lighting belongs to
    # the app tile, while the mark stays a flat, recognisable silhouette.
    edge = size * 4
    mask = Image.new("L", (edge, edge))
    bounds = (2, 2, edge - 3, edge - 3)
    ImageDraw.Draw(mask).rounded_rectangle(bounds, radius=edge * .235, fill=255)
    im = Image.new("RGBA", (edge, edge))
    draw = ImageDraw.Draw(im)
    for y in range(edge):
        value = round(48 - 30 * y / max(1, edge - 1))
        draw.line((0, y, edge, y), fill=(value, value, value + 2, 255))
    im.putalpha(mask)
    draw = ImageDraw.Draw(im)
    draw.rounded_rectangle(bounds, radius=edge * .235, outline=(98, 98, 105, 150),
                           width=max(1, round(edge / 256)))
    im.alpha_composite(mark_image(edge, PAPER if active else "#85858E"))
    return im.resize((size, size), Image.Resampling.LANCZOS)


def icon_image(active=True, size=64):
    return _icon(bool(active), size).copy()


def export_assets(directory=None):
    """Reproducible app assets; runtime and Windows shortcuts use this artwork."""
    from pathlib import Path
    destination = Path(directory) if directory else Path(__file__).resolve().parents[2] / "assets"
    destination.mkdir(parents=True, exist_ok=True)
    mark_image(512).save(destination / "mora-mark.png")
    icon = icon_image(size=512)
    for name in ("mora", "type"):
        icon.save(destination / f"{name}-icon.png")
        icon.save(destination / f"{name}.ico", sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)])


def switch_image(active, width=38, height=22, *, on=GREEN, off=SAGE, knob=PAPER):
    im = Image.new("RGBA", (width * 3, height * 3))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, width * 3 - 1, height * 3 - 1), height * 1.5,
                        fill=on if active else off)
    x = width - height + 3 if active else 3
    d.ellipse((x * 3, 9, (x + height - 6) * 3, (height - 3) * 3), fill=knob)
    return im.resize((width, height), Image.Resampling.LANCZOS)


if __name__ == "__main__":
    export_assets()
