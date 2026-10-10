"""Real focus-loss/selection replacement test in a native Win32 edit field."""
import ctypes
import multiprocessing
import time
import unittest
from unittest.mock import Mock, patch

from test_e2e import RealWin32EditWindow
from mora.win.text_win import TextInspector, send_msg
from mora.win.tool_bridge import CapturedTarget, ToolBridge


_WM_SETTEXT = 0x000C
_EM_SETSEL = 0x00B1


class AiSelectionRealEndToEnd(unittest.TestCase):
    def test_focus_is_restored_and_only_captured_selection_is_replaced(self):
        win = RealWin32EditWindow()
        try:
            send_msg(win.hwnd_edit, _WM_SETTEXT, 0, "Das ist ein test")
            send_msg(win.hwnd_edit, _EM_SETSEL, 12, 16)
            win.pump()

            assistant = Mock()
            inspector = TextInspector()
            context = inspector.get_context(256, hwnd=win.hwnd_edit)
            self.assertEqual(context.selection, "test")
            target = CapturedTarget(win.hwnd_main, win.hwnd_edit,
                                    context.text_before or "", context.selection)
            bridge = ToolBridge(assistant, inspector)

            # The test runner/Codex is foreground here, just as Type is while
            # its status card is visible. The bridge must recover the edit.
            self.assertEqual(bridge.replace_selection("Test", target), "sent")
            self.assertEqual(win.get_text(), "Das ist ein Test")
            assistant.request_reset.assert_called_once_with(False, False)
        finally:
            win.destroy()


def _remote_edit(connection):
    """A separately pumping target, matching a real external application."""
    win = RealWin32EditWindow()
    try:
        send_msg(win.hwnd_edit, _WM_SETTEXT, 0, "Das ist ein test")
        send_msg(win.hwnd_edit, _EM_SETSEL, 12, 16)
        connection.send((win.hwnd_main, win.hwnd_edit))
        running = True
        while running:
            win.pump()
            if connection.poll(.01):
                command = connection.recv()
                if command == "text":
                    connection.send(win.get_text())
                elif command == "stop":
                    running = False
            time.sleep(.002)
    finally:
        win.destroy()
        connection.close()


class AiSelectionWorkerEndToEnd(unittest.TestCase):
    def test_production_context_worker_replaces_external_edit(self):
        from mora.win.context_worker import ContextWorker
        parent, child = multiprocessing.Pipe()
        process = multiprocessing.Process(target=_remote_edit, args=(child,))
        process.start()
        try:
            hwnd, focus = parent.recv()
            inspector = ContextWorker(TextInspector)
            context = inspector.get_context(256, hwnd=focus, timeout=5.0)
            self.assertIsNotNone(context)
            self.assertEqual(context.selection, "test")
            target = CapturedTarget(hwnd, focus, context.text_before or "", context.selection)
            assistant = Mock()
            bridge = ToolBridge(assistant, inspector)
            self.assertEqual(bridge.replace_selection("Test", target), "sent")
            parent.send("text")
            self.assertEqual(parent.recv(), "Das ist ein Test")
        finally:
            if process.is_alive():
                parent.send("stop")
            process.join(3)
            if process.is_alive():
                process.terminate()
                process.join(2)
            parent.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
