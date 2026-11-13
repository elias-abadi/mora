"""How typing with mora feels, in numbers.

"It feels slow" has three possible sources, and they need different cures:

* a typed character reaches the application late (the key is swallowed, waits
  in the worker's queue and is sent again),
* the card arrives late after the key it belongs to (model, caret measurement,
  drawing),
* the card is restless: it changes while a word is typed, or flashes up and is
  gone again.

This module counts all three while mora runs. It stores durations and counts
only - no key codes, no characters, no words, no window names - so the numbers
may go into the status file (main.write_status, key "feel") and into a bug
report. Password fields never get here: their keys are passed through before
the pipeline is entered.

Called from three threads (hook, worker, overlay). Every method is a few
integer operations under one lock; none of them can raise into its caller.
"""
from __future__ import annotations

import threading
import time
from bisect import bisect_right

# Upper edges of the duration classes in ms; the last class is open.
EDGES = (2, 5, 10, 20, 35, 50, 75, 100, 150, 250, 400, 700, 1500)
# A card that stood for less than this was a flash, not an offer.
FLASH_MS = 150.0
# Longer than this after the last key, a card is not an answer to that key
# (the caret moved, a late result) and does not count as key-to-card time.
ANSWER_MS = 3000.0


class Histogram:
    __slots__ = ("counts", "n", "total", "peak")

    def __init__(self) -> None:
        self.counts = [0] * (len(EDGES) + 1)
        self.n = 0
        self.total = 0.0
        self.peak = 0.0

    def add(self, ms: float) -> None:
        self.counts[bisect_right(EDGES, ms)] += 1
        self.n += 1
        self.total += ms
        if ms > self.peak:
            self.peak = ms

    def quantile(self, q: float) -> float:
        """Upper edge of the class that holds the q-quantile (the peak for the open one)."""
        if not self.n:
            return 0.0
        need = q * self.n
        seen = 0
        for i, c in enumerate(self.counts):
            seen += c
            if seen >= need:
                return float(EDGES[i]) if i < len(EDGES) else round(self.peak, 1)
        return round(self.peak, 1)

    def share_over(self, ms: float) -> float:
        """Share of the values in classes entirely above `ms` (an edge of EDGES)."""
        if not self.n:
            return 0.0
        return round(sum(self.counts[bisect_right(EDGES, ms):]) / self.n, 4)

    def summary(self) -> dict:
        return {
            "n": self.n,
            "mean": round(self.total / self.n, 1) if self.n else 0.0,
            "p50": self.quantile(0.50), "p90": self.quantile(0.90), "p99": self.quantile(0.99),
            "max": round(self.peak, 1),
            "counts": list(self.counts),
        }


class Feel:
    def __init__(self, clock=time.perf_counter) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.key_to_app = Histogram()       # key seen by the hook -> sent on to the app
            self.key_to_card = Histogram()      # last key -> a new card painted
            self.card_life = Histogram()        # how long a card's content stood
            self.keys = 0
            self.words = 0
            self.cards = 0                      # card contents shown
            self.accepted = 0
            self.flashes = 0                    # contents that stood < FLASH_MS, not accepted
            self.changes = 0                    # content replaced by another while visible
            self.words_with_card = 0
            self.words_with_change = 0
            self._last_key = 0.0
            self._card_since = 0.0              # 0: no card visible
            self._word_cards = 0
            self._word_changes = 0

    # ------------------------------------------------------------ hook thread

    def key(self, at: float, word_end: bool = False) -> None:
        """A character key went down at `at` (perf_counter). `word_end`: space or Enter."""
        try:
            with self._lock:
                self.keys += 1
                self._last_key = at
                if word_end:
                    self.words += 1
                    if self._word_cards:
                        self.words_with_card += 1
                    if self._word_changes:
                        self.words_with_change += 1
                    self._word_cards = self._word_changes = 0
        except Exception:
            pass

    # ---------------------------------------------------------- worker thread

    def delivered(self, at: float) -> None:
        """The key that went down at `at` has been sent on to the application."""
        try:
            if at <= 0.0:
                return
            ms = (self._clock() - at) * 1000.0
            if 0.0 <= ms < 60000.0:
                with self._lock:
                    self.key_to_app.add(ms)
        except Exception:
            pass

    # --------------------------------------------------------- overlay thread

    def card(self, new_content: bool) -> None:
        """A card was painted. `new_content`: another word than the one standing there
        (the same word with one more typed letter is the same content)."""
        try:
            now = self._clock()
            with self._lock:
                visible = self._card_since > 0.0
                if visible and not new_content:
                    return
                if visible:
                    self._close(now, accepted=False)
                    self.changes += 1
                    self._word_changes += 1
                self.cards += 1
                self._word_cards += 1
                self._card_since = now
                since_key = (now - self._last_key) * 1000.0
                if self._last_key > 0.0 and 0.0 <= since_key <= ANSWER_MS:
                    self.key_to_card.add(since_key)
        except Exception:
            pass

    def card_gone(self, accepted: bool = False) -> None:
        try:
            with self._lock:
                if self._card_since > 0.0:
                    self._close(self._clock(), accepted)
        except Exception:
            pass

    def _close(self, now: float, accepted: bool) -> None:
        life = (now - self._card_since) * 1000.0
        self._card_since = 0.0
        self.card_life.add(life)
        if accepted:
            self.accepted += 1
        elif life < FLASH_MS:
            self.flashes += 1

    # ----------------------------------------------------------------- report

    def snapshot(self) -> dict:
        with self._lock:
            cards, words = self.cards, self.words
            return {
                "keys": self.keys,
                "words": words,
                "key_to_app_ms": self.key_to_app.summary(),
                "key_to_app_over_20ms": self.key_to_app.share_over(20),
                "key_to_app_over_50ms": self.key_to_app.share_over(50),
                "key_to_card_ms": self.key_to_card.summary(),
                "card_life_ms": self.card_life.summary(),
                "cards": cards,
                "cards_accepted": self.accepted,
                "cards_accepted_share": round(self.accepted / cards, 4) if cards else 0.0,
                "cards_flashed": self.flashes,
                "cards_flashed_share": round(self.flashes / cards, 4) if cards else 0.0,
                "cards_replaced": self.changes,
                "cards_per_100_words": round(100.0 * cards / words, 1) if words else 0.0,
                "words_with_card": self.words_with_card,
                "words_with_changing_card": self.words_with_change,
                "edges_ms": list(EDGES),
            }


FEEL = Feel()


def describe(snap: dict) -> str:
    """The snapshot as a few readable lines (tools/feel_report.py, the log at exit)."""
    a, c, life = snap["key_to_app_ms"], snap["key_to_card_ms"], snap["card_life_ms"]
    lines = [
        f"{snap['keys']} keys, {snap['words']} words",
        f"key -> application: p50 {a['p50']:.0f} ms, p90 {a['p90']:.0f}, p99 {a['p99']:.0f}, "
        f"max {a['max']:.0f}; over 20 ms {snap['key_to_app_over_20ms']:.1%}, "
        f"over 50 ms {snap['key_to_app_over_50ms']:.1%}",
        f"key -> card: p50 {c['p50']:.0f} ms, p90 {c['p90']:.0f}, p99 {c['p99']:.0f} ({c['n']} cards)",
        f"cards: {snap['cards']} shown ({snap['cards_per_100_words']:.0f} per 100 words), "
        f"{snap['cards_accepted_share']:.0%} taken with Tab, {snap['cards_flashed_share']:.0%} "
        f"flashed (< {FLASH_MS:.0f} ms), {snap['cards_replaced']} replaced while visible",
        f"card stands: p50 {life['p50']:.0f} ms, p90 {life['p90']:.0f}",
        f"words with a card {snap['words_with_card']}, with a changing card "
        f"{snap['words_with_changing_card']}",
    ]
    return "\n".join(lines)
