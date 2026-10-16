"""Word scoring that combines one LLM next-token distribution with mora's lexicon.

P(word | ctx) for a word the model splits into several tokens is approximated
without any further model call:

    P(word | ctx) ~= P_llm(first token | ctx) * P_lex(word | word starts with that token)

so long and rare words ("receipt" = " rece" + "ipt") get a proper score from
the same single forward pass. Candidates for a typed word come from the LLM's
top-k AND from the lexicon (all words within two edits, SymSpell-style).
"""
from __future__ import annotations

import bisect
import math
import re
from pathlib import Path


LET = re.compile(r"[a-z']+")


class Lex:
    def __init__(self, path: Path, top: int = 80000):
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            w, _, n = line.partition("\t")
            w = w.lower()
            if LET.fullmatch(w) and n.isdigit():
                rows.append((w, int(n)))
        rows.sort(key=lambda r: -r[1])
        self.freq: dict[str, int] = {}
        for w, n in rows[:top]:
            self.freq[w] = max(self.freq.get(w, 0), n)
        self.sorted = sorted(self.freq)
        cum, s = [], 0
        for w in self.sorted:
            s += self.freq[w]
            cum.append(s)
        self.cum = cum
        self.deletes: dict[str, list[str]] = {}
        for w in self.freq:
            if len(w) >= 3:
                # one deletion on the lexicon side, two on the typed side (`near`):
                # a tenth of the memory of the symmetric index, measured 1.75 M -> 0.6 M keys
                for d in self._dels(w, 1):
                    self.deletes.setdefault(d, []).append(w)

    @staticmethod
    def _dels(w: str, n: int) -> set[str]:
        out, frontier = {w}, {w}
        for _ in range(n):
            frontier = {x[:i] + x[i + 1:] for x in frontier for i in range(len(x)) if len(x) > 1}
            out |= frontier
        return out

    def known(self, w: str) -> bool:
        return w.lower() in self.freq

    def prefix_mass(self, p: str) -> int:
        i = bisect.bisect_left(self.sorted, p)
        j = bisect.bisect_left(self.sorted, p + "\uffff")
        if j <= i:
            return 0
        return self.cum[j - 1] - (self.cum[i - 1] if i else 0)

    def near(self, typed: str) -> set[str]:
        typed = typed.lower()
        out: set[str] = set()
        for d in self._dels(typed, 2):
            out.update(self.deletes.get(d, ()))
        return out


class Scorer:
    """Scores words for ONE context from ONE top-k distribution."""

    def __init__(self, lex: Lex, dist: list[tuple[str, float]]):
        self.lex = lex
        self.tok: dict[str, float] = {}
        for t, lp in dist:
            if t.startswith(" ") and LET.fullmatch(t[1:].lower() or "-"):
                k = t[1:].lower()
                self.tok[k] = max(self.tok.get(k, -1e9), lp)
        self.floor = min(self.tok.values()) if self.tok else -20.0

    def words(self) -> list[tuple[str, float]]:
        return sorted(self.tok.items(), key=lambda x: -x[1])

    def logp(self, word: str) -> float | None:
        w = word.lower()
        if w in self.tok and (self.lex.known(w) or len(w) <= 2):
            return self.tok[w]
        # longest first token that the word starts with
        best = None
        for k in range(len(w) - 1, 1, -1):
            if w[:k] in self.tok:
                best = w[:k]
                break
        if best is None or not self.lex.known(w):
            return self.tok.get(w)
        mass = self.lex.prefix_mass(best)
        if not mass:
            return None
        return self.tok[best] + math.log(self.lex.freq[w] / mass)

    def complete(self, prefix: str, n: int = 3) -> list[tuple[str, float]]:
        """Whole-word completions for a typed prefix, normalised over consistent mass."""
        p = prefix.lower()
        cands: dict[str, float] = {}
        for w, lp in self.tok.items():
            if w.startswith(p) and len(w) > len(p) and self.lex.known(w):
                cands[w] = lp
        # tokens that cover the prefix but are no whole word: expand through the lexicon
        for t, lp in self.tok.items():
            if (t.startswith(p) or p.startswith(t)) and len(t) >= 2 and not self.lex.known(t):
                for w in self._lex_with_prefix(max(t, p, key=len), 5):
                    v = self.logp(w)
                    if v is not None:
                        cands[w] = max(cands.get(w, -1e9), v)
        if not cands:
            return []
        tot = sum(math.exp(v) for v in cands.values())
        ranked = sorted(cands.items(), key=lambda x: -x[1])[:n]
        return [(w, math.exp(v) / tot) for w, v in ranked]

    def _lex_with_prefix(self, p: str, n: int) -> list[str]:
        i = bisect.bisect_left(self.lex.sorted, p)
        j = bisect.bisect_left(self.lex.sorted, p + "\uffff")
        ws = self.lex.sorted[i:j]
        return sorted(ws, key=lambda w: -self.lex.freq[w])[:n]

    def _scored(self, t: str, channel, n_exact: int) -> tuple[dict, list[str]]:
        cands = set(self.tok) | self.lex.near(t)
        cands = {c for c in cands if abs(len(c) - len(t)) <= 3}
        lp, unscored = {}, []
        for c in cands:
            v = self.logp(c)
            if v is not None:
                lp[c] = min(v, self.tok.get(c, v)) if c in self.tok else min(v, self.floor)
            elif self.lex.known(c):
                unscored.append(c)
        prior = lambda c: channel.log_align(c, t) + math.log(self.lex.freq[c])
        return lp, sorted(unscored, key=prior, reverse=True)[:n_exact]

    def exact_wanted(self, typed: str, channel, n_exact: int = 3) -> list[str]:
        """The words `correct` would score exactly - to compute them in one batch first."""
        t = typed.lower()
        want = self._scored(t, channel, n_exact)[1]
        return ([t] if t not in self.tok else []) + [w for w in want if w != t]

    def correct(self, typed: str, channel, oov: float = 14.0, typed_lp: float | None = None,
                exact=None, n_exact: int = 3) -> tuple[str, float]:
        """typed_lp: the model's own log P(typed | ctx) if known (exact, forced); replaces the flat penalty.
        exact: optional callable (or dict) word -> exact log P(word | ctx); used for the n_exact most
        likely lexicon candidates that the single distribution could not score at all."""
        t = typed.lower()
        lp, wanted = self._scored(t, channel, n_exact)
        if exact is not None:
            get = exact.get if isinstance(exact, dict) else exact
            for c in wanted:
                v = get(c)
                if v is not None:
                    lp[c] = min(v, self.floor)
        if typed_lp is not None:
            lp[t] = max(typed_lp, lp.get(t, -1e9))
        elif t not in lp:
            lp[t] = self.floor - (1.0 if self.lex.known(t) else oov)
        score = lambda c: lp[c] + channel.log_align(c, t)
        best = max(lp, key=score)
        return best, score(best) - score(t)
