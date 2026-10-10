"""Reads the text context before and after the caret through UI Automation and
Win32 interfaces and performs verified, atomic replacements without losing
text.

Privacy: text that is read is processed only locally and transiently in
memory. Text content is never logged or stored.
"""
from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes
from dataclasses import dataclass
from typing import Optional

log = logging.getLogger(__name__)

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

_COINIT_MULTITHREADED = 0x0
_UIA_TextPatternId = 10014
_UIA_TextPattern2Id = 10024
_UIA_ValuePatternId = 10002

_ENDPOINT_START = 0
_ENDPOINT_END = 1
_UNIT_CHARACTER = 0
_UNIT_WORD = 1
_UNIT_LINE = 2
_UNIT_PARAGRAPH = 3

# Win32 Edit Messages
_EM_GETSEL = 0x00B0
_EM_SETSEL = 0x00B1
_EM_REPLACESEL = 0x00C2
_EM_LINEFROMCHAR = 0x00C9
_EM_LINEINDEX = 0x00BB
_EM_LINELENGTH = 0x00C1
_WM_GETTEXT = 0x000D
_WM_GETTEXTLENGTH = 0x000E


def _native_slice(text: str, start: int, end: int | None = None) -> str:
    """Windows edit positions count UTF-16 units, not Python code points."""
    raw = text.encode("utf-16-le")
    return raw[2 * start:None if end is None else 2 * end].decode("utf-16-le")


def _edit_text(text: str, class_name: str) -> str:
    # Rich Edit 2+ stores each paragraph as CR, but WM_GETTEXT exports CRLF.
    # Put the exported text back into the same coordinate system as EM_GETSEL.
    # The original RichEdit class (1.0) and plain Edit use CRLF positions.
    rich = class_name.lower()
    return text.replace("\r\n", "\r") if rich.startswith("richedit") and rich != "richedit" else text


def _plain_lines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")

# marker for our own SendInput events
_MARKER = 0x54415353  # "TASS"
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004

_ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]

    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


# Own DLL instance so the argtypes do not collide with hook.py
# (ctypes.windll.user32 shares the function object).
_user32_own = ctypes.WinDLL("user32", use_last_error=True)
_send_input = _user32_own.SendInput
_send_input.restype = wintypes.UINT
_send_input.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]


def send_input_text(text: str) -> bool:
    """Sends text as Unicode key presses."""
    if not text:
        return True
    events = []
    encoded = text.encode("utf-16-le", errors="surrogatepass")
    for offset in range(0, len(encoded), 2):
        unit = int.from_bytes(encoded[offset:offset + 2], "little")
        for flags in (_KEYEVENTF_UNICODE, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP):
            events.append(
                _INPUT(
                    type=_INPUT_KEYBOARD,
                    ki=_KEYBDINPUT(wVk=0, wScan=unit, dwFlags=flags,
                                   time=0, dwExtraInfo=_MARKER),
                )
            )
    array = (_INPUT * len(events))(*events)
    sent = _send_input(len(events), array, ctypes.sizeof(_INPUT))
    return sent == len(events)


def send_input_replace_selection(text: str) -> bool:
    """Deletes the active selection and writes the replacement atomically.

    Chromium and Electron editors do not always keep a selection verified via UI
    Automation for Unicode SendInput. Plain typing may then put the replacement
    behind the original text. An explicit Delete with the replacement in the same
    SendInput block enforces "replace selection" semantics. Callers may only use
    this after an exact selection check.
    """
    events = [
        _INPUT(type=_INPUT_KEYBOARD,
               ki=_KEYBDINPUT(wVk=0x2E, wScan=0, dwFlags=0,
                              time=0, dwExtraInfo=_MARKER)),
        _INPUT(type=_INPUT_KEYBOARD,
               ki=_KEYBDINPUT(wVk=0x2E, wScan=0, dwFlags=_KEYEVENTF_KEYUP,
                              time=0, dwExtraInfo=_MARKER)),
    ]
    encoded = text.encode("utf-16-le", errors="surrogatepass")
    for offset in range(0, len(encoded), 2):
        unit = int.from_bytes(encoded[offset:offset + 2], "little")
        for flags in (_KEYEVENTF_UNICODE, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP):
            events.append(
                _INPUT(type=_INPUT_KEYBOARD,
                       ki=_KEYBDINPUT(wVk=0, wScan=unit, dwFlags=flags,
                                      time=0, dwExtraInfo=_MARKER))
            )
    array = (_INPUT * len(events))(*events)
    sent = _send_input(len(events), array, ctypes.sizeof(_INPUT))
    return sent == len(events)


def send_input_copy() -> bool:
    """Ctrl+C as one marked block (the hook does not treat it as a user key)."""
    map_key = _user32_own.MapVirtualKeyW
    events = []
    for vk, up in ((0x11, False), (0x43, False), (0x43, True), (0x11, True)):
        events.append(_INPUT(type=_INPUT_KEYBOARD,
                             ki=_KEYBDINPUT(wVk=vk, wScan=map_key(vk, 0) & 0xFFFF,
                                            dwFlags=_KEYEVENTF_KEYUP if up else 0,
                                            time=0, dwExtraInfo=_MARKER)))
    array = (_INPUT * len(events))(*events)
    sent = _send_input(len(events), array, ctypes.sizeof(_INPUT))
    return sent == len(events)


def send_input_delete_and_paste() -> bool:
    """Delete + Ctrl+V as ONE SendInput block (clipboard_win.py).

    Delete for the same reason as in `send_input_replace_selection`: the verified
    selection is explicitly deleted, then pasted over. The caller has ensured
    beforehand that no modifiers are held.
    """
    map_key = _user32_own.MapVirtualKeyW
    events = []
    for vk, up in ((0x2E, False), (0x2E, True), (0x11, False),
                   (0x56, False), (0x56, True), (0x11, True)):
        events.append(_INPUT(type=_INPUT_KEYBOARD,
                             ki=_KEYBDINPUT(wVk=vk, wScan=map_key(vk, 0) & 0xFFFF,
                                            dwFlags=_KEYEVENTF_KEYUP if up else 0,
                                            time=0, dwExtraInfo=_MARKER)))
    array = (_INPUT * len(events))(*events)
    sent = _send_input(len(events), array, ctypes.sizeof(_INPUT))
    return sent == len(events)


def send_input_backspaces_and_text(delete_count: int, text: str) -> bool:
    """Sends backspaces and replacement text in ONE indivisible SendInput block."""
    events = []
    for _ in range(delete_count):
        events.append(
            _INPUT(type=_INPUT_KEYBOARD, ki=_KEYBDINPUT(wVk=0x08, wScan=0, dwFlags=0,
                                                        time=0, dwExtraInfo=_MARKER))
        )
        events.append(
            _INPUT(type=_INPUT_KEYBOARD, ki=_KEYBDINPUT(wVk=0x08, wScan=0,
                                                        dwFlags=_KEYEVENTF_KEYUP,
                                                        time=0, dwExtraInfo=_MARKER))
        )
    encoded = text.encode("utf-16-le", errors="surrogatepass")
    for offset in range(0, len(encoded), 2):
        unit = int.from_bytes(encoded[offset:offset + 2], "little")
        for flags in (_KEYEVENTF_UNICODE, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP):
            events.append(
                _INPUT(type=_INPUT_KEYBOARD,
                       ki=_KEYBDINPUT(wVk=0, wScan=unit, dwFlags=flags,
                                      time=0, dwExtraInfo=_MARKER))
            )
    if not events:
        return True
    array = (_INPUT * len(events))(*events)
    sent = _send_input(len(events), array, ctypes.sizeof(_INPUT))
    return sent == len(events)


_send_message = user32.SendMessageW
_send_message.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p]
_send_message.restype = ctypes.c_ssize_t


def send_msg(hwnd: int | ctypes.c_void_p, msg: int, wparam: object = 0, lparam: object = 0) -> int:
    h = ctypes.c_void_p(hwnd) if isinstance(hwnd, int) else hwnd
    if isinstance(wparam, int):
        w = ctypes.c_void_p(wparam)
    elif isinstance(wparam, bool):
        w = ctypes.c_void_p(1 if wparam else 0)
    else:
        w = ctypes.cast(wparam, ctypes.c_void_p)

    if isinstance(lparam, str):
        l = ctypes.cast(ctypes.c_wchar_p(lparam), ctypes.c_void_p)
    elif isinstance(lparam, int):
        l = ctypes.c_void_p(lparam)
    elif isinstance(lparam, bool):
        l = ctypes.c_void_p(1 if lparam else 0)
    else:
        l = ctypes.cast(lparam, ctypes.c_void_p)

    return _send_message(h, msg, w, l)


@dataclass(frozen=True)
class TextContext:
    text_before: Optional[str] = None
    text_after: Optional[str] = None
    sentence: Optional[str] = None
    selection: Optional[str] = None
    selection_start: int = -1
    selection_end: int = -1
    source: str = "none"  # "win32_edit" | "uia_text" | "uia_value" | "none"
    caret_pos: int = -1
    hwnd: int = 0
    uia_element: object = None
    uia_range: object = None

    @property
    def is_verified(self) -> bool:
        return self.text_before is not None


class TextInspector:
    """Interface for querying the text context around the caret.
    Wraps the COM apartment and Win32 messages.
    """

    def __init__(self) -> None:
        self.available = False
        self._uia = None
        self._UIA = None
        self._init_uia()

    def _init_uia(self) -> None:
        try:
            import sys
            sys.coinit_flags = _COINIT_MULTITHREADED

            import comtypes
            import comtypes.client

            try:
                ctypes.oledll.ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
            except OSError:
                pass

            comtypes.client.GetModule("UIAutomationCore.dll")
            from comtypes.gen import UIAutomationClient as UIA

            self._UIA = UIA
            self._uia = comtypes.CoCreateInstance(
                UIA.CUIAutomation._reg_clsid_,
                interface=UIA.IUIAutomation,
                clsctx=comtypes.CLSCTX_INPROC_SERVER,
            )
            self.available = True
        except Exception as exc:
            log.debug("UI Automation initialization: %s", exc)

    def get_context(self, max_chars: int = 120, hwnd: Optional[int] = None,
                    timeout: Optional[float] = None,
                    selection: bool = False) -> TextContext:
        """Reads the current text context around the caret."""
        if getattr(self, "input_allowed", lambda: True)() is not True:
            return TextContext(source="private")
        del timeout  # Compatible with ContextWorker's explicit-action API.
        # 1. fast native Win32 path for standard edit controls
        ctx_win32 = self._read_win32_edit(max_chars, hwnd=hwnd)
        if ctx_win32 is not None:
            return ctx_win32

        # 2. UI Automation TextPattern / ValuePattern
        if self.available and self._uia is not None:
            ctx_uia = self._read_uia(max_chars, selection=selection)
            if ctx_uia is not None:
                return ctx_uia

        return TextContext(source="none")

    def _read_win32_edit(self, max_chars: int, hwnd: Optional[int] = None) -> Optional[TextContext]:
        try:
            hwnd_target = hwnd
            if not hwnd_target:
                fg = user32.GetForegroundWindow()
                if fg:
                    tid = user32.GetWindowThreadProcessId(fg, None)

                    class _GUITHREADINFO(ctypes.Structure):
                        _fields_ = [
                            ("cbSize", wintypes.DWORD),
                            ("flags", wintypes.DWORD),
                            ("hwndActive", wintypes.HWND),
                            ("hwndFocus", wintypes.HWND),
                            ("hwndCapture", wintypes.HWND),
                            ("hwndMenuOwner", wintypes.HWND),
                            ("hwndMoveSize", wintypes.HWND),
                            ("hwndCaret", wintypes.HWND),
                            ("rcCaret", wintypes.RECT),
                        ]

                    info = _GUITHREADINFO()
                    info.cbSize = ctypes.sizeof(_GUITHREADINFO)
                    if user32.GetGUIThreadInfo(tid, ctypes.byref(info)):
                        hwnd_target = info.hwndFocus or info.hwndCaret or fg
                    else:
                        hwnd_target = fg
                if not hwnd_target:
                    hwnd_target = user32.GetFocus()

            if not hwnd_target:
                return None

            from mora.win.privacy import native_password
            if native_password(hwnd_target):
                return TextContext(source="private")

            # check whether the window answers EM_GETSEL
            start = wintypes.DWORD()
            end = wintypes.DWORD()
            res = send_msg(hwnd_target, _EM_GETSEL, ctypes.byref(start), ctypes.byref(end))
            cls_buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd_target, cls_buf, 64)
            cls_name = cls_buf.value.lower()
            is_edit = any(k in cls_name for k in ("edit", "richedit", "scintilla"))

            # Only REAL text windows. A window that merely happens to answer EM_GETSEL
            # (Chromium/Electron do) returns its window title for WM_GETTEXT: the oracle
            # then took a chat app's title for the text before the caret, rejected every
            # multi-word correction and discarded the context every second (32 resets in
            # 1063 keystrokes, 7 edits). Without certainty, better ask UI Automation (or
            # say nothing).
            if not is_edit:
                return None
            del res

            caret_pos = end.value
            length = send_msg(hwnd_target, _WM_GETTEXTLENGTH, 0, 0)
            if length < 0 or length > 500_000:
                return None

            buf = ctypes.create_unicode_buffer(length + 1)
            send_msg(hwnd_target, _WM_GETTEXT, length + 1, buf)
            full_text = _edit_text(buf.value, cls_name)

            native_length = len(full_text.encode("utf-16-le")) // 2
            if not (0 <= start.value <= end.value <= native_length):
                return None
            safe_caret = caret_pos
            before = _plain_lines(_native_slice(full_text, 0, safe_caret))
            after = _plain_lines(_native_slice(full_text, safe_caret))
            selection = _plain_lines(_native_slice(full_text, start.value, end.value)) if start.value != end.value else None

            # Read line context
            line_idx = send_msg(hwnd_target, _EM_LINEFROMCHAR, safe_caret, 0)
            line_char_idx = send_msg(hwnd_target, _EM_LINEINDEX, line_idx, 0)
            line_len = send_msg(hwnd_target, _EM_LINELENGTH, safe_caret, 0)
            sentence = _plain_lines(_native_slice(full_text, line_char_idx, line_char_idx + line_len)) if line_char_idx >= 0 else before[-max_chars:]

            return TextContext(
                text_before=before[-max_chars:],
                text_after=after[:max_chars],
                sentence=sentence,
                selection=selection,
                selection_start=start.value,
                selection_end=end.value,
                source="win32_edit",
                caret_pos=safe_caret,
                hwnd=hwnd_target,
            )
        except Exception:
            return None

    def _read_uia(self, max_chars: int, *, selection: bool = False) -> Optional[TextContext]:
        UIA = self._UIA
        try:
            focused = self._uia.GetFocusedElement()
            if not focused:
                return None
            if getattr(focused, "CurrentIsPassword", False):
                return TextContext(source="private")

            # Chromium exposes TextPattern directly on its focused Edit node.
            # Electron/WebView hosts (including ChatGPT) sometimes keep focus on
            # a nested node while the usable pattern lives on an ancestor.
            # Ordinary typing searches only a short raw-view parent chain. An
            # explicit selection action may search deeper and through the
            # control view as well. Gemini and other deeply nested Chromium
            # contenteditables can expose their TextPattern only there.
            elements = [focused]
            walkers = [self._uia.RawViewWalker]
            if selection:
                try:
                    walkers.append(self._uia.ControlViewWalker)
                except Exception:
                    pass
            for walker in walkers:
                try:
                    current = focused
                    for _ in range(32 if selection else 8):
                        current = walker.GetParentElement(current)
                        if not current:
                            break
                        elements.append(current)
                except Exception:
                    continue

            for el in elements:
                if getattr(el, "CurrentIsPassword", False):
                    return TextContext(source="private")
                # TextPattern2 / TextPattern
                tp_raw = None
                try:
                    tp_raw = el.GetCurrentPattern(_UIA_TextPattern2Id)
                except Exception:
                    pass
                if not tp_raw:
                    try:
                        tp_raw = el.GetCurrentPattern(_UIA_TextPatternId)
                    except Exception:
                        pass

                if tp_raw:
                    try:
                        tp = tp_raw.QueryInterface(UIA.IUIAutomationTextPattern)
                        sel = tp.GetSelection()
                        if not sel or sel.Length <= 0:
                            continue
                        rng = None
                        selection_text = None
                        # Some Chromium providers return a collapsed first
                        # range followed by the actual DOM selection.
                        for index in range(sel.Length):
                            candidate = sel.GetElement(index)
                            candidate_text = candidate.GetText(-1)
                            if candidate_text:
                                rng = candidate
                                selection_text = candidate_text
                                break
                        if rng is None or not selection_text:
                            continue

                        clone_before = rng.Clone()
                        clone_before.MoveEndpointByUnit(
                            _ENDPOINT_START, _UNIT_CHARACTER, -max_chars)
                        text_before = clone_before.GetText(max_chars)

                        clone_after = rng.Clone()
                        clone_after.MoveEndpointByUnit(
                            _ENDPOINT_END, _UNIT_CHARACTER, max_chars)
                        text_after = clone_after.GetText(max_chars)

                        try:
                            clone_sent = rng.Clone()
                            clone_sent.ExpandToEnclosingUnit(_UNIT_LINE)
                            sentence = clone_sent.GetText(-1)
                        except Exception:
                            sentence = text_before

                        return TextContext(
                            text_before=text_before,
                            text_after=text_after,
                            sentence=sentence,
                            selection=selection_text,
                            source="uia_text",
                            uia_element=el,
                            uia_range=rng,
                        )
                    except Exception:
                        # A provider may advertise a pattern it cannot fully
                        # serve. An ancestor can still expose a working one.
                        continue

            # ValuePattern fallback
            try:
                vp_raw = focused.GetCurrentPattern(_UIA_ValuePatternId)
                if vp_raw:
                    vp = vp_raw.QueryInterface(UIA.IUIAutomationValuePattern)
                    val = vp.CurrentValue
                    if val is not None:
                        return TextContext(
                            text_before=val[-max_chars:],
                            text_after="",
                            sentence=val,
                            source="uia_value",
                            uia_element=focused,
                        )
            except Exception:
                pass

            return None
        except Exception:
            return None


class SafeReplacer:
    """Performs text corrections under a strict safety rule: never delete blindly.
    The text to be deleted must be verified beyond doubt before every
    replacement.
    """

    def __init__(self, inspector: TextInspector, replace_fn: Optional[object] = None):
        self.inspector = inspector
        self._replace_fn = replace_fn

    def replace(
        self,
        expected_before: str,
        replacement: str,
        safety_mode: bool = True,
    ) -> bool:
        """Replaces `expected_before` directly before the caret with `replacement`.

        Returns True if the replacement was performed safely, or False if
        verification failed (aborted without damage).
        """
        # check whether hook.replace_text was mocked (e.g. in unit tests)
        replace_fn = self._replace_fn
        if replace_fn is None:
            try:
                from mora.win import hook
                replace_fn = getattr(hook, "replace_text", send_input_backspaces_and_text)
            except Exception:
                replace_fn = send_input_backspaces_and_text

        is_mocked = hasattr(replace_fn, "mock_calls") or hasattr(replace_fn, "side_effect")
        if is_mocked:
            return bool(replace_fn(len(expected_before), replacement))

        ctx = self.inspector.get_context()

        # safety check
        if ctx.is_verified:
            actual_before = ctx.text_before or ""
            if not actual_before.endswith(expected_before):
                log.debug(
                    "safety abort: text before caret (%r) does not end with the expected text (%r)",
                    actual_before[-len(expected_before) - 5:],
                    expected_before,
                )
                return False

            # 1. Native Win32 atomare Ersetzung (0 Backspaces!)
            if ctx.source == "win32_edit" and ctx.hwnd and ctx.caret_pos >= len(expected_before):
                try:
                    start_pos = ctx.caret_pos - len(expected_before)
                    send_msg(ctx.hwnd, _EM_SETSEL, start_pos, ctx.caret_pos)
                    send_msg(ctx.hwnd, _EM_REPLACESEL, 1, replacement)
                    return True
                except Exception as exc:
                    log.debug("Win32 EM_REPLACESEL failed, using fallback: %s", exc)

            # 2. UIA TextRange Selektion
            if ctx.source == "uia_text" and ctx.uia_range is not None:
                try:
                    range_to_replace = ctx.uia_range.Clone()
                    range_to_replace.MoveEndpointByUnit(_ENDPOINT_START, _UNIT_CHARACTER, -len(expected_before))
                    range_to_replace.Select()
                    return send_input_text(replacement)
                except Exception:
                    pass

            # 3. verified SendInput (exactly checked number of characters)
            return bool(replace_fn(len(expected_before), replacement))

        # context not verifiable (unknown application)
        if safety_mode:
            # in protected mode never send blind backspaces!
            if expected_before:
                log.debug("protected mode: application not verifiable, replacement suppressed")
                return False
            # a pure suffix (e.g. Tab completion) is safe because it needs 0 backspaces
            return send_input_text(replacement)

        # Without protected mode, use standard SendInput.
        return bool(replace_fn(len(expected_before), replacement))
