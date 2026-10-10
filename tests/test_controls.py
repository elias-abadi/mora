import unittest
from types import SimpleNamespace
from unittest.mock import patch

from mora.ui.control_center import ControlCenter, SETTINGS, SETTINGS_SECTIONS
from mora.settings import DEFAULTS
from test_control_center import UiCase


class MotionGeometry(unittest.TestCase):
    def test_opening_uses_quartic_ease_out_for_200_ms(self):
        class Root:
            def __init__(self):
                self.geometries = []
                self.callback = None
                self.alpha = None

            def after_cancel(self, _job):
                self.callback = None

            def attributes(self, _name, value):
                self.alpha = value

            def geometry(self, value):
                self.geometries.append(value)

            def after_idle(self, callback):
                self.callback = callback
                return "idle"

            def after(self, _delay, callback):
                self.callback = callback
                return "frame"

            def run_frame(self):
                callback, self.callback = self.callback, None
                callback()

        ui = object.__new__(ControlCenter)
        ui.root = Root()
        ui._motion_job = None
        start = (52, 8, 100, 0)
        end = (280, 200, -14, 0)
        with patch("mora.ui.control_center.time.perf_counter", side_effect=(0.0, .10, .20)):
            ui._grow(start, end)
            ui.root.run_frame()
            ui.root.run_frame()
        self.assertEqual(ui.root.geometries[0], "52x8+100+0")
        # Halfway through time, the reveal has covered 93.75% without overshoot.
        self.assertEqual(ui.root.geometries[1], "266x188+-7+0")
        self.assertEqual(ui.root.geometries[-1], "280x200+-14+0")
        self.assertEqual(ui.root.alpha, 1.0)


class SettingsModel(unittest.TestCase):
    def make_ui(self):
        class LocalState:
            values = {
                "snippets_enabled": True,
                "translation_enabled": True,
                "ai_enabled": True,
                "calculator_enabled": True,
                "access_mode": "notch",
                "uncertain_underline": True,
            }

            def get(self, key):
                return self.values.get(key)

        ui = object.__new__(ControlCenter)
        ui.get = DEFAULTS.get
        ui.ui = LocalState()
        ui.ai = None
        ui._word_page = None
        ui._settings_page = "home"
        ui.uncertainty = SimpleNamespace(
            dictionary_words=[], snapshot=lambda: (None, None, []), action=None)
        return ui

    def test_sections_replace_simple_and_advanced_tiers(self):
        ui = self.make_ui()
        self.assertEqual([item.title for item in ui._settings_items("")],
                         [title for _key, title, _subtitle in SETTINGS_SECTIONS])
        self.assertFalse(any(key.startswith("toolbar_icon_") for key, _label, _kind in SETTINGS))
        results = [item.title for item in ui._settings_items("language")]
        self.assertIn("Writing language", results)
        self.assertIn("Detect writing language", results)

    def test_disabling_a_tool_also_removes_its_icon(self):
        ui = self.make_ui()
        self.assertIn("calc", ui._visible_notch_icons())
        ui.ui.values["calculator_enabled"] = False
        self.assertNotIn("calc", ui._visible_notch_icons())


class Controls(UiCase):
    def test_mousewheel_never_changes_dropdown_value(self):
        def body(ui):
            ui._open_mode("settings", "Writing language")
            ui.root.update_idletasks()
            inner = ui.list_frame.winfo_children()[0].winfo_children()[0]
            combo = next(w for w in inner.winfo_children() if w.winfo_class() == "TCombobox")
            before = combo.get()
            for delta in (-120, 120, -360):
                combo.event_generate("<MouseWheel>", delta=delta)
                ui.root.update_idletasks()
                self.assertEqual(combo.get(), before)
            combo.tk.eval(combo.cget("postcommand"))
            popup = combo.tk.call("ttk::combobox::PopdownWindow", str(combo))
            self.assertEqual(combo.tk.call("bind", str(popup) + ".f.l", "<MouseWheel>"), "break")
            self.assertEqual(self.changes, [])
        self.drive(body)

    def test_motion_does_not_redraw_and_dismissal_cancels_it(self):
        from unittest.mock import patch
        import time
        def body(ui):
            ui._open_mode("settings")
            target = ui._geometry
            with patch.object(ui, "_card_photo", wraps=ui._card_photo) as draw:
                ui._grow(target, target)
                self.assertAlmostEqual(float(ui.root.attributes("-alpha")), 1.0, places=2)
                deadline = time.perf_counter() + .5
                while ui._motion_job is not None and time.perf_counter() < deadline:
                    ui.root.update()
                    time.sleep(.005)
                self.assertIsNone(ui._motion_job)
                self.assertEqual(draw.call_count, 0)
                self.assertEqual(float(ui.root.attributes("-alpha")), 1.0)
                ui.root.update_idletasks()
                self.assertEqual((ui.root.winfo_x(), ui.root.winfo_y()), target[2:])
            ui.animate = True
            ui._open_mode("calc")
            self.assertIsNone(ui._motion_job)
            ui._collapse()
            ui._open_mode("calc")
            self.assertIsNotNone(ui._motion_job)
            ui._collapse()
            self.assertIsNone(ui._motion_job)
            self.assertEqual(float(ui.root.attributes("-alpha")), 1.0)
            ui.root.update_idletasks()
            self.assertEqual((ui.root.winfo_width(), ui.root.winfo_height()), ui._size())
        self.drive(body)

    def test_rounded_shell_is_not_covered_by_opaque_body(self):
        from mora.ui import glyphs
        def body(ui):
            for scale in (1, 1.25, 1.5, 2):
                ui.scale = scale
                ui.icon_photos = {}
                for access in ("context", "notch"):
                    ui.ui.set("access_mode", access)
                    for stage in ("bar", "panel"):
                        ui.stage, ui.mode = stage, "settings"
                        ui._refresh_items()
                        ui._render()
                        ui.root.update_idletasks()
                        w, h = ui._size()
                        if access == "notch":
                            mask = glyphs.notch_mask(
                                w, h, radius=ui.p(10 if stage == "bar" else 14))
                        else:
                            mask = glyphs._hard_mask(
                                w, h, h // 2 if stage == "bar" else ui.p(18))
                        x, y = ui.body.winfo_x(), ui.body.winfo_y()
                        right = x + ui.body.winfo_width() - 1
                        bottom = y + ui.body.winfo_height() - 1
                        for point in ((x, y), (right, y), (x, bottom), (right, bottom)):
                            self.assertEqual(mask.getpixel(point), 255, (scale, access, stage, point))
                        for child in ui.body.winfo_children():
                            if stage == "bar" and child.winfo_manager() == "pack":
                                self.assertTrue(child.winfo_ismapped(), (stage, child))
        self.drive(body)

    def test_settings_search_and_thumb_drag(self):
        from types import SimpleNamespace
        def body(ui):
            ui._settings_page = "writing"
            ui._open_mode("settings")
            ui.root.update_idletasks()
            self.assertTrue(ui.entry.winfo_ismapped())
            bar = ui.list_scrollbar
            top, height, travel = bar._geometry()
            bar._press(SimpleNamespace(y=top + height / 2))
            bar._motion(SimpleNamespace(y=top + height / 2 + travel))
            self.assertEqual(ui.offset, len(ui.items) - 5)
            bar._press(SimpleNamespace(y=0))
            self.assertLess(ui.offset, len(ui.items) - 5)
            ui.entry.insert(0, "commas")
            ui._on_query()
            ui.root.update_idletasks()
            self.assertEqual(len(ui.items), 1)
            self.assertIn("commas", ui.items[0].title)
            self.assertFalse(ui.list_scrollbar.winfo_ismapped())
        self.drive(body)

    def test_scrollbar_reaches_last_item_and_wheel_moves_viewport(self):
        seen = []
        def body(ui):
            ui._settings_page = "writing"
            ui._open_mode("settings")
            ui.root.update_idletasks()
            self.assertTrue(ui.list_scrollbar.winfo_ismapped())
            ui._scroll_list("moveto", "1")
            self.assertEqual(ui.offset, len(ui.items) - 5)
            self.assertEqual(ui.list_scrollbar.get()[1], 1.0)
            from types import SimpleNamespace
            ui._on_wheel(SimpleNamespace(delta=120))
            self.assertEqual(ui.offset, len(ui.items) - 6)
            ui._open_mode("settings", "commas")
            self.assertEqual(ui.offset, 0)
            self.assertFalse(ui.list_scrollbar.winfo_ismapped())
            seen.append(True)
        self.drive(body)
        self.assertEqual(seen, [True])

    def test_live_copy_continue_percent_and_invalid(self):
        from unittest.mock import Mock
        def body(ui):
            ui._open_mode("calc")
            grid = ui.body.winfo_children()[-1]
            buttons = {w.cget("text"): w for w in grid.winfo_children()}
            for key in ("2", "0", "0", "+", "1", "0"):
                buttons[key].invoke()
            self.assertEqual(ui.calc_result, "210")
            buttons["%"].invoke()
            self.assertEqual(ui.calc_result, "220")
            self.assertEqual(ui.calc_display.get(), "220")
            buttons["="].invoke()
            for key in ("×", "2", "="):
                buttons[key].invoke()
            self.assertEqual(ui.calc_result, "440")
            buttons["7"].invoke()
            self.assertEqual(ui.calc_result, "7")
            buttons["÷"].invoke()
            buttons["0"].invoke()
            self.assertEqual(ui.calc_result, "")
            self.assertEqual(ui.calc_display.get(), "…")
        self.drive(body)

    def test_trash_deletes_only_selected_snippet_without_insertion(self):
        sent = []
        def body(ui):
            first = ui.snippets.add("A", "aa", "First")
            second = ui.snippets.add("B", "bb", "Second")
            ui._open_mode("snippets")
            row = ui.list_frame.winfo_children()[0].winfo_children()[0]
            trash = next(w for w in row.winfo_children() if getattr(w, "action_name", "") == "Delete")
            trash.invoke()
            self.assertIsNone(ui.snippets.get(first.id))
            self.assertIsNotNone(ui.snippets.get(second.id))
            self.assertEqual(sent, [])
        self.drive(body, on_insert=lambda text: sent.append(text))

    def test_calculator_buttons_and_insert(self):
        sent = []
        def body(ui):
            ui._open_mode("calc")
            def descendants(widget):
                for child in widget.winfo_children():
                    yield child
                    yield from descendants(child)
            buttons = {w.cget("text"): w for w in descendants(ui.body)
                       if w.winfo_class() == "Button"}
            for key in ("1", "+", "2", "="):
                buttons[key].invoke()
            self.assertEqual(ui.calc_result, "3")
            self.assertEqual(ui.entry.get(), "1+2")
            ui.calc_display.selection_range(0, "end")
            ui.calc_display.event_generate("<<Copy>>")
            ui.root.update()
            self.assertEqual(ui.root.clipboard_get(), "3")
            ui.entry.delete(0, "end")
            ui.entry.event_generate("<<Paste>>")
            self.assertEqual(ui.entry.get(), "3")
            self.assertEqual(ui.calc_result, "3")
            self.assertEqual(sent, [])
        self.drive(body, on_insert=lambda text: sent.append(text) or True)

    def test_snippet_click_plus_and_language_dropdown(self):
        sent = []
        def body(ui):
            ui.snippets.add("Gruß", "gr", "Hallo zusammen")
            ui._open_mode("snippets")
            self.assertEqual(ui.items[0].text, "Hallo zusammen")
            ui._click(0)
            self.assertEqual(sent, [])
            self.assertEqual(ui.root.clipboard_get(), "Hallo zusammen")
            self.assertEqual(ui.stage, "panel")
            self.assertIn("Copied", ui.footer.cget("text"))
            ui._open_mode("snippets")
            head = ui.body.winfo_children()[0]
            # The plus icon is drawn like other toolbar glyphs. Find it by action_name rather
            # than label text.
            plus = next(w for w in head.winfo_children()
                        if getattr(w, "action_name", "") == "plus")
            plus.event_generate("<Button-1>", x=5, y=5)
            plus.event_generate("<ButtonRelease-1>", x=5, y=5)
            self.assertEqual(ui.stage, "editor")
            ui._open_mode("settings", "Writing language")
            row = ui.list_frame.winfo_children()[0].winfo_children()[0]
            combo = next(w for w in row.winfo_children() if w.winfo_class() == "TCombobox")
            combo.current(1)
            combo.event_generate("<<ComboboxSelected>>")
            self.assertEqual(ui._value("language"), "en")
        self.drive(body, on_insert=lambda text: sent.append(text) or True)
