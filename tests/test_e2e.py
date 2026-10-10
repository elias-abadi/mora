'End-to-end tests using a real native Win32 Edit control. A synthetic SendInput adapter delivers messages in order without typing into another application.'
from __future__ import annotations

import ctypes
import sys
import unittest
from unittest.mock import patch
from ctypes import wintypes
from pathlib import Path

if sys.platform != "win32":
    print("These tests require Windows.")
    raise SystemExit(0)

from mora.engine.core import DEFAULTS, Engine  # noqa: E402
from mora.win.hook import _KEYEVENTF_KEYUP, _KEYEVENTF_UNICODE, TypingAssistant  # noqa: E402
from mora.win.llhook import (VK_BACK, VK_LEFT, VK_LSHIFT, VK_RIGHT, VK_RSHIFT, VK_SHIFT, VK_TAB,  # noqa: E402
                    KeyEvent, translate)
from mora.win.text_win import send_msg  # noqa: E402

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.windll.kernel32
user32.DestroyWindow.argtypes = [ctypes.c_void_p]
user32.VkKeyScanW.restype = ctypes.c_short
user32.MapVirtualKeyW.restype = ctypes.c_uint

_WS_OVERLAPPEDWINDOW = 0x00CF0000
_WS_VISIBLE = 0x10000000
_WS_CHILD = 0x40000000
_ES_MULTILINE = 0x0004
_WM_GETTEXT = 0x000D
_WM_GETTEXTLENGTH = 0x000E
_WM_SETTEXT = 0x000C
_WM_CHAR = 0x0102
_WM_KEYDOWN = 0x0100
_WM_KEYUP = 0x0101
_EM_REPLACESEL = 0x00C2

ROOT = Path(__file__).resolve().parents[1]
BASE_DIR = ROOT / "mora" / "data"


class RealWin32EditWindow:
    def __init__(self, visible=True) -> None:
        user32.DefWindowProcW.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        WNDPROCTYPE = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p,
                                         ctypes.c_void_p)
        self.wnd_proc = WNDPROCTYPE(user32.DefWindowProcW)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROCTYPE),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HANDLE),
                        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
                        ("hIconSm", wintypes.HANDLE)]

        user32.CreateWindowExW.restype = ctypes.c_void_p
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                           ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                           ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        user32.SetFocus.argtypes = [ctypes.c_void_p]
        user32.SetFocus.restype = ctypes.c_void_p
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        wcls = WNDCLASSEXW()
        wcls.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wcls.lpfnWndProc = self.wnd_proc
        wcls.hInstance = kernel32.GetModuleHandleW(None)
        wcls.lpszClassName = "MoraE2ETestClass"
        user32.RegisterClassExW(ctypes.byref(wcls))
        self.hwnd_main = user32.CreateWindowExW(0, "MoraE2ETestClass", "mora E2E",
                                                _WS_OVERLAPPEDWINDOW | (_WS_VISIBLE if visible else 0), 100, 100, 500, 300,
                                                None, None, wcls.hInstance, None)
        self.hwnd_edit = user32.CreateWindowExW(0, "EDIT", "", _WS_CHILD | _WS_VISIBLE | _ES_MULTILINE,
                                                10, 10, 460, 240, self.hwnd_main, 101, wcls.hInstance, None)
        if visible:
            user32.SetFocus(self.hwnd_edit)
        self.pump()

    def pump(self) -> None:
        msg = wintypes.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), 0, 0, 0, 1):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def get_text(self) -> str:
        self.pump()
        length = int(send_msg(self.hwnd_edit, _WM_GETTEXTLENGTH, 0, 0))
        buf = ctypes.create_unicode_buffer(length + 1)
        send_msg(self.hwnd_edit, _WM_GETTEXT, length + 1, buf)
        return buf.value

    def clear(self) -> None:
        send_msg(self.hwnd_edit, _WM_SETTEXT, 0, "")
        self.pump()

    def inject(self, events: list) -> bool:
        'Deliver a SendInput block as ordered messages to the native Edit control.'
        # The injected block includes Shift because replacements use physical keys.
        shift = self._shift
        for e in events:
            ki = e.ki
            up = bool(ki.dwFlags & _KEYEVENTF_KEYUP)
            if ki.wVk in (VK_SHIFT, VK_LSHIFT, VK_RSHIFT) and not ki.dwFlags & _KEYEVENTF_UNICODE:
                shift = not up
                continue
            if up:
                continue
            if ki.dwFlags & _KEYEVENTF_UNICODE:
                send_msg(self.hwnd_edit, _EM_REPLACESEL, 1, chr(ki.wScan))
            elif ki.wVk == VK_BACK:
                send_msg(self.hwnd_edit, _WM_CHAR, 0x08, 0)
            elif ki.wVk in (VK_LEFT, VK_RIGHT):
                send_msg(self.hwnd_edit, _WM_KEYDOWN, ki.wVk, 0)
                send_msg(self.hwnd_edit, _WM_KEYUP, ki.wVk, 0)
            elif ki.wVk == VK_TAB:
                send_msg(self.hwnd_edit, _EM_REPLACESEL, 1, "\t")
            else:
                ch = translate(KeyEvent(vk=ki.wVk, scan=ki.wScan, down=True, extended=False,
                                        shift=shift, ctrl=False, alt=False, win=False, caps=False,
                                        time_ms=0))
                if ch:
                    send_msg(self.hwnd_edit, _EM_REPLACESEL, 1, ch)
        self.pump()
        return True

    _shift = False

    def destroy(self) -> None:
        if self.hwnd_main:
            user32.DestroyWindow(self.hwnd_main)
            self.hwnd_main = 0


_EM_GETSEL = 0x00B0
_FAKE_KEEP = []


def _fake_chromium_window() -> int:
    'An Electron-like shell answers EM_GETSEL but returns its title for WM_GETTEXT; it must not be mistaken for an edit control.'
    WNDPROCTYPE = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p,
                                     ctypes.c_void_p)

    def proc(hwnd, msg, wparam, lparam):
        if msg == _EM_GETSEL:
            return 1
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROCTYPE),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HANDLE),
                    ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
                    ("hIconSm", wintypes.HANDLE)]

    wnd_proc = WNDPROCTYPE(proc)
    _FAKE_KEEP.append(wnd_proc)          # Keep the ctypes callback alive.
    wcls = WNDCLASSEXW()
    wcls.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wcls.lpfnWndProc = wnd_proc
    wcls.hInstance = kernel32.GetModuleHandleW(None)
    wcls.lpszClassName = "MoraFakeChromium"
    user32.RegisterClassExW(ctypes.byref(wcls))
    return user32.CreateWindowExW(0, "MoraFakeChromium", "Claude", _WS_OVERLAPPEDWINDOW,
                                  0, 0, 200, 100, None, None, wcls.hInstance, None)


def key_event(ch: str, down: bool = True) -> KeyEvent:
    code = user32.VkKeyScanW(ord(ch))
    vk = code & 0xFF
    return KeyEvent(vk=vk, scan=user32.MapVirtualKeyW(vk, 0), down=down, extended=False,
                    shift=bool((code >> 8) & 1), ctrl=False, alt=False, win=False, caps=False, time_ms=0)


def special(vk: int, ctrl: bool = False) -> KeyEvent:
    return KeyEvent(vk=vk, scan=user32.MapVirtualKeyW(vk, 0), down=True, extended=False, shift=False,
                    ctrl=ctrl, alt=False, win=False, caps=False, time_ms=0)


class TestRealTypingEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Native message-based tests need no foreground activation. A visible
        # window previously captured real user keystrokes during model loading.
        cls.win = RealWin32EditWindow(visible=False)
        cls.engine = Engine(BASE_DIR, get_setting=DEFAULTS.get, load_personal=False)

    @classmethod
    def tearDownClass(cls):
        cls.win.destroy()

    def setUp(self):
        self.win.clear()
        self.engine.reset(start_certain=False)
        self.values = dict(DEFAULTS)
        self.values["enabled"] = True
        self.a = TypingAssistant(self.engine, self.values.get, inject=self.win.inject)

    def feed(self, text: str) -> None:
        for ch in text:
            ev = key_event(ch)
            self.win._shift = ev.shift
            self.a._handle_key(ev)
            self.a._handle_key(key_event(ch, down=False))
        self.win.pump()

    def test_1_transposition_in_flow(self):
        self.feed("das ist nciht gut ")
        self.assertEqual(self.win.get_text(), "das ist nicht gut ")

    def test_2_missing_letter_and_comma(self):
        self.feed("ich glaube dass wir das behebn können ")
        self.assertEqual(self.win.get_text(), "ich glaube, dass wir das beheben können ")

    def test_11_text_oracle_ignores_windows_that_are_not_text_fields(self):
        'A shell window title is not text around the caret, even when the shell answers selection messages.'
        from mora.win.text_win import TextInspector
        inspector = TextInspector()
        fake = _fake_chromium_window()
        try:
            self.assertIsNone(inspector._read_win32_edit(80, hwnd=fake),
                              "answering EM_GETSEL alone does not make a window a text field")
        finally:
            user32.DestroyWindow(fake)
        self.assertIsNone(inspector._read_win32_edit(80, hwnd=self.win.hwnd_main),
                          "a frame window is not a text field")
        ctx = inspector._read_win32_edit(80, hwnd=self.win.hwnd_edit)
        self.assertIsNotNone(ctx, "a real Edit control must be recognized")
        self.assertEqual(ctx.source, "win32_edit")

    def test_9_numbers_and_punctuation_stay_untouched(self):
        # Insert spaces only where typed or where the channel explains a missing separator.
        for text in ("das kostet 12,50 Euro ", "um 8:30 Uhr ", "Version 1.2.3 ist da ",
                     "am 3. Januar 2026 "):
            self.setUp()
            self.feed(text)
            self.assertEqual(self.win.get_text(), text)

    def test_10_ascii_transcription_of_umlauts(self):
        self.feed("ich habe 5 Aepfel ")
        self.assertEqual(self.win.get_text(), "ich habe 5 Äpfel ")

    def test_english_commas_and_literal_apostrophe(self):
        eng = Engine(BASE_DIR, language="en", get_setting=DEFAULTS.get, load_personal=False)
        self.a.engine = eng
        for typed, wanted in (
                ("I dont really know ", "I don't really know "),
                ("However I can help ", "However, I can help "),
                ("Because it was raining we stayed home ",
                 "Because it was raining, we stayed home ")):
            with self.subTest(typed=typed):
                self.win.clear()
                eng.reset(start_certain=False, clean_start=True)
                eng.recent.reset()
                self.feed(typed)
                self.assertEqual(self.win.get_text(), wanted)

    def test_3_missing_space(self):
        self.feed("gibt e s ein paar ")
        self.assertEqual(self.win.get_text(), "gibt es ein paar ")
        self.setUp()
        self.feed("So testenwir das ")
        self.assertEqual(self.win.get_text(), "So testen wir das ")

    def test_4_revision_one_word_back(self):
        self.feed("und deonnch gibt ")
        self.assertEqual(self.win.get_text(), "und dennoch gibt ")

    def test_5_ctrl_z_undoes_cleanly(self):
        self.feed("das ist nciht ")
        self.assertEqual(self.win.get_text(), "das ist nicht ")
        self.a._handle_key(special(0x5A, ctrl=True))
        self.win.pump()
        self.assertEqual(self.win.get_text(), "das ist nciht ")

    def test_5b_backspace_keeps_the_correction(self):
        self.feed("das ist nciht ")
        self.a._handle_key(special(VK_BACK))
        self.win.pump()
        self.assertEqual(self.win.get_text(), "das ist nicht")

    def test_6_fast_typing_after_tab_loses_nothing(self):
        self.feed("erfolgreic")
        self.a._handle_key(special(VK_TAB))
        self.feed("e Arbeit")
        self.assertEqual(self.win.get_text(), "erfolgreiche Arbeit")

    def test_7_correct_text_stays_untouched(self):
        text = "Die Kinder spielen im Garten, während wir das Essen vorbereiten. "
        self.feed(text)
        self.assertEqual(self.win.get_text(), text)

    def test_8_shadow_equals_document(self):
        self.feed("wir arbeiteb an dem Problem und ")
        self.assertTrue(self.win.get_text().endswith(self.engine.text))

    def test_11_verified_comma_and_split(self):
        self.a.verify_before = lambda expected: self.win.get_text().endswith(expected)
        self.feed("ich glaube dass testenwir richtig ist ")
        self.assertEqual(self.win.get_text(), "ich glaube, dass testen wir richtig ist ")
        self.assertEqual(self.a.aborted_edits, 0)

    def test_12_late_tab_offer_is_not_used(self):
        # Exercise the actual hook entry point, which ignores the application's own windows. A
        # fixed foreign target removes accidental dependence on whatever foreground window the
        # desktop happens to have.
        with patch("mora.win.hook.foreground_target", return_value=0x7F7F7F):
            self._late_tab()

    def _late_tab(self):
        self.a.require_display_ack = True
        self.feed("wahrsch")
        old = self.engine.decoder.current
        self.a.acknowledge_display(old)
        self.a.on_hook_key(key_event("e"))
        self.a.on_hook_key(special(VK_TAB))
        self.a._run_once()
        self.a._run_once()
        self.assertEqual(self.win.get_text(), "wahrsche\t")


if __name__ == "__main__":
    unittest.main(verbosity=2)
