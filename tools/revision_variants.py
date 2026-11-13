"""The thinking capsule and the revision card, before and after, as one picture.

    python tools/revision_variants.py [out.png]

Left the capsule look, right the quiet look that follows the suggestion card's
style ("paper"), each on a light and a dark page. Elsewhere than on Windows Inter
stands in for Segoe UI (see tools/card_variants.py).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw  # noqa: E402

from tools import card_variants as cv  # noqa: E402  (stubs Windows, picks the fonts)
from mora.ui import overlay, revision_preview as rp  # noqa: E402

BEFORE = "ich wollte fragen ob wir das treffen auf morgen verschieben können weil ich heute noch viel zu tun hab"
AFTER = "Ich wollte fragen, ob wir das Treffen auf morgen verschieben können, weil ich heute noch viel zu tun habe."
Z = 2
PAGE_PX = 15 * Z


def scene(state: str, style, dark: bool, size: tuple[int, int]) -> Image.Image:
    img = Image.new("RGB", size, (30, 30, 30) if dark else (255, 255, 255))
    d = ImageDraw.Draw(img)
    font = cv._page_font(PAGE_PX)
    fg = (228, 228, 228) if dark else (26, 26, 26)
    sel = (38, 79, 120) if dark else (181, 213, 255)
    ascent, descent = font.getmetrics()
    lh = ascent + descent
    text = "weil ich heute noch viel zu tun hab"
    x, y = 14 * Z, size[1] - lh - 12 * Z
    end = x + d.textlength(text, font=font)
    d.rectangle((x, y, end, y + lh), fill=sel)
    d.text((x, y), text, font=font, fill=fg)
    font_px = overlay.card_font_px(lh, float(Z), style)
    tone = dark if style.tone == "page" else None
    kw = dict(font_px=font_px, style=style, background_dark=tone, scale=float(Z))
    area = (0, 0) + size
    if state == "working":
        pic, _, _ = rp.render_revision("working", phase=0.4, **kw)
        left, top = rp.place_inline(int(end), y, lh, pic.size, area)
    elif state == "message":
        pic, _, _ = rp.render_revision("message", title="Nothing to change", **kw)
        left, top = rp.place_inline(int(end), y, lh, pic.size, area)
    else:
        pic, _, _ = rp.render_revision("result", runs=rp.diff_runs(BEFORE, AFTER), **kw)
        left, top = rp.place_result(int(end), y, lh, pic.size, area)
    base = img.convert("RGBA")
    base.alpha_composite(pic, (max(0, left), max(0, top)))
    return base.convert("RGB")


def board() -> Image.Image:
    styles = (("Vorher (Kapsel)", overlay.CAPSULE), ("Neu (Papier)", overlay.CARD_STYLES["paper"]))
    states = (("denkt nach", "working", 62), ("Vorschlag", "result", 170), ("Hinweis", "message", 62))
    cw, gap, head, label = 520 * Z, 6 * Z, 40 * Z, 96 * Z
    block = head + sum(h * Z + gap for _, _, h in states) * 2 + 10 * Z
    out = Image.new("RGB", (label + cw + 12 * Z, len(styles) * block + 8 * Z), (236, 236, 240))
    d = ImageDraw.Draw(out)
    title, small = cv._page_font(16 * Z), cv._page_font(12 * Z)
    for si, (name, style) in enumerate(styles):
        top = si * block
        d.text((10 * Z, top + 12 * Z), name, font=title, fill=(20, 20, 20))
        y = top + head
        for lab, state, h in states:
            for dark in (False, True):
                d.text((10 * Z, y + h * Z // 2 - 7 * Z), lab if not dark else "", font=small, fill=(90, 90, 96))
                out.paste(scene(state, style, dark, (cw, h * Z)), (label, y))
                y += h * Z + gap
    return out


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs" / "screenshots" / "revision-variants.png"
    board().save(target)
    print(target)
