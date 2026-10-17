"""Helper processes of the local AI: tied to mora's life, trimmed when idle.

* `adopt(proc)` puts a child into a Windows job object that is closed when mora
  ends - however it ends (tray, Ctrl+Alt+Q, a closed console, a crash). Before,
  a llama-server outlived mora and kept ~500 MB.
* `trim(proc)` hands the child's working set back to Windows. The model file is
  memory-mapped, so its pages come back from the file cache on the next request
  (a few ms) instead of being reloaded.
"""
from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

log = logging.getLogger(__name__)

_JOB = None
_KILL_ON_CLOSE = 0x2000
_EXTENDED_LIMIT = 9
_SET_QUOTA = 0x0100
_QUERY = 0x0400


class _IO(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]


class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _Extended(ctypes.Structure):
    _fields_ = [("Basic", _Basic), ("Io", _IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _job():
    global _JOB
    if _JOB is None:
        k32 = ctypes.windll.kernel32
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        job = k32.CreateJobObjectW(None, None)
        info = _Extended()
        info.Basic.LimitFlags = _KILL_ON_CLOSE
        k32.SetInformationJobObject(wintypes.HANDLE(job), _EXTENDED_LIMIT, ctypes.byref(info), ctypes.sizeof(info))
        _JOB = job          # never closed by us: closing happens when mora's process ends
    return _JOB


def adopt(proc) -> None:
    try:
        k32 = ctypes.windll.kernel32
        k32.AssignProcessToJobObject(wintypes.HANDLE(_job()), wintypes.HANDLE(int(proc._handle)))
    except Exception:
        log.debug("could not tie helper process to mora", exc_info=True)


def trim(proc) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(_SET_QUOTA | _QUERY, False, proc.pid)
        if h:
            ctypes.windll.psapi.EmptyWorkingSet(wintypes.HANDLE(h))
            k32.CloseHandle(wintypes.HANDLE(h))
    except Exception:
        log.debug("could not trim helper process", exc_info=True)


def trim_self() -> None:
    try:
        ctypes.windll.psapi.EmptyWorkingSet(ctypes.windll.kernel32.GetCurrentProcess())
    except Exception:
        log.debug("could not trim own working set", exc_info=True)
