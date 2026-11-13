"""The suggestion card's styles side by side, as one picture.

    python tools/card_variants.py [out.png]

Rows are typing situations, columns the styles in overlay.CARD_STYLES, each on
a light and a dark page. On Windows the pictures use the real fonts; elsewhere
Inter stands in for Segoe UI and the Windows API is stubbed, so widths differ
by a pixel or two. Everything is drawn at twice its size.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageFont

if sys.platform != "win32":
    import ctypes
    from unittest import mock
    ctypes.windll = mock.MagicMock()
    ctypes.WINFUNCTYPE = ctypes.CFUNCTYPE
    sys.modules.setdefault("mora.win.target", mock.MagicMock())

from mora.ui import notch_render, overlay  # noqa: E402

INTER = "/usr/share/fonts/opentype/inter/Inter-%s.otf"


def _page_font(size: int):
    for path in (r"C:\Windows\Fonts\segoeui.ttf", INTER % "Regular"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


if sys.platform != "win32":
    notch_render._font = lambda size, semibold: ImageFont.truetype(
        INTER % ("SemiBold" if semibold else "Regular"), size)

ROWS = [
    ("Wort", "Danke für die schnelle Antw", "Antwort", 4, {}),
    ("Tippfehler", "Ich habe es erhlat", "erhalten", 3, {"fix": True}),
    ("nächstes Wort", "Vielen Dank für deine ", "Hilfe", 0, {"next_word": True}),
    ("Wendung", "Mit freund", "freundlichen Grüßen", 6, {"take": 12}),
    ("Alternativen", "Bis mor", "morgen", 3, {"alts": ("Montag", "morgens")}),
]
STYLES = ("capsule", "slim", "minimal", "paper")
TITLES = {"capsule": "A  Kapsel (heute)", "slim": "B  Schlank", "minimal": "C  Nur das Wort",
          "paper": "D  Papier"}
PAGE_PX = 15            # page text, about 11 pt at 100 %


def cell(text: str, word: str, keep: int, dark: bool, kw: dict, size: tuple[int, int],
         page_px: int = PAGE_PX, scale: float = 1.0) -> Image.Image:
    img = Image.new("RGB", size, (30, 30, 30) if dark else (255, 255, 255))
    d = ImageDraw.Draw(img)
    font = _page_font(page_px)
    fg = (228, 228, 228) if dark else (26, 26, 26)
    ascent, descent = font.getmetrics()
    lh = ascent + descent
    x, y = round(14 * scale), size[1] - lh - round(10 * scale)
    d.text((x, y), text, font=font, fill=fg)
    caret = x + d.textlength(text, font=font)
    d.line((caret, y + 1, caret, y + lh - 1), fill=fg, width=max(1, round(scale)))
    typed = text[len(text) - keep:] if keep else ""
    word_x = caret - d.textlength(typed, font=font)
    font_px = overlay.card_font_px(lh, scale, overlay.card_style())
    pic, wx = overlay.render_card(word, keep, font_px, dark, **kw)
    left, top, _ = overlay.place_card(int(word_x), y, lh, pic.size, wx, (0, 0) + size)
    base = img.convert("RGBA")
    base.alpha_composite(pic, (left, max(0, top)))
    return base.convert("RGB")


def board(zoom: int = 2) -> Image.Image:
    """The styles below one another (readable on a phone), drawn at `zoom` x."""
    z = zoom
    cw, ch, gap, head, label = 300 * z, 58 * z, 6 * z, 40 * z, 100 * z
    block = head + len(ROWS) * (ch + gap) + 10 * z
    w = label + 2 * cw + gap + 12 * z
    out = Image.new("RGB", (w, len(STYLES) * block + 8 * z), (236, 236, 240))
    d = ImageDraw.Draw(out)
    title, small = _page_font(16 * z), _page_font(12 * z)
    for si, name in enumerate(STYLES):
        overlay.set_card_style(name)
        top = si * block
        d.text((10 * z, top + 12 * z), TITLES[name], font=title, fill=(20, 20, 20))
        for ri, (lab, text, word, keep, kw) in enumerate(ROWS):
            y0 = top + head + ri * (ch + gap)
            d.text((10 * z, y0 + ch // 2 - 7 * z), lab, font=small, fill=(90, 90, 96))
            for di, dark in enumerate((False, True)):
                out.paste(cell(text, word, keep, dark, kw, (cw, ch), PAGE_PX * z, float(z)),
                          (label + di * (cw + gap), y0))
    overlay.set_card_style("capsule")
    return out


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs" / "screenshots" / "card-variants.png"
    board().save(target)
    print(target)
