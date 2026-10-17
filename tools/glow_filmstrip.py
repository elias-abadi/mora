"""The island's working glow over one cycle, enlarged, without Tk.

    python tools/glow_filmstrip.py [output.png] [frames]
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

from mora.ui import notch_render
from mora.ui.notch_live import Display
from tools.notch_filmstrip import Stand

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("glow-filmstrip.png")
SHOW = int(sys.argv[2]) if len(sys.argv) > 2 else 8


def main():
    s = Stand()
    pic = Display(kind="ai", text="Improving selection", running=True, number=1)
    n = notch_render.PULSE_FRAMES
    picks = [round(i * n / SHOW) % n for i in range(SHOW)]
    shots = [notch_render.draw(pic, s.colors, "#E9E9EF", s.p, pulse=k) for k in picks]
    w, h = shots[0].size
    zoom = 2
    board = Image.new("RGB", (w * zoom + 20, SHOW * (h * zoom + 10) + 10), "#E9E9EF")
    for i, im in enumerate(shots):
        board.paste(im.resize((w * zoom, h * zoom), Image.Resampling.NEAREST), (10, 10 + i * (h * zoom + 10)))
    board.save(OUT)
    print(f"{n} frames per cycle, showing {SHOW} -> {OUT}")


if __name__ == "__main__":
    main()
