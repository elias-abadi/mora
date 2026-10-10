"""Windows application opening and login startup; independent of typing engine."""
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from mora.app_paths import install_dir, resource_dir, user_data_dir
from mora.persistence import atomic_write_text

BASE = resource_dir()
DATA = user_data_dir()


def desktop_name():
    """Report where this process receives input; a live PID alone is insufficient."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetThreadDesktop.argtypes = [ctypes.c_ulong]
    user.GetThreadDesktop.restype = ctypes.c_void_p
    user.GetUserObjectInformationW.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                             ctypes.c_void_p, ctypes.c_ulong,
                                             ctypes.POINTER(ctypes.c_ulong)]
    handle = user.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())
    name = ctypes.create_unicode_buffer(256)
    needed = ctypes.c_ulong()
    if not user.GetUserObjectInformationW(handle, 2, name, ctypes.sizeof(name), ctypes.byref(needed)):
        return None
    return name.value


PREFIX = "Local\\mora.UI."
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_bool, ctypes.c_wchar_p]
k32.CreateEventW.restype = ctypes.c_void_p
k32.OpenEventW.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_wchar_p]
k32.OpenEventW.restype = ctypes.c_void_p
k32.SetEvent.argtypes = [ctypes.c_void_p]
k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
k32.CloseHandle.argtypes = [ctypes.c_void_p]


def request(action, timeout=5.0):
    if action not in ("open", "quit"):
        raise ValueError(action)
    deadline = time.monotonic() + timeout
    while True:
        handle = k32.OpenEventW(2, False, PREFIX + action)
        if handle:
            try:
                if action == "open":
                    import json
                    try:
                        status = json.loads((DATA / "mora-status.json").read_text(encoding="utf-8"))
                        ctypes.windll.user32.AllowSetForegroundWindow(int(status["pid"]))
                    except (OSError, ValueError, KeyError):
                        pass
                return bool(k32.SetEvent(handle))
            finally:
                k32.CloseHandle(handle)
        if time.monotonic() >= deadline:
            return False
        time.sleep(.05)


class AppRequests:
    def __init__(self):
        self.stop = threading.Event()
        self.thread = None
        self.handles = {name: k32.CreateEventW(None, False, False, PREFIX + name)
                        for name in ("open", "quit")}
        if not all(self.handles.values()):
            for handle in self.handles.values():
                if handle:
                    k32.CloseHandle(handle)
            raise ctypes.WinError(ctypes.get_last_error())

    def listen(self, on_open, on_quit):
        def run():
            try:
                while not self.stop.wait(.1):
                    if k32.WaitForSingleObject(self.handles["quit"], 0) == 0:
                        on_quit()
                        return
                    if k32.WaitForSingleObject(self.handles["open"], 0) == 0:
                        on_open()
            finally:
                for handle in self.handles.values():
                    k32.CloseHandle(handle)
                self.handles.clear()
        self.thread = threading.Thread(target=run, daemon=True, name="app-requests")
        self.thread.start()

    def close(self, timeout=1.0):
        self.stop.set()
        thread = self.thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, float(timeout)))
        return thread is None or not thread.is_alive()


def _startup_folder():
    return Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup"


def startup_path():
    return _startup_folder() / "mora.cmd"


def _belongs_to_us(path):
    if not path.exists():
        return False
    try:
        content = path.read_text(encoding="utf-8-sig").casefold()
    except (OSError, UnicodeError):
        return False
    return str(install_dir()).casefold() in content or str(BASE).casefold() in content


def _start_command():
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).resolve()), "--background"]
    executable = Path(sys.executable).with_name("pythonw.exe")
    return [str(executable), str(BASE / "launcher.py"), "--background"]


def starts_with_windows():
    return _belongs_to_us(startup_path())


def set_start_with_windows(enabled):
    path = startup_path()
    if path.exists() and not _belongs_to_us(path):
        raise RuntimeError("Another installation already uses this startup entry.")
    if enabled:
        command = subprocess.list2cmdline(_start_command())
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            path,
            '@echo off\nchcp 65001 >nul\nstart "" ' + command + '\n',
            durable=True,
        )
    elif path.exists():
        path.unlink()
