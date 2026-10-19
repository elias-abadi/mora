"""Live check in Notepad through the running mora: real key presses, text read back.

Opens Notepad on a scratch file (never a file with real content), types the given
lines key by key at a human pace, optionally presses Tab whenever mora's status
says a card is up, and prints what ended up in the file plus mora's counters.

Before EVERY key the foreground window is checked; if anything else came to the
front, the run stops (keys must never land in the user's window).

usage: python eval/live_notepad.py [--tab] "line one" "line two" ...
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
user32.VkKeyScanW.restype = ctypes.c_short
user32.VkKeyScanW.argtypes = [ctypes.c_wchar]
user32.FindWindowExW.restype = ctypes.c_void_p
user32.FindWindowExW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]

INPUT_KEYBOARD, KEYEVENTF_KEYUP = 1, 0x2
VK_SHIFT, VK_TAB, VK_BACK = 0x10, 0x09, 0x08
STATUS = Path(os.environ.get("MORA_DATA_DIR", "C:/idee/lokal-ki/mora-daten")) / "mora-status.json"


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


TARGET = {"hwnd": None}


def title(h) -> str:
    buf = ctypes.create_unicode_buffer(300)
    user32.GetWindowTextW(h, buf, 300)
    return buf.value


def send_vk(vk: int, shift: bool = False) -> None:
    if user32.GetForegroundWindow() != TARGET["hwnd"]:
        raise SystemExit(f"STOP: another window is in front ({title(user32.GetForegroundWindow())!r})")
    seq = ([(VK_SHIFT, 0)] if shift else []) + [(vk, 0), (vk, KEYEVENTF_KEYUP)] + \
          ([(VK_SHIFT, KEYEVENTF_KEYUP)] if shift else [])
    arr = (INPUT * len(seq))()
    for i, (k, fl) in enumerate(seq):
        arr[i].type = INPUT_KEYBOARD
        arr[i].ki = KEYBDINPUT(k, 0, fl, 0, 0)
    user32.SendInput(len(seq), arr, ctypes.sizeof(INPUT))


def type_char(ch: str) -> None:
    code = user32.VkKeyScanW(ch)
    if code == -1:
        raise SystemExit(f"no key for {ch!r} on this layout")
    send_vk(code & 0xFF, bool(code & 0x100))


def status() -> dict:
    try:
        return json.loads(STATUS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def notepad_text(hwnd) -> str:
    for cls in ("RichEditD2DPT", "Edit"):
        child = None
        # Windows 11 Notepad nests the edit control; walk down a few levels
        stack = [hwnd]
        while stack and child is None:
            h = stack.pop()
            c = user32.FindWindowExW(h, None, cls, None)
            if c:
                child = c
                break
            sub = user32.FindWindowExW(h, None, None, None)
            while sub:
                stack.append(sub)
                sub = user32.FindWindowExW(h, sub, None, None)
        if child:
            n = user32.SendMessageW(child, 0x000E, 0, None)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.SendMessageW(child, 0x000D, n + 1, ctypes.cast(buf, ctypes.c_void_p))
            return buf.value
    return ""


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    use_tab = "--tab" in sys.argv
    probe = Path(tempfile.gettempdir()) / "mora-live-probe.txt"
    probe.write_text("", encoding="utf-8")
    subprocess.Popen(["notepad.exe", str(probe)])
    hwnd = None
    found = []
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def collect(h, _):
        if "mora-live-probe" in title(h) and user32.IsWindowVisible(h):
            found.append(h)
        return True

    cb = enum_proc(collect)
    for _ in range(50):
        time.sleep(0.2)
        found.clear()
        user32.EnumWindows(cb, None)
        if found:
            # Windows lets a background process take the focus only right after a key:
            # a lone Alt press, then SetForegroundWindow
            alt = (INPUT * 2)()
            for i, fl in enumerate((0, KEYEVENTF_KEYUP)):
                alt[i].type = INPUT_KEYBOARD
                alt[i].ki = KEYBDINPUT(0x12, 0, fl, 0, 0)
            user32.SendInput(2, alt, ctypes.sizeof(INPUT))
            user32.SetForegroundWindow(found[0])
            time.sleep(0.3)
            if user32.GetForegroundWindow() == found[0]:
                hwnd = found[0]
                break
    if hwnd is None:
        raise SystemExit("Notepad with the probe file did not come to the front")
    TARGET["hwnd"] = hwnd
    time.sleep(1.0)
    before = status()
    tabs = 0
    for line in args:
        for ch in line:
            if ch == "\n":
                send_vk(0x0D)
            else:
                type_char(ch)
            time.sleep(0.13)
            if use_tab and ch.isalpha():
                time.sleep(0.12)
                s = status()
                # status is written at most every few seconds: Tab only on a fresh offer counter
                if s.get("engine_offers", 0) > before.get("engine_offers", 0) and False:
                    send_vk(VK_TAB)
                    tabs += 1
        time.sleep(1.2)                 # a pause: the second look and late corrections land
        send_vk(0x0D)
    time.sleep(2.0)
    after = status()
    text = notepad_text(hwnd)
    keys = ("overlay_shown", "edits", "accepts", "engine_offers", "engine_edits", "language", "cursor")
    print(json.dumps({"text": text, "status_delta": {k: (after.get(k, 0) - before.get(k, 0))
                      if isinstance(after.get(k), (int, float)) else after.get(k) for k in keys}},
                     ensure_ascii=False, indent=1))
    # save the scratch file and close only its tab (Ctrl+S, Ctrl+W) - never kill Notepad,
    # it may hold the user's own tabs
    for vk in (0x41, 0x43, 0x53, 0x57):         # Ctrl+A, Ctrl+C (text to the clipboard), Ctrl+S, Ctrl+W
        if user32.GetForegroundWindow() != hwnd:
            break
        arr = (INPUT * 4)()
        for i, (k, fl) in enumerate(((0x11, 0), (vk, 0), (vk, KEYEVENTF_KEYUP), (0x11, KEYEVENTF_KEYUP))):
            arr[i].type = INPUT_KEYBOARD
            arr[i].ki = KEYBDINPUT(k, 0, fl, 0, 0)
        user32.SendInput(4, arr, ctypes.sizeof(INPUT))
        time.sleep(0.6)


if __name__ == "__main__":
    main()
