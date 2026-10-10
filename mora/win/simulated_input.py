"""Window-free input helpers shared by the keyboard protocol tests and evals."""
from __future__ import annotations

import ctypes

from mora.win.hook import _KEYEVENTF_KEYUP, _KEYEVENTF_UNICODE
from mora.win.llhook import (VK_BACK, VK_LEFT, VK_LSHIFT, VK_RIGHT, VK_RSHIFT,
                    VK_SHIFT, VK_TAB, KeyEvent, translate)


user32 = ctypes.windll.user32
user32.VkKeyScanW.restype = ctypes.c_short
user32.MapVirtualKeyW.restype = ctypes.c_uint


def key_event(ch: str, down: bool = True) -> KeyEvent:
    """KeyEvent for a character in the current layout (VkKeyScan + MapVirtualKey)."""
    code = user32.VkKeyScanW(ord(ch))
    vk = code & 0xFF
    shift = bool((code >> 8) & 1)
    scan = user32.MapVirtualKeyW(vk, 0)
    return KeyEvent(vk=vk, scan=scan, down=down, extended=False, shift=shift, ctrl=False, alt=False,
                    win=False, caps=False, time_ms=0)


def special(vk: int, down: bool = True, ctrl: bool = False, alt: bool = False,
            shift: bool = False) -> KeyEvent:
    return KeyEvent(vk=vk, scan=user32.MapVirtualKeyW(vk, 0), down=down, extended=False, shift=shift,
                    ctrl=ctrl, alt=alt, win=False, caps=False, time_ms=0)


class FakeScreen:
    """Applies SendInput blocks to a text buffer the way an edit control would."""

    def __init__(self) -> None:
        self._text = ""
        self.caret = 0
        self.blocks: list[list] = []

    @property
    def text(self) -> str:
        return self._text

    @text.setter
    def text(self, value: str) -> None:
        self._text = value
        self.caret = len(value)

    def _put(self, ch: str) -> None:
        self._text = self._text[:self.caret] + ch + self._text[self.caret:]
        self.caret += 1

    def inject(self, events: list) -> bool:
        self.blocks.append(events)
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
                self._put(chr(ki.wScan))
            elif ki.wVk == VK_BACK:
                if self.caret:
                    self._text = self._text[:self.caret - 1] + self._text[self.caret:]
                    self.caret -= 1
            elif ki.wVk == VK_LEFT:
                self.caret = max(0, self.caret - 1)
            elif ki.wVk == VK_RIGHT:
                self.caret = min(len(self._text), self.caret + 1)
            elif ki.wVk == VK_TAB:
                self._put(chr(9))
            else:
                ch = translate(KeyEvent(vk=ki.wVk, scan=ki.wScan, down=True, extended=False,
                                        shift=shift, ctrl=False, alt=False, win=False, caps=self._caps,
                                        time_ms=0))
                if ch:
                    self._put(ch)
        self._shift = shift
        return True

    _shift = False
    _caps = False
