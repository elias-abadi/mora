"""UI-only exchange. Publish immutable, measured snapshots from the target worker.

No spelling decisions or direct access to personal language files live here.
"""
from dataclasses import dataclass
import threading
import time


@dataclass(frozen=True)
class WordMark:
    text: str
    start: int
    end: int
    reason: str
    correction: str | None = None
    # Screen-space rectangles, one per visible line fragment (x, y, width, height).
    rectangles: tuple = ()


class UncertaintyUi:
    def __init__(self):
        self._lock = threading.Lock()
        self._snapshot = (0, 0.0, ())
        self.dictionary_words = ()
        self._recent = []
        # Adapter must schedule language mutations on the engine worker.
        # Returns a Future; completion means data has been saved/published.
        self.action = None

    # The latest corrections, so the user can keep a wrong one with one click.
    # Memory only: nothing of this goes into the log, the status or a file - it is
    # typed text.
    RECENT_MAX = 3
    RECENT_SECONDS = 15 * 60

    def note_correction(self, typed, corrected):
        """From the worker thread: a word was replaced by another."""
        with self._lock:
            recent = [r for r in self._recent if r[0].casefold() != typed.casefold()]
            recent.insert(0, (typed, corrected, time.monotonic()))
            self._recent = recent[:self.RECENT_MAX]

    def recent_corrections(self):
        """Newest first, as (typed, inserted); stale entries drop out."""
        now = time.monotonic()
        with self._lock:
            return [(t, c) for t, c, stamp in self._recent
                    if now - stamp < self.RECENT_SECONDS]

    def forget_correction(self, typed):
        with self._lock:
            self._recent = [r for r in self._recent if r[0] != typed]

    def publish(self, hwnd, words):
        marks = tuple(w for w in words if w.correction is None)
        with self._lock:
            self._snapshot = (hwnd, time.monotonic(), marks)

    def invalidate(self):
        with self._lock:
            self._snapshot = (0, 0.0, ())

    def snapshot(self):
        with self._lock:
            return self._snapshot

    def request(self, operation, word):
        if not callable(self.action):
            raise RuntimeError("The writing engine is not connected")
        return self.action(operation, word)


class UnderlineLayer:
    """Separate click-through windows; never share the suggestion queue.

    Call tick on the overlay thread. Stale geometry expires after 350 ms.
    Scroll/navigation/focus changes must invalidate the snapshot immediately.
    """
    def __init__(self, model, enabled, foreground, factory):
        self.model, self.enabled = model, enabled
        self.foreground, self.factory = foreground, factory
        self.windows = []

    def tick(self):
        hwnd, stamp, words = self.model.snapshot()
        rectangles = []
        if self.enabled() and hwnd and hwnd == self.foreground() and time.monotonic() - stamp < .35:
            for word in words:
                for x, y, w, h in word.rectangles:
                    if 2 < w < 10000 and 0 < h < 1000:
                        rectangles.append(("underline", int(x), int(y + h + 1), int(w - 2), None))
        rectangles = rectangles[:128]
        while len(self.windows) < len(rectangles):
            self.windows.append(self.factory())
        for index, window in enumerate(self.windows):
            if index < len(rectangles):
                window._paint(rectangles[index], 1.0)
            else:
                window.hide()

    def destroy(self):
        for window in self.windows:
            window.destroy()
        self.windows.clear()
