"""Interaction regressions for compact lists, motion and persistent themes."""
from types import SimpleNamespace
from unittest.mock import patch
from test_control_center import UiCase
from mora.ui.ui_state import UiState
from mora.ui.appearance import LIGHT, DARK


class AppearanceTests(UiCase):
    def test_light_and_dark_text_remain_readable_on_layered_surfaces(self):
        def luminance(color):
            values = [int(color[n:n+2], 16) / 255 for n in (1, 3, 5)]
            values = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in values]
            return sum(v * weight for v, weight in zip(values, (.2126, .7152, .0722)))
        for colors in (LIGHT, DARK):
            for ink in (colors.TEXT, colors.MUTED, colors.LINK):
                for surface in (colors.CARD, colors.GROUP, colors.FIELD, colors.SELECTED):
                    a, b = sorted((luminance(ink), luminance(surface)))
                    self.assertGreaterEqual((b + .05) / (a + .05), 4.5, (ink, surface))

    def test_theme_switch_persists_and_recolors_controls(self):
        def body(ui):
            ui._open_mode("settings")
            ui._set_theme("dark")
            ui.root.update_idletasks()
            self.assertEqual(ui.body.cget("bg"), DARK.CARD)
            self.assertEqual(ui.entry.cget("fg"), DARK.TEXT)
            self.assertEqual(ui.list_scrollbar.cget("bg"), DARK.CARD)
            self.assertEqual(UiState(ui.ui.path).get("theme"), "dark")
            ui._open_mode("calc")
            ui.entry.insert(0, "12+8")
            ui.entry.event_generate("<KeyRelease>")
            ui.root.update()
            self.assertEqual(ui.calc_display.cget("readonlybackground"), DARK.CARD)
            ui._set_theme("light")
            self.assertEqual(ui.body.cget("bg"), LIGHT.CARD)
            self.assertEqual(ui.entry.get(), "12+8")
            ui.root.update_idletasks()
        self.drive(body)

    def test_notch_status_line_uses_the_shared_switch_accent(self):
        def body(ui):
            ui.ui.set("access_mode", "notch")
            ui.stage = "dot"
            ui.card_photos.clear()
            ui._notch_hover_sets.clear()
            with patch("mora.ui.glyphs.notch_tab", wraps=__import__("importlib").import_module("mora.ui.glyphs").notch_tab) as draw:
                ui._render()
            self.assertTrue(any(call.kwargs.get("ink") == ui.colors.SWITCH_ON
                                for call in draw.call_args_list))
        self.drive(body)

    def test_wheel_preserves_widgets_focus_and_selection(self):
        def body(ui):
            ui._settings_page = "writing"
            ui._open_mode("settings")
            ui.root.update()
            widgets = ui.list_frame.winfo_children()
            selected = ui.selected
            focus = ui.root.focus_get()
            with patch.object(ui, "_draw_items", side_effect=AssertionError("wheel rebuilt list")):
                ui._on_wheel(SimpleNamespace(delta=-15))
                self.assertAlmostEqual(ui._scroll_pixels, ui._row_pixels()/8)
                self.assertGreater(ui.list_viewport.yview()[0], 0)
                ui._on_wheel(SimpleNamespace(delta=-345))
            self.assertEqual(ui.list_frame.winfo_children(), widgets)
            self.assertEqual(ui.selected, selected)
            self.assertEqual(ui.root.focus_get(), focus)
            self.assertEqual(ui.offset, 3)
            ui._scroll_list("moveto", "1")
            self.assertEqual(ui.offset, len(ui.items)-5)
            self.assertEqual(ui.list_viewport.yview()[1], 1.0)
        self.drive(body)

    def test_search_and_mode_switch_never_restart_opening_fade(self):
        def body(ui):
            ui._open_mode("settings")
            ui.animate = True
            with patch.object(ui, "_grow", side_effect=AssertionError("unexpected fade")):
                ui.entry.insert(0, "commas")
                ui._on_query()
                ui._open_mode("snippets")
                ui._set_theme("dark")
            self.assertEqual(float(ui.root.attributes("-alpha")), 1.0)
        self.drive(body)
