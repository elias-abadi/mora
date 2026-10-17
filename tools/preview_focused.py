"""Render the focused interface (writing help + AI revision) to PNGs, off screen.

    python tools/preview_focused.py [output folder]

No hooks, no network, disposable profile. The window is placed far outside the
visible desktop, so it never covers or takes the user's work.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from mora.settings import DEFAULTS
from mora.ui import glyphs
from mora.ui.control_center import ControlCenter
from tools.capture_preview import capture

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "docs" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)


class FakeLocal:
    ready = True

    def snapshot(self):
        return {"ready": True, "corrections": 42, "changed": 7, "ms_correct_avg": 81.0, "ms_dist_avg": 28.0}


class Preview(ControlCenter):
    def _passive(self, passive):
        pass

    def _maybe_collapse(self, event=None):
        pass

    def _place(self, w, h):
        super()._place(w, h)
        self.root.geometry(f"{w}x{h}+-6000+-6000")

    def _poll(self):
        self.error = None
        self.views = {}
        try:
            self.local_ai = FakeLocal()
            self.ui.set("access_mode", "keyboard")
            for theme in ("light", "dark"):
                self.scale = 1.5
                self.icon_photos.clear()
                self.card_photos.clear()
                self._set_theme(theme)
                for mode in ("search", "settings", "writing", "ai", "appearance", "words", "working"):
                    self.show(mode)
                    shot = capture(self.root).convert("RGBA")
                    shot.putalpha(glyphs._hard_mask(*shot.size, self.p(14)))
                    shot.save(OUT / f"mora-focused-{mode}-{theme}.png")
                    self.views[f"{mode}-{theme}"] = shot
            self.board()
        except Exception as exc:
            self.error = exc
        finally:
            self.root.destroy()

    def show(self, mode):
        self.set("enabled", True)
        self._settings_page = "home"
        self._word_page = None
        if mode in ("writing", "ai", "appearance", "words"):
            self._open_settings_page(mode)
        elif mode == "working":
            self._show_ai_status("Fixing the selection on this PC…", busy=True)
        else:
            self._open_mode(mode, "")
        import time
        for _ in range(4):           # rounded surfaces paint on <Configure>, after idle
            self.root.update()
            time.sleep(0.03)

    def board(self):
        names = [("search", "Home"), ("settings", "Settings"), ("ai", "AI")]
        board = Image.new("RGB", (1584, 1240), "#E9E9EF")
        draw = ImageDraw.Draw(board)
        title = ImageFont.truetype("C:/Windows/Fonts/seguisb.ttf", 34)
        caption = ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", 18)
        draw.text((42, 28), "mora · local AI", font=title, fill="#202024")
        draw.text((42, 77), "Writing help while you type, and a fix for any selection. On this PC.",
                  font=caption, fill="#606068")
        for row, theme in enumerate(("light", "dark")):
            for col, (name, label) in enumerate(names):
                x, y = 42 + col * 513, 154 + row * 560
                draw.text((x, y - 29), f"{label} · {theme}", font=caption, fill="#606068")
                shot = self.views[f"{name}-{theme}"]
                board.paste(shot, (x, y), shot)
        board.save(OUT / "mora-focused-overview.png")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        values = dict(DEFAULTS)
        ui = Preview(values.get, lambda k, v: values.update({k: v}), lambda v: None,
                     base_dir=folder, preview=True, animate=False)
        ui._run()
        if getattr(ui, "error", None):
            raise ui.error
        print("views:", len(ui.views), "->", OUT)
