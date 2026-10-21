"""The correction line is measured from the edit control's own character
positions (caret_win.word_rects_win32) - on hidden windows of this process,
nothing takes the focus."""
from __future__ import annotations

import ctypes
from ctypes import wintypes

import pytest

from mora.win.caret_win import word_rects_win32
from mora.win.text_win import send_msg

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.DestroyWindow.argtypes = [wintypes.HWND]

WS_POPUP = 0x80000000
ES_MULTILINE = 0x0004
WM_SETTEXT = 0x000C
EM_SETSEL = 0x00B1
EM_POSFROMCHAR = 0x00D6


@pytest.fixture(params=["EDIT"])
def edit(request):
    hwnd = user32.CreateWindowExW(0, request.param, "", WS_POPUP | ES_MULTILINE,
                                  -3000, -3000, 220, 400, None, None, None, None)
    assert hwnd, ctypes.get_last_error()

    def put(text: str):
        send_msg(hwnd, WM_SETTEXT, 0, text)
        n = len(text)
        send_msg(hwnd, EM_SETSEL, n, n)
        return hwnd

    yield request.param, put
    user32.DestroyWindow(hwnd)


def _pos(cls, hwnd, index):
    packed = send_msg(hwnd, EM_POSFROMCHAR, index, 0)
    return ctypes.c_short(packed & 0xFFFF).value, ctypes.c_short((packed >> 16) & 0xFFFF).value


def _screen(hwnd, x, y):
    pt = wintypes.POINT(x, y)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y


def test_the_word_is_measured_exactly(edit):
    cls, put = edit
    text = "ich hab das desk "
    hwnd = put(text)
    rects = word_rects_win32("desk ", 4, hwnd=hwnd)
    s = text.rfind("desk")
    x0, y0 = _screen(hwnd, *_pos(cls, hwnd, s))
    x1, _ = _screen(hwnd, *_pos(cls, hwnd, s + 4))
    assert rects == [(x0, y0, x1 - x0, 0)]


def test_typed_on_after_the_correction_still_finds_it(edit):
    cls, put = edit
    hwnd = put("ich hab das desk und ")
    rects = word_rects_win32("desk ", 4, hwnd=hwnd)
    assert rects and len(rects) == 1 and rects[0][2] > 10


def test_a_word_before_a_soft_wrap_stays_on_its_line(edit):
    # 220 px wide: the text wraps; the word is on an EARLIER line than the caret.
    cls, put = edit
    text = "word " * 12 + "desk " + "more " * 6
    hwnd = put(text)
    s = text.rfind("desk")
    rects = word_rects_win32("desk " + "more " * 6, 4, hwnd=hwnd)
    _, y_word = _screen(hwnd, *_pos(cls, hwnd, s))
    _, y_caret_line = _screen(hwnd, *_pos(cls, hwnd, len(text) - 2))
    assert y_caret_line > y_word
    assert rects and rects[-1][1] == y_word


def test_not_there_yet_is_an_empty_list(edit):
    _, put = edit
    hwnd = put("ich hab das dsek ")
    assert word_rects_win32("desk ", 4, hwnd=hwnd) == []


def test_rich_edit_is_left_to_ui_automation():
    # its EM_POSFROMCHAR would get a pointer into another process
    ctypes.WinDLL("Msftedit.dll")
    hwnd = user32.CreateWindowExW(0, "RICHEDIT50W", "", WS_POPUP | ES_MULTILINE,
                                  -3000, -3000, 220, 400, None, None, None, None)
    try:
        send_msg(hwnd, WM_SETTEXT, 0, "ich hab das desk ")
        assert word_rects_win32("desk ", 4, hwnd=hwnd) is None
    finally:
        user32.DestroyWindow(hwnd)
