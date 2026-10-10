'Snippet shortcuts carry the target window without requiring readable application text. Insert through the clipboard after modifiers are released; never route them through an unreliable selection capture (25 September 2026).'
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import Mock, patch

from mora import shortcuts
from mora.win.llhook import KeyEvent
from mora.snippets import SnippetStore


def _key_cap(vk, down=True, ctrl=False, alt=False, shift=False):
    return KeyEvent(vk=vk, scan=0, down=down, extended=False, shift=shift, ctrl=ctrl,
                    alt=alt, win=False, caps=False, time_ms=0)


class _Root:
    def __init__(self):
        self.plan = []

    def after(self, ms, f):
        self.plan.append((ms, f))

    def all_values(self):
        while self.plan:
            self.plan.pop(0)[1]()


class HookPassesTheWindow(unittest.TestCase):
    def test_snippet_notice_carries_the_window(self):
        from mora.win.hook import TypingAssistant
        events = []
        app = TypingAssistant(Mock(), lambda _k: False,
                              listener=lambda kind, value: events.append((kind, value)))
        app.snippet_bindings = {shortcuts.Shortcut(0x71, ctrl=True, alt=True): "abc"}
        with patch("mora.win.hook.foreground_target", return_value=4242):
            self.assertTrue(app.on_hook_key(_key_cap(0x71, ctrl=True, alt=True)))
            self.assertTrue(app.on_hook_key(_key_cap(0x71, down=False)))
            while not app.queue.empty():
                app._run_once()
        self.assertIn(("hotkey", ("snippet", "abc", 4242)), events)

    def test_window_change_before_processing_drops_shortcut(self):
        from mora.win.hook import TypingAssistant
        events = []
        app = TypingAssistant(Mock(), lambda _k: False,
                              listener=lambda kind, value: events.append((kind, value)))
        app.snippet_bindings = {shortcuts.Shortcut(0x71, ctrl=True, alt=True): "abc"}
        with patch("mora.win.hook.foreground_target", return_value=4242):
            app.on_hook_key(_key_cap(0x71, ctrl=True, alt=True))
        with patch("mora.win.hook.foreground_target", return_value=99):
            while not app.queue.empty():
                app._run_once()
        self.assertFalse([e for e in events if e[0] == "hotkey"])


class UiTypesWithoutAppText(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.store = SnippetStore(Path(self._dir.name) / "snippets.json")
        self.snippet = self.store.add("Gruss", "", "Viele Gruesse")

    def tearDown(self):
        self._dir.cleanup()

    def _cc(self):
        from mora.ui.control_center import ControlCenter
        cc = ControlCenter.__new__(ControlCenter)
        cc.root = _Root()
        cc.snippets = self.store
        cc._tool_enabled = lambda name: True
        cc._live_enabled = lambda: True
        cc.live = Mock()
        cc.typed = []

        def typing(text, target):
            cc.typed.append((text, target))
            f = Future()
            f.set_result("sent")
            return f
        cc.on_type = typing
        cc.copied = []
        cc._copy = lambda text, note: cc.copied.append(text) or True
        # An app without readable text returns target 0 from capture. Snippets must capture the
        # window without requesting text.
        cc.capture_target = Mock(side_effect=AssertionError("capture fuer Snippet"))
        cc.commands = __import__("queue").Queue()
        cc._ensure_thread = lambda: None
        return cc

    def test_whatsapp_case_is_typed_not_pasted(self):
        cc = self._cc()
        cc.insert_snippet(self.snippet.id, 4242)
        kind_value, arguments = cc.commands.get_nowait()
        self.assertEqual(kind_value, "snippet_hotkey")
        with patch("mora.win.tool_bridge.ToolBridge._modifiers_released", return_value=True):
            cc._type_snippet(*arguments)
        cc.root.all_values()
        self.assertEqual(cc.typed, [("Viele Gruesse", 4242)])
        self.assertEqual(cc.copied, [])

    def test_without_window_clipboard_is_the_fallback(self):
        cc = self._cc()
        cc._type_snippet(self.snippet.id, 0)
        self.assertEqual(cc.typed, [])
        self.assertEqual(cc.copied, ["Viele Gruesse"])

    def test_not_typed_means_pasted(self):
        cc = self._cc()

        def stale(text, target):
            f = Future()
            f.set_result("stale")
            return f
        cc.on_type = stale
        with patch("mora.win.tool_bridge.ToolBridge._modifiers_released", return_value=True):
            cc._type_snippet(self.snippet.id, 4242)
        cc.root.all_values()
        self.assertEqual(cc.copied, ["Viele Gruesse"])


if __name__ == "__main__":
    unittest.main()
