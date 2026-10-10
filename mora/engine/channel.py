"""The channel model: how intended text turns into what reaches the hook.

Every operation has a rate. Rates are counters with a Dirichlet prior (the
starting values below) and are updated from the user's own backspaces
(`learn_pair`). The decoder only asks for log costs. No Windows code.

All costs are natural logarithms of probabilities (<= 0).
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Optional

# German keyboard, three letter rows. Coordinates in key units, with the row
# stagger of a physical keyboard.
_ROWS = ("qwertzuiopü", "asdfghjklöä", "yxcvbnm")
_ROW_OFFSET = (0.0, 0.5, 1.0)
KEY_POS: dict[str, tuple[float, float]] = {}
for _r, _row in enumerate(_ROWS):
    for _i, _c in enumerate(_row):
        KEY_POS[_c] = (_i + _ROW_OFFSET[_r], float(_r))
KEY_POS["ß"] = (11.0, 0.0)


def key_distance(a: str, b: str) -> float:
    pa, pb = KEY_POS.get(a), KEY_POS.get(b)
    if pa is None or pb is None:
        return 3.0
    return math.hypot(pa[0] - pb[0], pa[1] - pb[1])


# Prior counters: (events, opportunities). The ratios are the starting rates;
# the sum is the weight of the prior against new observations (here: as if
# 2,000 characters of the user's typing had been seen).
_PRIOR = {
    "sub":        (9.0, 2000.0),     # 0.0045 per character
    "ins":        (12.0, 2000.0),    # 0,006
    "del":        (7.0, 2000.0),     # 0,0035
    "transp":     (6.0, 2000.0),     # 0,003
    "space_omit": (12.0, 1000.0),    # 0,012 je Wortgrenze
    "space_ins":  (1.0, 4000.0),     # 0.00025 per character (2 split words in 1,584 observed)
    # Lowercasing a word that should be capitalised: measured at about 40 % for a
    # typical user. The prior sits below that because many people do it less
    # often; it adapts from corrections and undos.
    "case_omit":  (50.0, 100.0),
    "case_extra": (0.3, 100.0),      # 0.003: an accidental Shift is rare
    "comma_omit": (50.0, 100.0),     # 0,5 je beabsichtigtem Komma
    "compound_split": (15.0, 100.0), # 0.15: compound written apart
    # Umlaut typed as two ASCII characters ("Aepfel"). The prior is low - most
    # people type real umlauts - but clearly above a typo; it adapts from undos.
    "translit":   (3.0, 100.0),
    "sub_near":   (40.0, 100.0),     # share of substitutions that hit a neighbouring key
    "ins_repeat": (35.0, 100.0),     # share of insertions that are repeats
    "ins_near":   (30.0, 100.0),     # ... neighbours of the surrounding keys
}

ALPHABET = "abcdefghijklmnopqrstuvwxyzäöüß"

# Two typed characters for one intended one: the ASCII transcription of
# umlauts. This is not a correction rule but a channel operation like any
# other - the user types "ae" and means "ä" (keyboard without umlauts, old
# habit, English layout). The table belongs to the language and therefore
# lives in lm_<lang>.json; this is the German fallback.
TRANSCRIPTIONS = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}


def _env_rates() -> dict[str, float]:
    """Override channel rates for experiments without editing a file:
    MORA_RATE_<NAME>, e.g. MORA_RATE_SPACE_OMIT=0.0015.

    Useful when comparing segmentations: with the sentence model enabled, every
    additional word of a segmentation collects its own n-gram transitions,
    while a single word collects only one. That shifts what a missing space has
    to cost for one word and two words to be compared fairly. Measured on
    "das Fenster zumachen": without the sentence model the two-word reading is
    0.65 nat ahead, with it 2.78 nat - enough to cross the edit threshold.

    A rate set here also replaces what was learned; it is meant for
    measurements, not for everyday use.
    """
    output_value: dict[str, float] = {}
    for name in _PRIOR:
        v = os.environ.get("MORA_RATE_" + name.upper())
        if v:
            try:
                value = float(v)
            except ValueError:
                continue
            if 0.0 < value < 1.0:
                output_value[name] = value
    return output_value


_ENV_RATE = _env_rates()

# The two rates whose observations can only point one way.
#
# `learn_pair` records an undone casing as (event 1, opportunity 1). There is
# no counter-observation ("the casing was right here"): a word with correct
# capitalisation never reports itself. Every observation therefore raises
# numerator AND denominator by one, and the rate can only go up, towards
# 1.00 - "every typed capital was a slipped Shift".
#
# Measured from the prior 0.003:
#
#      10 undos   0.094   (31x)
#      40 undos   0.288   (96x)
#     240 undos   0.707   (236x)
#
# For comparison, the same number of corrections for `sub`, whose
# denominator comes from `note_typed`: 0.0045 -> 0.0020. That is how a
# learned rate should move.
#
# The right denominator would be the number of words the user typed in this
# casing AND kept. It is not available here, and taking it from
# `note_typed` would be wrong: `case_omit` = 0.5 is not a measured typo rate
# but a model weight - it is what lets a lowercase German noun become
# capitalised at all. Divided by 25,000 word starts it would drop to 0.002
# and take German capitalisation with it.
#
# So the observation stays, and its reach is bounded: it may shift the ODDS
# by at most a factor of ten, in either direction. That is about 2.3 nat -
# as much evidence as a handful of undos deserves. A fresh profile sits on
# the prior and never touches the bound.
_ONE_SIDED = frozenset({"case_omit", "case_extra"})
_BAND = 10.0


def _in_band(name: str, r: float) -> float:
    """Clamp the rate to ten times the prior odds, upwards and downwards."""
    a, b = _PRIOR[name]
    p0 = a / b
    chance = p0 / (1.0 - p0)
    bottom = chance / _BAND
    top = chance * _BAND
    c = max(1e-12, r / max(1e-12, 1.0 - r))
    c = min(max(c, bottom), top)
    return c / (1.0 + c)


class Channel:
    def __init__(self, counts: Optional[dict[str, tuple[float, float]]] = None) -> None:
        self.counts: dict[str, list[float]] = {k: [a, b] for k, (a, b) in _PRIOR.items()}
        # The counter pairs that go up on EVERY keystroke (`note_typed`), looked up
        # once instead of five times per key.
        self._per_char = [self.counts[k] for k in ("sub", "ins", "del", "transp", "space_ins")]
        self._per_boundary = self.counts["space_omit"]
        # Pending opportunities. `note_typed` runs on every keystroke and must
        # therefore cost nothing: increment two integers. They are folded into the
        # counters only when someone asks for a rate (`_include`); per keystroke the
        # rates change in the sixth decimal place anyway.
        self._open_chars = 0
        self._open_boundaries = 0
        if counts:
            for k, (a, b) in counts.items():
                if k in self.counts:
                    self.counts[k][0] += a
                    self.counts[k][1] += b
        self._refresh()

    # ------------------------------------------------------------ Parameter

    def counter(self, name: str) -> tuple[float, float]:
        """(events, opportunities) of this operation, with everything included.

        Reading `self.counts` directly is not reliable: the opportunities of the
        latest keystrokes may still be pending (`_open_chars`). Ask here instead.
        """
        self._include()
        a, b = self.counts[name]
        return a, b

    def rate(self, name: str) -> float:
        self._include()
        a, b = self.counts[name]
        r = a / b
        if name in _ONE_SIDED:
            r = _in_band(name, r)
        over = _ENV_RATE.get(name)
        return over if over is not None else r

    def _refresh(self) -> None:
        r = self.rate
        p_err = r("sub") + r("ins") + r("del") + r("transp")
        self.log_match = math.log(max(1e-9, 1.0 - p_err))
        self.log_ins_base = math.log(r("ins"))
        self.log_del = math.log(r("del"))
        self.log_transp = math.log(r("transp"))
        self.log_space_omit = math.log(r("space_omit"))
        self.log_space_keep = math.log(1.0 - r("space_omit"))
        self.log_space_ins = math.log(r("space_ins"))
        self.log_case_omit = math.log(r("case_omit"))
        self.log_case_keep_upper = math.log(1.0 - r("case_omit"))
        self.log_case_extra = math.log(r("case_extra"))
        self.log_case_keep_lower = math.log(1.0 - r("case_extra"))
        self.log_comma_omit = math.log(r("comma_omit"))
        self.log_comma_keep = math.log(1.0 - r("comma_omit"))
        self.log_compound_split = math.log(r("compound_split"))
        self.log_compound_keep = math.log(1.0 - r("compound_split"))
        self.log_translit = math.log(r("translit"))
        self._sub_rate = r("sub")
        self._sub_near = r("sub_near")
        self._ins_repeat = r("ins_repeat")
        self._ins_near = r("ins_near")
        self._sub_cache: dict[tuple[str, str], float] = {}
        self._ins_cache: dict[tuple[str, str, str], float] = {}
        # Whole word pairs (log_align). While a misspelled word is in the window, the
        # engine asks for the same pairs on every key; the answer depends only on the
        # rates, and they change here - so the cache goes with them.
        self._align_cache: dict[tuple[str, str], float] = {}

    # ----------------------------------------------------------------- Costs

    def log_sub(self, intended: str, typed: str) -> float:
        """log P(typed | intended), typed != intended."""
        key = (intended, typed)
        v = self._sub_cache.get(key)
        if v is not None:
            return v
        d = key_distance(intended, typed)
        # Neighbours (distance <= 1.2) share the near share, all others the far share
        # - per character, not per class.
        if d <= 1.2:
            p = self._sub_rate * self._sub_near / 6.0
        else:
            p = self._sub_rate * (1.0 - self._sub_near) / (len(ALPHABET) - 6)
        v = math.log(p)
        self._sub_cache[key] = v
        return v

    def log_ins(self, typed: str, prev_intended: str, next_intended: str) -> float:
        """log P(typed as an extra character | surroundings)."""
        key = (typed, prev_intended, next_intended)
        v = self._ins_cache.get(key)
        if v is not None:
            return v
        p = 0.0
        if typed == prev_intended and prev_intended:
            p += self._ins_repeat
        near = 0
        if prev_intended and key_distance(typed, prev_intended) <= 1.2:
            near += 1
        if next_intended and key_distance(typed, next_intended) <= 1.2:
            near += 1
        if near:
            p += self._ins_near * near / 12.0
        p += (1.0 - self._ins_repeat - self._ins_near) / len(ALPHABET)
        v = self.log_ins_base + math.log(p)
        if len(self._ins_cache) < 50_000:
            self._ins_cache[key] = v
        return v

    def log_case(self, intended_upper: bool, typed_upper: bool, sentence_start: bool) -> float:
        if sentence_start:
            return 0.0
        if intended_upper:
            return self.log_case_keep_upper if typed_upper else self.log_case_omit
        return self.log_case_extra if typed_upper else self.log_case_keep_lower

    # -------------------------------------------------------------- Learning

    def observe(self, name: str, events: float, opportunities: float) -> None:
        self._include()
        self.counts[name][0] += events
        self.counts[name][1] += opportunities
        self._refresh()

    def learn_pair(self, deleted: str, retyped: str) -> None:
        """The user deleted `deleted` and typed `retyped`. An alignment (Levenshtein
        with transpositions) yields the operations the channel committed. Short
        pairs with a large distance are more likely rewordings than typos and are
        ignored.
        """
        self._include()
        a, b = deleted, retyped
        if not a or not b or abs(len(a) - len(b)) > 3:
            return
        # Only the casing changed: a Shift event, not a typo.
        if a.lower() == b.lower():
            if a[:1].islower() and b[:1].isupper():
                self.observe("case_omit", 1.0, 1.0)
            elif a[:1].isupper() and b[:1].islower():
                self.observe("case_extra", 1.0, 1.0)
            return
        n, m = len(a), len(b)
        if n > 24 or m > 24:
            return
        INF = 10 ** 6
        D = [[INF] * (m + 1) for _ in range(n + 1)]
        D[0][0] = 0
        for i in range(n + 1):
            for j in range(m + 1):
                if i > 0:
                    D[i][j] = min(D[i][j], D[i - 1][j] + 1)
                if j > 0:
                    D[i][j] = min(D[i][j], D[i][j - 1] + 1)
                if i > 0 and j > 0:
                    D[i][j] = min(D[i][j], D[i - 1][j - 1] + (0 if a[i - 1] == b[j - 1] else 1))
                if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1] and a[i - 1] != a[i - 2]:
                    D[i][j] = min(D[i][j], D[i - 2][j - 2] + 1)
        dist = D[n][m]
        if dist == 0 or dist > max(2, m // 3):
            return
        # backtrace
        i, j = n, m
        ops: dict[str, float] = {"sub": 0, "ins": 0, "del": 0, "transp": 0, "space_omit": 0, "space_ins": 0}
        while i > 0 or j > 0:
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1] and a[i - 1] != a[i - 2] \
                    and D[i][j] == D[i - 2][j - 2] + 1:
                ops["transp"] += 1
                i -= 2
                j -= 2
            elif i > 0 and j > 0 and D[i][j] == D[i - 1][j - 1] + (0 if a[i - 1] == b[j - 1] else 1):
                if a[i - 1] != b[j - 1]:
                    ops["sub"] += 1
                i -= 1
                j -= 1
            elif i > 0 and D[i][j] == D[i - 1][j] + 1:
                ops["space_ins" if a[i - 1] == " " else "ins"] += 1
                i -= 1
            else:
                ops["space_omit" if b[j - 1] == " " else "del"] += 1
                j -= 1
        # Events ONLY. Opportunities come from `note_typed`, i.e. from everything the
        # user types - not from what they retype.
        #
        # Counting the length of the retyped text as opportunities would only count
        # opportunities INSIDE a correction, and a correction contains at least one
        # error by construction. On real profiles that produced an omission rate of
        # about 35 % (every third intended character missing); with the right
        # denominator it is 0.5-0.6 %, close to the prior (0.35 %).
        #
        # The distortion is measurable (benchmark h, first suggestion correct):
        #
        #                     no profile   biased denominator   correct denominator
        #     English           56.25 %          49.32 %              54.26 %
        #     German            69.29 %          60.67 %              68.04 %
        #
        # A biased denominator makes the personal model hurt suggestions by seven to
        # nine points: it treats correctly typed text as likely typos and offers
        # corrections for it.
        for name in ("sub", "ins", "del", "transp"):
            self.counts[name][0] += ops[name]
        self.counts["space_omit"][0] += ops["space_omit"]
        self.counts["space_ins"][0] += ops["space_ins"]
        self._refresh()

    def note_typed(self, chars: int = 1, limits: int = 0) -> None:
        """Opportunities: this many characters (and word boundaries) were typed.

        The denominator of the channel rates. Called by `core.Engine` on every
        keystroke - especially when nothing is corrected, because that is an
        opportunity where no error happened.

        `_refresh` does NOT run here: per keystroke the rates change in the sixth
        decimal place, and `_refresh` computes a dozen logarithms. Rates are
        refreshed when a counter rises (`learn_pair`, `observe`) - exactly when
        something moves.
        """
        self._open_chars += chars
        self._open_boundaries += limits

    def _include(self) -> None:
        """Fold the pending opportunities into the counters."""
        if self._open_chars:
            for pair in self._per_char:
                pair[1] += self._open_chars
            self._open_chars = 0
        if self._open_boundaries:
            self._per_boundary[1] += self._open_boundaries
            self._open_boundaries = 0

    # -------------------------------------------------------------- Alignment

    def log_align(self, intended: str, typed: str, limit: int = 24) -> float:
        """log P(`typed` | the user meant `intended`) for two whole words.

        The same operations as in the lattice - match, substitution, insertion,
        omission, transposition - applied to a finished word pair instead of the
        search tree. This scores external suggestions (the Windows spell checker)
        with exactly the model that scores our own candidates: a swapped
        neighbouring key is cheap, a distant substitution expensive.

        Case is ignored; grammar decides that, not the channel.
        """
        a, b = intended.lower(), typed.lower()
        if len(a) > limit or len(b) > limit:
            return -1e9
        if a == b:
            return self.log_match * len(a)
        between = self._align_cache.get((a, b))
        if between is not None:
            return between
        neg = -1e9
        # rows[i][j] is the minimum cost of typing a[:i] as b[:j].
        rows = [[neg] * (len(b) + 1) for _ in range(len(a) + 1)]
        rows[0][0] = 0.0
        for j in range(1, len(b) + 1):
            rows[0][j] = rows[0][j - 1] + self.log_ins(b[j - 1], b[j - 2] if j > 1 else "", "")
        for i in range(1, len(a) + 1):
            rows[i][0] = rows[i - 1][0] + self.log_del
            for j in range(1, len(b) + 1):
                ca, cb = a[i - 1], b[j - 1]
                best = rows[i - 1][j - 1] + (self.log_match if ca == cb else self.log_sub(ca, cb))
                cand = rows[i - 1][j] + self.log_del
                if cand > best:
                    best = cand
                cand = rows[i][j - 1] + self.log_ins(cb, a[i - 1] if i else "",
                                                     a[i] if i < len(a) else "")
                if cand > best:
                    best = cand
                if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb and ca != cb:
                    cand = rows[i - 2][j - 2] + self.log_transp
                    if cand > best:
                        best = cand
                rows[i][j] = best
        value = rows[len(a)][len(b)]
        if len(self._align_cache) < 20_000:
            self._align_cache[(a, b)] = value
        return value

    # --------------------------------------------------------------- Saving

    def to_json(self) -> dict:
        self._include()
        prior = {k: v for k, v in _PRIOR.items()}
        return {k: [a - prior[k][0], b - prior[k][1]] for k, (a, b) in self.counts.items()}

    @classmethod
    def from_file(cls, path: Path) -> "Channel":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            counts = {k: (float(v[0]), float(v[1])) for k, v in data.items()}
        except (OSError, ValueError, TypeError, KeyError):
            counts = None
        return cls(counts)
