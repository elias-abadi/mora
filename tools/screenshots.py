"""Capture the real notch-off UI with disposable data; no hooks or network."""
from pathlib import Path
import tempfile

from PIL import Image, ImageDraw, ImageFont

from mora.ui import glyphs
from tools.capture_preview import capture
from mora.ui.control_center import ControlCenter
from mora.settings import DEFAULTS

OUTPUT = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
OUTPUT.mkdir(parents=True, exist_ok=True)


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


class KeyboardPreview(ControlCenter):
    def _passive(self, passive):
        pass

    def _maybe_collapse(self, event=None):
        pass

    def _poll(self):
        self.error = None
        self.views = {}
        try:
            self.ui.set("access_mode", "keyboard")
            self.snippets.add("A quick follow-up", ";follow", "Thanks for your time. Here are the next steps.", favorite=True)
            self.snippets.add("Meeting notes", ";notes", "A short recap of what we discussed.")
            self._open_mode("search")
            for theme in ("light", "dark"):
                self._set_theme(theme)
                for scale in (1, 1.25, 1.5, 2):
                    self.scale = scale
                    self.icon_photos.clear()
                    self.card_photos.clear()
                    for mode in ("search", "settings", "writing", "tools", "appearance", "words",
                                 "snippets", "editor", "calc", "ai", "translate", "empty", "paused"):
                        self.show(mode)
                        self.verify(mode)
                        if scale == 1.5:
                            shot = capture(self.root).convert("RGBA")
                            shot.putalpha(glyphs._hard_mask(*shot.size, self.p(14)))
                            shot.save(OUTPUT / f"mora-keyboard-{mode}-{theme}.png")
                            self.views[f"{mode}-{theme}"] = shot
            self.board()
            print("26 native notch-off views; 104 layout checks passed (both themes, 100–200% DPI).")
        except Exception as exc:
            self.error = exc
        finally:
            self.root.destroy()

    def show(self, mode):
        self.set("enabled", mode != "paused")
        self._settings_page = "home"
        self._word_page = None
        if mode == "editor":
            self._open_editor(self.snippets.all()[0].id)
        elif mode in ("writing", "tools", "appearance", "words"):
            self._open_settings_page(mode)
        elif mode == "ai":
            self._show_ai_status("Checking grammar and phrasing…", busy=True)
        elif mode == "translate":
            self._show_translate_status("Select text in any app, then use the translation shortcut.")
        elif mode in ("empty", "paused"):
            self._open_mode("search", "xyz-no-results" if mode == "empty" else "")
        else:
            self._open_mode(mode, "128 × 3.5" if mode == "calc" else "")
        self.root.update()

    def verify(self, mode):
        detail = (self.ui.get("theme"), self.scale, mode)
        if mode in ("search", "settings", "writing", "tools", "appearance", "words", "snippets", "empty", "paused"):
            viewport = self.list_viewport
            assert viewport.winfo_height() >= min(5, max(1, len(self.items))) * self._row_pixels(), (detail, "viewport")
            assert viewport.winfo_rooty() + viewport.winfo_height() <= self.footer.winfo_rooty(), (detail, "footer")
            for label in descendants(self.list_frame):
                if label.winfo_class() == "Label" and label.winfo_ismapped():
                    assert label.winfo_height() >= label.winfo_reqheight(), (detail, label.cget("text"), "text clipped")
            if mode in ("search", "paused"):
                assert self.hint.winfo_rootx() + self.hint.winfo_width() <= self._workspace_pause.winfo_rootx(), (detail, "placeholder")
        if mode == "editor":
            button = self._snippet_save
            assert button.winfo_ismapped(), (detail, "save hidden")
            assert button.winfo_rooty() + button.winfo_height() < self.body.winfo_rooty() + self.body.winfo_height(), (detail, "save clipped")

    def board(self):
        board = Image.new("RGB", (1584, 1150), "#E9E9EF")
        draw = ImageDraw.Draw(board)
        title = ImageFont.truetype("C:/Windows/Fonts/seguisb.ttf", 34)
        caption = ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", 18)
        draw.text((42, 28), "mora · Compact tools", font=title, fill="#202024")
        draw.text((42, 77), "Writing tools within reach.", font=caption, fill="#606068")
        for name, x, y, label in (
            ("search-light", 42, 154, "Tools"),
            ("settings-light", 555, 154, "Settings"),
            ("snippets-light", 1068, 154, "Snippets"),
            ("search-dark", 42, 700, "Dark theme"),
            ("writing-dark", 555, 700, "Writing options"),
            ("calc-dark", 1068, 700, "Calculator"),
        ):
            draw.text((x, y - 29), label, font=caption, fill="#606068")
            shot = self.views[name]
            board.paste(shot, (x, y), shot)
        board.save(OUTPUT / "mora-keyboard-overview.png")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        values = dict(DEFAULTS)
        ui = KeyboardPreview(values.get, lambda k, v: values.update({k: v}), lambda v: None,
                             base_dir=folder, preview=True, animate=False)
        ui._run()
        if getattr(ui, "error", None):
            raise ui.error
        if len(getattr(ui, "views", {})) != 26:
            raise RuntimeError("Not every view was captured")
