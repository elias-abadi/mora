"""Borrow the clipboard: insert text, then give the clipboard back.

Text typed as Unicode key packets into browser and Electron fields loses its
structure: a line end there is not a character but a key, and whether an
injected U+000A creates a paragraph, a soft break or nothing at all is up to
each editor. A real Enter key would be worse - in WhatsApp, Teams or Slack it
sends the message.

Pasting is the path every editor knows for multi-line text: Word makes
paragraphs of it, Gmail lines, WhatsApp line breaks without sending, and no
auto-formatting ("- " at the start of a line becoming a list) kicks in. The
price is the user's clipboard. It is therefore backed up completely before
and restored afterwards, and the borrowed content asks Windows to keep it out
of the clipboard history (Win+V) and the cloud.
"""
from __future__ import annotations

import ctypes
import logging
import time
from ctypes import wintypes

log = logging.getLogger(__name__)

CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_HWND_MESSAGE = wintypes.HWND(-3)
# Formats whose handle is no global memory (GDI objects, metafiles, owner
# draw). They cannot be backed up as bytes; Windows synthesises CF_BITMAP from
# CF_DIB anyway, which is backed up.
_NOT_MEMORY = {2, 3, 9, 14, 0x80, 0x82, 0x83, 0x8E}
BACKUP_MAX = 64 * 1024 * 1024

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.EmptyClipboard.restype = wintypes.BOOL
_user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
_user32.EnumClipboardFormats.restype = wintypes.UINT
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user32.SetClipboardData.restype = wintypes.HANDLE
_user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
_user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
_user32.RegisterClipboardFormatW.restype = wintypes.UINT
_user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                    wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                    wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.DestroyWindow.argtypes = [wintypes.HWND]
_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = wintypes.LPVOID
_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalSize.restype = ctypes.c_size_t
_kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalFree.restype = wintypes.HGLOBAL


def sequence() -> int:
    """Changes with every write to the clipboard, by whoever."""
    return int(_user32.GetClipboardSequenceNumber())


class _Open:
    """OpenClipboard with our own message window, waiting briefly.

    Without an owner window EmptyClipboard sets the owner to NULL, and
    SetClipboardData may then fail. Another application may be holding the
    clipboard open - then wait briefly a few times.
    """

    def __enter__(self):
        self.hwnd = _user32.CreateWindowExW(0, "STATIC", "mora clipboard", 0, 0, 0, 0, 0,
                                            _HWND_MESSAGE, None, None, None)
        for _ in range(25):
            if _user32.OpenClipboard(self.hwnd):
                return self
            time.sleep(0.02)
        self._window_gone()
        raise OSError("clipboard busy")

    def __exit__(self, *_exc):
        _user32.CloseClipboard()
        self._window_gone()
        return False

    def _window_gone(self):
        if self.hwnd:
            _user32.DestroyWindow(self.hwnd)
            self.hwnd = None


def _bytes_of(edit_applied) -> bytes | None:
    size = _kernel32.GlobalSize(edit_applied)
    pointer = _kernel32.GlobalLock(edit_applied)
    if not pointer:
        return None
    try:
        return ctypes.string_at(pointer, size)
    finally:
        _kernel32.GlobalUnlock(edit_applied)


def _set(format_id: int, data: bytes) -> bool:
    edit_applied = _kernel32.GlobalAlloc(_GMEM_MOVEABLE, max(1, len(data)))
    if not edit_applied:
        return False
    pointer = _kernel32.GlobalLock(edit_applied)
    if not pointer:
        _kernel32.GlobalFree(edit_applied)
        return False
    ctypes.memmove(pointer, data, len(data))
    _kernel32.GlobalUnlock(edit_applied)
    if not _user32.SetClipboardData(format_id, edit_applied):
        _kernel32.GlobalFree(edit_applied)          # only on failure is it still ours
        return False
    return True


def read_text() -> str | None:
    """The text on the clipboard (CF_UNICODETEXT), or None."""
    try:
        with _Open():
            edit_applied = _user32.GetClipboardData(CF_UNICODETEXT)
            if not edit_applied:
                return None
            data = _bytes_of(edit_applied)
    except OSError:
        return None
    if data is None:
        return None
    return data.decode("utf-16-le", errors="replace").split("\0", 1)[0]


def save_clipboard() -> list[tuple[int, bytes]] | None:
    """All formats as bytes, or None if that is not completely possible."""
    try:
        with _Open():
            out: list[tuple[int, bytes]] = []
            total = 0
            format_id = _user32.EnumClipboardFormats(0)
            while format_id:
                if (format_id not in _NOT_MEMORY
                        and not 0x200 <= format_id <= 0x3FF):
                    edit_applied = _user32.GetClipboardData(format_id)
                    data = _bytes_of(edit_applied) if edit_applied else None
                    if data is not None:
                        total += len(data)
                        if total > BACKUP_MAX:
                            return None
                        out.append((format_id, data))
                format_id = _user32.EnumClipboardFormats(format_id)
            return out
    except OSError:
        return None


def _without_history() -> list[tuple[int, bytes]]:
    """Ask Windows: not into the history, not into the cloud."""
    null = (0).to_bytes(4, "little")
    out = []
    for name in ("ExcludeClipboardContentFromMonitorProcessing",
                 "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard"):
        format_id = _user32.RegisterClipboardFormatW(name)
        if format_id:
            out.append((format_id, null))
    return out


def set_text(text: str) -> int | None:
    """Put text on the clipboard as its only content; returns the new sequence number."""
    data = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    try:
        with _Open():
            _user32.EmptyClipboard()
            if not _set(CF_UNICODETEXT, (data + "\0").encode("utf-16-le")):
                return None
            for format_id, content in _without_history():
                _set(format_id, content)
    except OSError:
        return None
    return sequence()


def restore(backup: list[tuple[int, bytes]], own_sequence: int) -> bool:
    """Put the backed-up content back - only if nobody wrote since."""
    if sequence() != own_sequence:
        log.info("clipboard changed in the meantime - not restored")
        return False
    try:
        with _Open():
            _user32.EmptyClipboard()
            for format_id, data in backup:
                _set(format_id, data)
    except OSError:
        return False
    return True
