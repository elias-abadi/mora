"""Every frame of the island's motions side by side, without Tk.

    python tools/notch_filmstrip.py [output.png]

Rows: open from the resting tab, switch from one message to another, close.
Uses ControlCenter._live_frames itself with a minimal stand-in for the window.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from mora.ui import notch_render
from mora.ui.appearance import LIGHT
from mora.ui.control_center import NOTCH_H, NOTCH_W, ControlCenter
from mora.ui.notch_live import Display

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("notch-filmstrip.png")
SCALE = 1.5


class Stand(ControlCenter):
    """Only what _live_frames needs."""

    def __init__(self):            # noqa: no Tk
        self.scale = SCALE
        self.animate = True
        self._live_pulse = 0
        self._live_cap_hover = False

    @property
    def colors(self):
        return LIGHT

    def _live_without_tab(self):
        return False

    def _live_photo(self, image):
        return image


def strip(frames, label, font):
    w = max(f[0] for f in frames)
    h = max(f[1] for f in frames)
    cell_w, cell_h = w + 16, h + 16
    out = Image.new("RGB", (len(frames) * cell_w + 150, cell_h), "#E9E9EF")
    d = ImageDraw.Draw(out)
    d.text((8, cell_h // 2 - 8), label, fill="#404048", font=font)
    for i, (fw, fh, im) in enumerate(frames):
        x = 150 + i * cell_w + (cell_w - fw) // 2
        out.paste(im.convert("RGB"), (x, 8))
        d.text((150 + i * cell_w + 2, cell_h - 14), str(i + 1), fill="#909098", font=font)
    return out


def main():
    s = Stand()
    font = ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", 13)
    a = Display(kind="ai", text="Improving selection", running=True, number=1)
    b = Display(kind="ai", text="Selection improved", beside="4 words", number=2)
    tab = (s.p(NOTCH_W), s.p(NOTCH_H))
    open_ = s._live_frames(tab, a)
    am = notch_render.measure_display(a, s.p)
    switch = s._live_frames((am.width, am.height), b, without_content_of=a)
    bm = notch_render.measure_display(b, s.p)
    close = s._live_frames((bm.width, bm.height), None, without_content_of=b)
    rows = [strip(open_, "open", font), strip(switch, "switch", font), strip(close, "close", font)]
    width = max(r.width for r in rows)
    board = Image.new("RGB", (width, sum(r.height for r in rows)), "#E9E9EF")
    y = 0
    for r in rows:
        board.paste(r, (0, y))
        y += r.height
    board.save(OUT)
    print(f"{len(open_)} / {len(switch)} / {len(close)} frames -> {OUT}")


if __name__ == "__main__":
    main()
