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
from array import array
import math
import re
from pathlib import Path


LET = re.compile(r"[a-zäöüß']+")
# A word the user writes is likelier from them than the corpus says.
OWN_BONUS = 1.5
# Weight of the mass outside the list in the completion confidence. 1.0 is the
# honest value (a quarter fewer wrong offers, eval/local_ai_offers.py), but the
# tester found it showed clearly too few suggestions; the self-tuning display
# bound (core.ai_threshold) calibrates from real use instead.
HONEST = 0.0
OWN_FLOOR_GAP = 3.0
# How much likelier another form of the same verb must be (log scale) before it
# replaces a correctly spelled word: e^2.5 = 12 times.
FORM_COST = -2.5
import os as _os
CAP_BY_BOUND = _os.environ.get("MORA_CAP_BOUND", "1") == "1"


_LOW = (1 << 20) - 1                # word number (a lexicon has at most 80 000 words)
_HIGH = ((1 << 64) - 1) ^ _LOW       # 44 bits of the deletion's hash


class Lex:
    def __init__(self, path: Path, top: int = 80000):
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            orig, _, n = line.partition("\t")
            w = orig.lower()
            if LET.fullmatch(w) and n.isdigit():
                rows.append((w, int(n), orig))
        rows.sort(key=lambda r: -r[1])
        self.freq: dict[str, int] = {}
        # The usual spelling of each word ("termin" -> "Termin"): German nouns.
        self.case: dict[str, str] = {}
        for w, n, orig in rows[:top]:
            self.freq[w] = max(self.freq.get(w, 0), n)
            self.case.setdefault(w, orig)
        self.sorted = sorted(self.freq)
        cum, s = [], 0
        for w in self.sorted:
            s += self.freq[w]
            cum.append(s)
        self.cum = cum
        # one deletion on the lexicon side, two on the typed side (`near`): a tenth of
        # the memory of the symmetric index, measured 1.75 M -> 0.6 M keys. Kept as ONE
        # sorted array of (hash of the deletion | word number): as a dict of lists the
        # index took 135 MB per language (26 October), now ~6 MB, same answers.
        self._words = list(self.freq)
        packed = []
        for i, w in enumerate(self._words):
            if len(w) >= 3:
                for d in self._dels(w, 1):
                    packed.append((hash(d) & _HIGH) | i)
        packed.sort()
        self._deletes = array("Q", packed)
        del packed
        # The user's own words (mora's personal model): candidates like any other,
        # and a word of their own is never "corrected" away (see Scorer.correct).
        self.own: dict[str, int] = {}
        self.own_deletes: dict[str, list[str]] = {}
        # Forms of the same verb (paradigms_<lang>.tsv): "he go" -> "goes" is no
        # typo, so the typo channel cannot find it. See Scorer.correct.
        self.forms: dict[str, frozenset] = {}
        forms_path = path.parent / path.name.replace("dict_", "paradigms_")
        if forms_path.exists():
            for line in forms_path.read_text(encoding="utf-8").splitlines():
                if not line or line.startswith("#"):
                    continue
                cols = line.split("	")
                if len(cols) < 2:
                    continue
                # Agreement only: base form <-> third person singular. Tense and
                # participles stay as typed - "go" -> "went" changes the meaning.
                group = {f.lower() for col in cols[:2] for f in col.split("|") if f}
                if group & {"be", "is"}:
                    continue
                fs = frozenset(group)
                for f in fs:
                    self.forms[f] = self.forms.get(f, frozenset()) | fs
            for fs in (frozenset({"am", "is", "are"}), frozenset({"was", "were"}),
                       frozenset({"doesn't", "don't"}), frozenset({"isn't", "aren't"}),
                       frozenset({"wasn't", "weren't"}), frozenset({"hasn't", "haven't"})):
                for f in fs:
                    self.forms[f] = fs

    # A personal word counts like a fairly common word, more with more use.
    OWN_BASE = 40_000

    def set_own(self, words: dict[str, float]) -> None:
        own = {w.lower(): int(self.OWN_BASE * max(1.0, c)) for w, c in words.items()
               if LET.fullmatch(w.lower() or "-") and len(w) >= 2}
        deletes: dict[str, list[str]] = {}
        for w in own:
            if len(w) >= 3:
                for d in self._dels(w, 1):
                    deletes.setdefault(d, []).append(w)
        self.own, self.own_deletes = own, deletes

    def count(self, w: str) -> int:
        return self.freq.get(w) or self.own.get(w, 0)

    def is_own(self, w: str) -> bool:
        return w.lower() in self.own

    @staticmethod
    def _dels(w: str, n: int) -> set[str]:
        out, frontier = {w}, {w}
        for _ in range(n):
            frontier = {x[:i] + x[i + 1:] for x in frontier for i in range(len(x)) if len(x) > 1}
            out |= frontier
        return out

    def known(self, w: str) -> bool:
        return w.lower() in self.freq or w.lower() in self.own

    def prefix_mass(self, p: str) -> int:
        i = bisect.bisect_left(self.sorted, p)
        j = bisect.bisect_left(self.sorted, p + "\uffff")
        if j <= i:
            return 0
        return self.cum[j - 1] - (self.cum[i - 1] if i else 0)

    def _deleted_to(self, d: str) -> list[str]:
        """The lexicon words that become `d` by deleting at most one letter."""
        h = hash(d) & _HIGH
        arr, words = self._deletes, self._words
        i = bisect.bisect_left(arr, h)
        out = []
        while i < len(arr) and arr[i] & _HIGH == h:
            out.append(words[arr[i] & _LOW])
            i += 1
        return out

    def near(self, typed: str) -> set[str]:
        typed = typed.lower()
        out: set[str] = set()
        for d in self._dels(typed, 2):
            out.update(self._deleted_to(d))
            out.update(self.own_deletes.get(d, ()))
        return out


class Scorer:
    """Scores words for ONE context from ONE top-k distribution."""

    def __init__(self, lex: Lex, dist: list[tuple[str, float]]):
        self.lex = lex
        self.raw = dist             # the model's own pieces, as written (mora/ai/complete.py)
        # Probability mass outside the top-k list (for honest completion confidence).
        self.rest = max(0.0, 1.0 - sum(math.exp(lp) for _, lp in dist))
        # Probability that a comma comes next (for commas from the model).
        self.comma = sum(math.exp(lp) for t, lp in dist if t.strip() == ",")
        self.tok: dict[str, float] = {}
        self.spelled: dict[str, str] = {}       # lower -> the token as the model wrote it ("bü" -> "Bü")
        for t, lp in dist:
            if t.startswith(" ") and LET.fullmatch(t[1:].lower() or "-"):
                k = t[1:].lower()
                if lp > self.tok.get(k, -1e9):
                    self.spelled[k] = t[1:]
                self.tok[k] = max(self.tok.get(k, -1e9), lp)
        self.floor = min(self.tok.values()) if self.tok else -20.0
        # first token -> {next piece: log P(piece | ctx + first token)}, filled by LocalAI
        self.sub: dict[str, dict[str, float]] = {}
        # word -> exact log P(word | ctx), filled by LocalAI.request_exact
        self.exact: dict[str, float] = {}

    def words(self) -> list[tuple[str, float]]:
        return sorted(self.tok.items(), key=lambda x: -x[1])

    def exact_wanted_prefix(self, prefix: str, n: int = 5) -> list[str]:
        """The likeliest whole words for a typed prefix, to be scored exactly by the
        model (LocalAI.request_exact): the lexicon's most frequent words with that
        prefix plus whole-word tokens - the forms of one stem ("gehe", "gehst",
        "geht", "gehen") compete on the context, not on frequency or tokenization."""
        p = prefix.lower()
        if len(p) < 2:
            return []
        i = bisect.bisect_left(self.lex.sorted, p)
        j = bisect.bisect_left(self.lex.sorted, p + "￿")
        ws = sorted(self.lex.sorted[i:min(j, i + 3000)], key=lambda w: -self.lex.freq[w])[:n]
        ws += sorted((t for t in self.tok if t.startswith(p) and len(t) > len(p) and self.lex.known(t)),
                     key=lambda t: -self.tok[t])[:2]
        return [w for w in dict.fromkeys(ws) if w != p and w not in self.exact]

    def logp(self, word: str) -> float | None:
        w = word.lower()
        if w in self.exact:
            return self.exact[w]            # scored by the model itself, canonical tokens
        if w in self.tok and (self.lex.known(w) or len(w) <= 2):
            whole = self.tok[w]
            # the same word can also come as first token + ending ("mach" + "en")
            split = self._via_sub(w)
            return whole if split is None else max(whole, split) + math.log1p(math.exp(-abs(whole - split)))
        return self._logp_split(w)

    def _via_sub(self, w: str) -> float | None:
        for k in range(len(w) - 1, 1, -1):
            t = w[:k]
            sub = self.sub.get(t)
            if t in self.tok and sub:
                rest = w[k:]
                if rest in sub:
                    return self.tok[t] + sub[rest]
                return None
        return None

    def _logp_split(self, w: str) -> float | None:
        # longest first token that the word starts with
        best = None
        for k in range(len(w) - 1, 1, -1):
            if w[:k] in self.tok:
                best = w[:k]
                break
        if best is None and self.lex.known(w):
            # No first token among the likely ones ("Ich mach..."): the model was asked
            # with the typed letters themselves; their own probability is unknown but
            # the same for every word that starts with them.
            for k in range(len(w) - 1, 1, -1):
                sub = self.sub.get(w[:k])
                if sub:
                    rest = w[k:]
                    piece = max((c for c in sub if rest.startswith(c)), key=len, default=None)
                    if piece is None:
                        return None
                    head = w[:k] + piece
                    n = self.lex.count(w)
                    share = 0.0 if head == w else math.log(max(1, n) / max(1, self.lex.prefix_mass(head)))
                    return self.floor - 1.0 + sub[piece] + share
        if best is None or not self.lex.known(w):
            return self.tok.get(w)
        n = self.lex.count(w)
        # The model's own next piece after the first token, if it was asked (LocalAI.
        # request_sub): the ending comes from the context, not from the lexicon -
        # "ich mach" -> "mache", "wir mach" -> "machen" (the lexicon always says "machen").
        sub = self.sub.get(best)
        if sub:
            rest = w[len(best):]
            piece = max((c for c in sub if rest.startswith(c)), key=len, default=None)
            if piece is not None:
                head = best + piece
                if head == w:
                    return self.tok[best] + sub[piece]
                mass = self.lex.prefix_mass(head) + (n if w not in self.lex.freq else 0)
                if mass and n:
                    return self.tok[best] + sub[piece] + math.log(n / mass)
            elif sub:
                return self.tok[best] + min(sub.values()) - 1.0 + math.log(
                    max(1, n) / max(1, self.lex.prefix_mass(best)))
        mass = self.lex.prefix_mass(best) + (n if w not in self.lex.freq else 0)
        if not mass or not n:
            return None
        return self.tok[best] + math.log(n / mass)

    def sub_wanted(self, prefix: str, n: int = 2) -> list[str]:
        """First tokens whose continuation decides the completions of `prefix`: tokens
        that are not whole words themselves, cover the typed prefix and are likely."""
        p = prefix.lower()
        # the token `logp` will build these words on: the longest one the prefix starts with
        covering = [t for t in self.tok if len(t) >= 2 and p.startswith(t)]
        out = [max(covering, key=len)] if covering else ([p] if len(p) >= 2 else [])
        # and the likeliest tokens that go beyond the typed letters
        longer = sorted((t for t in self.tok if len(t) > len(p) and t.startswith(p)),
                        key=lambda t: -self.tok[t])
        out += longer[:max(0, n - len(out))]
        return [t for t in dict.fromkeys(out) if t not in self.sub]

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
        # The user's own words complete too ("kub" -> "kubectl"), at least like an
        # ordinary word just below the list.
        for w in self.lex.own:
            if w.startswith(p) and len(w) > len(p):
                v = self.logp(w)
                cands[w] = max(cands.get(w, -1e9), max(v if v is not None else -1e9,
                                                       self.floor - OWN_FLOOR_GAP) + OWN_BONUS)
        if not cands:
            return []
        # Honest confidence: the words outside the list that start with the prefix
        # count too. Measured in real use: offers normalised over the list alone
        # claimed 90 %+ and were right 48 % of the time - with one consistent entry
        # left, any word looked certain.
        share = self.lex.prefix_mass(p) / max(1, self.lex.cum[-1]) if self.lex.cum else 0.0
        tot = sum(math.exp(v) for v in cands.values()) + HONEST * self.rest * share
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
            elif self.lex.is_own(c):
                lp[c] = self.floor - OWN_FLOOR_GAP     # raised to this floor in `correct` anyway
            elif self.lex.known(c):
                unscored.append(c)
        prior = lambda c: channel.log_align(c, t) + math.log(self.lex.count(c))
        return lp, sorted(unscored, key=prior, reverse=True)[:n_exact]

    def bound(self, word: str) -> float:
        """Upper bound of log P(word | ctx) for a word outside the top-k: it can be no
        likelier than its first token, and that is either in the list (as a prefix
        of the word) or below its last entry."""
        w = word.lower()
        best = self.floor
        for k in range(len(w), 0, -1):
            v = self.tok.get(w[:k])
            if v is not None:
                best = max(best, v)
        return best

    def exact_wanted(self, typed: str, channel, n_exact: int = 3) -> list[str]:
        """The words `correct` would score exactly - to compute them in one batch first.

        Branch and bound: a word outside the top-k is never likelier than `bound`.
        If even at that bound it cannot beat the best candidate already scored, its
        exact score cannot change the decision, and the model call is skipped.
        """
        t = typed.lower()
        lp, want = self._scored(t, channel, n_exact)
        bonus = lambda c: OWN_BONUS if self.lex.is_own(c) else 0.0
        top = lambda c: max(self.bound(c), self.floor - OWN_FLOOR_GAP) if self.lex.is_own(c) else self.bound(c)
        scored = [lp[c] + bonus(c) + channel.log_align(c, t) for c in lp if c != t]
        best = max(scored) if scored else -1e9
        out = []
        if t not in self.tok and self.bound(t) + channel.log_align(t, t) >= best:
            out.append(t)
        # The user's own words near the typed one always get their exact score.
        own = sorted((c for c in self.lex.near(t) if self.lex.is_own(c) and c not in lp and c != t),
                     key=lambda c: channel.log_align(c, t), reverse=True)[:2]
        out += [w for w in dict.fromkeys(own + want) if w != t
                and top(w) + bonus(w) + channel.log_align(w, t) >= best]
        return out

    def correct(self, typed: str, channel, oov: float = 14.0, typed_lp: float | None = None,
                exact=None, n_exact: int = 3) -> tuple[str, float]:
        """typed_lp: the model's own log P(typed | ctx) if known (exact, forced); replaces the flat penalty.
        exact: optional callable (or dict) word -> exact log P(word | ctx); used for the n_exact most
        likely lexicon candidates that the single distribution could not score at all."""
        t = typed.lower()
        lp, wanted = self._scored(t, channel, n_exact)
        if exact is not None:
            get = exact.get if isinstance(exact, dict) else exact
            if isinstance(exact, dict):
                wanted = list(dict.fromkeys(wanted + [c for c in exact if c != t]))
            for c in wanted:
                v = get(c)
                if v is not None:
                    # no likelier than its first token (bound): the floor for a word whose
                    # start is outside the list, but "werkstatt" after " Werk" (-2) may be
                    # -3 - capped at the floor it lost against every typo
                    lp[c] = min(v, self.bound(c) if CAP_BY_BOUND else self.floor)
        if typed_lp is not None:
            lp[t] = max(typed_lp, lp.get(t, -1e9))
        elif t not in lp:
            lp[t] = self.floor - (1.0 if self.lex.known(t) else oov)
        if self.lex.is_own(t):
            return t, 0.0          # the user's own word stays as typed
        # Grammar: another form of the same verb, much likelier here than the typed
        # one ("he go" -> "goes", "they was" -> "were"). Only for a correctly spelled
        # word the model expects at all, and only past a high bar - a wrong form costs
        # FORM_COST instead of the typo channel.
        if t in self.lex.forms and self.lex.known(t):
            # outside the top-k the typed form is no likelier than its bound
            here = self.tok[t] if t in self.tok else self.bound(t)
            best_form, best_lp = None, here - FORM_COST
            for f in self.lex.forms[t]:
                if f != t and f in self.tok and self.tok[f] > best_lp:
                    best_form, best_lp = f, self.tok[f]
            if best_form is not None:
                return best_form, best_lp - here + FORM_COST
        for c in lp:
            if self.lex.is_own(c):
                # The model barely knows a user's own word ("pnpm"); the user does. It
                # counts at least like an ordinary word just below the top-k list.
                lp[c] = max(lp[c], self.floor - OWN_FLOOR_GAP) + OWN_BONUS
        score = lambda c: lp[c] + channel.log_align(c, t)
        best = max(lp, key=score)
        return best, score(best) - score(t)
