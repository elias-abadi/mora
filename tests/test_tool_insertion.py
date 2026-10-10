"""Tool insertion must reject stale targets before sending any input."""
import unittest
from unittest.mock import Mock, patch
from mora.win.hook import TypingAssistant, _unicode_inputs, _KEYEVENTF_KEYUP, _KEYEVENTF_UNICODE


class ToolInsertion(unittest.TestCase):
    def setUp(self):
        self.worker = TypingAssistant(Mock(), lambda key: True, inject=Mock(return_value=True))
        self.worker.verify_before = Mock(return_value=True)
        self.worker._reset = Mock()
        self.worker._notify = Mock()
        self.worker._input_epoch = 7

    def execute(self, text="hello", **kwargs):
        future = self.worker.request_text_insert(text, 101, 102, "existing text")
        kind, args = self.worker.queue.get_nowait()
        self.assertEqual(kind, "insert")
        # Clipboard plus Ctrl+V insertion: never touch the real clipboard in this test.
        with patch("mora.win.hook.foreground_target", return_value=kwargs.get("target", 101)), \
                patch("mora.win.caret_win.focus_hwnd", return_value=kwargs.get("focus", 102)), \
                patch("mora.win.hook.modifier_held", return_value=kwargs.get("modifier", False)), \
                patch("mora.win.clipboard_win.save_clipboard", return_value=None), \
                patch("mora.win.clipboard_win.set_text", return_value=5) as self.clipboard:
            self.worker._insert_text(*args)
        return future.result()

    def test_success_uses_queue_and_resets_shadow(self):
        self.assertEqual(self.execute("Das ist ein Test"), "sent")
        self.worker.inject.assert_called_once()
        self.clipboard.assert_called_once_with("Das ist ein Test")
        from mora.win.hook import VK_V
        self.assertIn(VK_V, [e.ki.wVk for e in self.worker.inject.call_args[0][0]])
        self.worker._reset.assert_called_once_with(False, False)

    def test_stale_focus_and_modifiers_do_not_type(self):
        for args, expected in (({"target": 999}, "stale"),
                               ({"focus": 999}, "stale"), ({"modifier": True}, "busy")):
            self.assertEqual(self.execute(**args), expected)
        self.worker.inject.assert_not_called()

    def test_missing_verification_and_changed_epoch_do_not_type(self):
        self.worker.verify_before.return_value = None
        self.assertEqual(self.execute(), "unverified")
        def changed(_):
            self.worker._input_epoch += 1
            return True
        self.worker.verify_before.side_effect = changed
        self.assertEqual(self.execute(), "stale")
        self.worker.inject.assert_not_called()

    def test_failure_is_not_replayed(self):
        self.worker.inject.return_value = False
        self.assertEqual(self.execute(), "failed")
        self.worker.inject.assert_called_once()

    def test_focus_change_during_reset_is_rejected(self):
        def changed(*_):
            self.worker._input_epoch += 1
        self.worker._reset.side_effect = changed
        self.assertEqual(self.execute(), "stale")
        self.worker.inject.assert_not_called()

    def test_invalid_input_is_not_queued(self):
        for text in ("", "\x00", "x" * 8193, "\ud800"):
            self.assertEqual(self.worker.request_text_insert(text, 1, 2, "x").result(), "invalid")
        self.assertTrue(self.worker.queue.empty())

    def test_unicode_and_multiline_never_emit_enter_keys(self):
        text = "Grüße 😀\n1. item\tend"
        events = _unicode_inputs(text)
        down = [e.ki for e in events if not e.ki.dwFlags & _KEYEVENTF_KEYUP]
        self.assertTrue(all(e.wVk == 0 and e.dwFlags & _KEYEVENTF_UNICODE for e in down))
        raw = b"".join(e.wScan.to_bytes(2, "little") for e in down)
        self.assertEqual(raw.decode("utf-16-le"), text)
