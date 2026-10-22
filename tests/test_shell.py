"""Tray flyout and app window (ui/shell.py, flyout.py, app_window.py).

Placement and colours are pure and tested without a screen. The UI tests
build the real flyout and window with disposable data and show them without
activation (win11.show_quietly) - they never take the user's focus and
install no hook and no tray icon.
"""
import datetime as dt
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from mora.ui import fluent, flyout, win11
from mora.ui.screens import Rect
from mora.ui.usage import DailyUsage

MONITOR = Rect(0, 0, 1920, 1080)


class TestAnchor(unittest.TestCase):
    def test_bottom_taskbar_tray_icon_right(self):
        work = Rect(0, 0, 1920, 1032)
        x, y = win11.anchor_flyout((1800, 1056), (360, 274), MONITOR, work, "bottom")
        self.assertEqual(y, 1032 - 274 - 12)          # just above the taskbar
        self.assertEqual(x + 360, 1920 - 12)          # clamped to the right edge

    def test_bottom_taskbar_icon_in_the_middle_centres(self):
        work = Rect(0, 0, 1920, 1032)
        x, _ = win11.anchor_flyout((960, 1056), (360, 274), MONITOR, work, "bottom")
        self.assertEqual(x, 960 - 180)

    def test_edge_follows_from_the_work_area(self):
        size = (360, 274)
        top = win11.anchor_flyout((1800, 20), size, MONITOR, Rect(0, 48, 1920, 1080))
        self.assertEqual(top[1], 48 + 12)
        left = win11.anchor_flyout((20, 900), size, MONITOR, Rect(60, 0, 1920, 1080))
        self.assertEqual(left[0], 60 + 12)
        right = win11.anchor_flyout((1900, 900), size, MONITOR, Rect(0, 0, 1860, 1080))
        self.assertEqual(right[0], 1860 - 360 - 12)
        self.assertLessEqual(right[1] + 274, 1080 - 12)

    def test_auto_hidden_taskbar_keeps_clear_of_its_strip(self):
        bar = Rect(0, 1032, 1920, 1080)
        _, y = win11.anchor_flyout((1800, 1070), (360, 274), MONITOR, MONITOR, "bottom", bar)
        self.assertEqual(y, 1032 - 274 - 12)

    def test_second_monitor_with_negative_coordinates(self):
        monitor = Rect(-2560, -200, 0, 1240)
        work = Rect(-2560, -200, 0, 1192)
        x, y = win11.anchor_flyout((-100, 1220), (540, 411), monitor, work)
        self.assertGreaterEqual(x, work.left)
        self.assertLessEqual(x + 540, work.right)
        self.assertEqual(y, 1192 - 411 - 12)

    def test_never_outside_a_small_work_area(self):
        work = Rect(0, 0, 300, 200)
        x, y = win11.anchor_flyout((290, 190), (360, 274), Rect(0, 0, 300, 240), work, "bottom")
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)


class TestFlyoutLayout(unittest.TestCase):
    def test_tiles_fit_and_do_not_overlap(self):
        for scale in (1.0, 1.25, 1.5, 2.0):
            g = flyout.layout(scale)
            boxes = g["tiles"]
            self.assertEqual(len(boxes), len(flyout.TILES))
            for x, y, w, h in boxes:
                self.assertGreater(x, 0)
                self.assertLess(x + w, g["width"])
                self.assertLess(y + h, g["footer_top"])
            for i, a in enumerate(boxes):
                for b in boxes[i + 1:]:
                    overlap = (a[0] < b[0] + b[2] and b[0] < a[0] + a[2]
                               and a[1] < b[1] + b[3] and b[1] < a[1] + a[3])
                    self.assertFalse(overlap, (scale, a, b))
            self.assertGreater(g["height"], g["footer_top"])

    def test_scales_with_dpi(self):
        self.assertEqual(flyout.layout(2.0)["width"], 2 * flyout.layout(1.0)["width"])


class TestColours(unittest.TestCase):
    def test_text_contrast_on_every_surface(self):
        for mode in ("light", "dark"):
            theme = fluent.theme(mode)
            for surface in (theme.BG, theme.CARD, theme.FOOTER, theme.CONTROL, theme.SELECTED):
                self.assertGreaterEqual(fluent.contrast(theme.TEXT, surface), 4.5, (mode, surface))
                self.assertGreaterEqual(fluent.contrast(theme.MUTED, surface), 4.5, (mode, surface))
            self.assertGreaterEqual(fluent.contrast(theme.ON_ACCENT, theme.ACCENT), 4.5, mode)

    def test_system_accent_keeps_text_readable(self):
        for accent in (("#005FB8", "#60CDFF"), ("#107C10", "#6CCB5F"), ("#C239B3", "#F7A9EE")):
            for mode in ("light", "dark"):
                theme = fluent.theme(mode, accent)
                self.assertGreaterEqual(fluent.contrast(theme.ON_ACCENT, theme.ACCENT), 4.5, (accent, mode))

    def test_too_pale_accent_falls_back(self):
        self.assertEqual(fluent.theme("light", ("#FAFAFA", "#FAFAFA")).ACCENT, fluent.LIGHT.ACCENT)


class TestUsage(unittest.TestCase):
    def test_counts_changes_per_day_and_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "usage.json"
            day = ["2026-10-21"]
            usage = DailyUsage(path, today=lambda: day[0])
            usage.sample({"corrections": 2, "completions": 1, "saved_keys": 5})
            usage.sample({"corrections": 5, "completions": 1, "saved_keys": 9})
            self.assertEqual(usage.today()["corrections"], 5)
            day[0] = "2026-10-22"
            usage.sample({"corrections": 6, "completions": 3, "saved_keys": 9})
            self.assertEqual(usage.today(), {"corrections": 1, "completions": 2, "saved_keys": 0,
                                             "undos": 0, "keys": 0})
            self.assertEqual(usage.last_days(7)["corrections"], 6)
            self.assertTrue(usage.save())
            # A new process: its counters start at zero again.
            again = DailyUsage(path, today=lambda: day[0])
            again.sample({"corrections": 3})
            self.assertEqual(again.today()["corrections"], 4)
            self.assertNotIn("teh", path.read_text(encoding="utf-8"))

    def test_old_days_are_dropped(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "usage.json"
            day = ["2026-08-01"]
            usage = DailyUsage(path, today=lambda: day[0])
            usage.sample({"corrections": 1})
            day[0] = (dt.date(2026, 8, 1) + dt.timedelta(days=40)).isoformat()
            usage.sample({"corrections": 2})
            usage.save()
            self.assertNotIn("2026-08-01", path.read_text(encoding="utf-8"))

    def test_broken_file_starts_empty(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "usage.json"
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(DailyUsage(path).today()["corrections"], 0)


def _preview(folder):
    from tools.shell_preview import build
    return build(folder)


class TestShellValues(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        from tools.shell_preview import PreviewCentre
        from mora.settings import DEFAULTS
        from mora.ui.shell import Shell
        self.settings = dict(DEFAULTS)
        self.centre = PreviewCentre(folder.name, self.settings)
        self.languages = []
        self.shell = Shell(self.centre, get_setting=self.settings.get,
                           set_setting=lambda k, v: self.settings.__setitem__(k, v) or True,
                           change_language=self.languages.append, on_quit=lambda: None, preview=True)

    def test_migration_turns_the_notch_off_once(self):
        self.centre.ui.set("access_mode", "notch")
        self.shell.migrate()
        self.assertEqual(self.centre.ui.get("access_mode"), "keyboard")
        self.centre.ui.set("access_mode", "notch")          # the user wants it back
        self.shell.migrate()
        self.assertEqual(self.centre.ui.get("access_mode"), "notch")

    def test_language_modes(self):
        self.shell.change("language_mode", "de")
        self.assertFalse(self.settings["auto_language"])
        self.assertEqual(self.settings["language"], "de")
        self.assertEqual(self.shell.language_mode(), "de")
        self.shell.change("language_mode", "auto")
        self.assertTrue(self.settings["auto_language"])
        self.assertEqual(self.settings["language"], "de")   # auto keeps the current language

    def test_notch_tab_maps_to_access_mode(self):
        self.shell.change("notch_tab", True)
        self.assertEqual(self.centre.ui.get("access_mode"), "notch")
        self.assertTrue(self.shell.value("notch_tab"))
        self.shell.change("notch_tab", False)
        self.assertEqual(self.centre.ui.get("access_mode"), "keyboard")

    def test_state_text(self):
        self.assertEqual(self.shell.state_text(), "On")
        self.settings["enabled"] = False
        self.assertEqual(self.shell.state_text(), "Paused")


class TestTray(unittest.TestCase):
    def test_click_opens_the_flyout_and_menu_opens_the_window(self):
        from mora.ui import tray
        created = {}

        class FakeIcon:
            def __init__(self, name, image, title, menu):
                created["menu"] = menu

            def run(self):
                pass

        calls = []
        with patch.object(tray.pystray, "Icon", FakeIcon):
            tray.start_tray(lambda k: True, lambda k, v: None, lambda c: None, lambda: "",
                            lambda: None, on_open=lambda: calls.append("open"),
                            on_flyout=lambda: calls.append("flyout"))
        menu = created["menu"]
        menu(None)                                  # what a left click does
        self.assertEqual(calls, ["flyout"])
        visible = [str(item.text) for item in menu.items if item.visible]
        self.assertIn("Open mora", visible)
        self.assertIn("Quit mora", visible)


class TestUi(unittest.TestCase):
    """Real Tk windows, shown without activation."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.shell, self.root = _preview(folder.name)
        self.addCleanup(self.root.destroy)

    def test_flyout_opens_fast_and_switches(self):
        fly = self.shell.flyout
        fly.force_mode, fly.force_scale = "light", 1.0
        fly.show(focus=False)
        self.root.update()
        self.assertTrue(fly.visible)
        self.assertLess(fly.last_show_ms, 100)
        before = self.shell.get("autocorrect")
        fly._activate(("tile", 0))
        self.assertEqual(self.shell.get("autocorrect"), not before)
        fly._activate(("tile", 5))                 # pause
        self.assertFalse(self.shell.get("enabled"))
        self.assertEqual(self.shell.state_text(), "Paused")
        fly._activate(("tile", 3))                 # auto -> German
        self.assertEqual(self.shell.language_mode(), "de")
        fly.hide()
        self.assertFalse(fly.visible)
        self.assertEqual(self.root.nametowidget(str(fly.window)).state(), "withdrawn")

    def test_tray_click_while_open_closes(self):
        fly = self.shell.flyout
        fly.force_mode, fly.force_scale = "dark", 1.0
        fly.show(focus=False)
        fly.hide(by_focus=True)                    # the click took the focus away first
        self.shell._toggle_flyout()                # ... then arrives as a click
        self.assertFalse(fly.visible)
        fly.hidden_at = time.monotonic() - 5
        with patch.object(fly, "show", lambda **kw: setattr(fly, "visible", True)):
            self.shell._toggle_flyout()
        self.assertTrue(fly.visible)

    def test_every_page_lays_out_its_controls(self):
        from mora.ui.app_window import PAGES, AppWindow, _Card
        window = AppWindow(self.shell)
        self.shell.window = window
        for scale in (1.0, 1.5):
            window.force_scale = scale
            if window.window is not None:
                window.rebuild()
            for page, _title, _icon in PAGES:
                window.show(page, focus=False)
                self.root.update()
                cards = [w for w in window.body.winfo_children() if isinstance(w, _Card)]
                self.assertTrue(cards, page)
                for card in cards:
                    width = card.winfo_width()
                    self.assertLessEqual(width, window.canvas.winfo_width() + 1, page)
                    if card.control is not None:
                        x, _ = card.coords(card._control_item)
                        self.assertLessEqual(x, width, (page, scale))
                        self.assertGreater(x - card.control.winfo_reqwidth(), 0, (page, scale))
        window.hide()

    def test_window_switch_changes_the_setting(self):
        from mora.ui.app_window import AppWindow
        from mora.ui.fluent import Switch
        window = AppWindow(self.shell)
        window.force_scale = 1.0
        window.show("writing", focus=False)
        self.root.update()

        def switches(widget):
            for child in widget.winfo_children():
                if isinstance(child, Switch):
                    yield child
                yield from switches(child)

        first = next(switches(window.body))       # "Writing assistance"
        first.toggle()
        self.assertFalse(self.shell.get("enabled"))
        first.toggle()
        self.assertTrue(self.shell.get("enabled"))
        window.hide()


if __name__ == "__main__":
    unittest.main()
