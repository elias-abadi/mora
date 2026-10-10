"""Windows Spell Checking API, isolated from the keyboard worker.

Interfaces: Microsoft Windows SDK spellcheck.h. Uses the installed language
provider; no cloud requests and no access to an application's underlines.
Only plain word results are cached in memory, never documents or sentences.
"""
from __future__ import annotations

import ctypes as C
import logging
import queue
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SpellingResult:
    correct: bool
    suggestions: tuple[str, ...] = ()
    replacement: str | None = None


def _call(ptr, index, types=(), args=()):
    table = C.cast(ptr, C.POINTER(C.POINTER(C.c_void_p))).contents
    result = C.WINFUNCTYPE(C.c_long, C.c_void_p, *types)(table[index])(ptr, *args)
    if result < 0:
        raise OSError(f"Spell Checking API HRESULT {result & 0xffffffff:08x}")
    return result


def _release(ptr):
    if ptr:
        _call(ptr, 2)


# COM results that are not errors.
S_OK = 0
S_FALSE = 1                      # this thread was already initialised
RPC_E_CHANGED_MODE = -2147417850  # ... in a different apartment


class WindowsSpeller:
    """Synchronous, thread-affine COM wrapper; only used in its own worker."""
    def __init__(self, language="de-DE"):
        self.ole = C.OleDLL("ole32")
        self.ole.CoUninitialize.restype = None
        self._uninit = self._init_com()
        self.ole.CoTaskMemFree.argtypes = [C.c_void_p]
        self.ole.CoTaskMemFree.restype = None
        self.ole.CoCreateInstance.argtypes = [C.c_void_p, C.c_void_p, C.c_ulong, C.c_void_p,
                                               C.POINTER(C.c_void_p)]
        cls = (C.c_byte * 16).from_buffer_copy(uuid.UUID("7ab36653-1796-484b-bdfa-e74f1db7c1dc").bytes_le)
        iid = (C.c_byte * 16).from_buffer_copy(uuid.UUID("8e018a9d-2415-4677-bf08-794ea61f94bb").bytes_le)
        factory = C.c_void_p()
        self.ptr = C.c_void_p()
        self.ole.CoCreateInstance(cls, None, 1, iid, C.byref(factory))
        try:
            _call(factory, 5, (C.c_wchar_p, C.POINTER(C.c_void_p)), (language, C.byref(self.ptr)))
        finally:
            _release(factory)

    def _init_com(self) -> bool:
        """Make COM available on this thread. Returns whether we did it - only then may
        `close` uninitialise it again.

        Why not simply `OleDLL.CoInitializeEx`: `OleDLL` raises on every negative
        HRESULT, and one of them is not an error. If another apartment already runs
        on the same thread, Windows answers RPC_E_CHANGED_MODE - the thread stays in
        its apartment, and COM is usable there. Only `CoUninitialize` must not
        follow: the initialisation belongs to someone else.

        Seen in the full test run: an earlier test file had initialised COM as STA,
        and this call failed with `OSError [WinError -2147417850]`; spell-checker
        tests then skipped themselves with "no Windows language provider" instead of
        failing - green did not mean tested.
        """
        raw = C.WinDLL("ole32")
        raw.CoInitializeEx.argtypes = [C.c_void_p, C.c_ulong]
        raw.CoInitializeEx.restype = C.c_long
        hr = raw.CoInitializeEx(None, 0)
        if hr in (S_OK, S_FALSE):
            return True
        if hr == RPC_E_CHANGED_MODE:
            log.debug("COM already ran on this thread in another "
                      "apartment; reusing it, not uninitialising")
            return False
        raise OSError(f"CoInitializeEx HRESULT {hr & 0xffffffff:08x}")

    def close(self):
        _release(self.ptr)
        self.ptr = None
        if self._uninit:
            self.ole.CoUninitialize()

    def check(self, word: str) -> SpellingResult:
        errors = C.c_void_p()
        error = C.c_void_p()
        _call(self.ptr, 4, (C.c_wchar_p, C.POINTER(C.c_void_p)), (word, C.byref(errors)))
        try:
            _call(errors, 3, (C.POINTER(C.c_void_p),), (C.byref(error),))
            if not error:
                return SpellingResult(True)
            action = C.c_int()
            _call(error, 5, (C.POINTER(C.c_int),), (C.byref(action),))
            replacement = None
            if action.value == 2:
                value = C.c_void_p()
                _call(error, 6, (C.POINTER(C.c_void_p),), (C.byref(value),))
                if value:
                    replacement = C.wstring_at(value)
                    self.ole.CoTaskMemFree(value)
            return SpellingResult(False, self.suggest(word), replacement)
        finally:
            _release(error)
            _release(errors)

    def suggest(self, word: str) -> tuple[str, ...]:
        enum = C.c_void_p()
        _call(self.ptr, 5, (C.c_wchar_p, C.POINTER(C.c_void_p)), (word, C.byref(enum)))
        out = []
        try:
            for _ in range(8):
                value, fetched = C.c_void_p(), C.c_ulong()
                _call(enum, 3, (C.c_ulong, C.POINTER(C.c_void_p), C.POINTER(C.c_ulong)),
                      (1, C.byref(value), C.byref(fetched)))
                if not fetched.value:
                    break
                try:
                    out.append(C.wstring_at(value))
                finally:
                    self.ole.CoTaskMemFree(value)
        finally:
            _release(enum)
        return tuple(dict.fromkeys(out))


class SpellingWorker:
    def __init__(self, language="de", factory=WindowsSpeller):
        self.language = {"de": "de-DE", "en": "en-US"}.get(language, language)
        self.factory = factory
        self.available = None
        self.cache = OrderedDict()
        # Answers to early questions (`prefetch`) are kept separately and small: they
        # mostly concern intermediate pieces of a word ("hau" on the way to "haus"),
        # and in the main cache they would displace the words that are really needed.
        # Only a real question (`lookup`) moves an answer from here into `cache`.
        self.early = OrderedDict()
        self.pending = set()
        self.lock = threading.Lock()
        self.requests = queue.Queue(maxsize=128)
        self.ready = threading.Event()
        self.stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name="windows-spelling", daemon=True)
        self._thread.start()

    def _run(self):
        try:
            speller = self.factory(self.language)
        except Exception:
            self.available = False
            self.ready.set()
            log.warning("Windows spell checker not available for %s", self.language)
            return
        self.available = True
        self.ready.set()
        try:
            while not self.stopped.is_set():
                item = self.requests.get()
                if item is None:
                    break
                word, early_only = item
                try:
                    result = speller.check(word)
                except Exception:
                    log.debug("Windows word check failed", exc_info=True)
                    result = None
                with self.lock:
                    self.pending.discard(word)
                    if early_only and word not in self.cache:
                        self.early[word] = result
                        while len(self.early) > self.EARLY_SLOTS:
                            self.early.popitem(last=False)
                    else:
                        self.cache[word] = result
                        while len(self.cache) > 4096:
                            self.cache.popitem(last=False)
        finally:
            speller.close()

    def lookup(self, word: str) -> SpellingResult | None:
        if self.available is False or not word.isalpha() or len(word) > 64:
            return None
        with self.lock:
            if word in self.cache:
                self.cache.move_to_end(word)
                return self.cache[word]
            if word in self.early:
                # Asked early and now really needed: move it into the main cache.
                result = self.early.pop(word)
                self.cache[word] = result
                while len(self.cache) > 4096:
                    self.cache.popitem(last=False)
                return result
            if word not in self.pending:
                try:
                    self.requests.put_nowait((word, False))
                    self.pending.add(word)
                except queue.Full:
                    pass
        return None

    # Early questions go to the back and only while the queue is almost empty. At
    # human speed it always is (a check takes 1.6 ms, a keystroke about 80 ms).
    # When pasting or replaying a text, however, hundreds of intermediate pieces
    # would arrive at once - and push the real questions out of the queue (maximum
    # length 128). Without this bound five corrections the checker must deliver
    # were missing ("muessen" -> "müssen").
    EARLY_MAX_PENDING = 4
    EARLY_SLOTS = 64

    def prefetch(self, word: str) -> None:
        """Have a word checked early without waiting for the answer.

        Unlike `lookup` an early question displaces nothing: it is only asked when
        the queue is almost empty, and its answer goes into a small separate store
        until a real question picks it up. See `core.Engine._precheck`.
        """
        if self.available is False or not word.isalpha() or len(word) > 64:
            return
        with self.lock:
            if word in self.cache or word in self.early or word in self.pending:
                return
            if self.requests.qsize() >= self.EARLY_MAX_PENDING:
                return
            try:
                self.requests.put_nowait((word, True))
                self.pending.add(word)
            except queue.Full:
                pass

    def close(self):
        self.stopped.set()
        try:
            self.requests.put_nowait(None)
        except queue.Full:
            pass
        self._thread.join(timeout=0.2)
