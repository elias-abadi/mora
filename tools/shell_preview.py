"""Screenshots of the tray flyout and the app window - no hook, no tray icon.

    python -m tools.shell_preview            # writes docs/screenshots/mora-shell-*.png

Disposable data in a temporary folder, sample numbers instead of the hook's
counters. Windows are shown without activation (SW_SHOWNOACTIVATE) and
captured with PrintWindow, so the focus stays where the user is typing.
"""
from __future__ import annotations

from concurrent.futures import Future
from pathlib import Path
import queue
import sys
import tempfile
import time

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "screenshots"


class _Words:
    def __init__(self):
        self.dictionary_words = ("Pullrequest", "Zoom-Call", "mora", "Kubernetes", "Liebe", "OAuth")
        self.action = self.request

    def recent_corrections(self):
        return [("wiederrum", "wiederum"), ("teh", "the")]

    def forget_correction(self, _typed):
        pass

    def request(self, _operation, _word):
        done = Future()
        done.set_result(self.dictionary_words)
        return done


class _Phrases:
    def phrases(self):
        return [("Liebe Grüße", 7), ("see you tomorrow", 4)]

    def forget(self, _phrase):
        pass

    def clear(self):
        pass


class PreviewCentre:
    """Just enough of ControlCenter for the shell."""

    def __init__(self, folder, settings):
        from mora.ui.ui_state import UiState
        self.ui = UiState(Path(folder) / "ui_state.json")
        self.settings = settings
        self.commands = queue.Queue()
        self.uncertainty = _Words()
        self.quiet_mode = False

    def _value(self, key):
        if key in ("access_mode", "notch_activity", "bubble_visible"):
            return self.ui.get(key)
        if key == "start_with_windows":
            return True
        return self.settings.get(key)

    def _change(self, key, value):
        if key in ("access_mode", "notch_activity", "bubble_visible"):
            self.ui.set(key, value)
        else:
            self.settings[key] = value

    def _local_ai_summary(self):
        return "On this PC · Ready · 38 ms per word"

    def _phrase_memory(self):
        return _Phrases()


def _rounded(shot, radius):
    mask = Image.new("L", shot.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, shot.width - 1, shot.height - 1), radius=radius, fill=255)
    shot = shot.convert("RGBA")
    shot.putalpha(mask)
    return shot


def build(folder):
    import tkinter as tk
    from mora.settings import DEFAULTS
    from mora.ui.shell import Shell
    settings = dict(DEFAULTS)
    settings.update(learn_phrases=True, commas=False)
    centre = PreviewCentre(folder, settings)
    counters = {"corrections": 47, "completions": 132, "saved_keys": 611, "undos": 3, "keys": 5200}
    shell = Shell(centre, get_setting=settings.get,
                  set_setting=lambda k, v: settings.__setitem__(k, v) or True,
                  change_language=lambda _c: None, on_quit=lambda: None,
                  get_counters=lambda: counters, preview=True)
    from mora.ui import win11
    before = win11.foreground_window()
    root = tk.Tk()
    root.withdraw()
    centre.root, centre.tk = root, tk
    shell.install()
    root.update_idletasks()
    # Creating a Tk root in a freshly started process takes the foreground (to a
    # hidden window): give it back to where the user is working.
    if before and win11.foreground_window() != before:
        win11.bring_to_front(before)
    return shell, root


def main(argv=None):
    from tools.capture_preview import capture
    from mora.ui.app_window import PAGES
    OUTPUT.mkdir(parents=True, exist_ok=True)
    written = []
    timings = []
    with tempfile.TemporaryDirectory() as folder:
        shell, root = build(folder)
        try:
            flyout = shell.flyout
            for mode in ("light", "dark"):
                for scale in (1.0, 1.5):
                    flyout.force_mode, flyout.force_scale = mode, scale
                    flyout.show(focus=False)
                    timings.append(flyout.last_show_ms)
                    root.update()
                    time.sleep(0.15)
                    root.update()
                    shot = _rounded(capture(flyout.window), round(8 * scale))
                    name = OUTPUT / f"mora-shell-flyout-{mode}-{round(scale * 100)}.png"
                    shot.save(name)
                    written.append(name)
                    flyout.hide()
            for mode in ("light", "dark"):
                centre = shell.centre
                centre.ui.set("shell_theme", mode)
                from mora.ui.app_window import AppWindow
                window = shell.window or AppWindow(shell)
                shell.window = window
                window.force_scale = 1.0
                if window.window is not None:
                    window.rebuild()
                for page, _title, _icon in PAGES:
                    window.show(page, focus=False)
                    root.update()
                    time.sleep(0.05)
                    root.update()
                    name = OUTPUT / f"mora-shell-{page}-{mode}.png"
                    capture(window.window).save(name)
                    written.append(name)
                window.hide()
            # One page at 150 % to check the scaling of the window.
            window.force_scale = 1.5
            window.rebuild()
            window.show("overview", focus=False)
            root.update()
            name = OUTPUT / "mora-shell-overview-dark-150.png"
            capture(window.window).save(name)
            written.append(name)
            window.hide()
        finally:
            root.destroy()
    for name in written:
        print(name.relative_to(ROOT))
    print("flyout shown in " + ", ".join(f"{t:.0f} ms" for t in timings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
