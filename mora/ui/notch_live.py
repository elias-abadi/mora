"""What the island shows right now - and above all, when it stays quiet.

The island shows what just happened - the last correction with undo, the
progress of the AI, a language switch. With one condition: it must not
flicker while someone types fast.

That is why all the timing logic lives here, without Tk, and is testable on
its own (`test_notch_live.py`). The UI only asks `display(now)` and draws
what comes back. The rules:

1. **Nothing appears while typing.** A display only comes once `IDLE` has
   passed since the last keystroke - the moment the eyes leave the word.
2. **A keystroke ends every display** that has to do with typing. Whoever
   keeps writing has seen what they wanted to see.
3. **At least `GAP` lies between two displays.** No open-close-open.
4. **A correction is only shown while it was the last action** (`fresh`):
   only then does Ctrl+Z still undo it, and only then does the user wonder
   what just happened to their word. Whoever typed on does not get it shown
   later.
5. **AI has priority and does not depend on typing**: it runs while the user
   waits; its result stays for `DURATION_AI`.
6. **While the pointer is on the display, it stays** - otherwise it would
   vanish under the finger aiming at "undo".

Everything is thread-safe: corrections and keystrokes come from the hook's
worker thread, `display` is asked by the Tk thread.
"""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from typing import Callable, Optional


@dataclass(frozen=True)
class Display:
    """A finished picture for the island; equal = nothing to redraw."""
    kind: str                    # "correction" | "language" | "ai" | "calc" | "hint"
    text: str                   # Hauptzeile
    beside: str = ""             # quiet extra text
    key_cap: str = ""             # key cap, also the click area
    running: bool = False        # the AI is still working
    ok: bool = True            # False: something did not work
    epoch: int = -1            # for undo by click
    number: int = 0             # every new message gets a new number


class Live:
    IDLE = 0.65                 # Idle seconds before showing activity.
    GAP = 0.9               # s between vanishing and the next one
    DURATION_CORRECTION = 3.2
    DURATION_LANGUAGE = 2.2
    DURATION_AI = 2.6
    DURATION_AI_ERROR = 4.5
    DURATION_HINT = 1.6
    DECAY = 20.0              # s: a message never shown is outdated by then

    def __init__(self, epoch: Optional[Callable[[], int]] = None,
                 clock: Callable[[], float] = time.monotonic):
        self._lock = threading.Lock()
        self._clock = clock
        self._epoch = epoch
        self._number_ = 0
        self._last_key = -1e9
        self._vanished = -1e9
        self._open: dict[str, tuple[float, Display]] = {}
        self._shows: Optional[Display] = None
        self._since = 0.0
        self._until = 0.0
        self._hold = False
        self._ai: Optional[Display] = None

    # -------------------------------------------------- from the worker thread

    def _new(self, **columns_value) -> Display:
        self._number_ += 1
        return Display(number=self._number_, **columns_value)

    def key_cap(self) -> None:
        """Every keystroke, including Backspace and edits."""
        with self._lock:
            self._last_key = self._clock()

    def correction(self, alt: str, new_value: str, epoch: int = -1) -> None:
        with self._lock:
            self._open["correction"] = (self._clock(), self._new(
                kind="correction", text=f"{alt} → {new_value}",
                key_cap="Ctrl+Z" if epoch >= 0 else "", epoch=epoch))

    def language(self, name: str) -> None:
        with self._lock:
            self._open["language"] = (self._clock(), self._new(
                kind="language", text=name, beside="detected"))

    def hint(self, text: str, beside: str = "") -> None:
        """Answer to a deliberate action (pause via shortcut): immediately."""
        with self._lock:
            self._open["hint"] = (self._clock(), self._new(
                kind="hint", text=text, beside=beside))
            if self._shows is not None and self._shows.kind != "hint":
                self._hide(self._clock() - self.GAP)

    def ai_start(self, text: str) -> None:
        with self._lock:
            self._ai = self._new(kind="ai", text=text, running=True)
            self._shows = None
            self._open.pop("ai", None)

    def ai_end(self, text: str, beside: str = "", ok: bool = True) -> None:
        with self._lock:
            self._ai = None
            self._open["ai"] = (self._clock(), self._new(
                kind="ai", text=text, beside=beside, ok=ok))

    def ai_cancel(self) -> None:
        with self._lock:
            self._ai = None
            self._open.pop("ai", None)

    # Selected calculation (calc_hotkey). It takes the same place as the AI: it
    # runs immediately, even while typing, and its result does not depend on the
    # next keystroke.

    def calc_start(self) -> None:
        with self._lock:
            self._ai = self._new(kind="calc", text="Calculating", running=True)
            self._shows = None
            self._open.pop("calc", None)

    def calc_end(self, result: str, calculation: str = "", ok: bool = True,
                     key_cap: str = "") -> None:
        """`result` large, `calculation` quiet in front of it ("12 × 3,5 =  42").

        `key_cap`: a cap after it - "Ctrl+V" if the result could not be inserted and
        is on the clipboard.
        """
        with self._lock:
            if self._ai is not None and self._ai.kind == "calc":
                self._ai = None
            self._open["calc"] = (self._clock(), self._new(
                kind="calc", text=result, beside=calculation, ok=ok, key_cap=key_cap))

    def calc_cancel(self) -> None:
        with self._lock:
            if self._ai is not None and self._ai.kind == "calc":
                self._ai = None
            self._open.pop("calc", None)

    # -------------------------------------------------------- from the Tk thread

    def hold(self, ja: bool) -> None:
        with self._lock:
            self._hold = bool(ja)

    def consumed(self) -> None:
        """The display was used (click): hide immediately."""
        with self._lock:
            self._hide(self._clock())

    def _hide(self, now: float) -> None:
        if self._shows is not None:
            self._vanished = now
        self._shows = None

    def _fresh(self, display: Display) -> bool:
        if display.kind != "correction":
            return True
        if self._epoch is None or display.epoch < 0:
            return True
        try:
            return self._epoch() == display.epoch
        except Exception:
            return False

    def display(self, now: Optional[float] = None) -> Optional[Display]:
        """What is visible now; None means: the resting tab."""
        with self._lock:
            now = self._clock() if now is None else now
            if self._ai is not None:
                return self._ai
            if self._shows is not None:
                typed = self._last_key > self._since
                if self._hold and not typed:
                    return self._shows
                if (typed and self._shows.kind not in ("ai", "calc", "hint")) \
                        or now >= self._until \
                        or not self._fresh(self._shows):
                    self._hide(now)
                else:
                    return self._shows
            # Something new only when idle and with a gap to the last display.
            for kind in list(self._open):
                if now - self._open[kind][0] > self.DECAY:
                    del self._open[kind]
            if now - self._vanished < self.GAP:
                return None
            candidate = (self._open.get("ai") or self._open.get("calc")
                        or self._open.get("hint"))
            if candidate is None:
                if now - self._last_key < self.IDLE:
                    return None
                correction = self._open.get("correction")
                if correction is not None and not self._fresh(correction[1]):
                    del self._open["correction"]
                    correction = None
                # The correction is the newer one if both are waiting: a language switch
                # stays true later too.
                candidate = correction or self._open.get("language")
            if candidate is None:
                return None
            state_value, display = candidate
            del self._open[display.kind]
            duration = {"correction": self.DURATION_CORRECTION, "language": self.DURATION_LANGUAGE,
                     "hint": self.DURATION_HINT,
                     "ai": self.DURATION_AI if display.ok else self.DURATION_AI_ERROR,
                     "calc": self.DURATION_AI if display.ok else self.DURATION_AI_ERROR,
                     }[display.kind]
            self._shows = display
            self._since = now
            self._until = now + duration
            return display
