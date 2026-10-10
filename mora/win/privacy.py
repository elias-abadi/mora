"""Fail-closed focus privacy checks, without UIA calls on the keyboard thread.

Only a recent, explicitly non-password UIA result permits assistance. Focus
events invalidate it, including DOM focus changes within the same browser HWND.
Unavailable or hung accessibility providers leave normal keystrokes untouched.
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

from mora.win.caret_win import focus_hwnd, UiaCaret
from mora.win.hook import foreground_target


def native_password(hwnd):
    """ES_PASSWORD applies to native Edit/RichEdit controls; no messages sent."""
    if not hwnd:
        return False
    user = ctypes.windll.user32
    name = ctypes.create_unicode_buffer(128)
    user.GetClassNameW(ctypes.c_void_p(hwnd), name, len(name))
    if 'edit' not in name.value.lower():
        return False
    get_style = user.GetWindowLongW
    get_style.argtypes = [ctypes.c_void_p, ctypes.c_int]
    get_style.restype = ctypes.c_long
    return bool(get_style(ctypes.c_void_p(hwnd), -16) & 0x20)


class PrivacyGuard:
    MAX_AGE = .25

    def __init__(self):
        self._generation = 0
        self._state = None
        self._stop = threading.Event()
        self._events_ready = threading.Event()
        self._events_ok = False
        self._event_thread_id = 0
        self._events = threading.Thread(target=self._watch_focus, name='privacy-focus', daemon=True)
        self._reader = threading.Thread(target=self._run, name='privacy-reader', daemon=True)
        self._events.start()
        self._reader.start()

    def invalidate(self):
        self._generation += 1
        self._state = None

    def allows_input(self):
        state = self._state
        if not self._events_ok or state is None:
            return False
        generation, hwnd, focus, updated = state
        return (generation == self._generation and hwnd == foreground_target()
                and focus == focus_hwnd() and time.monotonic() - updated < self.MAX_AGE
                and not native_password(focus))

    def _read(self, reader):
        generation = self._generation
        hwnd, focus = foreground_target(), focus_hwnd()
        if not hwnd or not focus or native_password(focus) or not reader.available:
            return None
        element = reader._focused_text_element()
        if element is None:
            return None
        # The convenient CurrentIsPassword getter substitutes False when a
        # provider does not implement the property. Ignore defaults so that
        # UIA's reserved NotSupported object cannot grant privacy permission.
        password = element.GetCurrentPropertyValueEx(30019, True)
        if password is not False or not element.CurrentHasKeyboardFocus:
            return None
        if (generation != self._generation or hwnd != foreground_target()
                or focus != focus_hwnd()):
            return None
        return generation, hwnd, focus, time.monotonic()

    def _run(self):
        reader = UiaCaret()
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                state = self._read(reader)
                self._state = state if time.monotonic() - started < self.MAX_AGE else None
            except Exception:
                self._state = None
            self._stop.wait(.05)

    def _watch_focus(self):
        user = ctypes.WinDLL('user32', use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, wintypes.DWORD,
                                          wintypes.HWND, wintypes.LONG, wintypes.LONG,
                                          wintypes.DWORD, wintypes.DWORD)
        callback = callback_type(lambda *_: self.invalidate())
        user.SetWinEventHook.argtypes = [wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                        callback_type, wintypes.DWORD, wintypes.DWORD,
                                        wintypes.DWORD]
        user.SetWinEventHook.restype = ctypes.c_void_p
        user.UnhookWinEvent.argtypes = [ctypes.c_void_p]
        self._event_thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        hooks = [user.SetWinEventHook(event, event, None, callback, 0, 0, 0)
                 for event in (0x0003, 0x8005)]  # foreground and object focus
        self._events_ok = all(hooks)
        self._events_ready.set()
        try:
            msg = wintypes.MSG()
            while self._events_ok and not self._stop.is_set() and user.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user.TranslateMessage(ctypes.byref(msg))
                user.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._events_ok = False
            self.invalidate()
            for hook in hooks:
                if hook:
                    user.UnhookWinEvent(hook)

    def stop(self):
        self._stop.set()
        self.invalidate()
        if self._event_thread_id:
            ctypes.windll.user32.PostThreadMessageW(self._event_thread_id, 0x0012, 0, 0)
        self._events.join(timeout=.5)
        self._reader.join(timeout=.5)
