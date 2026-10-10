"""Character model: gives every letter string a price, including strings that
are in no word list. Unknown words (new compounds, inflections, names) thus
have a probability instead of a blocking rule.

Character n-grams of order ORDER with Witten-Bell interpolation, trained on
the lexicon's words and weighted by log(1 + rate): the *shape* of a word
counts, not how often it occurs - otherwise the model would consist of
"der/die/und". No Windows code.
"""
from __future__ import annotations

import math
from typing import Iterable

ORDER = 5
BOS = "\x02"
EOS = "\x03"


class CharModel:
    def __init__(self, order: int = ORDER) -> None:
        self.order = order
        # context -> (total, {char: weight})
        self._ctx: dict[str, tuple[float, dict[str, float]]] = {}
        self._alphabet: dict[str, float] = {}
        self._alpha_total = 0.0
        self._cache: dict[tuple[str, str], float] = {}

    # ------------------------------------------------------------- Training

    def train(self, words: Iterable[tuple[str, float]]) -> None:
        ctx: dict[str, dict[str, float]] = {}
        alpha: dict[str, float] = {}
        for word, rate in words:
            w = math.log1p(max(rate, 0.0)) + 1.0
            s = BOS * (self.order - 1) + word.lower() + EOS
            for i in range(self.order - 1, len(s)):
                ch = s[i]
                alpha[ch] = alpha.get(ch, 0.0) + w
                for k in range(0, self.order):
                    c = s[i - k:i]
                    d = ctx.setdefault(c, {})
                    d[ch] = d.get(ch, 0.0) + w
        self._ctx = {c: (sum(d.values()), d) for c, d in ctx.items()}
        self._alphabet = alpha
        self._alpha_total = sum(alpha.values())
        self._cache.clear()

    # --------------------------------------------------------------- Abfrage

    def logp_char(self, context: str, ch: str) -> float:
        """log P(ch | letzte order-1 Zeichen des Kontexts)."""
        key = (context[-(self.order - 1):], ch)
        v = self._cache.get(key)
        if v is not None:
            return v
        p = self._prob(key[0], ch)
        v = math.log(p) if p > 0 else -30.0
        if len(self._cache) < 200_000:
            self._cache[key] = v
        return v

    def _prob(self, context: str, ch: str) -> float:
        # Witten-Bell: P(ch|c) = (n(c,ch) + T(c) * P(ch|c[1:])) / (N(c) + T(c))
        if not context:
            base = (self._alphabet.get(ch, 0.0) + 0.5) / (self._alpha_total + 0.5 * 40)
            return base
        entry = self._ctx.get(context)
        lower = self._prob(context[1:], ch)
        if entry is None:
            return lower
        total, d = entry
        types = len(d)
        return (d.get(ch, 0.0) + types * lower) / (total + types)

    def logp_word(self, word: str) -> float:
        """log P of the whole word including the word end."""
        s = BOS * (self.order - 1) + word.lower()
        lp = 0.0
        for i in range(self.order - 1, len(s)):
            lp += self.logp_char(s[:i], s[i])
        lp += self.logp_char(s, EOS)
        return lp

    def logp_prefix_char(self, prefix: str, ch: str) -> float:
        """For incremental scoring: log P(ch | prefix)."""
        return self.logp_char(BOS * (self.order - 1) + prefix.lower(), ch)

    def logp_end(self, prefix: str) -> float:
        return self.logp_char(BOS * (self.order - 1) + prefix.lower(), EOS)

    def __len__(self) -> int:
        return len(self._ctx)

    # ----------------------------------------------------------- Snapshot

    def dump_state(self) -> dict:
        """The trained state as plain built-in types (for snapshot.py).

        `_cache` is not part of it: it is a query cache that refills itself at
        runtime and would only be dead weight in the snapshot.
        """
        return {
            "order": self.order,
            "ctx": {c: [total, d] for c, (total, d) in self._ctx.items()},
            "alphabet": self._alphabet,
            "alpha_total": self._alpha_total,
        }

    def load_state(self, state: dict) -> None:
        """Restore the state from `dump_state`. Raises if anything is missing."""
        order = int(state["order"])
        if order != self.order:
            raise ValueError("snapshot has a different order")
        self._ctx = {c: (float(total), d) for c, (total, d) in state["ctx"].items()}
        self._alphabet = state["alphabet"]
        self._alpha_total = float(state["alpha_total"])
        self._cache.clear()
        if not self._ctx or not self._alphabet:
            raise ValueError("snapshot is empty")
