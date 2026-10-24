"""Capture and restore the external editing target for explicit tool insertion."""
import ctypes
import logging
import os
import time
from ctypes import wintypes
from dataclasses import dataclass
from mora.win.caret_win import focus_hwnd
from mora.win.hook import foreground_target
from mora.win.llhook import VK_CONTROL, VK_MENU, VK_SHIFT, modifier_held
from mora.win import clipboard_win
_log = logging.getLogger(__name__)
from mora.win.text_win import (_EM_REPLACESEL, _EM_SETSEL, send_input_copy,
                      send_input_delete_and_paste, send_msg)


@dataclass(frozen=True)
class CapturedTarget:
    hwnd: int
    focus: int
    before: str
    selection: str | None = None
    # Read from the clipboard because the application exposes no text (WhatsApp).
    # The selection is then only valid as long as no key and no click came since
    # copying (`epoch`).
    copied: bool = False
    epoch: int = -1
    # The application exposed no text; the selection is only copied in
    # `selected_text`. `capture` runs in the hook's worker thread, which
    # re-injects the swallowed keys (including the Alt release) itself - waiting
    # for the release there would mean waiting for itself. `selected_text` runs
    # outside the hook's worker.
    fetch_later: bool = False
    # Why no selection was read, if it was not the selection's fault ("keys",
    # "window", "send"). Empty: nothing selected.
    reason: str = ""


class ToolBridge:
    def __init__(self, assistant, inspector):
        self.assistant = assistant
        self.inspector = inspector
        self._reason = ""

    def capture(self, copy=False):
        """Capture target and selection.

        `copy`: only for AI and translation via shortcut. If the application exposes
        no text at all, the selection is read via Ctrl+C. If it reports "no
        selection", that stands - in some editors Ctrl+C without a selection copies
        the whole line (VS Code).
        """
        if self.assistant.input_allowed() is False:
            return CapturedTarget(0, 0, "", reason="private")
        target, focus = foreground_target(), focus_hwnd()
        pid = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(ctypes.c_void_p(target), ctypes.byref(pid))
        if not target or not focus or pid.value == os.getpid():
            return None
        # Explicit toolbar actions can afford a bounded wait. Electron/WebView
        # providers often need longer than the 8 ms typing-time budget while
        # their accessibility pattern is resolved through an ancestor.
        context = self.inspector.get_context(
            max_chars=256, timeout=.75, selection=True)
        _kl = ctypes.create_unicode_buffer(64)
        ctypes.windll.user32.GetClassNameW(ctypes.c_void_p(focus), _kl, 64)
        _log.debug("Capture selection: focus %s, source %s, verified %s, selection %s characters",
                  _kl.value, getattr(context, "source", None), getattr(context, "is_verified", None),
                  len(getattr(context, "selection", None) or ""))
        if target != foreground_target() or focus != focus_hwnd():
            _log.info("Selection capture: window changed during read")
            return CapturedTarget(0, 0, "", reason="window")
        if getattr(context, "source", "") == "private":
            return CapturedTarget(0, 0, "", reason="private")
        if context is None or not context.is_verified or context.source == "uia_value":
            # The application exposes no text - WhatsApp (WebView2/Lexical), for example.
            # For AI and translation: copy.
            if copy:
                return CapturedTarget(target, focus, "", None, fetch_later=True)
            return CapturedTarget(0, 0, "")
        return CapturedTarget(target, focus, context.text_before.replace("\r", ""),
                              context.selection)

    COPY_MAX = 12_000
    RELEASE_WAIT = 4.0

    def _epoch(self):
        try:
            return int(self.assistant.undo_epoch())
        except Exception:
            return -1

    def _copy(self, target, focus):
        """Read the selection via Ctrl+C; the clipboard is restored afterwards.

        Only once the shortcut is released (otherwise it would be Ctrl+Alt+C). If the
        clipboard does not change, nothing was selected.
        """
        # People often hold Alt longer than three quarters of a second; with a 0.75 s
        # deadline this silently ended in "Select text first". The UI calls this off
        # its event thread (see control_center._read_selection), so waiting here
        # blocks nothing.
        if not self._modifiers_released(timeout=self.RELEASE_WAIT):
            _log.info("copy: shortcut keys still pressed")
            self._reason = "tasten"
            return None
        if target != foreground_target() or focus != focus_hwnd():
            _log.info("Copy: foreground window changed")
            self._reason = "window"
            return None
        if self.assistant.input_allowed() is False:
            return None
        backup = clipboard_win.save_clipboard()
        if (self.assistant.input_allowed() is False or target != foreground_target()
                or focus != focus_hwnd()):
            return None
        before = clipboard_win.sequence()
        if not send_input_copy():
            _log.info("copy: Ctrl+C could not be sent")
            self._reason = "senden"
            return None
        deadline = time.monotonic() + .6
        while clipboard_win.sequence() == before and time.monotonic() < deadline:
            time.sleep(.02)
        if clipboard_win.sequence() == before:
            _log.info("copy: clipboard stayed unchanged")
            return None
        time.sleep(.03)
        text = (clipboard_win.read_text() if self.assistant.input_allowed() is not False else None)
        if backup is not None:
            clipboard_win.restore(backup, clipboard_win.sequence())
        if not text or not text.strip() or len(text) > self.COPY_MAX:
            return None
        return text

    def selected_text(self, target):
        if self.assistant.input_allowed() is False:
            return None
        selection = getattr(target, "selection", None)
        if selection is None and getattr(target, "fetch_later", False):
            self._reason = ""
            copy_ = self._copy(target.hwnd, target.focus)
            object.__setattr__(target, "fetch_later", False)
            object.__setattr__(target, "reason", self._reason)
            if copy_:
                object.__setattr__(target, "selection", copy_)
                object.__setattr__(target, "copied", True)
                object.__setattr__(target, "epoch", self._epoch())
                selection = copy_
        return selection

    @staticmethod
    def _parts(target):
        if isinstance(target, CapturedTarget):
            return target.hwnd, target.focus, target.before, target.selection
        try:
            hwnd, focus, before = target
            return hwnd, focus, before, None
        except (TypeError, ValueError):
            return 0, 0, "", None

    @staticmethod
    def _modifiers_released(timeout=.75):
        """Do not type a result while the shortcut keys are still held."""
        deadline = time.monotonic() + timeout
        modifiers = (VK_CONTROL, VK_MENU, VK_SHIFT, 0x5B, 0x5C)
        while any(modifier_held(vk) for vk in modifiers):
            if time.monotonic() >= deadline:
                return False
            time.sleep(.01)
        return True

    @staticmethod
    def _restore_focus(hwnd, focus, timeout=.6):
        """Bring back the exact child edit control after Type owned focus.

        SetForegroundWindow restores only the top-level window. Chromium and
        some Win32 applications do not synchronously restore their former
        focused child, so the old immediate equality check rejected a valid
        selection. AttachThreadInput lets us restore that already captured
        child explicitly; the bounded wait covers asynchronous activation.
        """
        if not hwnd or not focus:
            return False
        user32 = ctypes.windll.user32
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        if focus_hwnd() == focus:
            return True
        attached_threads = []
        try:
            user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p,
                                                        ctypes.POINTER(wintypes.DWORD)]
            user32.GetWindowThreadProcessId.restype = wintypes.DWORD
            user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD,
                                                 wintypes.BOOL]
            user32.SetFocus.argtypes = [ctypes.c_void_p]
            user32.SetFocus.restype = ctypes.c_void_p
            current_thread = ctypes.windll.kernel32.GetCurrentThreadId()
            target_thread = user32.GetWindowThreadProcessId(ctypes.c_void_p(focus), None)
            foreground = user32.GetForegroundWindow()
            foreground_thread = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
            # Attach before SetForegroundWindow. Calling it first and aborting
            # on False left Chromium focused on Type, which produced "Fokus hat
            # gewechselt" even though the user had not touched anything.
            for thread_id in (foreground_thread, target_thread):
                if (thread_id and thread_id != current_thread
                        and thread_id not in attached_threads
                        and user32.AttachThreadInput(current_thread, thread_id, True)):
                    attached_threads.append(thread_id)
            try:
                user32.BringWindowToTop(ctypes.c_void_p(hwnd))
                user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
                user32.SetActiveWindow(ctypes.c_void_p(hwnd))
                user32.SetFocus(ctypes.c_void_p(focus))
            finally:
                for thread_id in reversed(attached_threads):
                    user32.AttachThreadInput(current_thread, thread_id, False)
        except Exception:
            pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if focus_hwnd() == focus:
                return True
            time.sleep(.02)
        return False

    def insert(self, text, target):
        hwnd, focus, before, selection = self._parts(target)
        if (not hwnd or selection or getattr(target, "copied", False)
                or getattr(target, "fetch_later", False)):
            return "unverified"
        if not self._restore_focus(hwnd, focus):
            return "stale"
        return self.assistant.request_text_insert(text, hwnd, focus, before)

    def replace_selection(self, text, target):
        """Replace only the still-identical captured selection."""
        hwnd, focus, _before, expected = self._parts(target)
        if not hwnd or not expected:
            return "unverified"
        if getattr(target, "copied", False):
            _log.info("replacing a copied selection (%d chars, paste)", len(text))
            return self._replace_copy(text, target)
        # A toolbar click reaches this path with no keys held. A shortcut can
        # finish quickly enough that Ctrl/Shift/Alt are still physically down;
        # injecting into Chromium then looks like random shortcuts or symbols.
        if not self._modifiers_released(timeout=self.RELEASE_WAIT):
            return "busy"
        if not self._restore_focus(hwnd, focus):
            return "stale"
        context = self.inspector.get_context(
            max_chars=max(256, min(len(expected) + 32, 12_100)),
            hwnd=focus, timeout=1.0, selection=True)
        if context is None or context.selection != expected:
            return "selection_changed"
        if self.assistant.input_allowed() is False:
            return "unverified"
        if text == expected:
            return "unchanged"
        try:
            _log.info("replacing a confirmed selection (%s, %d chars)", context.source, len(text))
            if (context.source == "win32_edit" and context.hwnd
                    and context.selection_start >= 0 and context.selection_end >= 0):
                send_msg(context.hwnd, _EM_SETSEL, context.selection_start, context.selection_end)
                send_msg(context.hwnd, _EM_REPLACESEL, 1, text)
                sent = True
            elif context.source == "uia_text" and context.uia_range is not None:
                # Some Chromium/WebView contenteditables expose a valid current
                # selection but do not implement TextRange.Select. The exact
                # selection was verified just above. Delete it explicitly in
                # the same input block as the replacement: Unicode typing alone
                # is treated as an insertion by some editors after focus return.
                try:
                    context.uia_range.Select()
                except Exception:
                    pass
                # Through the clipboard, single lines too: a sentence typed as Unicode
                # SendInput came out as "Schauen eeeeeeee......" (24 October) - the same
                # repeat spam the typing path left behind on 5 September.
                sent = self._insert(text, focus)
            else:
                return "unverified"
        except Exception:
            return "failed"
        if sent:
            self.assistant.request_reset(False, False)
            return "sent"
        return "failed"

    def _replace_copy(self, text, target):
        """Replace without confirmation from the application - only while nothing
        happened.

        The selection was copied, not confirmed. It is valid as long as no key was
        pressed and no click happened since copying (the hook's input epoch) and the
        same window is in front. Then the selection is still exactly the copied one,
        and Delete + Ctrl+V replaces it.
        """
        if target.epoch < 0 or self._epoch() != target.epoch:
            return "selection_changed"
        if text == target.selection:
            return "unchanged"
        if not self._modifiers_released(timeout=self.RELEASE_WAIT):
            return "busy"
        if not self._restore_focus(target.hwnd, target.focus):
            return "stale"
        if self.assistant.input_allowed() is False:
            return "unverified"
        if foreground_target() != target.hwnd or self._epoch() != target.epoch:
            return "selection_changed"
        try:
            sent = self._insert(text, target.focus, restore_after=1.2)
        except Exception:
            logging.getLogger(__name__).exception("inserting the copied selection")
            return "failed"
        if sent:
            self.assistant.request_reset(False, False)
            return "sent"
        return "failed"

    # How long to wait for the end of the inserted text to appear in the field
    # before the clipboard is restored. Chromium reads it while processing Ctrl+V;
    # once the text appears, that is over.
    INSERT_WAIT = 2.0

    def _insert(self, text, focus, restore_after=None):
        """Multi-line text via the clipboard (clipboard_win.py).

        The clipboard is only restored once the end of the text is in the field -
        otherwise the application might process Ctrl+V afterwards and paste the old
        content. If the field confirms nothing, the corrected text stays on the
        clipboard: lost content there is more harmless than wrong content in the
        document.
        """
        backup = clipboard_win.save_clipboard()
        own_ = clipboard_win.set_text(text)
        if own_ is None:
            return False
        if not send_input_delete_and_paste():
            return False
        end = "".join(text.split())[-24:]
        deadline = time.monotonic() + self.INSERT_WAIT
        arrived = False
        while time.monotonic() < deadline:
            time.sleep(.06)
            context = self.inspector.get_context(max_chars=256, hwnd=focus, timeout=.25)
            if context is not None and "".join((context.text_before or "").split()).endswith(end):
                arrived = True
                break
        if arrived and backup is not None:
            clipboard_win.restore(backup, own_)
        elif restore_after is not None and backup is not None:
            # The application never confirms anything (WhatsApp). Ctrl+V reads the
            # clipboard while processing the key - after this deadline that has long
            # happened; the backup is restored.
            time.sleep(max(0.0, restore_after - self.INSERT_WAIT))
            clipboard_win.restore(backup, own_)
        return True
