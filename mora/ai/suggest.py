"""Typo-tolerant autofill and the second look at the previous word.

Autofill used to complete only what was typed letter for letter: one typo in
the first letters ("recie") and the card was gone - or showed a wrong word -
right when it would help most. Here a word is scored by

    P(word | ctx) * P(typed | the user is typing the start of word)

with mora's typing channel (Channel) for the second factor, so "recie" still
offers "receive" and Tab writes it correctly.

Measured with eval/typing_sim.py (simulated typist, 5 % typos per letter):
same keys saved as the exact completion, a quarter to a third fewer wrong cards,
and typos repaired by Tab before the word is finished.

The second look (`second_look`) decides a finished word again once the next one
is there: left score + log P(next word | ..., candidate). "ths is" -> "this",
"What do you" keeps "do". Only for suspicious words (unknown, already changed,
or a verb form), in the background.
"""
from __future__ import annotations

import bisect
import math
import os
from typing import Optional

# Display rule (eval/typing_sim.py, en_dev tuned, sentences_en tested)
BOUND = 0.45         # confidence for a completion (0.5: 1.2 points less saved on clean text)
FIX_BOUND = 0.7      # a card that also repairs a typo must be surer
FIX_MIN_TYPED = 3    # and needs three letters typed
MIN_GAIN = 1         # letters a completion must save at least (2 cost 3 points of saving)
# After one or two letters a card below 0.5 was right 43 % of the time (eval/autofill_replay.py,
# English, real time, 24 October): 0.5 there = 22 % fewer wrong cards for 1.1 points of saving.
EARLY_BOUND = float(os.environ.get("MORA_EARLY_BOUND", "0.5"))   # 0.45 = as before
EARLY_TYPED = 2
# Every candidate whose prefix needs more typos than this (log scale) is dropped.
ALIGN_SPAN = 14.0
# The second look changes a word only if the new reading is this much likelier.
SECOND_MARGIN = 1.0


def prefix_align(channel, word: str, typed: str) -> float:
    """log P(typed | the user is typing `word`): best alignment of `typed` against
    a prefix of `word` (the rest of the word is simply not typed yet)."""
    a, b = word, typed
    n = len(b)
    top = min(len(a), n + 2)
    neg = -1e9
    prev = [0.0] + [neg] * n
    for j in range(1, n + 1):
        prev[j] = prev[j - 1] + channel.log_ins(b[j - 1], b[j - 2] if j > 1 else "", "")
    rows = [prev]
    best = prev[n] if n <= 2 else neg
    for i in range(1, top + 1):
        cur = [rows[-1][0] + channel.log_del] + [neg] * n
        ca = a[i - 1]
        for j in range(1, n + 1):
            cb = b[j - 1]
            v = rows[-1][j - 1] + (channel.log_match if ca == cb else channel.log_sub(ca, cb))
            d = rows[-1][j] + channel.log_del
            if d > v:
                v = d
            ins = cur[j - 1] + channel.log_ins(cb, ca, a[i] if i < len(a) else "")
            if ins > v:
                v = ins
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb and ca != cb:
                tr = rows[-2][j - 2] + channel.log_transp
                if tr > v:
                    v = tr
            cur[j] = v
        rows.append(cur)
        if i >= n - 2 and cur[n] > best:
            best = cur[n]
    return best


def _top_with_prefix(lex, p: str, n: int) -> list[str]:
    cache = lex.__dict__.setdefault("_top_prefix", {})
    key = (p, n)
    got = cache.get(key)
    if got is None:
        i = bisect.bisect_left(lex.sorted, p)
        j = bisect.bisect_left(lex.sorted, p + "￿")
        ws = lex.sorted[i:min(j, i + 4000)]
        got = sorted(ws, key=lambda w: -lex.freq[w])[:n]
        if len(cache) > 50_000:
            cache.clear()
        cache[key] = got
    return got


def _candidates(sc, lex, p: str) -> dict[str, float]:
    first = {p[0]} | ({p[1]} if len(p) > 1 else set())
    cands: dict[str, float] = {}
    for t, lp in sc.tok.items():
        if t[:1] not in first:
            continue
        if lex.known(t) and len(t) >= len(p) - 1:
            cands[t] = max(cands.get(t, -1e9), lp)
        if len(t) >= 2:
            for w in _top_with_prefix(lex, t, 6):
                if w not in cands:
                    v = sc.logp(w)
                    if v is not None:
                        cands[w] = v
    # lexicon words that start like the typed text (their first token may be shorter)
    for k in range(min(len(p), 4), 1, -1):
        for w in _top_with_prefix(lex, p[:k], 8):
            if w not in cands:
                v = sc.logp(w)
                if v is not None:
                    cands[w] = v
    # words the model scored exactly in this context win over every estimate
    for w, lp in getattr(sc, "exact", {}).items():
        if w[:1] in first:
            cands[w] = lp
    from mora.ai.scorer import OWN_BONUS, OWN_FLOOR_GAP
    for w in lex.own:
        if w[:1] in first and w not in cands:
            v = sc.logp(w)
            cands[w] = max(v if v is not None else -1e9, sc.floor - OWN_FLOOR_GAP) + OWN_BONUS
    return cands


def rank(sc, typed: str, channel, lex, n: int = 3) -> list[tuple[str, float]]:
    """The likeliest words the user is typing, with posterior probabilities."""
    p = typed.lower()
    if not p:
        return []
    cands = _candidates(sc, lex, p)
    exact = channel.log_match * len(p)
    scored = {}
    for w, lp in cands.items():
        if len(w) < len(p) - 2:
            continue
        al = exact if w.startswith(p) else prefix_align(channel, w, p)
        if al < exact - ALIGN_SPAN:
            continue
        scored[w] = lp + al - exact
    if not scored:
        return []
    tot = sum(math.exp(v) for v in scored.values())
    ranked = sorted(scored.items(), key=lambda x: -x[1])[:n]
    return [(w, math.exp(v) / tot) for w, v in ranked]


def offer(sc, typed: str, channel, lex, bound: Optional[float] = None) -> Optional[tuple[str, float, bool]]:
    """The card for the word being typed: (word, p, repairs a typo) or None."""
    low = typed.lower()
    # The typed letters may be a word themselves ("mach", "geh"): then the card
    # offers the likeliest longer word ("mache", "gehst"), not nothing.
    r = [(w, p) for w, p in rank(sc, typed, channel, lex, n=3) if w != low]
    if not r:
        return None
    w, p = r[0]
    fixes = not w.startswith(low)
    if fixes:
        if len(typed) < FIX_MIN_TYPED or p < FIX_BOUND:
            return None
    elif len(w) - len(low) < MIN_GAIN or p < (bound if bound is not None else
                                                EARLY_BOUND if len(typed) <= EARLY_TYPED else BOUND):
        return None
    return w, p, fixes


# --------------------------------------------------------------- second look

def suspicious(lex, typed: str, decided: str) -> bool:
    t = typed.lower()
    return (not lex.known(t)) or decided != t or t in lex.forms


def _left_candidates(ai, ctx: str, typed: str, decided: str, n: int = 3) -> list[str]:
    sc = ai._dist(ctx)
    t = typed.lower()
    lp, wanted = sc._scored(t, ai.channel, 3)
    order = sorted(lp, key=lambda c: lp[c] + ai.channel.log_align(c, t), reverse=True)
    out = [decided, t] + order[:n] + list(wanted[:1])
    if t in ai.lex.forms:
        out += [f for f in ai.lex.forms[t] if f in sc.tok]
    return [c for c in dict.fromkeys(out) if c and (ai.lex.known(c) or c == t)]


def second_look(ai, ctx: str, typed: str, decided: str, nxt: str,
                margin: float = SECOND_MARGIN) -> str:
    """The word to keep for `typed` (lower case) now that `nxt` follows it."""
    decided = (decided or typed).lower()
    if not nxt or not suspicious(ai.lex, typed, decided) or ai.lex.is_own(typed.lower()):
        return decided
    cands = _left_candidates(ai, ctx, typed, decided)
    if len(cands) < 2:
        return decided
    t = typed.lower()
    nxt = nxt.lower()
    words = list(cands)
    left = list(ai._pool.map(lambda c: ai.word_logp(ctx, c), words))
    right = list(ai._pool.map(lambda c: ai.word_logp((ctx + " " + c).strip(), nxt), words))
    total = {c: l + ai.channel.log_align(c, t) + r for c, l, r in zip(words, left, right)}
    best = max(total, key=total.get)
    if best != decided and total[best] - total.get(decided, -1e9) >= margin:
        return best
    return decided
