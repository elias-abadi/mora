import time
import types
import unittest
from unittest.mock import patch

from mora.win.field_context import FieldContext, FieldTracker, anchor
from mora.ui.screens import Rect
from test_control_center import UiCase, event


class FieldPlacement(unittest.TestCase):
    def test_field_corner_is_stable_and_scales(self):
        field = FieldContext(7, 8, Rect(200, 200, 700, 400), True)
        self.assertEqual(anchor(field, Rect(0, 0, 1920, 1040)), (660, 377, 32, 18, "field"))
        self.assertEqual(anchor(field, Rect(0, 0, 1920, 1040), 1.5), (640, 365, 48, 27, "field"))

    def test_unknown_or_clipped_bounds_use_the_monitor_edge(self):
        area = Rect(-1920, 0, 0, 1040)
        for bounds in (None, Rect(-100, 100, 300, 400), Rect(-100, 100, -90, 110)):
            x, y, w, h, kind = anchor(FieldContext(1, 2, bounds, True), area)
            self.assertEqual(kind, "edge")
            self.assertEqual(x + w, area.right)
            self.assertTrue(area.contains(x, y))

    def test_no_grip_outside_editing_or_in_keyboard_mode(self):
        area = Rect(0, 0, 1920, 1040)
        self.assertIsNone(anchor(None, area))
        self.assertIsNone(anchor(FieldContext(1, 2), area))
        self.assertIsNone(anchor(FieldContext(1, 2, editable=True), area, mode="keyboard"))

    def test_slow_or_wrong_window_snapshots_are_ignored(self):
        tracker = FieldTracker.__new__(FieldTracker)
        with patch("mora.win.field_context.foreground", return_value=7):
            tracker._state = FieldContext(8, 8, editable=True, updated_at=time.monotonic())
            self.assertIsNone(tracker.latest())
            tracker._state = FieldContext(7, 8, editable=True, updated_at=time.monotonic()-2)
            self.assertIsNone(tracker.latest())
            tracker._state = FieldContext(7, 8, editable=True, updated_at=time.monotonic())
            self.assertIs(tracker.latest(), tracker._state)

    def test_reader_rejects_password_readonly_and_nontext_controls(self):
        tracker = FieldTracker.__new__(FieldTracker)
        constants = types.SimpleNamespace(UIA_EditControlTypeId=1, UIA_DocumentControlTypeId=2,
                                         UIA_ValuePatternId=3, IUIAutomationValuePattern=object)
        value = types.SimpleNamespace(CurrentIsReadOnly=False)
        pattern = types.SimpleNamespace(QueryInterface=lambda _: value)
        element = types.SimpleNamespace(CurrentIsPassword=False, CurrentIsOffscreen=False,
                    CurrentIsEnabled=True, CurrentHasKeyboardFocus=True, CurrentControlType=1,
                    GetCurrentPattern=lambda _: pattern,
                    CurrentBoundingRectangle=types.SimpleNamespace(left=100, top=200, right=500, bottom=400))
        reader = types.SimpleNamespace(available=True, _UIA=constants,
                    _uia=types.SimpleNamespace(GetFocusedElement=lambda: element))
        with patch("mora.win.field_context.foreground", return_value=7), \
             patch("mora.win.caret_win.focus_hwnd", return_value=8), \
             patch("mora.win.field_context.ctypes.windll.user32.GetWindowThreadProcessId"):
            self.assertTrue(tracker._read(reader).editable)
            element.CurrentIsPassword = True
            self.assertIsNone(tracker._read(reader))
            element.CurrentIsPassword = False
            value.CurrentIsReadOnly = True
            self.assertIsNone(tracker._read(reader))
            value.CurrentIsReadOnly = False
            element.CurrentControlType = 99
            self.assertIsNone(tracker._read(reader))


class ContextControls(UiCase):
    def test_grip_opens_directly_and_disappears_on_focus_loss(self):
        source = [FieldContext(7, 8, Rect(200, 200, 700, 400), True)]
        reached = []
        def body(ui):
            reached.append(True)
            with patch("mora.win.field_context.monitor_point", return_value=(400, 300)):
                ui._follow_field()
                self.assertEqual(ui._handle_kind, "field")
                self.assertEqual(ui._size(), (ui.p(32), ui.p(18)))
                stable = ui.pos
                ui._follow_field()
                self.assertEqual(ui.pos, stable)
                ui._press(event())
                ui._release(event())
                self.assertEqual((ui.stage, ui.mode), ("panel", "snippets"))
                ui._collapse()
                source[0] = None
                ui._follow_field()
                self.assertEqual(ui.root.state(), "withdrawn")
        self.drive(body, get_field=lambda: source[0])
        self.assertTrue(reached, "UI initialization must reach the test body")

    def test_keyboard_mode_hides_grip_but_explicit_open_works(self):
        source = FieldContext(7, 8, Rect(200, 200, 700, 400), True)
        reached = []
        def body(ui):
            reached.append(True)
            with patch("mora.win.field_context.monitor_point", return_value=(400, 300)):
                ui._change("access_mode", "keyboard")
                self.assertEqual(ui.root.state(), "withdrawn")
                ui._follow_field(force=True)
                ui._open_mode("snippets")
                self.assertEqual(ui.root.state(), "normal")
                ui._collapse()
                self.assertEqual(ui.root.state(), "withdrawn")
        self.drive(body, get_field=lambda: source)
        self.assertTrue(reached)

    def test_edge_fallback_on_secondary_monitor_and_no_offscreen_popup(self):
        reached = []
        def body(ui):
            reached.append(True)
            with patch("mora.win.field_context.monitor_point", return_value=(-100, 300)), \
                 patch("mora.ui.screens.work_area", return_value=Rect(-1920, 0, 0, 1040)):
                ui._follow_field()
                self.assertEqual(ui._handle_kind, "edge")
                ui._open_mode("snippets")
                w, h, x, y = ui._geometry
                self.assertGreaterEqual(x, -1920)
                self.assertLessEqual(x+w, 0)
                self.assertGreaterEqual(y, 0)
                self.assertLessEqual(y+h, 1040)
        self.drive(body, get_field=lambda: FieldContext(7, 8, editable=True))
        self.assertTrue(reached)


class ToolShortcut(unittest.TestCase):
    def test_full_gesture_swallowed_once_even_when_disabled(self):
        from mora.win.hook import TypingAssistant
        from test_win import engine, special
        events = []
        app = TypingAssistant(engine(), lambda k: False, listener=lambda k,v: events.append((k,v)))
        with patch("mora.win.hook.foreground_target", return_value=7):
            self.assertTrue(app.on_hook_key(special(0x77, ctrl=True, shift=True)))
            self.assertTrue(app.on_hook_key(special(0x77, ctrl=True, shift=True)))
            self.assertTrue(app.on_hook_key(special(0x77, down=False)))
            while not app.queue.empty():
                app._run_once()
        self.assertEqual(events.count(("hotkey", "tools")), 1)
        self.assertNotIn("tools", app._hotkeys_down)

    def test_live_worker_dispatches_both_shortcuts_once(self):
        import threading
        from unittest.mock import Mock
        from mora.win.hook import TypingAssistant
        from test_win import special
        for vk, action in ((0x77, "tools"), (0x78, "ai")):
            with self.subTest(action=action):
                events = []
                app = TypingAssistant(Mock(), lambda _key: False,
                    listener=lambda kind, value: events.append((kind, value)))
                with patch("mora.win.hook.foreground_target", return_value=7):
                    app.on_hook_key(special(vk, ctrl=True, shift=True))
                    app.on_hook_key(special(vk, ctrl=True, shift=True))
                    app.on_hook_key(special(vk, down=False))
                    app.queue.put(None)
                    worker = threading.Thread(target=app._run, daemon=True)
                    worker.start()
                    worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertEqual(events.count(("hotkey", action)), 1)

    def test_previous_shortcuts_remain_available_to_other_apps(self):
        from mora.win.hook import TypingAssistant
        from test_win import engine, special
        app = TypingAssistant(engine(), lambda _key: False)
        with patch("mora.win.hook.foreground_target", return_value=7):
            self.assertFalse(app.on_hook_key(special(0x20, ctrl=True)))
            self.assertFalse(app.on_hook_key(special(0x4B, alt=True)))
        self.assertEqual(app._hotkeys_down, {})

    def test_old_target_does_not_open_tools_in_new_app(self):
        from mora.win.hook import TypingAssistant
        from test_win import engine, special
        events = []
        app = TypingAssistant(engine(), lambda k: False, listener=lambda k,v: events.append((k,v)))
        with patch("mora.win.hook.foreground_target", return_value=7):
            app.on_hook_key(special(0x77, ctrl=True, shift=True))
        with patch("mora.win.hook.foreground_target", return_value=8):
            app._run_once()
        self.assertNotIn(("hotkey", "tools"), events)

    def test_ai_shortcut_is_swallowed_once_and_requests_ai(self):
        from mora.win.hook import TypingAssistant
        from test_win import engine, special
        events = []
        app = TypingAssistant(engine(), lambda _key: False,
                              listener=lambda kind, value: events.append((kind, value)))
        with patch("mora.win.hook.foreground_target", return_value=7):
            self.assertTrue(app.on_hook_key(special(0x78, ctrl=True, shift=True)))
            self.assertTrue(app.on_hook_key(special(0x78, ctrl=True, shift=True)))
            self.assertTrue(app.on_hook_key(special(0x78, down=False)))
            while not app.queue.empty():
                app._run_once()
        self.assertEqual(events.count(("hotkey", "ai")), 1)
        self.assertNotIn("ai", app._hotkeys_down)


if __name__ == "__main__":
    unittest.main()
