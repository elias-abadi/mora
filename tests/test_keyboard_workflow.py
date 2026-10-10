"""The notch-off workflow, with disposable data and no typing hooks."""
from types import SimpleNamespace
from unittest.mock import patch

from mora.ui.control_center import ControlCenter
from mora.win.field_context import FieldContext
from mora.ui.screens import Rect
from test_control_center import UiCase


class KeyboardWorkflow(UiCase):
    def test_no_handle_on_start_or_after_dismissal_without_a_field_tracker(self):
        def body(ui):
            self.assertEqual(ui.root.state(), "withdrawn")
            ui._open_mode("search")
            self.assertEqual(ui.root.state(), "normal")
            ui._collapse()
            self.assertEqual((ui.stage, ui.root.state()), ("dot", "withdrawn"))
        self.drive(body, access_mode="keyboard")

    def test_one_anchor_across_tools_search_and_editor_on_the_target_monitor(self):
        area = Rect(-1600, -900, 0, 0)
        context = FieldContext(123, 0, Rect(-1400, -700, -200, -200), True)

        def body(ui):
            with patch("mora.ui.screens.work_area", return_value=area), \
                 patch("mora.ui.screens.dpi_scale", return_value=1), \
                 patch.object(ui, "_raise"):
                ui._target = object()
                target = ui._target
                ui._open_mode("search")
                expected_top = ui._geometry[3]
                for mode in ("snippets", "calc", "settings", "search"):
                    ui._open_mode(mode)
                    w, h, x, y = ui._geometry
                    self.assertAlmostEqual(x + w / 2, -800, delta=1)
                    self.assertEqual(y, expected_top)
                    self.assertTrue(area.contains(x, y))
                    self.assertTrue(area.contains(x + w - 1, y + h - 1))
                ui.entry.insert(0, "rewrite")
                ui._on_query()
                self.assertEqual(ui._geometry[3], expected_top)
                ui._open_editor(None)
                self.assertEqual(ui._geometry[3], expected_top)
                self.assertIs(ui._target, target)
                self.assertIs(ui._field, context)
                with patch("ctypes.windll.user32.SetForegroundWindow") as restore:
                    ui._dismiss()
                    self.assertEqual(restore.call_args.args[0].value, 123)
        self.drive(body, access_mode="keyboard", get_field=lambda: context)

    def test_dragging_keeps_the_session_anchor_but_next_invocation_uses_active_monitor(self):
        area = Rect(0, 0, 1600, 900)

        def body(ui):
            with patch("mora.ui.screens.work_area", return_value=area), patch("mora.ui.screens.dpi_scale", return_value=1):
                ui._open_mode("search")
                ui.root.update_idletasks()
                _, _, x, y = ui._geometry
                ui._press(SimpleNamespace(x_root=x, y_root=y))
                ui._move_window(SimpleNamespace(x_root=x + 80, y_root=y + 40))
                ui._release(SimpleNamespace(x_root=x + 80, y_root=y + 40))
                ui._open_mode("calc")
                w, _, x, y = ui._geometry
                self.assertEqual(x + w // 2, 880)
                self.assertEqual(y, 238)
                ui._collapse()
                ui._open_mode("search")
                w, _, x, y = ui._geometry
                self.assertEqual((x + w // 2, y), (800, 198))
        self.drive(body, access_mode="keyboard")

    def test_shortcuts_navigate_and_leave_editor_content_untouched(self):
        def body(ui):
            ui._open_mode("search")
            ui.root.update()
            ui.entry.event_generate("<Tab>")
            ui.root.update()
            self.assertEqual(ui.mode, "search")
            self.assertIs(ui.root.focus_get(), ui._workspace_gear)
            ui._focus_search()
            ui.entry.event_generate("<Control-comma>")
            ui.root.update()
            self.assertEqual(ui.mode, "settings")
            ui._open_settings_page("appearance")
            ui.root.event_generate("<Alt-Left>")
            self.assertEqual(ui._settings_page, "home")
            ui.root.event_generate("<Alt-Left>")
            self.assertEqual(ui.mode, "search")
            ui.entry.insert(0, "example")
            ui.root.event_generate("<Control-l>")
            self.assertEqual(ui.entry.selection_get(), "example")
            ui.root.event_generate("<Control-n>")
            self.assertEqual(ui.stage, "editor")
            ui.f_name.insert(0, "Unsaved draft")
            ui.root.event_generate("<Control-n>")
            ui.root.event_generate("<Control-comma>")
            self.assertEqual(ui.stage, "editor")
            self.assertEqual(ui.f_name.get(), "Unsaved draft")
        self.drive(body, access_mode="keyboard")

    def test_feedback_returns_to_keyboard_hints(self):
        def body(ui):
            ui._open_mode("snippets")
            ui._set_notice("Copied", timeout=0)
            ui._expire_notice("Copied")
            self.assertIn("Ctrl N", ui.footer.cget("text"))
            ui._settings_home()
            ui._set_notice("Saved", timeout=0)
            ui._refresh_items()
            self.assertEqual(ui.footer.cget("text"), "Saved")
            ui._expire_notice("Saved")
            self.assertIn("Alt ←", ui.footer.cget("text"))
        self.drive(body, access_mode="keyboard")

    def test_opening_during_feedback_cancels_its_animation(self):
        def body(ui):
            ui.stage = "live"
            ui._live_job = ui.root.after(20, lambda: self.fail("Old feedback replaced the workspace"))
            ui._open_mode("search")
            self.assertIsNone(ui._live_job)
            self.assertEqual((ui.stage, ui.mode), ("panel", "search"))
            with patch.object(ui.root, "after", return_value=None):
                ControlCenter._poll(ui)
            self.assertEqual((ui.stage, ui.mode), ("panel", "search"))
        self.drive(body, access_mode="keyboard")
