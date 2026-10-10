"""Hover timing, focus and dismissal through the real Tk control centre."""
from unittest.mock import patch

from mora.ui import glyphs
from mora.ui.control_center import KEY_COLOR, NOTCH_H, NOTCH_ICONS, NOTCH_W
from test_control_center import UiCase
from mora.ui.screens import Rect


class Notch(UiCase):
    def test_resting_notch_is_a_top_edge_tab_with_status_dash(self):
        image = glyphs.notch_tab(NOTCH_W, NOTCH_H, fill="#EAF0EC",
                                 border="#DDE3DF", ink="#365F4B",
                                 key=KEY_COLOR)

        self.assertEqual(image.size, (44, 8))
        self.assertEqual(image.getpixel((0, 0)), (221, 227, 223),
                         "the straight top meets the screen edge")
        self.assertEqual(image.getpixel((0, NOTCH_H - 1)), (255, 0, 254),
                         "only the lower corners are rounded")
        self.assertEqual(image.getpixel((NOTCH_W // 2, NOTCH_H // 2)),
                         (54, 95, 75), "the green status line stays visible")

    def test_notch_bitmap_is_cached_but_callers_get_safe_copies(self):
        glyphs._notch_tab.cache_clear()
        first = glyphs.notch_tab(NOTCH_W, NOTCH_H)
        before = glyphs._notch_tab.cache_info()
        second = glyphs.notch_tab(NOTCH_W, NOTCH_H)
        after = glyphs._notch_tab.cache_info()
        self.assertEqual(after.hits, before.hits + 1)
        self.assertIsNot(first, second)

    def test_shortcut_opens_panel_from_hover_toolbar(self):
        from mora.ui.control_center import ControlCenter
        def body(ui):
            ui.ui.set("access_mode", "notch")
            ui.stage = "bar"
            ui._render()
            ui.commands.put(("toggle", ""))
            ui.animate = False
            with patch.object(ui.root, "after", return_value=None):
                ControlCenter._poll(ui)
            self.assertEqual(ui.stage, "panel")
            self.assertEqual(ui.mode, "search")
        self.drive(body)

    def test_black_notch_and_panels_are_opaque(self):
        def body(ui):
            ui.ui.set("access_mode", "notch")
            for stage, opacity in (("dot", 1.0), ("bar", 1.0), ("panel", 1.0)):
                ui.stage = stage
                ui.animate = False
                ui._render()
                self.assertAlmostEqual(float(ui.root.attributes("-alpha")), opacity, places=2)
        self.drive(body)

    def test_drawer_orders_snippets_translation_ai_calc_settings_and_close(self):
        seen = []
        def body(ui):
            ui.ui.set("access_mode", "notch")
            ui.stage = "bar"
            ui.animate = False
            ui._render()
            seen.append((ui._visible_notch_icons(), ui._size()))
            ui._change("calculator_enabled", False)
            seen.append((ui._visible_notch_icons(), ui._size()))
        self.drive(body)
        self.assertEqual(NOTCH_ICONS,
                         ("snippets", "translate", "ai", "calc", "settings"))
        self.assertEqual(seen, [
            (["snippets", "translate", "ai", "calc", "settings"], (156, 30)),
            (["snippets", "translate", "ai", "settings"], (132, 30)),
        ])

    def test_hover_uses_prepared_frames_and_grows_from_the_centre(self):
        seen = []
        def body(ui):
            ui.ui.set("access_mode", "notch")
            ui.stage = "dot"
            ui.animate = False
            ui._render()  # primes all frames before the pointer arrives
            normal = ui._geometry
            with patch("mora.ui.glyphs.notch_tab", side_effect=AssertionError("PIL draw during hover")):
                ui._hover_handle(True)
                grown = ui._geometry
                ui._hover_handle(False)
                rested = ui._geometry
            seen.append((normal, grown, rested))
        self.drive(body)
        normal, grown, rested = seen[0]
        self.assertEqual(grown[0] - normal[0], 2)
        self.assertEqual(grown[1] - normal[1], 2)
        self.assertEqual(grown[2] + grown[0] // 2, normal[2] + normal[0] // 2)
        self.assertEqual(rested, normal)

    def test_choosing_notch_enables_hidden_grip_and_hide_remains_available(self):
        seen = []
        def body(ui):
            ui.ui.set("bubble_visible", False)
            ui._change("access_mode", "notch")
            self.assertTrue(ui.ui.get("bubble_visible"))
            ui._open_mode("settings", "Access point")
            self.assertEqual(ui.items[0].action, "cycle:access_mode")
            ui._change("bubble_visible", False)
            self.assertEqual(ui.root.state(), "withdrawn")
            ui._follow_notch()
            self.assertEqual(ui.root.state(), "withdrawn")
            seen.append(True)
        self.drive(body)
        self.assertEqual(seen, [True])

    def test_dwell_leave_and_explicit_panel(self):
        seen = []

        def body(ui):
            ui.ui.set("access_mode", "notch")
            ui.ui.set("bubble_visible", True)
            with patch("mora.ui.screens.work_area", return_value=Rect(-1920, 0, 0, 1040)), \
                 patch("mora.ui.screens.dpi_scale", return_value=1), \
                 patch.object(ui.root, "winfo_pointerxy", return_value=(-960, 1)) as pointer, \
                 patch("mora.ui.control_center.time.monotonic", return_value=1.0) as clock, \
                 patch.object(ui, "_raise") as activate:
                ui._follow_notch()
                self.assertEqual(ui.stage, "dot")
                clock.return_value = 1.2
                ui._follow_notch()
                self.assertEqual(ui.stage, "dot")
                clock.return_value = 1.3
                ui._follow_notch()
                self.assertEqual(ui.stage, "bar")
                activate.assert_not_called()
                self.assertEqual(ui._geometry, (156, 30, -1038, 0))
                pointer.return_value = (-960, 25)
                ui._follow_notch()
                self.assertEqual(ui.stage, "bar")
                pointer.return_value = (-500, 300)
                ui._follow_notch()
                clock.return_value = 1.9
                ui._follow_notch()
                self.assertEqual(ui.stage, "dot")
                ui._open_mode("snippets")
                clock.return_value = 3
                ui._follow_notch()
                self.assertEqual(ui.stage, "panel")
                self.assertEqual(ui._geometry[3], 0)
                seen.append(True)
        self.drive(body)
        self.assertEqual(seen, [True])

    def test_hidden_stays_hidden_and_escape_requires_leaving_edge(self):
        seen = []

        def body(ui):
            ui.ui.set("access_mode", "notch")
            with patch("mora.ui.screens.work_area", return_value=Rect(0, 0, 1920, 1040)), \
                 patch("mora.ui.screens.dpi_scale", return_value=1), \
                 patch.object(ui.root, "winfo_pointerxy", return_value=(960, 1)) as pointer, \
                 patch("mora.ui.control_center.time.monotonic", return_value=1.0) as clock:
                ui.ui.set("bubble_visible", False)
                ui._follow_notch()
                self.assertEqual(ui.root.state(), "withdrawn")
                ui.ui.set("bubble_visible", True)
                ui._follow_notch()
                clock.return_value = 1.3
                ui._follow_notch()
                self.assertEqual(ui.stage, "bar")
                ui._collapse()
                clock.return_value = 2
                ui._follow_notch()
                self.assertEqual(ui.stage, "dot")
                pointer.return_value = (960, 300)
                ui._follow_notch()
                pointer.return_value = (960, 1)
                ui._follow_notch()
                clock.return_value = 2.3
                ui._follow_notch()
                self.assertEqual(ui.stage, "bar")
                seen.append(True)
        self.drive(body)
        self.assertEqual(seen, [True])
