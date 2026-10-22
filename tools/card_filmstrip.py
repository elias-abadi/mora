"""The suggestion card and the correction mark, frame by frame, without a hook.

    python tools/card_filmstrip.py [out_dir]

Writes two pictures (default docs/screenshots/):

* card-gallery.png - every kind of card on a light, a dark and an unknown page,
  placed by overlay.place_card over a line of text exactly as on screen
  (typed word, typo repair, capital from the lexicon, next word, phrase, three
  alternatives, 150 % scale, and the card flipped below the line at the top of
  a monitor).
* card-filmstrip.png - the motions as the overlay really produces them: the
  GhostOverlay runs with a stand-in for its window (every _blit is recorded with
  its picture, place and alpha) on a fixed clock. Rows: calm fade-in, typing
  through a word while the suggestion changes width (glide), Tab (dip), the
  correction mark (hold, fade).
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from mora.ui import overlay

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "docs" / "screenshots"
PAGE_FONT = "C:/Windows/Fonts/segoeui.ttf"
LABEL = ImageFont.truetype(PAGE_FONT, 12)


def page(width, height, dark):
    bg = (30, 30, 30) if dark else (255, 255, 255)
    if dark is None:
        bg = (120, 150, 190)            # a coloured page: background unknown
    return Image.new("RGB", (width, height), bg)


def write_line(img, x, y, text, size, dark):
    """Draw a text line; return (caret x, line top, line height) like a caret."""
    font = ImageFont.truetype(PAGE_FONT, size)
    fg = (230, 230, 230) if dark else (20, 20, 20)
    d = ImageDraw.Draw(img)
    ascent, descent = font.getmetrics()
    d.text((x, y), text, font=font, fill=fg)
    caret = x + d.textlength(text, font=font)
    lh = ascent + descent
    d.line((caret, y, caret, y + lh), fill=fg, width=1)
    return caret, y, lh, font


def put_card(img, word_x, line_y, lh, word, keep, dark, scale=1.0, area=None, **kw):
    font_px = overlay.card_font_px(lh, scale)
    pic, wx = overlay.render_card(word, keep, font_px, dark, **kw)
    area = area or (0, 0, img.width, img.height)
    left, top, below = overlay.place_card(int(word_x), line_y, lh, pic.size, wx, area)
    base = img.convert("RGBA")
    base.alpha_composite(pic, (left, top))
    img.paste(base.convert("RGB"))
    return below


def gallery():
    rows = [
        ("typed word", "Thanks, I have rec", "received", 3, {}),
        ("typo repair", "I will recie", "receive", 3, {"fix": True}),
        ("capital from lexicon", "Wir haben einen ter", "Termin", 0, {}),
        ("next word", "Thank you for your ", "help", 0, {"next_word": True}),
        ("phrase, Tab takes 'forward'", "I look for", "forward to hearing", 3, {"take": 7}),
        ("alternatives (dormant)", "See you tom", "tomorrow", 3, {"alts": ("tonight", "Tom")}),
    ]
    themes = ((False, "light page"), (True, "dark page"), (None, "unknown page"))
    col_w, row_h = 470, 74
    board = Image.new("RGB", (150 + col_w * 3, 34 + row_h * (len(rows) + 3)),(233, 233, 239))
    d = ImageDraw.Draw(board)
    for c, (_, name) in enumerate(themes):
        d.text((150 + c * col_w + 8, 10), name, font=LABEL, fill=(60, 60, 70))
    for r, (name, line, word, keep, kw) in enumerate(rows):
        d.text((8, 34 + r * row_h + 40), name, font=LABEL, fill=(60, 60, 70))
        for c, (dark, _) in enumerate(themes):
            tile = page(col_w - 10, row_h - 6, dark)
            caret, y, lh, font = write_line(tile, 14, 38, line, 15, dark)
            typed = "" if line.endswith(" ") else line.split(" ")[-1]
            word_x = caret - ImageDraw.Draw(tile).textlength(typed, font=font)
            put_card(tile, word_x, y, lh, word, keep, dark, **kw)
            board.paste(tile, (150 + c * col_w, 34 + r * row_h))
    # 150 % scale and the flip below the line at the top of a monitor
    r = len(rows)
    d.text((8, 34 + r * row_h + 40), "150 % scale", font=LABEL, fill=(60, 60, 70))
    for c, (dark, _) in enumerate(themes[:2]):
        tile2 = page(col_w - 10, 2 * row_h - 6, dark)
        caret, y, lh, font = write_line(tile2, 14, 62, "Danke für Ihre schnelle Antw", 22, dark)
        put_card(tile2, caret - ImageDraw.Draw(tile2).textlength("Antw", font=font), y, lh,
                 "Antwort", 4, dark, scale=1.5)
        board.paste(tile2, (150 + c * col_w, 34 + r * row_h))
    r += 2
    d.text((8, 34 + r * row_h + 24), "top of the monitor:\nbelow the line", font=LABEL, fill=(60, 60, 70))
    for c, (dark, _) in enumerate(themes):
        tile = page(col_w - 10, row_h - 6, dark)
        caret, y, lh, font = write_line(tile, 14, 4, "Hello wor", 15, dark)
        put_card(tile, caret - ImageDraw.Draw(tile).textlength("wor", font=font), y, lh, "world", 3, dark)
        board.paste(tile, (150 + c * col_w, 34 + r * row_h))
    return board


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Recorder(overlay.GhostOverlay):
    """GhostOverlay without windows: records what each _blit would put on screen."""

    def __init__(self):        # noqa: no window
        self.offer_guard = lambda s: True
        self.on_present = lambda s: None
        self._painted_offer = None
        self.hwnd, self.mark_hwnd = 1, 2
        self._mark = None
        self._visible = False
        self._shown_at = 0.0
        self._last_args = None
        self._fading = False
        self._motion = None
        self._dy = 0
        self._hidden_at = 0.0
        self._glide = None
        self._card_w = 0
        self._surfaces = {}
        self.screen = {}

    def _new_window(self, title):
        return 2

    def _blit(self, hwnd, img, x, y, alpha=255):
        self.screen[hwnd] = (img, x, y, int(alpha))

    def _withdraw(self, hwnd):
        self.screen.pop(hwnd, None)


def frame_of(rec, line, dark=False):
    tile = page(300, 76, dark)
    write_line(tile, 14, 40, line, 15, dark)
    base = tile.convert("RGBA")
    for img, x, y, alpha in rec.screen.values():
        pic = img.copy()
        if alpha < 255:
            pic.putalpha(pic.getchannel("A").point(lambda v: v * alpha // 255))
        base.alpha_composite(pic, (int(x), int(y)))
    return base.convert("RGB")


def filmstrip():
    clock = Clock()
    overlay.time.perf_counter = clock
    overlay.monitor_area = lambda x, y: ((0, 0, 300, 76), 1.0)
    font = ImageFont.truetype(PAGE_FONT, 15)
    probe = ImageDraw.Draw(Image.new("L", (1, 1)))
    lh = sum(font.getmetrics())

    def at(line, typed):
        return int(14 + probe.textlength(line[:len(line) - len(typed)], font=font)), 40, lh

    rows = []
    # 1. after a pause: fade in over 90 ms, then still
    rec = Recorder()
    rec._hidden_at = clock.t - 5
    frames = []
    x, y, h = at("Thanks, I have rec", "rec")
    rec.show_bubble("received", 3, x, y, h, False)
    for _ in range(8):
        frames.append(("%d ms" % round((clock.t - 1000) * 1000), frame_of(rec, "Thanks, I have rec")))
        clock.t += 0.015
        rec.tick()
    rows.append(("calm fade-in", frames))
    # 2. typing through: same place, new suggestions of other widths glide
    rec = Recorder()
    rec._hidden_at = clock.t        # typing: the card was there a moment ago - no fade
    frames = []
    seq =[("Thanks, I have rec", "received", 3), ("Thanks, I have rece", "receiving", 4),
           ("Thanks, I have recei", "receive", 5)]
    for line, word, keep in seq:
        x, y, h = at(line, line.split(" ")[-1])
        rec.show_bubble(word, keep, x, y, h, False)
        for k in range(4 if word != "received" else 1):
            frames.append(("%s +%d ms" % (line.split(" ")[-1], k * 30), frame_of(rec, line)))
            clock.t += 0.030
            rec.tick()
    rows.append(("typing, width glides", frames))
    # 3. Tab: the card settles into the text and dissolves (70 ms)
    frames = []
    rec.accept()
    rec.hide()
    for k in range(6):
        frames.append(("Tab +%d ms" % round(k * 15), frame_of(rec, "Thanks, I have recei")))
        clock.t += 0.015
        rec.tick()
    rows.append(("Tab: dip", frames))
    # 4. correction mark: holds 350 ms, fades over 1150 ms
    rec = Recorder()
    frames = []
    line = "I will receive "
    x0 = 14 + probe.textlength("I will ", font=font)
    w = probe.textlength("receive", font=font)
    start = clock.t
    rec.show_mark(int(x0), 40 + lh - max(2, lh // 8), int(w), lh)
    for ms in (0, 300, 500, 800, 1100, 1400, 1520):
        clock.t = start + ms / 1000
        rec.tick()
        frames.append(("%d ms" % ms, frame_of(rec, line)))
    rows.append(("correction mark", frames))

    cell_w, cell_h = 310, 100
    width = 170 + max(len(f) for _, f in rows) * cell_w
    board = Image.new("RGB", (width, len(rows) * cell_h + 10), (233, 233, 239))
    d = ImageDraw.Draw(board)
    for r, (name, frames) in enumerate(rows):
        d.text((8, r * cell_h + 40), name, font=LABEL, fill=(60, 60, 70))
        for i, (label, im) in enumerate(frames):
            board.paste(im, (170 + i * cell_w, r * cell_h + 8))
            d.text((170 + i * cell_w + 2, r * cell_h + 86), label, font=LABEL, fill=(110, 110, 120))
    return board


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    gallery().save(OUT / "card-gallery.png")
    filmstrip().save(OUT / "card-filmstrip.png")
    print("->", OUT / "card-gallery.png", OUT / "card-filmstrip.png")


if __name__ == "__main__":
    main()
