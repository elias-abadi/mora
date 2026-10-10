"""Bounded access to application text. A hung UIA provider cannot stop typing."""
from __future__ import annotations

import queue
import threading
from concurrent.futures import Future, TimeoutError


class ContextWorker:
    def __init__(self, factory, budget: float = 0.008):
        self.factory = factory
        self.budget = budget
        self.requests = queue.Queue(maxsize=1)
        self.timeouts = 0
        self._slot = threading.BoundedSemaphore(1)
        self._failed = False
        threading.Thread(target=self._run, name="text-oracle", daemon=True).start()

    def _run(self):
        import ctypes
        try:
            ctypes.oledll.ole32.CoInitializeEx(None, 0)
            inspector = self.factory()
        except Exception:
            self._failed = True
            return
        while True:
            future, size, hwnd, selection = self.requests.get()
            if not future.set_running_or_notify_cancel():
                continue
            try:
                if selection:
                    future.set_result(inspector.get_context(
                        max_chars=size, hwnd=hwnd, selection=True))
                elif hwnd is None:
                    future.set_result(inspector.get_context(max_chars=size))
                else:
                    future.set_result(inspector.get_context(max_chars=size, hwnd=hwnd))
            except Exception as exc:
                future.set_exception(exc)

    def get_context(self, max_chars=120, hwnd=None, timeout=None, selection=False):
        # A slow/hung provider gets one budget, not a fresh wait for every
        # keystroke. An explicit UI action (the AI button) may wait longer,
        # while ordinary typing keeps the original non-blocking 8 ms path.
        if self._failed or getattr(self, "input_allowed", lambda: True)() is not True:
            return None
        wait = self.budget if timeout is None else max(0.0, float(timeout))
        acquired = (self._slot.acquire(blocking=False) if timeout is None
                    else self._slot.acquire(timeout=wait))
        if not acquired:
            return None
        future = Future()
        future.add_done_callback(lambda _: self._slot.release())
        try:
            self.requests.put_nowait((future, max_chars, hwnd, bool(selection)))
        except queue.Full:
            future.cancel()
            return None
        try:
            return future.result(timeout=wait)
        except TimeoutError:
            self.timeouts += 1
            future.cancel()
            return None
        except Exception:
            return None
