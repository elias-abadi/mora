"""Alpha navigation and preservation of existing writing preferences."""
from unittest.mock import patch
from test_control_center import UiCase
from mora.ui.control_center import SETTINGS, SETTINGS_SECTIONS
from mora.ui.brand import mark_image
from mora.ui import palette


class MoraAlpha(UiCase):
    def test_settings_sections_and_every_setting_are_searchable(self):
        def body(ui):
            original = dict(self.values)
            ui._settings_home()
            ui.root.update_idletasks()
            self.assertEqual([item.title for item in ui.items],
                             [title for _key, title, _subtitle in SETTINGS_SECTIONS])
            self.assertFalse(ui.list_scrollbar.winfo_ismapped())
            self.assertEqual(set(ui._hotkey_buttons), set())
            ui.selected = next(i for i, item in enumerate(ui.items)
                               if item.action == "settings_page:writing")
            ui._activate_selected()
            self.assertEqual(ui._settings_page, "writing")
            self.assertTrue(any(item.action == "cycle:style" for item in ui.items))
            for key, label, kind in SETTINGS:
                ui._open_mode("settings", label)
                self.assertIn(f"{kind}:{key}", [item.action for item in ui.items])
            self.assertEqual(self.values, original, "Navigation must not reset existing preferences")
        self.drive(body)

    def test_tools_open_correct_pages_and_preserve_captured_target(self):
        def body(ui):
            ui._target = 123
            for tool in ("snippets", "calc", "ai", "translate"):
                ui._open_mode("search")
                ui.selected = next(i for i, item in enumerate(ui.items) if item.action == "tool:" + tool)
                with patch.object(ui, "_start_ai") as ai, patch.object(ui, "_start_translation") as translation:
                    ui._activate_selected()
                    if tool == "ai":
                        ai.assert_called_once()
                    elif tool == "translate":
                        translation.assert_called_once()
                    else:
                        self.assertEqual(ui.mode, tool)
                self.assertEqual(ui._target, 123)
        self.drive(body)

    def test_visible_rows_fit_at_common_display_scales(self):
        def body(ui):
            for scale in (1.0, 1.5, 2.0):
                ui.scale = scale
                for mode in ("search", "settings", "snippets"):
                    pages = ("home", "writing", "tools", "appearance") if mode == "settings" else ("home",)
                    for page in pages:
                        ui._settings_page = page
                        ui._open_mode(mode)
                        ui.root.update_idletasks()
                        required = min(5, max(1, len(ui.items))) * ui._row_pixels()
                        self.assertGreaterEqual(ui.list_viewport.winfo_height(), required,
                                                (scale, mode, page))
        self.drive(body)

    def test_legacy_commands_still_work_and_alias_results_are_unique(self):
        self.assertEqual(palette.evaluate("/hilfe"), palette.evaluate("/help"))
        self.assertEqual(palette.evaluate("/einstellungen"), palette.evaluate("/settings"))
        actions = [item.action for item in palette.evaluate("/b").items]
        self.assertEqual(len(actions), len(set(actions)))

    def test_mark_cache_is_not_mutated_by_callers(self):
        original = mark_image(32)
        mark_image(32).paste((255, 0, 0, 255), (0, 0, 32, 32))
        self.assertEqual(original.tobytes(), mark_image(32).tobytes())
