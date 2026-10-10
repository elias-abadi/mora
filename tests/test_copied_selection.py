'AI and translation in applications that expose no text: copy the selection through the clipboard and restore its previous contents. Replace only while the input epoch, window and focused control remain unchanged. Regressions from WhatsApp on 23 September 2026.'
import unittest
from unittest.mock import patch

from mora.win import tool_bridge
from mora.win.tool_bridge import CapturedTarget, ToolBridge


class Assistant:
    def __init__(self):
        self.epoch = 5
        self.resets = []

    def input_allowed(self):
        return True

    def undo_epoch(self):
        return self.epoch

    def request_reset(self, *a):
        self.resets.append(a)


class Blind:
    'An inspector that exposes no text, as in some WebView2 fields.'

    def get_context(self, **_):
        return None


class Clipboard:
    def __init__(self, selection):
        self.content = "ALT"
        self.seq = 1
        self.selection = selection
        self.set_ = []

    def save_clipboard(self):
        return [("ALT",)]

    def sequence(self):
        return self.seq

    def copy(self):
        if self.selection is not None:
            self.content = self.selection
            self.seq += 1
        return True

    def read_text(self):
        return self.content

    def restore(self, backup, _seq):
        self.content = "ALT"
        self.seq += 1
        return True

    def set_text(self, text):
        self.set_.append(text)
        self.content = text
        self.seq += 1
        return self.seq


class CopiedSelection(unittest.TestCase):
    def setUp(self):
        self.assistant = Assistant()
        self.bridge = ToolBridge(self.assistant, Blind())

    def _environment(self, clipboard):
        return [patch.object(tool_bridge, "foreground_target", return_value=10),
                patch.object(tool_bridge, "focus_hwnd", return_value=11),
                patch.object(tool_bridge.os, "getpid", return_value=-1),
                patch.object(tool_bridge.clipboard_win, "save_clipboard", clipboard.save_clipboard),
                patch.object(tool_bridge.clipboard_win, "sequence", clipboard.sequence),
                patch.object(tool_bridge.clipboard_win, "read_text", clipboard.read_text),
                patch.object(tool_bridge.clipboard_win, "restore", clipboard.restore),
                patch.object(tool_bridge.clipboard_win, "set_text", clipboard.set_text),
                patch.object(tool_bridge, "send_input_copy", clipboard.copy),
                patch.object(tool_bridge, "send_input_delete_and_paste", return_value=True),
                patch.object(ToolBridge, "_modifiers_released", return_value=True),
                patch.object(ToolBridge, "_restore_focus", return_value=True),
                patch.object(ToolBridge, "INSERT_WAIT", 0.01),
                patch.object(tool_bridge.time, "sleep", lambda *_: None)]

    def _with(self, clipboard, body):
        patches = self._environment(clipboard)
        for p in patches:
            p.start()
        try:
            return body()
        finally:
            for p in reversed(patches):
                p.stop()

    def test_copy_only_for_ai(self):
        clipboard = Clipboard("hallo welt")
        target = self._with(clipboard, lambda: self.bridge.capture())
        self.assertEqual(target, CapturedTarget(0, 0, ""))

    def test_selection_is_copied_and_clipboard_restored(self):
        clipboard = Clipboard("hallo welt")

        def sequence_():
            target = self.bridge.capture(copy=True)
            return target, self.bridge.selected_text(target)
        target, text = self._with(clipboard, sequence_)
        self.assertEqual(text, "hallo welt")
        self.assertTrue(target.copied)
        self.assertEqual(clipboard.content, "ALT")

    def test_without_selection_it_stays_empty(self):
        clipboard = Clipboard(None)

        def sequence_():
            target = self.bridge.capture(copy=True)
            return self.bridge.selected_text(target)
        self.assertIsNone(self._with(clipboard, sequence_))

    def test_replace_only_without_intermediate_input(self):
        clipboard = Clipboard("hallo welt")

        def sequence_(typing):
            target = self.bridge.capture(copy=True)
            self.bridge.selected_text(target)
            if typing:
                self.assistant.epoch += 1
            return self.bridge.replace_selection("Hallo Welt", target)
        self.assertEqual(self._with(clipboard, lambda: sequence_(True)), "selection_changed")
        self.assertEqual(self._with(clipboard, lambda: sequence_(False)), "sent")
        self.assertIn("Hallo Welt", clipboard.set_)

    def test_copied_selection_is_not_an_insert_target(self):
        clipboard = Clipboard("hallo")

        def sequence_():
            target = self.bridge.capture(copy=True)
            return self.bridge.insert("x", target)
        self.assertEqual(self._with(clipboard, sequence_), "unverified")


    def test_holding_alt_long_is_not_a_cancel(self):
        'A 1.5-second Alt hold exceeded the former 0.75-second copy wait; allow enough time to release the shortcut.'
        self.assertGreaterEqual(ToolBridge.RELEASE_WAIT, 3.0)
        deadlines = []

        def released_(timeout=.75):
            deadlines.append(timeout)
            return True
        clipboard = Clipboard("hallo welt")

        def sequence_():
            with patch.object(ToolBridge, "_modifiers_released", staticmethod(released_)):
                target = self.bridge.capture(copy=True)
                return self.bridge.selected_text(target)
        self.assertEqual(self._with(clipboard, sequence_), "hallo welt")
        self.assertEqual(deadlines, [ToolBridge.RELEASE_WAIT])


    def test_reason_when_reading_fails(self):
        'Distinguish a failed selection read from the absence of selected text.'
        clipboard = Clipboard("hallo")

        def sequence_(released_):
            with patch.object(ToolBridge, "_modifiers_released",
                              staticmethod(lambda timeout=.75: released_)):
                target = self.bridge.capture(copy=True)
                return target, self.bridge.selected_text(target)
        target, text = self._with(clipboard, lambda: sequence_(False))
        self.assertIsNone(text)
        self.assertEqual(target.reason, "tasten")
        empty = Clipboard(None)
        target, text = self._with(empty, lambda: sequence_(True))
        self.assertIsNone(text)
        self.assertEqual(target.reason, "")

    def test_hinweistext(self):
        from mora.ui.control_center import ControlCenter
        cc = ControlCenter.__new__(ControlCenter)
        cc._target = CapturedTarget(1, 2, "", reason="tasten")
        self.assertEqual(cc._selection_hint(), "Couldn't read selection")
        cc._target = CapturedTarget(1, 2, "")
        self.assertEqual(cc._selection_hint(), "Select text first")
        cc._target = None
        self.assertEqual(cc._selection_hint(), "Select text first")


if __name__ == "__main__":
    unittest.main()
