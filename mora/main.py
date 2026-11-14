"""
mora entry point (Windows only).

Run with python -m mora. Accept completion with Tab; undo with Ctrl+Z.
The tray menu and configurable shortcuts control assistance and optional tools.
The keyboard callback queues events; a worker decodes them. Separate threads
track the caret, check field privacy and render the tools UI and overlay.
"""
from __future__ import annotations

import ctypes
import gc
import json
import logging
import os
import queue
import re
import sys
import threading
import time
import types
from logging.handlers import RotatingFileHandler
from pathlib import Path

if sys.platform != "win32":
    sys.exit("mora requires Windows (keyboard hook, caret API and system tray).")

# The hook callback is Python code and needs the GIL. If the worker thread is
# computing, the callback waits until the next switch point - with the default
# of 5 ms, 4.7 ms were measured inside the callback. Windows removes a
# low-level hook that takes too long; 1 ms leaves enough headroom.
sys.setswitchinterval(0.001)

from mora.win.caret_win import CaretTracker, enable_dpi_awareness, focus_hwnd  # noqa: E402

enable_dpi_awareness()   # before the first window, otherwise the overlay sits off on scaled screens

from mora.engine.core import Engine  # noqa: E402
from mora.win.hook import TypingAssistant  # noqa: E402
from mora.feel import FEEL  # noqa: E402
from mora.ui import overlay as overlay_module  # noqa: E402
from mora.ui.overlay import GhostOverlay  # noqa: E402
from mora import shortcuts  # noqa: E402
from mora.settings import Settings  # noqa: E402
from mora.win.target import TargetRegistry  # noqa: E402
from mora.win.text_win import TextInspector  # noqa: E402
from mora.ui.tray import start_tray  # noqa: E402
from mora.app_paths import data_dir, open_diagnostics_dir, user_data_dir  # noqa: E402
from mora.app_version import APP_VERSION  # noqa: E402
from mora.persistence import atomic_write_text  # noqa: E402

BASE_DIR = data_dir()
# The German typing model (lokal-ki/models); MORA_LOCAL_AI_DE_MODEL overrides it.
# mora-de2 = mora-v2 + German chat text (lokal-ki/train/prep_v5de.py): 38.4 against
# 36.7 % keys saved (eval/exact_sim.py, 2026-10-21); falls back to mora-v2 if missing.
def _de_model() -> str:
    env = os.environ.get("MORA_LOCAL_AI_DE_MODEL")
    if env:
        return env
    from mora.ai.runtime import default_runtime_dir
    root = default_runtime_dir()
    return "mora-de2-q8_0.gguf" if root and (root / "models" / "mora-de2-q8_0.gguf").exists() else "mora-v2-q8_0.gguf"


LOCAL_AI_DE_MODEL = _de_model()
# Seconds without a key after which mora and its AI give their memory back.
IDLE_TRIM_S = 60.0
DATA_DIR = user_data_dir()
LOG_PATH = DATA_DIR / "mora.log"
STATUS_PATH = DATA_DIR / "mora-status.json"
# Shortest interval between two automatic language switches, in seconds. A
# switch rebuilds the models; with mixed text that should not happen every
# second.
LANGUAGE_COOLDOWN = 1.0  # Cached engines; evidence hysteresis handles rapid changes.
# Second language (auto_language): wait this long after start, then wait for a
# typing pause of this length (main.warm_up_).
WARMUP_DELAY = 8.0
WARMUP_IDLE = 2.0
# The status file is diagnostics, not a heartbeat (app_lifecycle only reads the
# PID). It is only written when something changed, and then at most this
# often - every second would be 86,400 replacements a day.
STATUS_INTERVAL = 15.0
_INSTANCE_MUTEX = None


def tune_interpreter() -> None:
    """The hook callback runs in the Python interpreter. While the worker thread
    decodes a keystroke (1 to 12 ms) it holds the GIL; the callback waits that
    long - up to 6 ms were measured for a single callback. A short switch
    interval hands the GIL back to the hook thread sooner and keeps the delay per
    event small.

    It does NOT fix keys dropped by Notepad: a counting hook shows that the hook
    sees all injected events and the target application drops them. It is a
    latency precaution, not a fix for that.
    """
    sys.setswitchinterval(0.0005)


def configure_logging() -> None:
    handler = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s"))
    root = logging.getLogger()
    # DEBUG logs edits with text fragments - for debugging only.
    root.setLevel(logging.DEBUG if os.environ.get("MORA_DEBUG") == "1" else logging.INFO)
    root.addHandler(handler)

    def log_exception(exc_type, exc_value, exc_traceback):
        logging.critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_traceback))

    sys.excepthook = log_exception
    threading.excepthook = lambda args: log_exception(args.exc_type, args.exc_value, args.exc_traceback)


def acquire_single_instance() -> bool:
    global _INSTANCE_MUTEX
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    _INSTANCE_MUTEX = kernel32.CreateMutexW(None, False, "Local\\mora.SingleInstance")
    return bool(_INSTANCE_MUTEX) and kernel32.GetLastError() != 183



# Smallest overlap that counts as backlog. Shorter would be coincidence: two
# characters easily match without being the same text.
MIN_OVERLAP = 4


def _backlog(document, shadow) -> "int | None":
    """How many characters of the shadow has the application not processed yet?

    An application processes keyboard input from a queue. When typing quickly
    the document shows the state of a few keystrokes ago - the same text, just
    behind. That is NOT a mismatch, and it must neither prevent an edit nor
    discard the context: our own blocks land in the same queue, i.e. behind the
    pending keys, and then meet exactly the text the shadow describes.

    The largest overlap is measured: the document ends with a PREFIX of the
    shadow.

      0     - the application is up to date with the shadow
      n > 0 - it is missing the last n characters
      None  - not measurable: it is further behind than the shadow reaches, or
              a different text really stands there.
    """
    doc = (document or "").replace(chr(13), "")
    sch = shadow or ""
    if not doc or not sch:
        return None
    # Case-insensitive: while an edit is in flight, the document already shows "I"
    # and the shadow still "i" (or the other way round). Four matching characters
    # are still evidence of the same text.
    doc, sch = doc.lower(), sch.lower()
    limit = min(len(doc), len(sch))
    for length in range(limit, 0, -1):
        if doc.endswith(sch[:length]):
            if length < MIN_OVERLAP and length < len(sch):
                break
            return len(sch) - length
    return None


def _deviation_kind(document, shadow) -> str:
    """How do document and shadow differ? Only the shape, no text.

    "empty" means: the application exposes no text before the caret although it
    claims to be verified. "casing" and "whitespace" mean: the application
    rewrites (soft wraps, non-breaking spaces, its own autocorrect). "different"
    means: the text really is a different one - there a reset is right.
    """
    doc = (document or "").replace(chr(13), "")
    shadow = shadow or ""
    if not shadow:
        return "no shadow"
    if not doc:
        return "empty"
    if doc.endswith(shadow):
        return "gleich"
    if doc.lower().endswith(shadow.lower()):
        return "casing"
    hollowed = "".join(doc.split())
    if hollowed.endswith("".join(shadow.split())):
        return "whitespace"
    if hollowed.lower().endswith("".join(shadow.split()).lower()):
        return "leerraum+schreibweise"
    return "different"



_oracle_log = logging.getLogger("orakel")
# Document and shadow may differ in casing (Presenter.verify_before).
# A/B: MORA_SPELLING_ONLY=0.
_CASE_ONLY = os.environ.get("MORA_SPELLING_ONLY", "1") != "0"


def _window_class(hwnd) -> str:
    """Class name of a window - for debugging only."""
    if not hwnd:
        return "-"
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(96)
        ctypes.windll.user32.GetClassNameW(int(hwnd), buf, 96)
        return buf.value or "-"
    except Exception:
        return "?"


class Presenter:
    """Connects worker thread, caret thread and overlay: holds the current
    suggestion, the characters typed since the last measurement and the target
    model per window; decides with its uncertainty whether to draw.
    """

    def __init__(self, settings: Settings, ui_queue: "queue.Queue", tracker: CaretTracker,
                 inspector: TextInspector) -> None:
        self.settings = settings
        self.ui = ui_queue
        self.tracker = tracker
        self.inspector = inspector
        from mora.win.context_worker import ContextWorker
        self.input_inspector = ContextWorker(TextInspector)
        self.targets = TargetRegistry()
        self._lock = threading.Lock()
        self._suggestion = None
        self._typed_since = ""
        self._jumped = False
        self._hwnd = 0
        self.engine: Engine | None = None
        self.assistant = None          # touch the engine only through the worker thread
        self.shown = 0
        self.withheld = 0
        self.desyncs = 0
        self.caret_repairs = 0
        self._edits_to_verify = 0
        self._mismatch = None
        self._last_typed = 0.0
        self._calm_timer: threading.Timer | None = None
        self._shown_form = ""           # word on the card right now ("" = no card)
        self._card_extra = ""           # typed since the current suggestion arrived
        self._stale = None              # suggestion whose card no longer fits the typed text
        self._anchor = None             # (line y, typed, x): the card's place for this word
        self._mark = None               # (corrected word, text after it): line to draw
        self._waiting = False           # the hook said: the next suggestion is on its way
        self._hold_until = 0.0          # a stale card may stand until then

    # A card whose successor is still being computed stays standing instead of being
    # withdrawn: with the model on, every key first reported "no card yet" and ~50 ms
    # later the new card - the card popped up anew on every character (user, 26 October).
    # A card that still completes the typed text waits longer than one that no longer
    # does; after that it goes. MORA_CARD_HOLD_MS (0 = hide at once as before).
    HOLD_FIT_S = float(os.environ.get("MORA_CARD_HOLD_MS", "350")) / 1000.0
    HOLD_MISS_S = min(HOLD_FIT_S, 0.12)
    _waiting = False
    _hold_until = 0.0

    def _hold(self, s) -> None:
        """Keep the card on screen as stale until its successor arrives (in place) or
        the hold runs out (then the caret update hides it)."""
        fits = s is not None and not s.replaces and self._still_fits(s.typed + self._card_extra)
        self._stale = s
        self._hold_until = time.monotonic() + (self.HOLD_FIT_S if fits else self.HOLD_MISS_S)
        old = getattr(self, "_hold_timer", None)
        if old is not None:
            old.cancel()
        timer = threading.Timer(self._hold_until - time.monotonic() + 0.01, self.tracker.request)
        timer.daemon = True
        self._hold_timer = timer
        timer.start()

    # Optional calm typing: a suggestion appears only once typing pauses for this long.
    # Off by default (2026-10-18): at 150-250 ms per key the card vanished on nearly
    # every key and faded back in - slow and restless. Now it is there the moment the
    # suggestion is, and a new suggestion replaces it in place. MORA_SUGGEST_DELAY_MS.
    HESITATE = float(os.environ.get("MORA_SUGGEST_DELAY_MS", "0")) / 1000.0
    # Setting "suggest_timing" = "pause" (user, 14 November: the card coming up all the
    # time while writing disturbs): nothing while the keys flow, the card after this
    # long without a key. Longer than the gap between two keys of fluent typing, so it
    # does not come and go between them; a card that stands stays while it still fits.
    PAUSE_S = 0.2

    @property
    def hesitate(self) -> float:
        if self.HESITATE > 0:
            return self.HESITATE
        settings = getattr(self, "settings", None)
        return self.PAUSE_S if settings is not None and settings.get("suggest_timing") == "pause" else 0.0

    FIELD_CONTEXT_CHARS = 0 if os.environ.get("MORA_FIELD_CONTEXT") == "0" else 1500

    def _hide(self) -> None:
        self._shown_form = ""
        self.ui.put(("hide", None))

    def _still_fits(self, typed: str) -> bool:
        """The card on screen still completes what is typed now: keep it standing
        instead of blinking it away and back while someone types through it."""
        form = self._shown_form.lower()
        return bool(form) and len(typed) < len(form) and form.startswith(typed.lower())

    # How long a found caret bridges empty measurements in the same window.
    CARET_GAP_S = 1.0

    FIELD_MAX_HEIGHT = 240     # px: a chat line or a small box, not a whole document

    def _field_place(self):
        """Where the card goes when the application hides its caret (Chromium and
        Electron apps such as the Claude app): above the left end of the focused
        input field, if that field is small enough for the card to be near the text."""
        tracker = getattr(self, "field_tracker", None)
        ctx = tracker.latest() if tracker is not None else None
        b = getattr(ctx, "bounds", None) if ctx is not None and ctx.editable else None
        if b is None or b.height > self.FIELD_MAX_HEIGHT or b.width < 60:
            return None
        from types import SimpleNamespace
        return SimpleNamespace(x=b.left + 14, y=b.top + 4, height=max(18, min(26, b.height - 8)),
                               source="field")

    def _anchored(self, rect, typed: str, x_word: int) -> int:
        """One place per word. The word start is estimated from the caret minus the
        advance of the typed letters; that estimate is off by a pixel or two in a
        different direction on every key, so the card wobbled sideways while typing.
        While the same word grows on the same line, the first place is kept."""
        a = self._anchor
        if (a is not None and a[0] == rect.y and typed.lower().startswith(a[1].lower())
                and abs(a[2] - x_word) <= max(6, rect.height)):
            return a[2]
        # A card without typed letters sits at the caret = exactly the word start.
        self._anchor = (rect.y, typed, x_word)
        return x_word

    def card_parts(self, suggestion) -> tuple[int, int, bool]:
        """(keep, take, fix) of a card: what it shows is exactly what Tab inserts.

        keep - leading letters that already stand there exactly like this, casing
               included (shown quiet). "ter" -> "Termin" keeps none: the T changes,
               so the whole word is bright. The old rule (replaces -> 0, else the
               typed length) did the same for repairs but is spelled out here.
        take - how much of the form one Tab inserts. Tab takes a phrase word by word
               (Engine.accept, MORA_TAB_WORDS); the later words are shown in between
               quiet and bright, because they only come with the next Tab.
        fix  - a typo repair ("recieve" -> "received"), not just a capital letter: a
               small green check in front of the word.
        """
        form, typed = suggestion.form, suggestion.typed or ""
        keep = 0
        while keep < min(len(form), len(typed)) and form[keep] == typed[keep]:
            keep += 1
        fix = bool(typed) and form[:len(typed)].lower() != typed.lower()
        take = len(form)
        cut = form.find(" ", len(typed))
        settings = getattr(self, "settings", None)
        tab_space = bool(settings.get("tab_space")) if settings is not None else True
        if (getattr(Engine, "TAB_WORD_BY_WORD", False) and tab_space
                and cut > 0 and form[cut + 1:].strip()):
            take = cut
        return keep, take, fix

    def _calm(self) -> bool:
        return time.monotonic() - self._last_typed < self.hesitate

    def _after_pause(self) -> None:
        if self._calm_timer is not None:
            self._calm_timer.cancel()
        timer = threading.Timer(self.hesitate + 0.02, self.tracker.request)
        timer.daemon = True
        self._calm_timer = timer
        timer.start()

    # ---- from the worker thread
    def on_worker_event(self, kind: str, payload) -> None:
        with self._lock:
            if kind == "typed":
                self._typed_since += payload
                if self.hesitate > 0:
                    self._last_typed = time.monotonic()
                s = self._suggestion
                self._card_extra += payload
                if self._shown_form and not (s is not None and not s.replaces
                                             and self._still_fits(s.typed + self._card_extra)):
                    # The card no longer completes what is typed. Hiding it here blinked:
                    # the next suggestion is a few ms away, but the card is only drawn
                    # again after the caret measurement (settle + lookup, 30-60 ms), so
                    # every non-fitting key showed 2-4 empty frames. Mark it stale; the
                    # caret update replaces it in place, or hides it if nothing new came.
                    # The caret measurement can be quicker than the suggestion for this key:
                    # it stands for a moment rather than vanishing just before it.
                    if self.HOLD_FIT_S > 0:
                        self._hold(s)
                    else:
                        self._stale = s
            elif kind == "wait":
                self._waiting = True
            elif kind == "jump":
                self._jumped = True
                self._edits_to_verify += 1
            elif kind == "suggest":
                waiting, self._waiting = self._waiting, False
                if payload is not None and payload is self._suggestion:
                    return             # the same suggestion again: leave it standing
                if payload is None and waiting and self._shown_form and self.HOLD_FIT_S > 0:
                    self._hold(self._suggestion)
                    return             # the successor is on its way: no blink
                if payload is None:
                    self._hide()
                # a different suggestion is painted over the card in place (on_caret_update):
                # hiding first made it blink and fade in again on every word
                self._suggestion = payload
                self._card_extra = ""
                self._stale = None
            elif kind == "reset":
                self._suggestion = None
                self._jumped = True
                self._hide()
            elif kind == "accepted":
                self.ui.put(("accept", None))
            # A suggestion that arrives after the caret was already measured for every
            # key so far (the model's answer, ~50 ms behind the key): the caret has not
            # moved, so the measurement need not wait for the application to draw.
            quick = kind == "suggest" and not self._typed_since and not self._jumped
        if kind in ("typed", "jump", "suggest"):
            fast = getattr(self.tracker, "request_quick", None) if quick else None
            (fast or self.tracker.request)()
        # the pause is counted from the last key, not from the suggestion: a key that
        # keeps the same suggestion would otherwise leave no timer to show it
        if kind in ("typed", "suggest") and self._suggestion is not None and self.hesitate > 0:
            self._after_pause()

    # ---- from the caret thread
    def on_caret_update(self, state) -> None:
        with self._lock:
            typed = self._typed_since
            jumped = self._jumped
            self._typed_since = ""
            self._jumped = False
            suggestion = self._suggestion
            verify = self._edits_to_verify
            self._edits_to_verify = 0
        hwnd = self._hwnd or focus_hwnd()
        model = self.targets.for_window(hwnd)
        field = False
        held = False
        last = getattr(self, "_last_caret", None)
        if state.rect is not None:
            self._last_caret = (hwnd, state.rect, time.monotonic())
        elif (last is not None and last[0] == hwnd and not jumped
              and time.monotonic() - last[2] < self.CARET_GAP_S):
            # The caret was there a moment ago and nothing moved it: one measurement came
            # back empty (Chrome's accessibility answers only every other time). The card
            # used to jump to the input field's top left for that frame and back.
            held = True
        if state.rect is None and not held:
            rect = self._field_place()
            if rect is None:
                if self._mark is not None:
                    self._draw_mark(None, model)
                self._hide()
                return
            field = True
        else:
            rect = state.rect if not held else last[1]
        if not field and not held:
            if jumped:
                model.forget_position()
            model.caret(rect.x, rect.y, rect.height, rect.source, typed)
            model.background(state.background)
            if verify and self.engine is not None:
                self._verify_shadow()
        if self._mark is not None:
            # without a caret (field place) only a measured line, never an estimate
            self._draw_mark(None if field or held else rect, model)
        if (suggestion is not None and suggestion is self._stale and self._shown_form
                and self.settings.get("overlay") and time.monotonic() < self._hold_until):
            return      # held: its successor replaces it in place, or the hold runs out
        if suggestion is None or not self.settings.get("overlay") or suggestion is self._stale:
            self._hide()
            return
        steady = bool(self._shown_form) and suggestion.form.lower() == self._shown_form.lower()
        if held and steady:
            return      # the card stands where it belongs: leave it there
        if self.hesitate > 0 and self._calm() and not steady:
            self._hide()   # still typing: the timer asks again after the pause
            return
        est = model.estimate()
        # Inline (grey text after the cursor) needs the field's font: where the estimate
        # is not sure, or the suggestion changes typed letters (a repair has no suffix
        # to show), the card stands in - before, the suggestion was withheld there.
        inline = (self.settings.get("overlay_style") == "inline" and suggestion.typed != ""
                  and est.show and not field and not self.card_parts(suggestion)[2])
        if not inline:
            # Card above the word: needs only the caret, no font estimate. x = left edge of
            # the typed word, from the target model (advance widths); if unknown, the card
            # sits at the caret.
            typed = suggestion.typed
            x_word = rect.x
            if typed and est.observations > 0 and not field:
                fm = None
                try:
                    from mora.win.target import font_metrics
                    fm = font_metrics(est.family)
                except Exception:
                    fm = None
                if fm is not None:
                    x_word = int(round(rect.x - est.font_px * fm.advance(typed)))
            x_word = x_word if field else self._anchored(rect, typed, x_word)
            self.shown += 1
            self._shown_form = suggestion.form
            keep, take, fix = self.card_parts(suggestion)
            overlay_module.requested_style = self.settings.get("card_style") or "paper"
            self.ui.put(("offer", ("bubble", (suggestion.form, keep,
                                    x_word, rect.y, rect.height, est.background_dark,
                                    suggestion.typed == "" and not suggestion.replaces,
                                    fix, take, tuple(getattr(suggestion, "alternatives", None) or ())[:3]),
                                   suggestion)))
            return
        self.shown += 1
        self._shown_form = ""           # no card stands: nothing to hold in place
        self.ui.put(("offer", ("show", (suggestion.suffix, rect.x, rect.y, rect.height, int(round(est.font_px)),
                              est.family, est.background_dark, 0), suggestion)))

    # ---- from the hook's worker thread: a word was just corrected
    def mark_correction(self, word: str, after: str) -> None:
        if self.settings.get("correction_mark") is False:
            return
        with self._lock:
            self._mark = (word, after, time.monotonic())
        self.tracker.request()

    # How long the line waits for the corrected word to arrive in the application.
    MARK_WAIT_S = 0.6

    def _draw_mark(self, rect, model) -> None:
        """The fine line under the corrected word.

        Measured where the application exposes its text (Rich Edit / Edit via
        character positions, otherwise UI Automation): the line then covers exactly
        the word, on the line the word stands on. Estimated from the caret back used
        to be the only way - with the font guess the line was a few letters too
        short or too long, and after a space at a soft wrap the caret is already on
        the NEXT line: the line jumped there, to its left edge.

        Only without readable text the estimate remains (advance widths of the
        estimated font); without a font estimate nothing is drawn."""
        with self._lock:
            mark, self._mark = self._mark, None
        if mark is None:
            return
        word, after, since = mark
        measure = getattr(self.tracker, "word_rects", None)
        needle = word + after
        rects = measure(needle, len(word)) if measure is not None and len(needle) <= 60 else None
        if rects == []:
            # The text is readable but the word is not there (yet): the edit is still on
            # its way into the application. Ask again shortly instead of guessing.
            if time.monotonic() - since < self.MARK_WAIT_S:
                with self._lock:
                    if self._mark is None:
                        self._mark = mark
                timer = threading.Timer(0.04, self.tracker.request)
                timer.daemon = True
                timer.start()
            return
        if rects:
            x, y, width, height = rects[-1]
            height = height or (rect.height if rect is not None else 0)
            if width < 4 or height <= 0:
                return
            if rect is not None and height > 2.2 * rect.height:
                height = rect.height    # a whole paragraph box is no line height
            self.ui.put(("mark", (x, y + height - max(2, height // 8), width, height)))
            return
        if rect is None:
            return
        est = model.estimate()
        if est.observations <= 0:
            return
        try:
            from mora.win.target import font_metrics
            fm = font_metrics(est.family)
        except Exception:
            fm = None
        if fm is None:
            return
        x_end = rect.x - est.font_px * fm.advance(after)
        width = est.font_px * fm.advance(word)
        if width < 4 or x_end - width < -50:
            return
        y = rect.y + rect.height - max(2, rect.height // 8)
        self.ui.put(("mark", (int(round(x_end - width)), int(y), int(round(width)), rect.height)))

    # ---- from the caret thread, as soon as another window has the focus
    def on_focus_change(self, hwnd: int) -> None:
        with self._lock:
            self._hwnd = hwnd
            self._suggestion = None
            self._typed_since = ""
            self._jumped = True
        self._hide()
        self.ui.put(("hide_mark", None))
        if self.assistant is not None:
            self.assistant.request_reset(None, None)

    def verify_before(self, expected: str):
        """Does the text before the caret really end with `expected`? True/False, or
        None if the application exposes no text (then the caller decides).
        """
        try:
            ctx = self.input_inspector.get_context(max_chars=max(80, len(expected) + 20))
        except Exception:
            return None
        if ctx is None or not ctx.is_verified or ctx.source == "uia_value":
            return None
        if ctx.selection:
            return False
        before = (ctx.text_before or "").replace("\r", "")
        if expected == "":
            return before == ""
        if before.endswith(expected):
            return True
        # Soft wraps and non-breaking spaces count as spaces.
        norm = before.replace("\u00a0", " ").replace("\n", " ")
        if norm.endswith(expected.replace("\u00a0", " ")):
            return True
        # Only upper/lower case differs: the application corrected itself (Windows 11
        # Notepad: "brot" -> "Brot"). The number of characters to delete is still
        # right, and the edit rewrites the position anyway. Rejecting it lost the
        # context ("ich kaufe Brot milch und butter" without commas).
        if _CASE_ONLY and norm.lower().endswith(expected.replace("\u00a0", " ").lower()):
            _oracle_log.info("document differs only in casing (%d characters)",
                             len(expected))
            return True
        # Contradiction. Which window answered, and with what? Without this one cannot
        # tell from outside whether the application returns the wrong text or the
        # shadow has expired.
        _oracle_log.info(
            "Document mismatch: source %s, class %s, caret %s, "
            "document %d characters, expected %d",
            ctx.source, _window_class(getattr(ctx, "hwnd", None)),
            getattr(ctx, "caret_pos", None), len(before), len(expected))
        _oracle_log.debug("  Document suffix %r, expected %r",
                          before[-60:], expected)
        return False

    def document_is_behind(self, shadow: str):
        """Does the document show an EARLIER state of the same text?

        True  - the end of the document is a real prefix of the shadow, so the
                application has not processed all keys yet.
        False - the text does not overlap at all; something else stands there.
        None  - no information (no text, or no measurable overlap because the
                backlog is longer than the shadow).

        Only asked after `verify_before` has already said "no".
        """
        if not shadow:
            return None
        try:
            ctx = self.input_inspector.get_context(max_chars=max(120, len(shadow) + 40))
        except Exception:
            return None
        if ctx is None or not ctx.is_verified or ctx.source == "uia_value":
            return None
        if ctx.selection:
            return False
        before = (ctx.text_before or "").replace(chr(13), "")
        if not before:
            return None
        backlog = _backlog(before, shadow)
        if backlog is None:
            _oracle_log.info("document does not overlap the shadow "
                             "(document %d, shadow %d)", len(before), len(shadow))
            _oracle_log.debug("  Document suffix %r, shadow %r", before[-60:], shadow)
            return None
        if backlog:
            _oracle_log.info("Document lags by %d characters (shadow %d)",
                             backlog, len(shadow))
        return backlog > 0

    def caret_at_line_end(self):
        """Is there more text after the caret on this line? True/False/None.

        An inserted character (comma, apostrophe) is placed by moving the caret, and
        the way back uses the END key - which is only idempotent if the caret really
        is at the end of the line.

        If the application lags behind, exactly what it has not processed from us
        yet stands behind ITS caret. Those are our own characters; behind them the
        end of the line is still reached. Without this distinction no comma and no
        apostrophe ever arrived in a real text window: "don" + apostrophe was
        computed and discarded again while preparing.
        """
        shadow = self.engine.text if self.engine is not None else ""
        try:
            ctx = self.input_inspector.get_context(
                max_chars=max(80, len(shadow) + 40))
        except Exception:
            return None
        if ctx is None or not ctx.is_verified or ctx.source == "uia_value":
            return None
        after = ctx.text_after
        if after is None:
            return None
        if after == "" or after[:1] in (chr(13), chr(10)):
            return True
        backlog = _backlog((ctx.text_before or ""), shadow)
        if backlog:
            open_ = shadow[len(shadow) - backlog:]
            rest = after.replace(chr(13), "")
            if rest.startswith(open_):
                behind = rest[len(open_):]
                return behind == "" or behind[:1] == chr(10)
        return False

    def _caret_shortfall(self, before, after):
        """Is only the caret too far left while the text is right?

        Then the text before the caret is exactly the shadow without its last k
        characters - which is what an insertion leaves behind when its way back lost
        an event. Characters are compared, not words: k must match exactly. Where the
        target application rewrites whitespace nothing is found, and the context is
        reset as before.

        The other side must match as well: exactly the k missing characters stand to
        the right of the caret. The text on the left alone repeats easily in real
        text ("das das", spaces, punctuation) - right arrows then ran into foreign
        text ("the caret sometimes jumps"). If the application does not say what is
        on the right, no repair happens.
        """
        assistant = self.assistant
        if assistant is None or not getattr(assistant, "last_was_insertion", False):
            return None
        if after is None:
            return None
        right = after.replace("\r", "")
        shadow = self.engine.text
        probe = (before or "")[-24:]
        if len(probe) < 6 or not shadow:
            return None
        from mora.win.hook import CARET_REPAIR_MAX
        for k in range(1, CARET_REPAIR_MAX + 1):
            if len(shadow) - k < len(probe):
                return None
            if (shadow[:len(shadow) - k].endswith(probe)
                    and right.startswith(shadow[len(shadow) - k:])):
                return k
        return None

    def start_info(self):
        """What is before the caret? (sentence start certain, clean start) - or None if
        the application exposes no text. Then: uncertain.
        """
        try:
            ctx = self.input_inspector.get_context(max_chars=4096)
        except Exception:
            return None
        if ctx is None or not ctx.is_verified or ctx.source == "uia_value" or ctx.selection:
            return None
        before = (ctx.text_before or "").replace("\r", "")
        stripped = before.rstrip(" \t")
        clean = before == "" or before[-1] in " \t\n"
        if stripped == "":
            certain = self._caret_really_at_start(ctx)
        elif self.engine is not None:
            # No sentence starts after "usw.", "z.B." or an initial.
            certain = self.engine.is_sentence_end(stripped)
        else:
            certain = stripped[-1] in ".!?\n"
        fragment = re.split(r"[.!?\n]", before)[-1]
        # Everything before the current sentence goes to the model as context (RAM
        # only): clicking into a half-written mail, it knows what the mail is about.
        earlier = before[:len(before) - len(fragment)][-self.FIELD_CONTEXT_CHARS:] if self.FIELD_CONTEXT_CHARS else ""
        return certain, clean, fragment, earlier

    @staticmethod
    def _caret_really_at_start(ctx) -> bool:
        """Nothing before the caret - is that really true?

        An empty text left of the caret means "sentence start", and the next initial
        letter is capitalised. But Chromium and Electron fields sometimes return an
        empty string for a text range although half a sentence stands to the left.
        Then a word was capitalised mid-sentence ("Schau dir an Wie der aktuelle
        Stand ist"). So the application must prove the empty start; when in doubt:
        uncertain.
        """
        if ctx.source == "win32_edit":
            # There the caret position is known: if the text read reaches up to it, there
            # really is nothing but whitespace to the left.
            return ctx.caret_pos <= len(ctx.text_before or "")
        # UIA: the line around the caret must not contain more than what is behind it.
        # If it does, there is something on the left after all - the range just did
        # not return it.
        line = (ctx.sentence or "").strip()
        after = (ctx.text_after or "").strip()
        return len(line) <= len(after)

    def _verify_shadow(self) -> None:
        """After an edit: does the text before the caret match the shadow?"""
        if self.engine is None:
            return
        shadow_snapshot = self.engine.text
        epoch = self.assistant._input_epoch if self.assistant is not None else 0
        try:
            ctx = self.inspector.get_context(max_chars=80)
        except Exception:
            return
        if not ctx.is_verified or self.engine is None:
            return
        if ctx.source == "uia_value":
            return      # whole field content, not caret-relative: not comparable

        def last_words(text: str, n: int = 2) -> list[str]:
            return [w for w in re.split(r"[^\wäöüÄÖÜß]+", text) if w][-n:]

        def matches(text_before) -> bool:
            # Compare the last words, not whitespace and breaks: applications insert soft
            # wraps, non-breaking spaces, paragraph marks.
            shadow = shadow_snapshot
            before = (text_before or "")
            a, b = last_words(shadow), last_words(before)
            if not a:
                return True
            if b[-len(a):] == a:
                return True
            # If the application is only lagging behind, that is no mismatch - it is the
            # same text, just a few keystrokes behind. Without this question the context
            # was thrown away every second while typing quickly, and without context no
            # rule reaches further back than one word: no comma, no sentence start, no
            # capital after the period.
            return _backlog(before, shadow) is not None

        if self.assistant is not None and self.assistant._input_epoch != epoch:
            return
        if matches(ctx.text_before):
            self._mismatch = None
            return
        # The SendInput block may still sit in the target application's queue (or the
        # application is busy): read up to three times before a mismatch counts.
        if self._mismatch != (epoch, shadow_snapshot):
            self._mismatch = (epoch, shadow_snapshot)
            with self._lock:
                self._edits_to_verify += 1
            self.tracker.request()
            return
        # Is only the caret wrong while the text is right? That is the way back of an
        # insertion that lost an event. Then repair instead of giving up - the context
        # stays valid, because nothing is wrong with the text.
        steps = self._caret_shortfall(ctx.text_before, ctx.text_after)
        if steps is not None and self.assistant is not None:
            self.caret_repairs += 1
            self._mismatch = None
            self.assistant.last_was_insertion = False
            from mora.win.hook import foreground_target
            self.assistant.request_caret_repair(steps, foreground_target())
            return
        # The target application processed the text differently (its own autocorrect,
        # wrapping, IME): do not fight it, start a new context.
        self.desyncs += 1
        # Every mismatch throws the context away, and without context there is no
        # correction: a few of them in a sentence and it stays untouched. So that the
        # next report can be investigated without debug mode, the KIND of mismatch is
        # logged - shape and lengths, no text.
        logging.info("Shadow/document mismatch (%s, source %s, document %d, shadow %d);"
                     " context reset", _deviation_kind(ctx.text_before, shadow_snapshot),
                     ctx.source, len(ctx.text_before or ""), len(shadow_snapshot))
        logging.debug("Document %r, shadow %r", (ctx.text_before or "")[-30:], self.engine.text[-30:])
        if self.assistant is not None:
            # After a mismatch the oracle is suspect too: no certain sentence start
            # (otherwise a word mid-sentence would be capitalised); whether the start is
            # clean it may still say.
            self.assistant.request_reset(False, None)


# Quitting must not take longer. A process once hung after "quitting" and held
# on to the single instance: every new start contacted it and exited - after
# that no typing assistance ran.
QUIT_TIMEOUT_S = 8.0


def _quit_watch(state) -> None:
    """After the deadline: log the stacks of all threads and exit hard."""
    import faulthandler
    try:
        file = open(DATA_DIR / "quit-hang.log", "a", encoding="utf-8")
        file.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} PID {os.getpid()} ---\n")
        file.flush()
        state["beenden_log"] = file          # faulthandler needs the open file
        faulthandler.dump_traceback_later(QUIT_TIMEOUT_S, exit=True, file=file)
    except Exception:
        logging.exception("quit watchdog could not be set")


def _hang_watch(stop: threading.Event, deadline_ms: int = 3000) -> None:
    """If a mora window does not respond, log the stacks of all threads.

    A hang ("pythonw.exe has stopped interacting with Windows") once left no
    trace of which thread it was. This asks the way Windows itself does: WM_NULL
    with a timeout to every own window. One entry per hang; the process keeps
    running.
    """
    import faulthandler
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                           wintypes.LPARAM, wintypes.UINT, wintypes.UINT,
                                           ctypes.POINTER(ctypes.c_size_t)]
    own = os.getpid()
    reported: set = set()
    enumerate_ = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    while not stop.wait(3.0):
        window = []

        def gather(hwnd, _):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == own:
                window.append(hwnd)
            return True
        user32.EnumWindows(enumerate_(gather), 0)
        stuck = set()
        for hwnd in window:
            result = ctypes.c_size_t()
            if not user32.SendMessageTimeoutW(hwnd, 0, 0, 0, 0x0002, deadline_ms,
                                              ctypes.byref(result)):
                if ctypes.windll.kernel32.GetLastError() == 1460:     # timeout
                    stuck.add(user32.GetWindowThreadProcessId(hwnd, None))
        for thread in stuck - reported:
            logging.error("UI not responding (thread %s) - stacks in "
                          "ui-hang.log", thread)
            try:
                with open(DATA_DIR / "ui-hang.log", "a", encoding="utf-8") as file:
                    file.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} PID {own}, "
                                f"Window thread {thread} is not responding ---\n")
                    file.flush()
                    faulthandler.dump_traceback(file, all_threads=True)
            except Exception:
                logging.exception("hang stacks could not be written")
        reported = stuck


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tune_interpreter()
    configure_logging()
    logging.info("mora %s startet (PID %s)", APP_VERSION, os.getpid())
    try:
        # A hard crash (a fatal Python error, an access violation in a native call) ends
        # the process without a word in mora.log - 24 October the revision card's window
        # procedure did that. faulthandler leaves the stack of every thread here.
        import faulthandler
        path = DATA_DIR / "crash.log"
        # on Windows it also notes some exceptions that COM handles itself: kept small
        big = path.exists() and path.stat().st_size > 256_000
        crash = open(path, "w" if big else "a", encoding="utf-8")
        crash.write(f"--- mora {APP_VERSION}, PID {os.getpid()}, {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        crash.flush()
        faulthandler.enable(file=crash, all_threads=True)
        _keep_alive_crash_log = crash        # noqa: F841 - the file must stay open
    except OSError:
        pass
    if not acquire_single_instance():
        from mora.win.app_lifecycle import request
        if "--background" not in sys.argv and not request("open"):
            ctypes.windll.user32.MessageBoxW(None,
                "An older version is still running. Quit it from the system tray, then open mora again.",
                "mora", 0x40)
        return
    from mora.win.app_lifecycle import AppRequests
    app_requests = AppRequests()
    settings = Settings(DATA_DIR / "settings.json")
    language = str(settings.get("language"))

    t0 = time.perf_counter()
    from mora.win.spelling_win import SpellingWorker
    spelling = SpellingWorker(language)
    engine = Engine(BASE_DIR, language=language, get_setting=settings.get, spelling=spelling,
                    personal_path=DATA_DIR / f"personal_{language}.json")
    engine_cache = {language: engine}
    # Whoever builds an engine holds this lock: warming up the second language and
    # a language switch must not both build the same engine.
    engine_build = threading.Lock()

    def core_for(code: str) -> "Engine":
        with engine_build:
            done = engine_cache.get(code)
            if done is None:
                done = Engine(BASE_DIR, language=code, get_setting=settings.get,
                                spelling=SpellingWorker(code),
                                personal_path=DATA_DIR / f"personal_{code}.json")
                done.ai_attach(state.get("local_ai_de" if code == "de" else "local_ai"))
                engine_cache[code] = done
                gc.freeze()
            return done
    # The loaded models are immutable: they never need to be collected again.
    # Without this every second-generation collection stalls the hook callback
    # (measured outliers of several milliseconds).
    gc.freeze()
    gc.set_threshold(20_000, 100, 100)
    logging.info("Engine loaded in %.2f s (%d words)", time.perf_counter() - t0, len(engine.lexicon))

    ui_queue: "queue.Queue" = queue.Queue()
    tracker = CaretTracker()
    inspector = TextInspector()
    presenter = Presenter(settings, ui_queue, tracker, inspector)
    presenter.engine = engine

    state = {"assistant": None, "quit": False, "language_switched_at": 0.0,
             "diagnostics_thread": None}

    from mora.ui.notch_live import Live
    # The live island (notch_live.py): every keystroke keeps it quiet; the hook
    # reports corrections with their epoch.
    live = Live()

    def on_worker_event(kind: str, payload) -> None:
        if kind in ("typed", "jump", "reset"):
            live.key_cap()
        if kind == "hotkey":
            if payload == "toggle":
                if assistant.quiet_mode and settings.get("enabled") and state.get("vollbild"):
                    # Quiet only because of full screen: the shortcut brings mora back for this
                    # full-screen application instead of pausing it.
                    state["vollbild_trotzdem"] = True
                    check_quiet()
                    live.hint("Writing help on")
                    return
                on_value = not bool(settings.get("enabled"))
                if on_value:
                    # Whoever switches on via shortcut wants mora now - even in full screen.
                    state["vollbild_trotzdem"] = bool(state.get("vollbild"))
                set_setting("enabled", on_value)
                live.hint("Writing help on" if on_value else "Writing help paused")
            elif payload == "quit":
                shutdown()
            elif payload == "tools" and state.get("control_center") is not None:
                state["control_center"].toggle()
            elif payload == "ai" and state.get("control_center") is not None:
                state["control_center"].improve_selection()
            elif payload == "translate" and state.get("control_center") is not None:
                state["control_center"].translate_selection()
            elif payload == "calc" and state.get("control_center") is not None:
                state["control_center"].calculate_selection()
            elif (isinstance(payload, tuple) and payload[0] == "snippet"
                  and state.get("control_center") is not None):
                state["control_center"].insert_snippet(*payload[1:])
            return
        presenter.on_worker_event(kind, payload)

    assistant = TypingAssistant(engine, settings.get, listener=on_worker_event)
    # The local model (mora/ai): starts in the background, mora types without it
    # until it is ready - and if the runtime is missing, for good.
    if settings.get("local_ai") is not False:
        try:
            from mora.ai.runtime import LocalAI
            from mora.engine.channel import Channel
            local_ai = LocalAI(BASE_DIR / "dict_en.tsv", Channel())
            local_ai.on_result = lambda item: assistant.queue.put(("ai", item))
            # The user's own recurring phrases, encrypted on this PC (only used and
            # learned while the setting learn_phrases is on).
            from mora.engine.phrase_memory import PhraseMemory
            local_ai.phrases = PhraseMemory(DATA_DIR / "phrases.bin")
            local_ai.lang = "en"
            local_ai.start()
            state["local_ai"] = local_ai
            # German: its own model (mora-v2, trained on German and English text) and
            # the German lexicon - for autofill; corrections stay with mora's rules.
            local_ai_de = LocalAI(BASE_DIR / "dict_de.tsv", Channel(), model=LOCAL_AI_DE_MODEL,
                                  threads=int(os.environ.get("MORA_LOCAL_AI_DE_THREADS")
                                              or min(3, max(1, (os.cpu_count() or 2) // 2))))
            local_ai_de.on_result = local_ai.on_result
            local_ai_de.phrases = PhraseMemory(DATA_DIR / "phrases_de.bin")
            local_ai_de.lang = "de"
            local_ai_de.start()
            state["local_ai_de"] = local_ai_de
            for cached in engine_cache.values():
                cached.ai_attach(local_ai_de if cached.language == "de" else local_ai)
        except Exception:
            logging.exception("local AI not available")
    from mora.win.privacy import PrivacyGuard
    assistant.privacy = PrivacyGuard()
    live._epoch = assistant.undo_epoch
    # The island no longer shows single word corrections: it is for AI,
    # translation, language and pause. Ctrl+Z still undoes a correction.
    # Switch back on: MORA_NOTCH_CORRECTION=1.
    if os.environ.get("MORA_NOTCH_CORRECTION") == "1":
        assistant.on_live_correction = live.correction
    # Instead: a fine green line under the corrected word that fades in 1.5 s
    # (decided 2026-10-19). Setting correction_mark = false switches it off.
    assistant.on_correction_mark = presenter.mark_correction
    assistant.require_display_ack = True
    state["assistant"] = assistant
    presenter.assistant = assistant
    inspector.input_allowed = assistant.input_allowed
    presenter.input_inspector.input_allowed = assistant.input_allowed
    assistant.start_info = presenter.start_info
    assistant.verify_before = presenter.verify_before
    assistant.verify_lag = presenter.document_is_behind
    assistant.line_end = presenter.caret_at_line_end
    tracker.on_update = presenter.on_caret_update
    tracker.on_focus_change = presenter.on_focus_change
    assistant.start()
    diagnostics_stop = threading.Event()

    from mora.win.quiet_mode import WakeHotkey, fullscreen_active

    def own_window(hwnd) -> bool:
        pid = ctypes.c_ulong()
        ctypes.windll.user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        return pid.value == os.getpid()

    def check_quiet() -> None:
        """Quiet mode (quiet_mode.py): paused or full screen in front -> no hook, no island."""
        full = (settings.get("quiet_fullscreen") is not False
                and fullscreen_active(own_window))
        if not full:
            state["vollbild_trotzdem"] = False
        if full != state.get("vollbild"):
            state["vollbild"] = full
            logging.info("Full screen in front: %s", "yes" if full else "no")
        target = (not settings.get("enabled")
                or (full and not state.get("vollbild_trotzdem")))
        centre = state.get("control_center")
        if centre is not None:
            centre.quiet_mode = target
        if target != assistant.quiet_mode:
            logging.info("Ruhemodus %s", "an" if target else "aus")
            assistant.set_quiet(target)
            if target:
                ui_queue.put(("hide", None))

    def wake_pressed() -> None:
        """Pause shortcut in quiet mode - the hook is gone, Windows reports it."""
        on_worker_event("hotkey", "toggle")

    wake = WakeHotkey(lambda: shortcuts.resolve("toggle_hotkey", settings.get("toggle_hotkey")),
                       wake_pressed)
    wake.start()
    state["weck_kuerzel"] = wake

    status_last = {"content": None, "time": 0.0}

    def write_status(running: bool = True) -> None:
        if running and time.monotonic() - status_last["time"] < STATUS_INTERVAL:
            return
        from mora.win.app_lifecycle import desktop_name
        caret_state = tracker.latest()
        payload = {
            "running": running,
            "pid": os.getpid(),
            "version": APP_VERSION,
            "desktop": desktop_name(),
            "language": settings.get("language"),
            "engine_language": engine.language,
            "enabled": bool(settings.get("enabled")),
            "foreground_app": caret_state.app_name,
            "cursor": tracker.diagnosis(),
            "overlay_shown": presenter.shown,
            "overlay_withheld": presenter.withheld,
            "shadow_desyncs": presenter.desyncs,
            "caret_repairs": presenter.caret_repairs,
            **assistant.diagnostic_snapshot(),
            # How typing feels, durations and counts only (mora/feel.py).
            "feel": FEEL.snapshot(),
        }
        content = json.dumps(payload, indent=2)
        if content == status_last["content"]:
            return
        payload["updated_at"] = time.time()
        try:
            atomic_write_text(STATUS_PATH, json.dumps(payload, indent=2))
            status_last.update(content=content, time=time.monotonic())
        except OSError:
            logging.exception("runtime status could not be written")

    def check_language() -> None:
        """If the engine reports another language, switch.

        Not on the key path: the switch rebuilds word list, language model and spell
        checker (about a second). Here, in the diagnostics tick, nobody notices.

        The switch changes the setting too - whoever writes German and drops in an
        English paragraph finds English selected afterwards and sees it in the tools
        window.
        """
        if time.time() - state["language_switched_at"] < LANGUAGE_COOLDOWN:
            return
        try:
            target = engine.suggested_language()
        except Exception:
            logging.exception("Language detection failed")
            return
        if not target or target == str(settings.get("language")):
            return
        state["language_switched_at"] = time.time()
        logging.info("Language switched automatically: %s -> %s",
                     settings.get("language"), target)
        settings.set("language", target)
        change_language(target)
        live.language("German" if target == "de" else "English")
        tray_icon = state.get("tray_icon")
        if tray_icon is not None:
            tray_icon.update_menu()

    def diagnostics_loop() -> None:
        n = 0
        while not diagnostics_stop.wait(1.0):
            try:
                check_quiet()
            except Exception:
                logging.exception("Ruhemodus")
            write_status()
            check_language()
            n += 1
            if n % 60 == 0:
                with assistant._lock:
                    engine.flush()

    def set_setting(key: str, value) -> bool:
        saved = settings.set(key, value)
        with assistant._lock:
            engine.refresh_settings()
        if key == "enabled" and not value:
            assistant.request_reset(False)
            ui_queue.put(("hide", None))
        if key in ("enabled", "quiet_fullscreen"):
            check_quiet()
        if key == "toggle_hotkey" and state.get("weck_kuerzel") is not None:
            state["weck_kuerzel"].new_value()
        tray_icon = state.get("tray_icon")
        if tray_icon is not None:
            if key == "enabled":
                from mora.ui.brand import icon_image
                tray_icon.icon = icon_image(bool(value))
            tray_icon.update_menu()
        return saved

    def change_language(code: str) -> None:
        nonlocal engine
        new_engine = core_for(code)
        if new_engine is engine:
            return
        # Replaying the text (inherit_context) costs 130-560 ms depending on its
        # length. Under the worker thread's lock, mora held back every key for that
        # long ("it stopped typing when it detected the language"). Now the new engine
        # works on a copy; under the lock it is only swapped, and only if nothing was
        # typed in the meantime.
        new_engine.refresh_settings()
        for _attempt in range(3):
            with assistant._lock:
                old = engine.decoder
                transcript = types.SimpleNamespace(decoder=types.SimpleNamespace(
                    text=old.text, start_certain=old.start_certain,
                    unsafe_first=old.unsafe_first, context_prefix=old.context_prefix,
                    o_comma=old.o_comma))
            new_engine.inherit_context(transcript)
            assistant._lock.acquire()
            if engine.text == transcript.decoder.text:
                break           # the lock stays held for the swap
            assistant._lock.release()
        else:
            # The user keeps typing without a pause: switch without context instead of
            # holding them up.
            new_engine.reset(start_certain=False, clean_start=False)
            assistant._lock.acquire()
        try:
            old_engine = engine
            assistant.hide_offer()
            assistant.engine = new_engine
            presenter.engine = new_engine
            engine = new_engine
        finally:
            assistant._lock.release()
        # Persist the old engine only after swapping it out, when no other code can modify it.
        old_engine.flush()
        centre = state.get("control_center")
        if centre is not None:
            # Every language keeps its own dictionary.
            try:
                centre.uncertainty.dictionary_words = tuple(new_engine.dictionary_words())
            except Exception:
                logging.exception("own words could not be read")

    def status() -> str:
        return f"{tracker.diagnosis()} | {assistant.diagnosis()}"

    def report_problem() -> None:
        try:
            open_diagnostics_dir(DATA_DIR)
        except OSError:
            logging.exception("diagnostics folder could not be opened")

    def shutdown() -> None:
        if state["quit"]:
            return
        state["quit"] = True
        _quit_watch(state)
        app_requests.close()
        tray_icon = state.get("tray_icon")
        if tray_icon is not None:
            try:
                tray_icon.stop()
            except Exception:
                logging.exception("mora tray icon could not be stopped")
        if state.get("shell") is not None:
            state["shell"].close()
        if state.get("control_center") is not None:
            state["control_center"].close()
        if state.get("field_tracker") is not None:
            state["field_tracker"].stop()
        logging.info("quitting mora")
        diagnostics_stop.set()
        diagnostics_thread = state.get("diagnostics_thread")
        if (diagnostics_thread is not None
                and diagnostics_thread is not threading.current_thread()):
            diagnostics_thread.join(timeout=1.2)
        if state.get("weck_kuerzel") is not None:
            state["weck_kuerzel"].stop()
        assistant.stop()
        for key in ("local_ai", "local_ai_de"):
            if state.get(key) is not None:
                phrases = getattr(state[key], "phrases", None)
                if phrases is not None and phrases._dirty:
                    phrases.save()
                state[key].stop()
        for key in ("local_editor", "local_rewriter"):
            if state.get(key) is not None:
                state[key].stop()
        with assistant._lock:
            engine.flush()
        for cached in list(engine_cache.values()):
            if cached.spelling:
                cached.spelling.close()
        write_status(False)
        tracker.stop()
        ui_queue.put(("quit", None))

    write_status()
    diagnostics_thread = threading.Thread(
        target=diagnostics_loop, daemon=True, name="diagnostics")
    state["diagnostics_thread"] = diagnostics_thread
    diagnostics_thread.start()
    threading.Thread(target=_hang_watch, args=(diagnostics_stop,), daemon=True,
                     name="hang-watchdog").start()

    def warm_up_() -> None:
        """The second language for automatic switching - after start.

        Building it BEFORE the hook made every start read both snapshots (60 + 42
        MB) and wait about 0.9 s for a language it might never need. Right after
        boot, with every autostart competing for the SSD, that was up to 11.5 s.

        Now after a grace period and only in a typing pause: unpacking holds the GIL
        in one piece (~0.2 s), and no keystroke should feel that. If a switch comes
        earlier, change_language builds it as before.
        """
        if diagnostics_stop.wait(WARMUP_DELAY):
            return
        while not diagnostics_stop.is_set() and settings.get("auto_language"):
            if time.perf_counter() - assistant.last_key_at >= WARMUP_IDLE:
                missing = [c for c in ("de", "en") if c not in engine_cache]
                if missing:
                    t0 = time.perf_counter()
                    try:
                        core_for(missing[0])
                    except Exception:
                        logging.exception("second language could not be warmed up")
                        return
                    logging.info("Second language (%s) warmed in %.2f s",
                                 missing[0], time.perf_counter() - t0)
                return
            diagnostics_stop.wait(0.5)

    threading.Thread(target=warm_up_, daemon=True, name="model-warmup").start()

    def idle_trim() -> None:
        """Near zero while nobody types: after a minute without a key the local AI
        servers and mora hand their working sets back to Windows (no CPU is used
        idle anyway). The first key brings the pages back from the file cache."""
        from mora.ai.procs import trim_self
        trimmed = False
        while not diagnostics_stop.wait(10):
            idle = time.perf_counter() - assistant.last_key_at
            if idle >= IDLE_TRIM_S and not trimmed:
                for key in ("local_ai", "local_editor"):
                    helper = state.get(key)
                    if helper is not None:
                        if key == "local_ai":
                            helper.trim()
                        elif getattr(helper, "_proc", None) is not None:
                            from mora.ai.procs import trim
                            trim(helper._proc)
                trim_self()
                trimmed = True
                logging.info("idle: working sets handed back to Windows")
            elif idle < IDLE_TRIM_S:
                trimmed = False

    threading.Thread(target=idle_trim, daemon=True, name="idle-trim").start()
    from mora.ui.control_center import ControlCenter
    from mora.ai_improver import AiImprover
    from mora.translator import Translator
    from mora.win.tool_bridge import ToolBridge
    from mora.win.field_context import FieldTracker
    field_tracker = FieldTracker()
    state["field_tracker"] = field_tracker
    presenter.field_tracker = field_tracker      # card place when an app hides its caret
    bridge = ToolBridge(assistant, presenter.input_inspector)
    # Endpoint, model, mode and the user's extra instruction come from the
    # settings; empty values fall through to environment variable and default
    # (ai_improver.py).
    ai = AiImprover(DATA_DIR, get_setting=settings.get)
    ai.local = state.get("local_ai")
    # The local editing model for grammar and phrasing on the shortcut: loaded on
    # the first revision, unloaded after five idle minutes (mora/ai/editor.py).
    # The repair model checks finished sentences (no shortcut revision any more:
    # mora does autofill, autocorrection and the sentence check - ARCHIVE.md).
    try:
        from mora.ai.editor import LocalEditor
        editor = LocalEditor()
        if (editor.available() and state.get("local_ai") is not None
                and settings.get("sentence_check")):
            state["local_ai"].editor = editor
            state["local_editor"] = editor
    except Exception:
        logging.exception("local editor not available")
    # The shortcut revision (Ctrl+Shift+F9): an instruct model that may restructure
    # sentences, guarded by ai_improver.meaning_problem and shown as a preview first.
    try:
        from mora.ai.editor import REWRITE_MODEL, LocalEditor
        rewriter = LocalEditor(model=REWRITE_MODEL, threads=max(2, (os.cpu_count() or 4) // 2))
        if rewriter.available() and state.get("local_ai") is not None:
            ai.editor = rewriter
            state["local_rewriter"] = rewriter
    except Exception:
        logging.exception("local rewriter not available")
    translator = Translator(ai=ai)
    control_center = ControlCenter(settings.get, set_setting, change_language, on_quit=shutdown,
                                   capture_target=bridge.capture, on_insert=bridge.insert,
                                   get_caret=tracker.latest, get_field=field_tracker.latest, animate=True,
                                   ai=ai, translator=translator, selection_text=bridge.selected_text,
                                   on_replace_selection=bridge.replace_selection, base_dir=DATA_DIR,
                                   live=live, on_undo=assistant.request_undo,
                                   on_type=assistant.request_typing,
                                   on_snippet_hotkeys=lambda b: setattr(assistant, "snippet_bindings", b),
                                   on_modal_keys=lambda cb: setattr(assistant, "modal_keys", cb),
                                   on_notch_area=lambda area: setattr(assistant, "mouse_exempt", area))
    # The "Words" page and the recent corrections in the workspace.
    words = control_center.uncertainty
    words.action = assistant.request_word_action
    try:
        words.dictionary_words = tuple(engine.dictionary_words())
    except Exception:
        logging.exception("own words could not be read")
    assistant.on_correction = words.note_correction
    control_center.local_ai = state.get("local_ai")
    # The ways in (ui/shell.py): the tray flyout and the app window, both on the
    # control centre's Tk thread. Start menu and a second start open the window.
    from mora.ui.shell import Shell
    shell = Shell(control_center, get_setting=settings.get, set_setting=set_setting,
                  change_language=change_language, on_quit=shutdown, on_report=report_problem,
                  get_counters=lambda: {"corrections": assistant.edits, "completions": assistant.accepts,
                                        "undos": assistant.undos, "keys": assistant.keys_seen,
                                        "saved_keys": getattr(assistant, "saved_keys", 0)},
                  data_dir=DATA_DIR)
    shell.migrate()
    control_center.open_window = shell.open_window
    control_center.start()
    control_center.commands.put(("call", shell.install))
    state["control_center"] = control_center
    state["shell"] = shell
    check_quiet()
    state["tray_icon"] = start_tray(settings.get, set_setting, change_language, status, shutdown,
                                    on_open=shell.open_window, on_report=report_problem,
                                    on_flyout=shell.toggle_flyout)
    shell.tray_icon = state["tray_icon"]
    app_requests.listen(shell.open_window, shutdown)
    if not control_center.ui.get("onboarding_complete"):
        control_center.welcome()
    elif "--background" not in sys.argv:
        shell.open_window()

    overlay = GhostOverlay()
    from mora.ui.uncertainty_ui import UnderlineLayer
    underlines = UnderlineLayer(control_center.uncertainty,
                               lambda: settings.get("enabled") and control_center.ui.get("uncertain_underline"),
                               focus_hwnd, GhostOverlay)
    overlay.on_tick = underlines.tick
    overlay.get_theme = lambda: control_center.ui.get("theme")
    overlay.offer_guard = assistant.can_present
    overlay.keep_guard = assistant.can_keep
    overlay.on_present = lambda s: assistant.acknowledge_display(s) if s is not None else assistant.hide_offer()
    print(f"mora {APP_VERSION} is running · Writing language: {language} · Press Tab to accept.")
    print("Pause/resume: "
          f"{shortcuts.label('toggle_hotkey', settings.get('toggle_hotkey'))} or system tray. "
          "Quit: Ctrl+Alt+Q or system tray.")
    print("Improve selection: select text and press "
          f"{shortcuts.label('ai_hotkey', settings.get('ai_hotkey'))}.")
    try:
        overlay.run(ui_queue)
    finally:
        shutdown()
        overlay.destroy()
        underlines.destroy()
    # Everything is saved. Interpreter clean-up afterwards hangs: it frees an
    # ImageTk.PhotoImage whose __del__ calls Tk from this thread and waits for the
    # long-finished Tk thread. The process stayed alive and held on to the single
    # instance.
    logging.shutdown()
    os._exit(0)


if __name__ == "__main__":
    main()
