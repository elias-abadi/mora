import queue
import unittest
from concurrent.futures import Future
from unittest.mock import Mock, patch

from mora.win.text_win import TextContext, TextInspector
from mora.win.tool_bridge import CapturedTarget, ToolBridge
from mora.ui.control_center import ControlCenter


class AiSelectionSafetyTests(unittest.TestCase):
    def setUp(self):
        self.assistant = Mock()
        self.inspector = Mock()
        self.bridge = ToolBridge(self.assistant, self.inspector)
        self.target = CapturedTarget(101, 102, "vorher ", "feler")

    def test_changed_selection_is_never_replaced(self):
        self.inspector.get_context.return_value = TextContext(
            text_before="anderer Text", selection="anderer Text", source="win32_edit")
        with patch.object(__import__("importlib").import_module("mora.win.tool_bridge").ctypes.windll.user32,
                          "SetForegroundWindow", return_value=1), \
             patch("mora.win.tool_bridge.focus_hwnd", return_value=102), \
             patch("mora.win.tool_bridge.send_msg") as send:
            self.assertEqual(self.bridge.replace_selection("Fehler", self.target),
                             "selection_changed")
        send.assert_not_called()
        self.inspector.get_context.assert_called_once_with(
            max_chars=256, hwnd=102, timeout=1.0, selection=True)

    def test_capture_requests_deep_selection_scan_for_gemini_like_editors(self):
        self.inspector.get_context.return_value = TextContext(
            text_before="vorher feler", selection="feler", source="uia_text")
        with patch("mora.win.tool_bridge.foreground_target", return_value=101), \
             patch("mora.win.tool_bridge.focus_hwnd", return_value=102), \
             patch.object(__import__("importlib").import_module("mora.win.tool_bridge").ctypes.windll.user32,
                          "GetWindowThreadProcessId", return_value=1):
            target = self.bridge.capture()
        self.assertEqual(target.selection, "feler")
        self.inspector.get_context.assert_called_once_with(
            max_chars=256, timeout=.75, selection=True)

    def test_identical_native_selection_is_replaced_atomically(self):
        self.inspector.get_context.return_value = TextContext(
            text_before="vorher feler", selection="feler", selection_start=7,
            selection_end=12, source="win32_edit", hwnd=102)
        with patch.object(__import__("importlib").import_module("mora.win.tool_bridge").ctypes.windll.user32,
                          "SetForegroundWindow", return_value=1), \
             patch("mora.win.tool_bridge.focus_hwnd", return_value=102), \
             patch("mora.win.tool_bridge.send_msg") as send:
            self.assertEqual(self.bridge.replace_selection("Fehler", self.target), "sent")
        self.assertEqual(send.call_count, 2)
        self.assistant.request_reset.assert_called_once_with(False, False)

    def test_unchanged_result_restores_focus_without_writing(self):
        self.inspector.get_context.return_value = TextContext(
            text_before="vorher feler", selection="feler", source="win32_edit")
        with patch.object(__import__("importlib").import_module("mora.win.tool_bridge").ctypes.windll.user32,
                          "SetForegroundWindow", return_value=1), \
             patch("mora.win.tool_bridge.focus_hwnd", return_value=102), \
             patch("mora.win.tool_bridge.send_msg") as send:
            self.assertEqual(self.bridge.replace_selection("feler", self.target), "unchanged")
        send.assert_not_called()

    def test_browser_selection_is_replaced_when_range_cannot_reselect(self):
        """Chromium contenteditables may reject Select despite a valid selection."""
        text_range = Mock()
        text_range.Select.side_effect = OSError("provider does not support Select")
        self.inspector.get_context.return_value = TextContext(
            text_before="vorher feler", selection="feler", source="uia_text",
            uia_range=text_range)
        with patch.object(self.bridge, "_restore_focus", return_value=True), \
             patch.object(self.bridge, "_insert", return_value=True) as send:
            self.assertEqual(self.bridge.replace_selection("Fehler", self.target), "sent")
        text_range.Select.assert_called_once_with()
        # through the clipboard: Unicode SendInput left "eeeeee....." (24 October)
        send.assert_called_once_with("Fehler", 102)
        self.assistant.request_reset.assert_called_once_with(False, False)

    def test_held_shortcut_modifiers_never_reach_the_text_field(self):
        with patch.object(self.bridge, "_modifiers_released", return_value=False), \
             patch.object(self.bridge, "_restore_focus") as restore, \
             patch.object(self.bridge, "_insert") as send:
            self.assertEqual(self.bridge.replace_selection("Fehler", self.target), "busy")
        restore.assert_not_called()
        send.assert_not_called()


class ChromiumSelectionDiscoveryTests(unittest.TestCase):
    def test_explicit_scan_finds_deep_pattern_and_nonfirst_range(self):
        class Range:
            def __init__(self, text):
                self.text = text

            def GetText(self, _limit):
                return self.text

            def Clone(self):
                return Range(self.text)

            def MoveEndpointByUnit(self, *_args):
                return 0

            def ExpandToEnclosingUnit(self, _unit):
                return None

        class Selection:
            Length = 2

            def GetElement(self, index):
                return Range("" if index == 0 else "feler")

        class Pattern:
            def GetSelection(self):
                return Selection()

        class PatternHandle:
            def QueryInterface(self, _interface):
                return Pattern()

        class Element:
            def __init__(self, depth):
                self.depth = depth

            def GetCurrentPattern(self, _pattern_id):
                return PatternHandle() if self.depth == 10 else None

        elements = [Element(depth) for depth in range(11)]

        class Walker:
            def GetParentElement(self, element):
                return elements[element.depth + 1] if element.depth < 10 else None

        class Automation:
            RawViewWalker = Walker()
            ControlViewWalker = Walker()

            def GetFocusedElement(self):
                return elements[0]

        class UIA:
            IUIAutomationTextPattern = object

        inspector = TextInspector.__new__(TextInspector)
        inspector.available = True
        inspector._uia = Automation()
        inspector._UIA = UIA

        self.assertIsNone(inspector._read_uia(256))
        context = inspector._read_uia(256, selection=True)
        self.assertEqual(context.selection, "feler")
        self.assertEqual(context.source, "uia_text")

class AiMicroFeedbackTests(unittest.TestCase):
    def test_hotkey_capture_clears_an_old_target_first(self):
        center = ControlCenter.__new__(ControlCenter)
        center._target = "old selection"
        center.capture_target = Mock(return_value=None)
        center._ensure_thread = Mock()
        center.commands = queue.Queue()

        center.improve_selection()

        self.assertIsNone(center._target)
        center.capture_target.assert_called_once_with(copy=True)  # 23 September 2026: copy fallback
        center._ensure_thread.assert_called_once_with()
        self.assertEqual(center.commands.get_nowait(), ("ai", ""))

    def test_translation_hotkey_captures_the_current_selection(self):
        center = ControlCenter.__new__(ControlCenter)
        center._target = "old selection"
        center.capture_target = Mock(return_value="new selection")
        center._ensure_thread = Mock()
        center.commands = queue.Queue()

        center.translate_selection()

        self.assertEqual(center._target, "new selection")
        center.capture_target.assert_called_once_with(copy=True)  # 23 September 2026: copy fallback
        self.assertEqual(center.commands.get_nowait(), ("translate", ""))

    def test_success_ping_shows_green_check_then_collapses(self):
        center = ControlCenter.__new__(ControlCenter)
        center._ai_busy = True
        center._ai_anim_job = "pulse"
        center.root = Mock()
        center._ai_icon = Mock()
        center._ai_icon.winfo_exists.return_value = True
        center._ai_title = Mock()
        center._ai_title.winfo_exists.return_value = True
        center._pad_icon = Mock(return_value="green check")
        center._collapse = Mock()

        center._show_ai_success()

        self.assertFalse(center._ai_busy)
        center.root.after_cancel.assert_called_once_with("pulse")
        center._ai_icon.configure.assert_called_once_with(image="green check")
        center._ai_title.configure.assert_called_once()
        center.root.after.assert_called_once_with(1100, center._collapse)


class TranslationUiTests(unittest.TestCase):
    def test_target_switch_is_explicit_and_persistent(self):
        values = {"translation_target": "en"}
        center = ControlCenter.__new__(ControlCenter)
        center.get = values.get
        center._change = lambda key, value: values.__setitem__(key, value)
        center._show_translate_status = Mock()

        center._cycle_translation_target()

        self.assertEqual(values["translation_target"], "de")
        center._show_translate_status.assert_called_once()
        self.assertIn("German", center._translate_message)

    def test_completed_translation_uses_the_guarded_selection_replacement(self):
        future = Future()
        future.set_result("Hello world")
        center = ControlCenter.__new__(ControlCenter)
        center.root = Mock()
        center.on_replace_selection = Mock(return_value="sent")
        center._tool_enabled = Mock(return_value=True)
        center._show_translate_success = Mock()
        center._show_translate_status = Mock()

        center._await_translation(future, "Hallo Welt", "captured target", "en")

        center.on_replace_selection.assert_called_once_with("Hello world", "captured target")
        center._show_translate_success.assert_called_once_with(unchanged=False)
        center._show_translate_status.assert_not_called()


if __name__ == "__main__":
    unittest.main()
