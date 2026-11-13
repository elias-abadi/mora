"""The input pipeline and its edit protocol.

All keyboard events go through a queue and are re-injected by the worker
thread in the same order (SendInput with the original key and our marker).
That gives exactly one place where the order is decided: an edit of the
engine (backspaces + replacement) is sent together with the triggering key as
ONE SendInput block. No physical key can slip in between, no character is
lost, and the engine's shadow document is exactly what the target application
received.

The hook callback (llhook.py) only queues the event and decides whether it
is swallowed. The engine (core.py) runs here in the worker thread; it costs
~1 ms per key (p99 below 8 ms, eval/harness.py d), so the target application
sees the key that much later - below perception.

Safety: if the worker thread dies or the queue backs up, the hook switches to
pass-through; the keyboard always works.
"""
from __future__ import annotations

import ctypes
import dataclasses
import logging
import os
import queue
import threading
import time
from concurrent.futures import Future
from ctypes import wintypes
from typing import Callable, Optional

from mora import shortcuts
from mora.engine.core import Engine, is_word_char
from mora.feel import FEEL
from mora.win.llhook import (MARKER, VK_BACK, VK_CONTROL, VK_END, VK_LEFT, VK_MENU, VK_RETURN, VK_RIGHT,
                    VK_SHIFT, VK_TAB, KeyEvent,
                    LowLevelHook, MouseEvent, caps_on, foreground_layout, key_for_char,
                    is_altgr, modifier_held, scan_of, translate)

VK_SPACE = 0x20
VK_Z = 0x5A
VK_ESCAPE = 0x1B
VK_V = 0x56

log = logging.getLogger(__name__)

_INPUT_KEYBOARD = 1
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_KEYEVENTF_SCANCODE = 0x0008

_ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR)]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUT(ctypes.Structure):
    """The union MUST contain all three variants, otherwise the structure is 32
    instead of 40 bytes and SendInput fails with error 87 without anyone
    noticing (test_win.py guards this).
    """

    class _U(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]

    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


# Own DLL instance: ctypes.windll.user32 always returns the same function
# object for SendInput, and text_win.py sets different argtypes there with its
# own INPUT class. Through the shared instance SendInput rejected our arrays
# ("expected LP__INPUT instance") - every key was lost. test_win.py checks the
# interplay.
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_send_input = _user32.SendInput
_send_input.restype = wintypes.UINT
_send_input.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
_user32.GetForegroundWindow.restype = wintypes.HWND


def foreground_target() -> int:
    return int(_user32.GetForegroundWindow() or 0)


def _key_input(vk: int, scan: int, up: bool, extended: bool) -> _INPUT:
    flags = (_KEYEVENTF_KEYUP if up else 0) | (_KEYEVENTF_EXTENDEDKEY if extended else 0)
    return _INPUT(type=_INPUT_KEYBOARD, ki=_KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0,
                                                       dwExtraInfo=MARKER))


def _char_inputs(ch: str) -> list[_INPUT]:
    out = []
    # KEYBDINPUT carries UTF-16 code units, not Unicode code points.
    encoded = ch.encode("utf-16-le", errors="surrogatepass")
    for i in range(0, len(encoded), 2):
        unit = int.from_bytes(encoded[i:i+2], "little")
        out.extend(_INPUT(type=_INPUT_KEYBOARD, ki=_KEYBDINPUT(
            wVk=0, wScan=unit, dwFlags=f, time=0, dwExtraInfo=MARKER))
            for f in (_KEYEVENTF_UNICODE, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP))
    return out


def _backspace_inputs(n: int) -> list[_INPUT]:
    out = []
    for _ in range(n):
        out.append(_key_input(VK_BACK, 0x0E, False, False))
        out.append(_key_input(VK_BACK, 0x0E, True, False))
    return out


def _typed_inputs(ch: str, layout, caps: bool) -> list[_INPUT]:
    """A character the way a keyboard sends it: the key that produces it.

    Why not simply a Unicode packet: Windows 11 Notepad (and other XAML/TSF
    surfaces) mishandles a block of KEYEVENTF_UNICODE events as soon as it
    contains a backspace or a space - every further character arrives as the
    LAST one of the block ("Das beheb" -> "Das bbbbb"). Measured in Notepad, 12
    attempts each: Unicode block 0/12 correct, real keys 12/12. A real edit
    control accepts both.

    Layout-dependent special characters and quotation marks are sent singly as
    Unicode, as are AltGr/dead-key characters and foreign alphabets. Ordinary
    ASCII letters stay on the tested key path.
    """
    # German keyboards produce ' with Shift+#. A lost synthetic Shift
    # yields don#t. Umlauts also use layout-specific OEM keys. Deliver these
    # characters literally; keep ordinary letters on the tested key path.
    if ch in "'\";:!?" or not ch.isascii():
        return _char_inputs(ch)
    key = key_for_char(ch, layout, caps)
    # A Unicode packet in the MIDDLE of a block cuts off everything after it in
    # TSF editors (see `_sections`) - "nciht ob er" -> "nicht, ob er" became
    # "nicht," (swallowed words). On common layouts the comma is VK_OEM_COMMA
    # without Shift; only where it would need Shift does the packet remain.
    if key is None or (ch == "," and key[2]):
        return _char_inputs(ch)
    vk, scan, shift = key
    out: list[_INPUT] = []
    if shift:
        out.append(_key_input(VK_SHIFT, scan_of(VK_SHIFT, layout), False, False))
    out.append(_key_input(vk, scan, False, False))
    out.append(_key_input(vk, scan, True, False))
    if shift:
        out.append(_key_input(VK_SHIFT, scan_of(VK_SHIFT, layout), True, False))
    return out


# A caret is not moved back further than this many characters: a comma
# insertion reaches back only a few words, and a big jump would be a
# misunderstanding rather than a repair.
CARET_REPAIR_MAX = 40


def _insertion_of(old: str, new: str) -> Optional[tuple[str, int]]:
    """Is the edit a pure insertion? Then (inserted text, characters behind it).
    "glaube dass" -> "glaube, dass" gives (",", 5): five characters left, comma,
    five back. Otherwise None - then the text is retyped.
    """
    if not old or len(new) <= len(old):
        return None
    head = 0
    while head < len(old) and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < len(old) - head and old[len(old) - 1 - tail] == new[len(new) - 1 - tail]:
        tail += 1
    if head + tail != len(old):
        return None
    return new[head:len(new) - tail], tail


def _caret_inputs(vk: int, times: int, layout) -> list[_INPUT]:
    scan = scan_of(vk, layout)
    out: list[_INPUT] = []
    for _ in range(times):
        out.append(_key_input(vk, scan, False, True))
        out.append(_key_input(vk, scan, True, True))
    return out


def _comma_insertions(old: str, new: str):
    """Offsets for a pure comma insertion, retaining every original byte."""
    positions, i, j = [], 0, 0
    while j < len(new):
        if i < len(old) and old[i] == new[j]:
            i += 1
            j += 1
        elif new[j] == ",":
            positions.append(i)
            j += 1
        else:
            return ()
    return tuple(positions) if i == len(old) else ()


def _caret_travel(old: str, new: str) -> int:
    """How many characters does the caret move left for this edit?

    Mirrors the branches of `_edit_inputs` that are NOT an insertion: the casing
    change and multiple commas. 0 means "the caret stays where it is" - then
    neither the End-key way back nor the repair is needed, and the end of the
    line is not queried.
    """
    if not old or old == new:
        return 0
    if old.lower() == new.lower():
        links = 0
        while old[links] == new[links]:
            links += 1
        right = len(new)
        while right > links and old[right - 1] == new[right - 1]:
            right -= 1
        return len(new) - right
    steps = _commas_and_capitalization(old, new)
    if steps:
        # At the far left the path ends: behind the last step.
        position, kind_value, _ = steps[-1]
        inserted_before = sum(1 for p, a, _ in steps if a == "komma" and p < position)
        return len(new) - (position + 1 + inserted_before)
    positions = list(_comma_insertions(old, new))
    if len(positions) > 1:
        return len(new) - (positions[-1] + 1)
    return 0


def _commas_and_capitalization(old: str, new: str):
    """Commas inserted AND single letters capitalised - nothing else?

    Result: steps from right to left, each (position in `old`, "comma" or
    "capital", character); empty if the edit is not exactly of this kind or one
    of the two kinds is missing (there are separate branches for that). A comma
    at position p stands BEFORE old[p]; it therefore comes after the letter at
    the same position.
    """
    steps, i, j = [], 0, 0
    while j < len(new):
        if i < len(old) and old[i] == new[j]:
            i += 1
            j += 1
        elif i < len(old) and old[i].lower() == new[j].lower() and old[i].isalpha():
            steps.append((i, "gross", new[j]))
            i += 1
            j += 1
        elif new[j] == ",":
            steps.append((i, "komma", ","))
            j += 1
        else:
            return ()
    kinds = {a for _, a, _ in steps}
    if i != len(old) or kinds != {"komma", "gross"}:
        return ()
    return sorted(steps, key=lambda s: s[0] + (.5 if s[1] == "gross" else 0), reverse=True)


def _edit_inputs(back: int, text: str, ev: Optional[KeyEvent] = None,
                 before: str = "", line_end: Optional[Callable[[], Optional[bool]]] = None,
                 arrows: bool = True, released: tuple[int, ...] = ()) -> list[_INPUT]:
    """An edit: backspaces + replacement, as one block.

    If the user is holding Shift right now (typing a capital or ':'), it would
    shift our keys too: it is released before the block and pressed again after
    it, so the triggering key after the block stays unchanged. If Ctrl or Alt is
    down, nothing is written via keys - Unicode packets know no modifiers.

    Modifier and Caps Lock state come from the triggering event: the hook tracks
    them in key order, while GetAsyncKeyState in the worker thread may lag
    behind (llhook.py).
    """
    if ev is not None:
        ctrl_or_alt, shift_held, caps = ev.ctrl or ev.alt, ev.shift, ev.caps
    else:
        ctrl_or_alt = modifier_held(VK_CONTROL) or modifier_held(VK_MENU)
        shift_held, caps = modifier_held(VK_SHIFT), caps_on()
    layout = foreground_layout()
    # Self-healing: if the operating system thinks a modifier is pressed that the
    # user does not hold according to the event sequence, it is stuck - whatever
    # the source. Every edit would then take the Unicode path, and the user's
    # keyboard would be unusable anyway. Releasing costs nothing: releasing an
    # already released key again has no effect.
    recovery: list[_INPUT] = []
    if ev is not None:
        for vk, held in ((VK_CONTROL, ev.ctrl), (VK_MENU, ev.alt)):
            # `released`: the caller releases this key itself and presses it again
            # afterwards (Ctrl+Z) - it is not stuck.
            if not held and vk not in released and modifier_held(vk):
                recovery.append(_key_input(vk, scan_of(vk, layout), True, False))
        if recovery:
            log.warning("modifier stuck (Ctrl/Alt) - released before the edit")
            ctrl_or_alt = ev.ctrl or ev.alt
    # Keep the common prefix: every backspace relies on the field matching the
    # shadow. If it differs (a lost event, an autocorrect of the application),
    # every surplus backspace deletes foreign text - up to the word boundary before
    # it ("er bist" -> "erist"). "nciht" -> "nicht" thus needs 4 instead of 5
    # backspaces, "weiss nciht" -> "weiß nicht" 8 instead of 11.
    old_tail = before[-back:] if back and before else ""
    if len(old_tail) == back:
        equal = 0
        while (equal < min(len(old_tail), len(text))
               and old_tail[equal] == text[equal]):
            equal += 1
        # `before` stays: it still ends with the (shorter) old remainder.
        back, text = back - equal, text[equal:]
    if ctrl_or_alt:
        return recovery + _backspace_inputs(back) + _unicode_inputs(text)
    out_recovery = recovery
    shift_scan = scan_of(VK_SHIFT, layout)
    out: list[_INPUT] = list(out_recovery)
    if shift_held:
        out.append(_key_input(VK_SHIFT, shift_scan, True, False))
    # Does the application confirm that nothing follows the caret on this line?
    # Only the branches that move the caret ask - and only the first time. An
    # ordinary replacement ("teh" -> "the") does not ask at all: the query costs up
    # to 8 ms (context_worker.budget), and it does not need the answer.
    line_ending: list[Optional[bool]] = []

    def way_back(steps: int) -> list[_INPUT]:
        """The caret had moved `steps` characters to the left: go back.

        First the arrows, then the idempotent End key - the measured combination
        (test_line_breaks.py: before, the check failed for 9 of 25 field widths,
        after, for none):

          * if all arrows arrive, the caret is at the end and End moves nothing -
            a soft wrap does not matter;
          * if an arrow is lost, End catches up, as long as no wrap lies in between.

        Casing changes and multiple commas used to go back with bare arrows - and a
        German capitalisation is the most frequent edit of all and moves 2*(n-1)
        arrows ("arbeitsgemeinschaft" -> 18 there, 18 back). If one was lost, the
        caret stood mid-word and the user kept typing there.
        """
        back = _caret_inputs(VK_RIGHT, steps, layout)
        if not line_ending:
            at_end = None
            if line_end is not None:
                try:
                    at_end = line_end()
                except Exception:
                    at_end = None
            line_ending.append(at_end)
        if line_ending[0] is True:
            back += _caret_inputs(VK_END, 2, layout)
        return back
    old_tail = before[-back:] if back and before else ""
    # `arrows=False`: the application does not confirm the caret position, so no
    # path via arrow keys - backspaces and retyping (hook._prepare_edit).
    insertion = _insertion_of(old_tail, text) if arrows else None
    comma_positions = _comma_insertions(old_tail, text) if arrows else ()
    if arrows and old_tail and old_tail != text and old_tail.lower() == text.lower():
        # Case-only fixes must reach the editor literally. Synthetic Shift
        # can disappear in TSF editors, leaving 'i' on screen while the
        # engine believes it already wrote 'I'. Replace just the differing
        # span and retain the suffix instead of replaying the whole sentence.
        left = 0
        while old_tail[left] == text[left]:
            left += 1
        right = len(text)
        while right > left and old_tail[right - 1] == text[right - 1]:
            right -= 1
        keep = len(text) - right
        out += _caret_inputs(VK_LEFT, keep, layout)
        out += _backspace_inputs(right - left)
        if right - left == 1:
            out += _unicode_inputs(text[left:right])
        else:
            # NEVER several characters as Unicode after a backspace: Notepad then delivers
            # every further character as the last one of the block ("openai" -> "OpenAI"
            # arrived as "IIIIII"). A single character ("i" -> "I") is not affected.
            for ch in text[left:right]:
                out += _typed_inputs(ch, layout, caps)
        if keep:
            out += way_back(keep)
    elif (commas_and_capitalization := _commas_and_capitalization(old_tail, text) if arrows else None):
        # Insert commas AND capitalise first letters in one edit
        # (core._enumeration_edit: "…montag dienstag und mittwoch" -> ", Dienstag und
        # Mittwoch"). Retyped, the Shift state got lost in Notepad (TSF): "Montag,
        # dienstag und mittwoch". So as with pure capitalisation: every letter
        # replaced singly, every comma inserted as a key, right to left, then the usual
        # way back.
        cursor = len(old_tail)
        screen_ = list(old_tail)
        for position, kind_value, chars in commas_and_capitalization:
            if kind_value == "gross":
                out += _caret_inputs(VK_LEFT, cursor - (position + 1), layout)
                out += _backspace_inputs(1)
                out += _unicode_inputs(chars)
                screen_[position] = chars
                cursor = position + 1
            else:
                out += _caret_inputs(VK_LEFT, cursor - position, layout)
                out += _char_inputs(",")
                screen_.insert(position, ",")
                cursor = position + 1
        if len(screen_) - cursor:
            out += way_back(len(screen_) - cursor)
    elif len(comma_positions) > 1:
        cursor = len(old_tail)
        for position in reversed(comma_positions):
            out += _caret_inputs(VK_LEFT, cursor - position, layout)
            out += _char_inputs(",")
            cursor = position + 1
        if len(text) - cursor:
            out += way_back(len(text) - cursor)
    elif insertion is not None:
        # Pure insertion (almost always a comma): move the caret back, insert, move
        # forward again - instead of retyping the whole rest.
        #
        # The reason is measured (Notepad): if an injected block contains punctuation,
        # the characters AFTER it are lost as soon as any low-level hook is installed
        # - even an empty one. ", dass wir das" became ", dass w" or ", ir x"; without
        # a hook the same block arrived intact 20 of 20 times, with a hook 14 times.
        # With the punctuation at the end of the block nothing can break off: 8 of 8
        # correct. As a side effect nothing flickers any more.
        insert, keep_right = insertion
        out += _caret_inputs(VK_LEFT, keep_right, layout)
        for ch in insert:
            out += _typed_inputs(ch, layout, caps)
        # Way back. If the application confirms that nothing follows the caret on the
        # line, the End key is enough: it is idempotent, so a swallowed event breaks
        # nothing - sent twice, it practically always arrives. Arrow keys are not: if
        # one is lost, the user keeps typing mid-word.
        # Ctrl+End would hit the end of the text regardless of line wrapping, while
        # plain End goes to the end of the VISIBLE line. It is deliberately not used:
        # if the Ctrl release is lost - exactly the kind of event loss this whole path
        # works around - the key is stuck SYSTEM-WIDE, and every keystroke of the user
        # becomes a shortcut. An edit must not leave a state behind that it cannot
        # safely resolve.
        #
        # The way back goes FIRST via the arrows and THEN via End. End alone made the
        # caret jump: it goes to the end of the VISIBLE line. If a soft wrap lies
        # between the insertion point and the caret - in a narrow chat field a
        # question of a few characters - the caret stays one screen line higher in the
        # middle of the text, and the user types on there.
        #
        # Both together no longer have that failure:
        #   * if all arrows arrive, the caret is back at the end and End moves
        #     nothing - the wrap does not matter;
        #   * if an arrow is lost, End catches up as long as no wrap lies in between.
        # Only the case in which BOTH coincide remains.
        out += way_back(keep_right)
    else:
        out += _backspace_inputs(back)
        for ch in text:
            out += _typed_inputs(ch, layout, caps)
    if shift_held:
        out.append(_key_input(VK_SHIFT, shift_scan, False, False))
    return out


# Pause after a Unicode packet that real keys follow.
PACKET_PAUSE_S = 0.012
# Pause between an edit and the Enter that triggered it (VK_RETURN branch in
# `_handle_key`).
ENTER_AFTER_EDIT_S = 0.08


def _sections(events: list[_INPUT]) -> list[list[_INPUT]]:
    """Split the block after every Unicode packet that real keys follow.

    Measured in Notepad: if a punctuation mark is a Unicode packet in the middle
    of the injected block, the characters after it are lost as soon as a
    low-level hook is installed; at the end of the block never (8 of 8). The
    editor applies the packet (VK_PACKET) via TSF with a delay, and the following
    real keys overtake or displace it. So every section ends at such a packet.
    Pure packet sequences (Ctrl/Alt path, insertion) stay one block.
    """
    parts: list[list[_INPUT]] = [[]]
    for i, e in enumerate(events):
        parts[-1].append(e)
        is_packet = bool(e.ki.dwFlags & _KEYEVENTF_UNICODE)
        if (is_packet and e.ki.dwFlags & _KEYEVENTF_KEYUP and i + 1 < len(events)
                and not events[i + 1].ki.dwFlags & _KEYEVENTF_UNICODE):
            parts.append([])
    return [t for t in parts if t]


def send_block(events: list[_INPUT]) -> bool:
    """One SendInput block; split with a short pause after Unicode packets.

    The split opens no gap for foreign keys: the hook swallows every physical key
    and only re-injects it after this block, from the same worker thread.
    """
    if not events:
        return True
    parts = _sections(events)
    for n, part in enumerate(parts):
        if n:
            time.sleep(PACKET_PAUSE_S)
        array = (_INPUT * len(part))(*part)
        sent = _send_input(len(part), array, ctypes.sizeof(_INPUT))
        if sent != len(part):
            log.error("SendInput: %d of %d events (error %d)", sent, len(part),
                      ctypes.get_last_error())
            return False
    return True


def type_text(text: str) -> bool:
    events: list[_INPUT] = []
    for ch in text:
        events.extend(_char_inputs(ch))
    return send_block(events)


def replace_text(delete: int, text: str) -> bool:
    return send_block(_edit_inputs(delete, text))


# ---------------------------------------------------------------------------

_TYPING_PUNCT = " ,.;:!?"
VK_MASK = 0xE8            # unassigned; suppresses menu/Start after Alt/Win shortcuts
QUEUE_PANIC = 64          # this many unprocessed events: the hook passes keys through

# Modifier watch: if the system thinks Ctrl/Alt/Shift/Win is pressed although
# the user released it according to the event sequence, every letter becomes a
# shortcut (Ctrl+T opens a tab). Group -> (generic code, side codes).
MODIFIER_GROUPS = {
    "Ctrl": (0x11, (0xA2, 0xA3)),
    "Alt": (0x12, (0xA4, 0xA5)),
    "Shift": (0x10, (0xA0, 0xA1)),
    "Win": (0x5B, (0x5B, 0x5C)),
}
STUCK_AFTER_S = 0.6         # the mismatch must last this long
WATCH_TICK_S = 0.15


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.GetCurrentProcess.restype = wintypes.HANDLE
_advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
_advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
_ELEVATED: dict[int, bool] = {}


def _token_elevated(process) -> Optional[bool]:
    token = wintypes.HANDLE()
    if not _advapi32.OpenProcessToken(process, 0x0008, ctypes.byref(token)):   # TOKEN_QUERY
        return None
    try:
        value, length = wintypes.DWORD(), wintypes.DWORD()
        if not _advapi32.GetTokenInformation(token, 20, ctypes.byref(value),       # TokenElevation
                                             ctypes.sizeof(value), ctypes.byref(length)):
            return None
        return bool(value.value)
    finally:
        _kernel32.CloseHandle(token)


_SELF_ELEVATED = bool(_token_elevated(_kernel32.GetCurrentProcess()))


def process_elevated(pid: int) -> bool:
    """Does the target window run elevated while we do not?

    Then Windows (UIPI) silently discards every injected key - SendInput reports
    success. A swallowed key would never arrive: a swallowed Ctrl release would
    leave Ctrl stuck in the game (Task Manager and games with anti-cheat run
    elevated). Such windows get their keys untouched. If the process cannot even
    be queried, it is protected - so treat it as elevated too.
    """
    if _SELF_ELEVATED or not pid:
        return False
    known = _ELEVATED.get(pid)
    if known is not None:
        return known
    process = _kernel32.OpenProcess(0x1000, False, pid)        # QUERY_LIMITED_INFORMATION
    if not process:
        elevated = True
    else:
        try:
            elevated = _token_elevated(process) is not False
        finally:
            _kernel32.CloseHandle(process)
    if len(_ELEVATED) > 256:
        _ELEVATED.clear()
    _ELEVATED[pid] = elevated
    return elevated


def _without_chars(trace: list[str]) -> list[str]:
    """Event trace for the log: letters, digits and punctuation as '·'.

    The trace ("d41", "ua2+3") would otherwise show what was typed. Modifier,
    control, arrow and function keys stay - the diagnostics need them.
    """
    out = []
    for e in trace:
        try:
            vk = int(e[1:3], 16)
        except ValueError:
            out.append("?")
            continue
        chars = 0x30 <= vk <= 0x5A or 0x60 <= vk <= 0x6F or 0xBA <= vk <= 0xE2
        out.append(e[0] + "·" + e[3:] if chars and vk not in (0x5B, 0x5C) else e)
    return out
_PAUSE_MS = 150.0         # pause after which a suggestion counts as "at rest"


class TypingAssistant:
    """Worker thread of the input pipeline. Receives every event from the hook and
    re-injects it, with the engine's edit in front.

    `inject` is replaceable (tests); the default is SendInput.
    """

    def __init__(self, engine: Engine, get_setting: Callable[[str], object],
                 listener: Optional[Callable[[str, object], None]] = None,
                 inject: Callable[[list], bool] = send_block) -> None:
        """`listener(kind, payload)` is called in the worker thread:
            "typed", ch        a character is on its way to the target application
            "jump", None       the caret jumps (edit, backspace, Tab)
            "suggest", s       suggestion (decoder.Suggestion) or None
            "reset", None      context discarded
            "hotkey", name     "toggle" | "quit" | "tools" | "ai" | "translate"
        """
        self.engine = engine
        self.get_setting = get_setting
        self.listener = listener
        self.inject = inject
        # Oracle: () -> (sentence_start_certain, clean_start) or None (unknown)
        self.start_info: Optional[Callable[[], Optional[tuple]]] = None
        # Oracle: (expected text before the caret) -> True/False/None (unknown).
        # Without confirmation nothing is deleted beyond the word being typed
        # (invariant 3).
        self.verify_before: Optional[Callable[[str], Optional[bool]]] = None
        # Does the document show an EARLIER state of the same text? Optional; without
        # this information `verify_before` decides alone.
        self.verify_lag: Optional[Callable[[str], Optional[bool]]] = None
        # Oracle: is the caret at the end of the line? True/False/None (unknown).
        # Only for the way back of an insertion (End key instead of arrows).
        self.line_end: Optional[Callable[[], Optional[bool]]] = None
        self.aborted_edits = 0
        # Called when a word was replaced by another (typed, inserted) - for "Recent
        # corrections" in the workspace. Only in the UI's memory, never in the log.
        self.on_correction: Optional[Callable[[str, str], None]] = None
        self.caret_repairs = 0
        # Did the last edit move the caret? Only then can a mismatch be read as
        # "caret too far left".
        self.last_was_insertion = False
        self.queue: "queue.Queue" = queue.Queue()
        self.hook: Optional[LowLevelHook] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.RLock()
        self.alive = True
        self.keys_seen = 0
        self.edits = 0
        self.undos = 0
        self.accepts = 0
        # Keys a completion saved (inserted characters minus deleted ones minus the
        # Tab): only a count, for the overview in the app window (ui/usage.py).
        self.saved_keys = 0
        self.passthrough_events = 0
        self.last_key_at = 0.0
        self.worker_ms: list[float] = []
        self._suggestion_active = False
        # An offer becomes actionable only after the UI has painted it. Capture
        # that exact object when Tab ARRIVES, not later in the worker queue.
        self.require_display_ack = False  # headless protocol clients
        self._input_epoch = 0
        self._cursor_epoch = 0
        self._offer_epoch = -1
        self._offered = None
        self._visible_offer = None
        self._drain_requested = False
        self.modifier_releases = 0
        # Swallowed keys not yet re-injected. Two counters with ONE writing thread
        # each (hook / worker) - a shared "+= 1" would not be safe between threads.
        self._queued = 0
        self._completed = 0
        self._quiet = False
        # action -> VK of the currently held configured shortcut. Remembering
        # it keeps repeats and key-up safe even if a setting changes mid-press.
        self._hotkeys_down: dict[str, int] = {}
        # Shortcuts of the user's snippets: {shortcuts.Shortcut: snippet id}. The UI
        # replaces the whole dictionary when snippets change (a swap, not an in-place
        # change).
        self.snippet_bindings: dict = {}
        # While the revision preview is open (ui/revision_preview.py): called in the hook
        # thread with "accept" (Enter), "cancel" (Esc) or "other" (any other key, which
        # still goes on to the application). The card never takes the focus, so the
        # selection stays intact and Enter can never land in the text by mistake.
        self.modal_keys: Optional[Callable[[str], None]] = None
        self._modal_down: set[int] = set()
        self.privacy = None
        self._target = 0
        self._offer_target = 0
        self._inject_failures = 0
        # Ring buffer of the last events without characters (key codes and block sizes
        # only) - Ctrl+Alt+R writes it to the log, for bug reports such as "numbers
        # are spammed".
        self._trace: list[str] = []

    @property
    def enabled(self) -> bool:
        return bool(self.get_setting("enabled"))

    # ---------------------------------------------------------------- Hook

    def on_hook_key(self, ev: KeyEvent) -> bool:
        """In the hook thread: queue; swallow if we re-inject it ourselves."""
        self._capture_input(ev)
        if not self.alive:
            self.passthrough_events += 1
            return False
        if ev.private:
            pid = wintypes.DWORD()
            ctypes.windll.user32.GetWindowThreadProcessId(ctypes.c_void_p(ev.target), ctypes.byref(pid))
            if process_elevated(pid.value):
                self._navigation_delivered(ev)
                self.queue.put(("observe", ev))
                return False
            return self._pass_through(ev)
        # Reserve each complete configured gesture, including repeats and
        # key-up. These explicit tools remain available when assistance is off.
        # mora does two things: writing help while typing and the AI revision of a
        # selection. Tool menu, translation, calculator and snippet shortcuts are
        # archived (ARCHIVE.md) - their keys belong to the application again.
        # The shortcut revision is back (23 October): grammar and sentence structure of
        # a selection, shown as a preview first (ui/revision_preview.py).
        if self._configured_hotkey(ev, "ai", "ai_hotkey", "ai_open"):
            return True
        if self._configured_hotkey(ev, "toggle", "toggle_hotkey", "toggle_assistance"):
            return True
        pid = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(ctypes.c_void_p(ev.target), ctypes.byref(pid))
        if process_elevated(pid.value):
            # Even an orderly re-injected key would never arrive here (UIPI) - so pass it
            # through immediately, otherwise its release gets stuck in the system.
            self._navigation_delivered(ev)
            self.queue.put(("observe", ev))
            return False
        if pid.value == os.getpid():
            return self._pass_through(ev)
        if self._modal_key(ev):
            return True
        if self._quiet:
            return self._pass_through(ev)
        if self.queue.qsize() > QUEUE_PANIC:
            # Do not let a new physical key overtake already swallowed keys.
            # Drain the queue without language processing, in original order.
            self._drain_requested = True
            self._visible_offer = None
        if not self.enabled and not (ev.ctrl and ev.alt and ev.vk in (0x51, 0x52)
                                     and not is_altgr(ev)):
            # Off: touch nothing, but keep counters and resets up to date
            return self._pass_through(ev)
        if ev.down and not ev.is_modifier:
            ev.at = time.perf_counter()
            FEEL.key(ev.at, ev.vk in (VK_SPACE, VK_RETURN))
        self._queued += 1
        self.queue.put(("key", ev))
        return True

    def _for_preview(self, ev: KeyEvent) -> bool:
        """Enter/Esc that the open revision preview takes (_modal_key): they never reach
        the application, so they are no input there. Counted as input, Enter moved the
        epoch, and replacing a copied selection always ended "selection_changed"
        (tool_bridge._replace_copy, log of 24 October)."""
        return (self.modal_keys is not None and ev.vk in (VK_RETURN, VK_ESCAPE)
                and not (ev.ctrl or ev.alt or ev.shift or ev.win))

    def _modal_key(self, ev: KeyEvent) -> bool:
        """In the hook thread: Enter/Esc for the open revision preview (swallowed, with
        their release); any other key closes the card and goes on as usual."""
        if not ev.down and ev.vk in self._modal_down:
            self._modal_down.discard(ev.vk)
            return True
        callback = self.modal_keys
        if callback is None or not ev.down or ev.is_modifier:
            return False
        plain = not (ev.ctrl or ev.alt or ev.shift or ev.win)
        what = ("accept" if ev.vk == VK_RETURN else "cancel") if plain and ev.vk in (VK_RETURN, VK_ESCAPE) else "other"
        try:
            callback(what)
        except Exception:
            log.exception("revision preview key failed")
        if what == "other":
            return False
        self._modal_down.add(ev.vk)
        return True

    @property
    def _keys_open(self) -> int:
        return self._queued - self._completed

    def _pass_through(self, ev: KeyEvent) -> bool:
        """In the hook thread: leave the key alone - but never let it overtake a
        swallowed key still waiting in the queue.

        If it passed straight through while a swallowed Ctrl press was still queued,
        the system saw the Ctrl release (passed through) BEFORE the press
        (re-injected) - and Ctrl got stuck: every letter became a shortcut, Ctrl+T
        opened a tab. That happened when pausing mid-typing and when switching into
        our own window.
        """
        if self._keys_open:
            self._queued += 1
            self.queue.put(("pass_through", ev))
            return True
        self._navigation_delivered(ev)
        self.queue.put(("observe", ev))
        return False

    def _configured_hotkey(self, ev: KeyEvent, action: str,
                           setting_key: str, queue_kind: str) -> bool:
        """Swallow one configured shortcut and enqueue it exactly once."""
        held_vk = self._hotkeys_down.get(action)
        if held_vk is not None:
            if ev.vk != held_vk:
                return False
            if not ev.down:
                self._hotkeys_down.pop(action, None)
            return True
        binding = shortcuts.resolve(setting_key, self.get_setting(setting_key))
        if binding is None or not binding.matches(ev):
            return False
        self._hotkeys_down[action] = ev.vk
        self.queue.put((queue_kind, ev))
        if binding.alt or binding.win:
            # Only the key is swallowed; Alt/Win pass through. Without a key in between,
            # Windows sees a lone Alt press: Notepad shows its menu hints on release, the
            # Start button opens the Start menu (e.g. with Alt+Minus). An unassigned mask
            # key in the queue - after the passed-through press, before the release -
            # prevents that.
            self.queue.put(("mask_key", None))
        return True

    def _snippet_hotkey(self, ev: KeyEvent) -> bool:
        """Swallow a snippet shortcut and report it exactly once.

        Like `_configured_hotkey`, only with the shortcuts from `snippet_bindings`.
        """
        held_vk = self._hotkeys_down.get("snippet")
        if held_vk is not None:
            if ev.vk != held_vk:
                return False
            if not ev.down:
                self._hotkeys_down.pop("snippet", None)
            return True
        bindings = self.snippet_bindings
        if not bindings or not ev.down:
            return False
        for binding, snippet_id in tuple(bindings.items()):
            if binding.matches(ev):
                self._hotkeys_down["snippet"] = ev.vk
                self.queue.put(("snippet_open", (ev, snippet_id)))
                if binding.alt or binding.win:
                    self.queue.put(("mask_key", None))    # see _configured_hotkey
                return True
        return False

    def request_typing(self, text: str, target: int) -> Future:
        """Insert text at the caret without deleting anything.

        For snippets via shortcut. Unlike `request_text_insert` it needs no
        confirmation of the text before it: nothing is replaced, only inserted - so
        it also works in applications that expose no text (WhatsApp, many browser
        fields). Result: 'sent', 'stale', 'busy', 'invalid' or 'failed'.
        """
        result = Future()
        if (not isinstance(text, str) or not text or len(text) > 20_000
                or any(0xD800 <= ord(c) <= 0xDFFF for c in text) or not target):
            result.set_result("invalid")
        elif not self.alive:
            result.set_result("busy")
        else:
            self.queue.put(("type", (text, target, self._input_epoch, result)))
        return result

    def _type_text(self, text, target, epoch, result):
        if not result.set_running_or_notify_cancel():
            return
        outcome = "failed"
        try:
            if not self.input_allowed():
                outcome = "unverified"
            elif epoch != self._input_epoch or target != foreground_target():
                outcome = "stale"
            elif any(modifier_held(vk) for vk in (VK_CONTROL, VK_MENU, VK_SHIFT, 0x5B, 0x5C)):
                outcome = "busy"
            else:
                self._reset(False, False)
                # Always via the clipboard, as text expanders do. Typed, it did not arrive
                # reliably (Notepad, 6 attempts each): as a Unicode block 0/6 (only the last
                # character from the first space on), as real keys 0/6 ("Test" -> "test":
                # Notepad loses the injected Shift; with a hook installed, characters at the
                # end break off too). Ctrl+V is a single keystroke, keeps upper/lower case and
                # line breaks, and sends nothing in chat applications.
                outcome = "sent" if self._paste(text) else "failed"
                self._notify(None)
        except Exception:
            log.exception("snippet could not be inserted")
        finally:
            result.set_result(outcome)

    # After this many seconds the old clipboard content comes back. Ctrl+V reads
    # it while processing the key; a Chromium field needs less than a second for
    # that (tool_bridge).
    CLIPBOARD_RESTORE_S = 1.2

    def _paste(self, text) -> bool:
        from mora.win import clipboard_win
        backup = clipboard_win.save_clipboard()
        own_ = clipboard_win.set_text(text)
        if own_ is None:
            return False
        scan = scan_of(VK_CONTROL, foreground_layout())
        v_scan = scan_of(VK_V, foreground_layout())
        ok = self.inject([_key_input(VK_CONTROL, scan, False, False),
                          _key_input(VK_V, v_scan, False, False),
                          _key_input(VK_V, v_scan, True, False),
                          _key_input(VK_CONTROL, scan, True, False)])
        if ok and backup is not None:
            back = threading.Timer(self.CLIPBOARD_RESTORE_S,
                                      clipboard_win.restore, (backup, own_))
            back.daemon = True
            back.start()
        return ok

    # Screen rectangle (left, top, right, bottom) of the island while it cannot be
    # activated. A click there does not move the editor's caret - so it must not
    # discard the context either, otherwise "undo" in the island would never be
    # possible (notch_live.py).
    mouse_exempt: Optional[tuple[int, int, int, int]] = None

    def on_hook_mouse(self, ev: MouseEvent) -> None:
        free = self.mouse_exempt
        if free is not None and free[0] <= ev.x < free[2] and free[1] <= ev.y < free[3]:
            return
        # A click on the open revision card replaces: it must not make the copied
        # selection look changed (24 October: every click ended "selection_changed").
        callback = self.modal_keys
        card = getattr(callback, "area", None)
        card = card() if callable(card) else None
        if card is not None and card[0] <= ev.x < card[2] and card[1] <= ev.y < card[3]:
            button = getattr(callback, "on_button", None)
            if callable(button) and button(ev.x, ev.y):
                callback("accept")          # the round button: as Enter
            return
        if self.privacy is not None:
            self.privacy.invalidate()
        self._cursor_epoch += 1
        self._input_epoch += 1
        self._visible_offer = None
        self.queue.put(("mouse", ev))

    def request_caret_repair(self, steps: int, target) -> None:
        """Bring the caret `steps` characters to the right - from any thread.

        An insertion moves the caret back, sets the character and moves forward
        again. If an event is lost on the way back, it stays mid-word and the user
        types on there ("it sometimes jumps back while typing"). That used to be
        noticed but answered only with a context reset while the caret stayed in the
        wrong place. Right arrows are the only edit that cannot delete anything; in
        the worst case the caret ends up a few characters too far right.
        """
        self.queue.put(("caret", (steps, target)))

    def undo_epoch(self) -> int:
        """The input epoch; an undo by click only applies to it."""
        return self._input_epoch

    def request_undo(self, epoch: int) -> Future:
        """Undo the last edit, triggered from the island.

        Only valid as long as nothing was typed and nothing clicked since the edit
        (`epoch`). Result: "sent", "stale", "busy", "nothing" or "failed".
        """
        result = Future()
        if not self.alive:
            result.set_result("busy")
        else:
            self.queue.put(("undo", (epoch, result)))
        return result

    def _undo_from_ui(self, epoch, result):
        if not result.set_running_or_notify_cancel():
            return
        outcome = "failed"
        try:
            if epoch != self._input_epoch:
                outcome = "stale"
            elif any(modifier_held(vk) for vk in (VK_CONTROL, VK_MENU, VK_SHIFT, 0x5B, 0x5C)):
                outcome = "busy"
            else:
                with self._lock:
                    before = self.engine.text
                    edit = _edit_of(self.engine.undo())
                    if edit is None:
                        outcome = "nothing"
                    else:
                        back, text = edit
                        ev = KeyEvent(vk=0, scan=0, down=True, extended=False, shift=False,
                                      ctrl=False, alt=False, win=False, caps=caps_on(),
                                      time_ms=0, epoch=self._input_epoch,
                                      target=foreground_target(),
                                      cursor_epoch=self._cursor_epoch)
                        block = (self._prepare_edit(back, text, ev, before)
                                 if self._may_delete(back, before) else None)
                        if (block is None or epoch != self._input_epoch
                                or not self._edit_still_valid(ev)):
                            self.aborted_edits += 1
                            self.engine.reset(start_certain=False, clean_start=False)
                            outcome = "stale"
                        else:
                            outcome = "sent" if self.inject(block) else "failed"
                            self.undos += 1
                if outcome == "sent":
                    self._emit("jump")
                    self._notify(None)
        except Exception:
            log.exception("undo from the island failed")
        finally:
            result.set_result(outcome)

    def request_reset(self, certain: Optional[bool] = None, clean: Optional[bool] = None) -> None:
        """Discard the context - allowed from any thread, executed in the worker
        thread. The engine is not thread-safe: only the worker thread calls it.
        certain/clean = None: the worker thread asks the oracle (start_info).
        """
        self.queue.put(("reset", (certain, clean)))

    def request_word_action(self, operation: str, word: str) -> Future:
        """Change the user's dictionary - in the worker thread, because only it calls
        the engine.

        operation: "add", "remove" or "ignore". The future's result is the new list
        of the user's words; a rejected request ends with an exception so that the UI
        does not report success.
        """
        result = Future()
        if operation not in ("add", "remove", "ignore") or not isinstance(word, str) or not word.strip():
            result.set_exception(ValueError("invalid word action"))
        elif not self.alive:
            result.set_exception(RuntimeError("The writing engine is not running"))
        else:
            self.queue.put(("word", (operation, word.strip(), result)))
        return result

    def _word_action(self, operation, word, result):
        if not result.set_running_or_notify_cancel():
            return
        try:
            engine = self.engine
            if operation == "add":
                ok = engine.add_to_dictionary(word)
            elif operation == "remove":
                ok = engine.remove_from_dictionary(word)
            else:
                engine.ignore_word(word)
                ok = True
            if not ok and operation == "add" and word in engine.dictionary_words():
                ok = True          # already added: the goal is reached
            if not ok:
                raise RuntimeError("The dictionary did not accept the change")
            result.set_result(tuple(engine.dictionary_words()))
        except Exception as exc:
            log.exception("dictionary request %s failed", operation)
            result.set_exception(exc)

    def request_text_insert(self, text: str, target: int, focus: int,
                            expected_before: str) -> Future:
        """Queue an explicit tool result after the UI restored the target.

        Caller captures target/focus/text before opening its UI and supplies
        a nonempty text suffix for verification. Future result is 'sent',
        'stale', 'unverified', 'busy', 'invalid' or 'failed'. 'sent' confirms
        SendInput acceptance, not that the application stored the text.
        No Enter/Tab key commands and no automatic retry on a partial send.
        """
        result = Future()
        if (not isinstance(text, str) or not text or len(text) > 8192
                or any(ord(c) < 32 and c not in "\n\r\t" for c in text)
                or any(0xD800 <= ord(c) <= 0xDFFF for c in text)
                or not target or not focus or not isinstance(expected_before, str)
                or len(expected_before) > 8192):
            result.set_result("invalid")
        elif not self.alive:
            result.set_result("busy")
        else:
            self.queue.put(("insert", (text, target, focus, expected_before,
                                        self._input_epoch, result)))
        return result

    def _insert_text(self, text, target, focus, expected_before, epoch, result):
        from mora.win.caret_win import focus_hwnd
        if not result.set_running_or_notify_cancel():
            return
        outcome = "failed"
        try:
            if not self.input_allowed():
                outcome = "unverified"
            elif (epoch != self._input_epoch or target != foreground_target()
                    or focus != focus_hwnd()):
                outcome = "stale"
            elif any(modifier_held(vk) for vk in (VK_CONTROL, VK_MENU, VK_SHIFT, 0x5B, 0x5C)):
                outcome = "busy"
            elif self.verify_before is None or self.verify_before(expected_before) is not True:
                outcome = "unverified"
            elif (epoch != self._input_epoch or target != foreground_target()
                    or focus != focus_hwnd()):
                outcome = "stale"
            else:
                self._reset(False, False)
                # Via Ctrl+V like snippets: a block of Unicode packets arrives garbled in
                # Notepad from the first space on (0/6). No VK_RETURN - line breaks are part of
                # the pasted text and send nothing in chat applications.
                if (epoch != self._input_epoch or target != foreground_target()
                        or focus != focus_hwnd()):
                    outcome = "stale"
                else:
                    outcome = "sent" if self._paste(text) else "failed"
                self._notify(None)
        except Exception:
            log.exception("tool text could not be inserted")
        finally:
            result.set_result(outcome)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="typing-worker", daemon=True)
        self._thread.start()
        self.hook = LowLevelHook(self.on_hook_key, self.on_hook_mouse)
        if not self.hook.start():
            log.error("keyboard hook could not be installed: %s", self.hook.error)
        else:
            self._hook_running = True
            threading.Thread(target=self._modifier_watch, name="modifier-wache",
                             daemon=True).start()

    # ------------------------------------------------------- Quiet mode

    _hook_running = False
    _quiet_lock = threading.Lock()

    @property
    def quiet_mode(self) -> bool:
        return self._quiet

    def set_quiet(self, on_value: bool) -> None:
        """Quiet mode (quiet_mode.py): without a hook no key passes through mora.

        From any thread. The hook is only removed once no swallowed key is in flight
        and the user holds no modifier - otherwise its release would bypass the hook
        and arrive after the press (Ctrl stuck). Until then `on_hook_key` already
        passes everything through in order.
        """
        with self._quiet_lock:
            if bool(on_value) == self._quiet:
                return
            self._quiet = bool(on_value)
            if not on_value:
                self._hook_install()
                return
        threading.Thread(target=self._hook_teardown, name="ruhe", daemon=True).start()

    def _hook_install(self) -> None:
        if self._hook_running or not self.alive:
            return
        self._hotkeys_down.clear()
        hook = LowLevelHook(self.on_hook_key, self.on_hook_mouse)
        if hook.start():
            self.hook = hook
            self._hook_running = True
            log.info("Quiet mode ended: keyboard hook active again")
        else:
            log.error("keyboard hook could not be reinstalled: %s", hook.error)
        self.queue.put(("reset", (False, False)))

    def _hook_teardown(self, deadline: float = 3.0) -> None:
        end = time.monotonic() + deadline
        all_ = tuple(vk for _s, sides in MODIFIER_GROUPS.values() for vk in sides)
        while time.monotonic() < end and (
                self._keys_open or (self.hook and self.hook.physically_down(all_))):
            time.sleep(0.02)
        # Whatever the system still holds now, nobody holds any more (same order as above).
        self.queue.put(("release_modifiers", tuple(MODIFIER_GROUPS)))
        while time.monotonic() < end + 1.0 and (self._keys_open or not self.queue.empty()):
            time.sleep(0.02)
        with self._quiet_lock:
            if not self._quiet or not self._hook_running:
                return
            self._hook_running = False
            if self.hook is not None:
                self.hook.stop()
        log.info("Quiet mode: keyboard hook removed")
        self._visible_offer = None
        self.queue.put(("reset", (False, False)))

    def _stuck_modifiers(self) -> list[str]:
        """Groups the system holds but the user does not."""
        hook = self.hook
        if hook is None:
            return []
        return [name for name, (collect, sides) in MODIFIER_GROUPS.items()
                if modifier_held(collect) and not hook.physically_down(sides + (collect,))]

    def _modifier_watch(self) -> None:
        """Own thread: reports stuck modifiers to the worker thread.

        They are released there, in queue order - a user key not yet re-injected
        must not be overtaken.
        """
        since: dict[str, float] = {}
        while self.alive:
            time.sleep(WATCH_TICK_S)
            if not self._hook_running:
                since.clear()            # quiet mode: no comparison without a hook
                continue
            try:
                now = time.monotonic()
                hangs = self._stuck_modifiers()
                for name in list(since):
                    if name not in hangs:
                        del since[name]
                for name in hangs:
                    since.setdefault(name, now)
                due = [n for n in hangs if now - since[n] >= STUCK_AFTER_S]
                if (due and self.queue.empty()
                        and now - self.hook.physical_at >= STUCK_AFTER_S / 2):
                    self.queue.put(("release_modifiers", tuple(due)))
                    for name in due:
                        since[name] = now + 5 * STUCK_AFTER_S   # not again right away
            except Exception:
                log.exception("Modifier watchdog")

    def _release_modifiers(self, names) -> None:
        """In the worker thread: check again, then release the keys."""
        hangs = [n for n in names if n in self._stuck_modifiers()]
        if not hangs:
            return
        layout = foreground_layout()
        block: list[_INPUT] = []
        if "Alt" in hangs or "Win" in hangs:
            # A lone Alt/Win release would otherwise open the menu/Start.
            block += [_key_input(VK_MASK, 0, False, False), _key_input(VK_MASK, 0, True, False)]
        for name in hangs:
            collect, sides = MODIFIER_GROUPS[name]
            for vk in sides:
                block.append(_key_input(vk, scan_of(vk, layout), True, vk in (0xA3, 0xA5, 0x5B, 0x5C)))
        self.inject(block)
        self.modifier_releases += 1
        log.warning("Stuck modifier (%s) released. Recent events: %s",
                    "+".join(hangs), " ".join(_without_chars(self._trace[-40:])))
        self._reset(False, False)

    def stop(self, timeout: float = 1.0) -> None:
        self.alive = False
        if self.privacy is not None:
            self.privacy.stop()
        if self.hook:
            self.hook.stop(timeout=min(max(0.0, float(timeout)), 1.0))
        self.queue.put(None)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, float(timeout)))

    # ------------------------------------------------------------- Worker

    def _run(self) -> None:
        try:
            ctypes.oledll.ole32.CoInitializeEx(None, 0)   # MTA, for the oracle (UI Automation)
        except OSError:
            pass
        while True:
            item = self.queue.get()
            if item is None:
                return
            t0 = time.perf_counter()
            try:
                self._dispatch(*item)
            except Exception:
                log.exception("Worker event failed: %s", item[0] if item else "stop")
                # The key must never be lost.
                try:
                    if item and item[0] in ("key", "pass_through") and not item[1].delivered:
                        self._reinject(item[1])
                    self._reset(False, False)
                except Exception:
                    log.exception("Emergency pass-through failed")
                    self._panic("Input injection raised an exception")
            finally:
                self._tick_off(item)
            if item[0] == "key" and item[1].at:
                FEEL.delivered(item[1].at)
            dt = (time.perf_counter() - t0) * 1000
            self.worker_ms.append(dt)
            if len(self.worker_ms) > 2000:
                del self.worker_ms[:1000]

    def _navigation_delivered(self, ev: KeyEvent) -> None:
        # Tab can accept an offer without navigating. Invalidate only when a
        # real Tab/Enter reaches the application, before it can focus a password.
        if self.privacy is not None and ev.down and ev.vk in (VK_TAB, VK_RETURN):
            self.privacy.invalidate()

    def _reinject(self, ev: KeyEvent, extra: Optional[list] = None) -> None:
        self._navigation_delivered(ev)
        events = list(extra or [])
        events.append(_key_input(ev.vk, ev.scan, not ev.down, ev.extended))
        if not ev.private:
            self._trace.append(f"{'d' if ev.down else 'u'}{ev.vk:02x}{'+' + str(len(extra)) if extra else ''}")
        if len(self._trace) > 300:
            del self._trace[:100]
        ev.delivered = True  # an uncertain send must never be replayed
        if not self.inject(events):
            self._inject_failures += 1
            if self._inject_failures >= 2:
                self._panic("SendInput refused events")
        else:
            self._inject_failures = 0

    def _panic(self, why: str) -> None:
        """Emergency brake (invariant: the keyboard always works): swallow nothing any more."""
        if self.hook is not None and not self.hook.passthrough:
            self.hook.passthrough = True
            log.error("Emergency stop: hook passes all keys through (%s)", why)

    def _may_delete(self, back: int, before: Optional[str] = None) -> bool:
        """May this edit delete `back` characters?

        Up to the length of the word being typed, yes: these characters passed
        through our hands since the last reset. Anything beyond must be confirmed by
        the document. If the application does not answer, the replacement counts as
        unsafe and is skipped.
        """
        if not self.input_allowed():
            return False
        if self._target and self._target != foreground_target():
            return False
        if back <= 0:
            return True
        shadow = self.engine.text if before is None else before
        if back > len(shadow):
            # Deleting more than we have seen since the last reset can never be right.
            return False
        typed_word = len(shadow) - (shadow.rstrip().rfind(" ") + 1)
        if back <= max(typed_word, 1) and self.verify_before is None:
            return True     # only the word being typed - it passed through our hands
        if self.verify_before is None:
            return True
        try:
            ok = self.verify_before(shadow[-back:])
        except Exception:
            log.debug("check before the edit failed", exc_info=True)
            return True
        if ok is False and self.verify_lag is not None:
            # "No" and "not yet" look the same. An application processes its keyboard
            # input from a queue; when typing quickly the document shows the state of a
            # few keystrokes ago, and then it naturally does not end with what we expect
            # right now. Measured in a real text window: document "...one works now",
            # shadow "now so " - the same text, just two characters behind. Every edit was
            # discarded because of that.
            #
            # If the document is provably an EARLIER state of the same text, it knows
            # nothing better than the shadow: our block lands in the same queue, i.e.
            # BEHIND the pending keys, and then meets the text the shadow describes. "No"
            # becomes "don't know".
            if self.verify_lag(shadow) is True:
                ok = None
        # If the application contradicts, nothing is deleted. If it says nothing (many
        # Electron and web UIs expose no text), the shadow applies: it only reaches
        # back to the last reset, and resets happen on mouse, focus change, arrow keys
        # and shortcuts - everything in between passed through our hands (the hook
        # swallows every key). Allowing only the current word here meant there was
        # never a comma in exactly these applications, because a comma reaches two
        # words back.
        return ok is not False

    def _log_refusal(self, back: int, before: str) -> None:
        """Why was the edit discarded? Lengths only, no text.

        Without these details one cannot tell from outside whether the window
        changed, the shadow is too short, or the application reports a different
        text before the caret. The text itself is only included with MORA_DEBUG=1.
        """
        reason = "unbekannt"
        expected = before[-back:] if 0 < back <= len(before) else None
        if self._target and self._target != foreground_target():
            reason = "window changed"
        elif back > len(before):
            reason = f"Schatten zu kurz (zurueck {back}, Schatten {len(before)})"
        elif self.verify_before is None:
            reason = "no document check"
        else:
            try:
                answer = self.verify_before(expected)
            except Exception:
                answer = "Fehler"
            reason = f"Dokument sagt {answer!r}"
        log.info("Edit discarded: %s (back %d, shadow %d)",
                 reason, back, len(before))
        log.debug("  expected %r, shadow %r", expected, before)

    def _emit(self, kind: str, payload=None) -> None:
        if self.listener is not None:
            try:
                self.listener(kind, payload)
            except Exception:
                log.exception("Listener %s", kind)

    # Does a sentence start after Enter? Not always: "Hallo Frau Weber," + Enter +
    # "ich wollte" must stay lowercase. The engine decides based on the finished
    # line (core.is_sentence_end: in German a line ending in a comma continues); a
    # blank line keeps the decision of the line before.
    _after_enter_sentence_start = True

    def _sentence_start_after_enter(self) -> bool:
        try:
            line = "".join(self.engine.decoder.O).rstrip(" \t")
            if line.strip():
                self._after_enter_sentence_start = bool(self.engine.is_sentence_end(line + "\n"))
        except Exception:
            self._after_enter_sentence_start = True
        return self._after_enter_sentence_start

    def _reset(self, certain: Optional[bool] = False, clean: Optional[bool] = True) -> None:
        self._visible_offer = None
        # Mouse, focus change, arrow keys: the caret belongs to the user again. What
        # was inserted before must not be repaired any more.
        self.last_was_insertion = False
        context = earlier = ""
        epoch = self._input_epoch
        if self.input_allowed() and (certain is None or clean is None) and self.start_info is not None:
            info = None
            try:
                info = self.start_info()
            except Exception:
                log.debug("oracle not reachable", exc_info=True)
            if info is not None:
                certain = info[0] if certain is None else certain
                clean = info[1] if clean is None else clean
                if len(info) > 2 and clean and epoch == self._input_epoch:
                    context = info[2]
                    earlier = info[3] if len(info) > 3 else ""
        with self._lock:
            self.engine.reset(start_certain=bool(certain), clean_start=bool(clean))
            self.engine.decoder.context_prefix = context
            if earlier and hasattr(self.engine, "_ai_prev"):
                self.engine._ai_prev = earlier      # model context only; never edited
        self._notify(None)
        self._emit("reset")

    def _repair_caret(self, steps: int, target) -> None:
        """In the worker thread: right arrows, if the window still matches."""
        if steps < 1 or steps > CARET_REPAIR_MAX:
            return
        if target is not None and target != foreground_target():
            return                      # window guard before every event
        self.caret_repairs += 1
        log.info("Caret was %d characters too far left; repaired", steps)
        self.inject(_caret_inputs(VK_RIGHT, steps, foreground_layout()))
        self._emit("jump")

    def _run_once(self) -> None:
        """Process one event from the queue (for tests)."""
        item = self.queue.get_nowait()
        try:
            self._dispatch(*item)
        finally:
            self._tick_off(item)

    def _tick_off(self, item) -> None:
        if item and item[0] in ("key", "pass_through"):
            self._completed += 1

    def _dispatch(self, kind, ev):
        """One dispatch path for the live worker and deterministic tests."""
        if kind == "key":
            self._handle_key(ev)
        elif kind == "pass_through":
            self._capture_input(ev)
            self._reinject(ev)
            if ev.down and not ev.is_modifier:
                self._reset(False, False)
        elif kind == "mask_key":
            self.inject([_key_input(VK_MASK, 0, False, False),
                         _key_input(VK_MASK, 0, True, False)])
        elif kind == "observe":
            if ev.down and not ev.is_modifier:
                self.keys_seen += 1
                self._reset(False, False)
        elif kind == "mouse":
            self._reset(None, None) if self.input_allowed() else self._reset(False, False)
        elif kind == "reset":
            self._reset(*ev)
        elif kind == "caret":
            self._repair_caret(*ev)
        elif kind == "insert":
            self._insert_text(*ev)
        elif kind == "tool_open":
            self._open_tools(ev)
        elif kind == "ai_open":
            self._open_ai(ev)
        elif kind == "translate_open":
            self._open_translation(ev)
        elif kind == "toggle_assistance":
            self._toggle_assistance(ev)
        elif kind == "calc_open":
            if ev.target == foreground_target():
                self._reset(False, False)
                self._emit("hotkey", "calc")
        elif kind == "snippet_open":
            key_activity, snippet_id = ev
            if key_activity.target == foreground_target():
                self._reset(False, False)
                # The window travels with it: a snippet replaces nothing and needs no text
                # from the application. Reading it via tool_bridge.capture returned window 0
                # in applications without readable text (WhatsApp, browser fields), and the
                # snippet only ended up on the clipboard.
                self._emit("hotkey", ("snippet", snippet_id, key_activity.target))
            else:
                log.info("Snippet shortcut discarded: foreground window changed")
        elif kind == "type":
            self._type_text(*ev)
        elif kind == "word":
            self._word_action(*ev)
        elif kind == "undo":
            self._undo_from_ui(*ev)
        elif kind == "release_modifiers":
            self._release_modifiers(ev)
        elif kind == "ai":
            self._ai_result(ev)

    def _open_tools(self, ev):
        if ev.target == foreground_target():
            self._reset(False, False)
            self._emit("hotkey", "tools")

    def _open_ai(self, ev):
        if ev.target == foreground_target():
            self._reset(False, False)
            self._emit("hotkey", "ai")

    def _open_translation(self, ev):
        if ev.target == foreground_target():
            self._reset(False, False)
            self._emit("hotkey", "translate")

    def _toggle_assistance(self, ev):
        if ev.target == foreground_target():
            self._reset(False, False)
            self._emit("hotkey", "toggle")

    def _notify(self, suggestion) -> None:
        self._suggestion_active = suggestion is not None
        self._offered = suggestion
        self._offer_epoch = getattr(self, "_processing_epoch", self._input_epoch)
        self._offer_target = self._target
        self._visible_offer = None
        if not self.require_display_ack and self.can_present(suggestion):
            self._visible_offer = suggestion
        self._emit("suggest", suggestion)

    def _capture_input(self, ev: KeyEvent) -> None:
        if ev.epoch >= 0:
            return
        ev.target = foreground_target()
        ev.private = not self.input_allowed()
        if ev.down and (ev.vk in {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28}
                        or ((ev.ctrl or ev.win or ev.alt) and not is_altgr(ev))):
            self._cursor_epoch += 1
        ev.cursor_epoch = self._cursor_epoch
        if ev.down and not ev.is_modifier and not self._for_preview(ev):
            ev.offer = (self._visible_offer if ev.vk == VK_TAB and ev.target == self._offer_target else None)
            self._input_epoch += 1
            self._visible_offer = None
        ev.epoch = self._input_epoch

    def can_present(self, suggestion) -> bool:
        return (suggestion is not None and suggestion is self._offered
                and self._offer_epoch == self._input_epoch and self.enabled
                and self._offer_target == foreground_target() and self.input_allowed())

    def can_keep(self, suggestion) -> bool:
        """May a card that is already on screen stay there while its successor is
        computed? Only a key has passed since (Tab still never takes it: the key
        cleared `_visible_offer`); another window, a pause or privacy end it at once."""
        return (suggestion is not None and self.enabled
                and self._offer_target == foreground_target() and self.input_allowed())

    def acknowledge_display(self, suggestion) -> None:
        if self.can_present(suggestion):
            self._visible_offer = suggestion

    def hide_offer(self) -> None:
        self._visible_offer = None

    def input_allowed(self):
        # Synthetic protocol clients have no desktop privacy guard. The live app
        # installs it before starting either hook or text-reading callbacks.
        if self.privacy is None:
            return True
        try:
            return self.privacy.allows_input() is True
        except Exception:
            return False

    def _handle_key(self, ev: KeyEvent) -> None:
        self._capture_input(ev)
        self._processing_epoch = ev.epoch
        if ev.private or not self.input_allowed():
            ev.private = True
            self._reinject(ev)
            self._reset(False, False)
            return
        if ev.down and not ev.is_modifier:
            if ev.target != foreground_target():
                self._reinject(ev)
                self._reset(False, False)
                self._target = foreground_target()
                return
            if self._target and self._target != ev.target:
                self._reset(False, False)
            self._target = ev.target
        if self._drain_requested:
            self._reinject(ev)
            self.passthrough_events += 1
            self._notify(None)
            if self.queue.empty():
                self._drain_requested = False
                self._reset(False, False)
            return
        # Key releases and modifiers: pass on unchanged, in order.
        if not ev.down or ev.is_modifier:
            self._reinject(ev)
            return
        self.keys_seen += 1
        now = time.perf_counter()
        self.last_key_at = now
        vk = ev.vk
        # More shortcuts: Ctrl+Alt+Q (quit), Ctrl+Alt+R (event trace to the log).
        # AltGr+Q is '@' on the German keyboard - not a shortcut. Where the layout
        # assigns a character, the key belongs to the user; for quitting,
        # Ctrl+Alt+Shift+Q remains there, which carries no character.
        altgr = is_altgr(ev)
        if ev.ctrl and ev.alt and vk in (0x51, 0x52) and not altgr:
            if vk == 0x52:
                log.info("Event trace (last %d): %s", len(self._trace), " ".join(_without_chars(self._trace)))
                return
            self._emit("hotkey", "quit")
            return
        # Ctrl+Z right after an edit undoes it (see core.Engine.undo). Otherwise Ctrl+Z
        # belongs to the application.
        if (vk == VK_Z and ev.ctrl and not (ev.shift or ev.alt or ev.win or altgr)
                and self._ctrl_z_undo(ev)):
            return
        # Shortcut (Ctrl, Win, Alt without AltGr): no typing, context gone.
        if (ev.ctrl or ev.win or ev.alt) and not altgr:
            self._reinject(ev)
            self._reset(False)
            return
        with self._lock:
            before = self.engine.text
            if vk == VK_BACK:
                actions = self.engine.backspace()
                edit = _edit_of(actions)
                if edit is not None and not self._may_delete(edit[0], before):
                    self.aborted_edits += 1
                    self.engine.reset(start_certain=False, clean_start=False)
                    edit = None
                if edit is not None:
                    # Undo: the physical backspace is replaced by the reverse block
                    back, text = edit
                    self.undos += 1
                    block = self._prepare_edit(back, text, ev, before)
                    if block is not None and self._edit_still_valid(ev):
                        ev.delivered = True
                        self.inject(block)
                    else:
                        self._reinject(ev)
                        self.engine.reset(False, False)
                else:
                    self._reinject(ev)
                self._emit("jump")
                self._notify(None)
                return
            if vk == VK_TAB:
                if (not ev.shift and ev.offer is not None
                        and ev.offer is self.engine.decoder.current):
                    actions = self.engine.accept()
                    edit = _edit_of(actions)
                    if edit is not None and not self._may_delete(edit[0], before):
                        self.aborted_edits += 1
                        edit = None
                    if edit is not None:
                        back, text = edit
                        self.accepts += 1
                        block = self._prepare_edit(back, text, ev, before)
                        if block is None or not self._edit_still_valid(ev):
                            self.aborted_edits += 1
                            self.engine.reset(False, False)
                            self._notify(None)
                            ev.delivered = True  # consume stale acceptance, no focus navigation
                            return
                        ev.delivered = True
                        self.inject(block)
                        self.saved_keys += max(0, len(text) - back - 1)
                        self._emit("accepted")
                        self._emit("jump")
                        # the rest of a phrase stays on the card for the next Tab
                        rest = next((a[1] for a in actions if a[0] == "suggest"), None)
                        self._notify(rest)
                        return
                self._reinject(ev)
                self._reset(False)
                return
            if vk == VK_RETURN:
                # Enter ends the last word just like a space. Without this call every
                # correction decided only at the end of the word was lost - "i" stayed
                # lowercase, "auf englisch" stayed lowercase. The same guards as on the
                # ordinary key path.
                extra = None
                edit = _edit_of(self.engine.finish_line())
                if edit is not None and (not self._edit_still_valid(ev)
                                         or not self._may_delete(edit[0], before)):
                    self.aborted_edits += 1
                    self._log_refusal(edit[0], before)
                    edit = None
                if edit is not None:
                    back, text = edit
                    extra = self._prepare_edit(back, text, ev, before)
                    if extra is None or not self._edit_still_valid(ev):
                        extra = None
                        self.aborted_edits += 1
                    else:
                        self.edits += 1
                if extra:
                    # First the edit, then - after a short pause - the Enter. Measured in Notepad
                    # (TSF): in the same block the application processed the Enter BEFORE the
                    # retyped characters - "…montag dienstag und mittwoch" + Enter became
                    # "Montag\n, dienstag und mittwoch". The hook swallows every user key and only
                    # re-injects it afterwards; the pause opens no gap for foreign keys.
                    if not self.inject(extra):
                        self._inject_failures += 1
                    time.sleep(ENTER_AFTER_EDIT_S)
                    extra = None
                self._reinject(ev, extra)
                self._reset(self._sentence_start_after_enter())
                return
            ch = translate(ev)
            if ch is None or not (is_word_char(ch) or ch in _TYPING_PUNCT or ch.isdigit()):
                # Navigation, function keys and symbols pass through and clear context.
                self._reinject(ev)
                self._reset(False, False)
                return
            last_before = getattr(self.engine, "_last_edit", None)
            self.engine.ai_cookie = (ev.target, ev.cursor_epoch)
            actions = self.engine.key(ch, defer_suggestion=True)
            edit = _edit_of(actions)
            extra = None
            if edit is not None and (not self._edit_still_valid(ev)
                                     or not self._may_delete(edit[0], before)):
                # The text before the caret is not what we expect - the edit would delete
                # foreign characters. Discard and start over; the key passes unchanged.
                self.aborted_edits += 1
                self._log_refusal(edit[0], before)
                self.engine.reset(start_certain=False, clean_start=False)
                edit = None
                actions = []
            if edit is not None:
                back, text = edit
                self.edits += 1
                extra = self._prepare_edit(back, text, ev, before)
                # Building the block can call a slow text provider. A click
                # or navigation during that call invalidates the transaction.
                if extra is None or not self._edit_still_valid(ev):
                    extra = None
                    edit = None
                    actions = []
                    self.aborted_edits += 1
                    self.engine.reset(False, False)
                # Only with MORA_DEBUG=1 (main.py): contains text fragments.
                log.debug("edit at vk=%d %r: %d back, %r", vk, ch, back, text)
            self._reinject(ev, extra)
            if edit is not None:
                self._emit("jump")
                self._note_correction(last_before)
            self._emit("typed", ch)
            sug = None
            # A newer key already invalidates this picture. Skip its search;
            # the last queued character will produce the current suggestion.
            waiting = bool(self.engine.text)
            if ev.epoch == self._input_epoch and self.engine.text:
                actions += self.engine.suggestion_actions(ch)
                waiting = bool(getattr(self.engine, "_ai_pending", False))
            for a in actions:
                if a[0] == "suggest":
                    sug = a[1]
            if sug is None and waiting:
                # No card YET: the model's answer or the next key's search is a few ms
                # away. Hiding the card for that gap made it pop up anew on every key.
                self._emit("wait")
            self._notify(sug)

    on_live_correction: Optional[Callable[[str, str, int], None]] = None
    # (new word, text after it on screen): the fine line under a corrected word
    on_correction_mark: Optional[Callable[[str, str], None]] = None

    # The sentence check is applied in a typing pause only: it retypes everything
    # after the first changed character, which would fight with keys still coming.
    SENTENCE_PAUSE_S = 0.6
    SENTENCE_GIVE_UP_S = 12.0

    def _sentence_result(self, item) -> None:
        job, fixed = item[1], item[2]
        cookie = job.get("cookie")
        if (cookie is None or not self.input_allowed() or cookie[0] != foreground_target()
                or cookie[0] != self._target or cookie[1] != self._cursor_epoch):
            return
        waited = time.perf_counter() - job.setdefault("_since", time.perf_counter())
        idle = time.perf_counter() - self.last_key_at
        if idle < self.SENTENCE_PAUSE_S:
            if waited < self.SENTENCE_GIVE_UP_S:
                timer = threading.Timer(self.SENTENCE_PAUSE_S - idle + 0.05,
                                        lambda: self.queue.put(("ai", item)))
                timer.daemon = True
                timer.start()
            return
        if any(modifier_held(vk) for vk in (VK_SHIFT, VK_CONTROL, VK_MENU)):
            return
        with self._lock:
            before = self.engine.ai_screen()
            last_before = getattr(self.engine, "_last_edit", None)
            edit = _edit_of(self.engine.ai_sentence_apply(job, fixed))
            if edit is None:
                return
            back, text = edit
            if not self._may_delete(back, before):
                self.aborted_edits += 1
                self.engine.reset(start_certain=False, clean_start=False)
                return
            ev = KeyEvent(vk=0, scan=0, down=True, extended=False, shift=False, ctrl=False, alt=False,
                          win=False, caps=caps_on(), time_ms=0, epoch=self._input_epoch,
                          target=cookie[0], cursor_epoch=self._cursor_epoch)
            block = _edit_inputs(back, text, ev, before, self.line_end, arrows=False)
            if not block or not self._edit_still_valid(ev):
                self.aborted_edits += 1
                self.engine.reset(start_certain=False, clean_start=False)
                return
            self.inject(block)
            self.edits += 1
        self._emit("jump")
        self._note_correction(last_before)
        self._notify(None)

    def _ai_result(self, item) -> None:
        """A result of the local model (mora/ai), queued behind the keys typed so far.

        "correct": replace a finished word - only in the same window, with the caret
        where it was (no click, no arrow since), no modifier held, and only if the
        word is still exactly on screen (Engine.ai_apply checks that).
        "ready": a next-word distribution arrived - refresh the suggestion.
        """
        kind = item[0]
        if kind == "ready":
            if not self.input_allowed() or not self.engine.text:
                return
            with self._lock:
                last = self.engine.text[-1]
                actions = self.engine.suggestion_actions(last)
            sug = None
            for a in actions:
                if a[0] == "suggest":
                    sug = a[1]
            if sug is not None and sug is not self._offered:
                self._notify(sug)       # only a changed suggestion is drawn again
            return
        if kind == "sentence":
            self._sentence_result(item)
            return
        if kind != "correct":
            return
        job, best = item[1], item[2]
        cookie = job.get("cookie")
        if (cookie is None or not self.input_allowed() or cookie[0] != foreground_target()
                or cookie[0] != self._target or cookie[1] != self._cursor_epoch):
            return
        if any(modifier_held(vk) for vk in (VK_SHIFT, VK_CONTROL, VK_MENU)):
            return
        with self._lock:
            before = self.engine.ai_screen()
            last_before = getattr(self.engine, "_last_edit", None)
            edit = _edit_of(self.engine.ai_apply(job, best))
            if edit is None:
                return
            back, text = edit
            if not self._may_delete(back, before):
                self.aborted_edits += 1
                self._log_refusal(back, before)
                self.engine.reset(start_certain=False, clean_start=False)
                return
            ev = KeyEvent(vk=0, scan=0, down=True, extended=False, shift=False, ctrl=False, alt=False,
                          win=False, caps=caps_on(), time_ms=0, epoch=self._input_epoch,
                          target=cookie[0], cursor_epoch=self._cursor_epoch)
            # Never with arrow keys: delete the short tail and type it again. Arrows
            # moved the caret back into the line and to its end again - visible as a
            # jump while typing on.
            block = self._blind_retype(back, text, ev, before, self.line_end)
            if block is None or not self._edit_still_valid(ev):
                self.aborted_edits += 1
                self.engine.reset(start_certain=False, clean_start=False)
                return
            self.inject(block)
            self.edits += 1
        self._emit("jump")
        self._note_correction(last_before)
        self._notify(None)

    def _note_correction(self, last_before) -> None:
        """Reports a replaced word, not casing, comma or space."""
        report_ = self.on_correction
        live = self.on_live_correction
        mark = self.on_correction_mark
        last_ = getattr(self.engine, "_last_edit", None)
        if (report_ is None and live is None and mark is None) or last_ is None or last_ is last_before:
            return
        try:
            alt, new_value = last_[3].strip(), last_[4].strip()
            if (alt and new_value and alt.casefold() != new_value.casefold()
                    and alt.isalpha() and all(c.isalpha() or c in "'’-" for c in new_value)):
                if report_ is not None:
                    report_(alt, new_value)
                if live is not None:
                    live(alt, new_value, getattr(self, "_processing_epoch", -1))
                if mark is not None:
                    screen = self.engine.ai_screen()
                    at = screen.rfind(new_value)
                    if at >= 0 and "\n" not in screen[at:]:
                        # An edit may replace only part of a word (an ending): the line
                        # belongs under the whole word, not under the changed letters.
                        start, end = at, at + len(new_value)
                        while start > 0 and (screen[start - 1].isalpha() or screen[start - 1] in "'’-"):
                            start -= 1
                        while end < len(screen) and (screen[end].isalpha() or screen[end] in "'’-"):
                            end += 1
                        mark(screen[start:end], screen[end:])
        except Exception:
            log.exception("correction could not be reported")

    def _ctrl_z_undo(self, ev: KeyEvent) -> bool:
        """Undo the fresh edit; False = Ctrl+Z belongs to the application.

        Ctrl is physically pressed. Backspaces with Ctrl would be Ctrl+Backspace
        (whole word gone) - so Ctrl is released before the block and pressed again
        after it, like Shift in `_edit_inputs`.
        """
        with self._lock:
            before = self.engine.text
            edit = _edit_of(self.engine.undo())
            if edit is None:
                return False
            back, text = edit
            without_ctrl = dataclasses.replace(ev, ctrl=False)
            block = (self._prepare_edit(back, text, without_ctrl, before, released=(VK_CONTROL,))
                     if self._may_delete(back, before) else None)
            if block is None or not self._edit_still_valid(ev):
                self.aborted_edits += 1
                self.engine.reset(start_certain=False, clean_start=False)
                return False
            scan = scan_of(VK_CONTROL, foreground_layout())
            block = ([_key_input(VK_CONTROL, scan, True, False)] + block
                     + [_key_input(VK_CONTROL, scan, False, False)])
            ev.delivered = True
            self.inject(block)
            self.undos += 1
        self._emit("jump")
        self._notify(None)
        return True

    def _edit_still_valid(self, ev: KeyEvent) -> bool:
        return (self.input_allowed() and not ev.private
                and ev.cursor_epoch == self._cursor_epoch and ev.target == foreground_target())

    def _prepare_edit(self, back, text, ev, before, released=()):
        # Only the most recently PREPARED kind of edit counts. If the mark stayed once
        # an insertion had run, the caret repair (main._caret_shortfall) could also
        # react to mismatches from an ordinary replacement - and send right arrows
        # where none belonged.
        self.last_was_insertion = False
        line_end = self.line_end
        old_tail = before[-back:] if back and before else ""
        insertion = _insertion_of(old_tail, text) if back else None
        if insertion is not None and line_end is not None:
            # Relative cursor moves have no reliable recovery if a target app
            # drops an arrow. In production require a confirmed line end and
            # the idempotent End return. Never attempt it during a backlog.
            if ev.epoch != self._input_epoch:
                return None
            if line_end() is not True:
                # The application confirms nothing (WhatsApp exposes no text via UI
                # Automation). Then retype without arrows instead of dropping the edit
                # completely - the missing letter ("behebn" -> "beheben") like the comma.
                #
                # The comma used to be blocked here: in Notepad (XAML/TSF) characters after a
                # punctuation mark in an injected block were lost (_edit_inputs, insertion).
                # But Notepad confirms the end of the line and never gets here. Measured in
                # WhatsApp: comma block 9 of 9 intact at 30, 50 and 90 ms per keystroke.
                return self._blind_retype(back, text, ev, before, line_end, released)
            line_end = lambda: True
            self.last_was_insertion = True
        elif _caret_travel(old_tail, text) and line_end is not None:
            # Casing changes and multiple commas also move back with arrows - a German
            # capitalisation with 2*(n-1) of them. They need the same way back and the
            # same repair.
            #
            # If the application does NOT confirm the end of the line, it goes without
            # arrows: WhatsApp (Lexical editor in WebView2) applies injected arrows only
            # after the following backspace. "ich" became "icI", "bahnhof" "bahnhBf". The
            # capitalisation is then retyped; multiple commas are skipped like the
            # insertion.
            confirmed = line_end()
            if confirmed is not True:
                return self._blind_retype(back, text, ev, before, line_end, released)
            line_end = lambda: confirmed
            self.last_was_insertion = True
        return _edit_inputs(back, text, ev, before, line_end, released=released)

    # Without confirmation from the application, nothing further back than this
    # is deleted and retyped. A comma reaches back a few words ("weisst du ob er
    # kommt" -> 21); a larger block would more likely be a stale shadow than an
    # edit.
    BLIND_MAX = CARET_REPAIR_MAX

    def _blind_retype(self, back, text, ev, before, line_end, released=()):
        if back > self.BLIND_MAX:
            return None
        return _edit_inputs(back, text, ev, before, line_end, arrows=False, released=released)

    def diagnosis(self) -> str:
        if self.keys_seen == 0:
            return "hook active, no key seen yet"
        return (f"Hook: {self.keys_seen} Tasten, {self.edits} Eingriffe, {self.undos} zurueck, "
                f"{self.accepts} angenommen")

    def diagnostic_snapshot(self) -> dict:
        ms = sorted(self.worker_ms)
        snap = {
            "keys_seen": self.keys_seen,
            "edits": self.edits,
            "undos": self.undos,
            "accepts": self.accepts,
            "saved_keys": self.saved_keys,
            "caret_repairs": self.caret_repairs,
            "passthrough_events": self.passthrough_events,
            "aborted_edits": self.aborted_edits,
            "modifier_releases": self.modifier_releases,
            "ruhe": self._quiet,
            "hook_aktiv": self._hook_running,
            "panic": bool(self.hook.passthrough) if self.hook else False,
            "queue": self.queue.qsize(),
            "worker_p50_ms": round(ms[len(ms) // 2], 2) if ms else 0.0,
            "worker_p99_ms": round(ms[int(len(ms) * 0.99)], 2) if ms else 0.0,
            "hook_callback_max_us": round(self.hook.callback_ns_max / 1000, 1) if self.hook else 0.0,
            # Our own injections that passed through the hook: comparing them with what is
            # in the document reveals losses in the target application.
            "hook_own_events": self.hook.own_seen if self.hook else 0,
            # Windows' Ctrl companion for injected AltGr (llhook.altgr_companion).
            "hook_altgr_strg": getattr(self.hook, "altgr_companion", 0),
            # Synthesized release of the companion Ctrl (llhook.altgr_ctrl_up).
            "hook_altgr_strg_los": getattr(self.hook, "altgr_ctrl_up", 0),
        }
        snap.update({f"engine_{k}": v for k, v in self.engine.diagnostic_snapshot().items()})
        return snap


def _edit_of(actions: list) -> Optional[tuple[int, str]]:
    for a in actions:
        if a[0] == "edit":
            return a[1], a[2]
    return None


def _unicode_inputs(text: str) -> list[_INPUT]:
    """Replacement text as Unicode packets (fallback, independent of modifiers)."""
    out: list[_INPUT] = []
    encoded = text.encode("utf-16-le")
    for i in range(0, len(encoded), 2):
        out.extend(_char_inputs(chr(int.from_bytes(encoded[i:i+2], "little"))))
    return out
