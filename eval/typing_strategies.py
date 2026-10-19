"""Autofill strategies for eval/typing_sim.py (research; the winner moves into mora.ai.scorer)."""
from __future__ import annotations

import math
from functools import lru_cache


def prefix_align(channel, word: str, typed: str) -> float:
    """log P(typed | the user is typing `word`): best alignment of `typed` against a
    prefix of `word` (the rest of the word is simply not typed yet)."""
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


class Fuzzy:
    """Typo-tolerant completion: P(word | ctx) * P(typed | prefix of word)."""

    def __init__(self, lex):
        self.lex = lex
        self._top = {}

    def top_with_prefix(self, p: str, n: int = 6):
        got = self._top.get(p)
        if got is None:
            import bisect
            i = bisect.bisect_left(self.lex.sorted, p)
            j = bisect.bisect_left(self.lex.sorted, p + "￿")
            ws = self.lex.sorted[i:j]
            if len(ws) > 4000:
                ws = ws[:4000]
            got = sorted(ws, key=lambda w: -self.lex.freq[w])[:n]
            self._top[p] = got
        return got

    def candidates(self, sc, typed: str) -> dict:
        p = typed.lower()
        first = {p[0]} | ({p[1]} if len(p) > 1 else set())
        cands: dict[str, float] = {}
        for t, lp in sc.tok.items():
            if t[:1] not in first:
                continue
            if self.lex.known(t) and len(t) >= len(p) - 1:
                cands[t] = max(cands.get(t, -1e9), lp)
            if len(t) >= 2:
                for w in self.top_with_prefix(t):
                    if w not in cands:
                        v = sc.logp(w)
                        if v is not None:
                            cands[w] = v
        # lexicon words that start like the typed text (first token may be shorter)
        for k in range(min(len(p), 4), 1, -1):
            for w in self.top_with_prefix(p[:k], 8):
                if w not in cands:
                    v = sc.logp(w)
                    if v is not None:
                        cands[w] = v
        for w in self.lex.own:
            if w[:1] in first and w not in cands:
                v = sc.logp(w)
                cands[w] = max(v if v is not None else -1e9, sc.floor - 3.0) + 1.5
        return cands

    def rank(self, sc, typed: str, channel, n: int = 3):
        p = typed.lower()
        cands = self.candidates(sc, p)
        if not cands:
            return []
        scored = {}
        exact_align = channel.log_match * len(p)
        for w, lp in cands.items():
            if len(w) < len(p) - 2:
                continue
            al = exact_align if w.startswith(p) else prefix_align(channel, w, p)
            if al < exact_align - 14:
                continue
            scored[w] = lp + al
        if not scored:
            return []
        tot = sum(math.exp(v - exact_align) for v in scored.values())
        ranked = sorted(scored.items(), key=lambda x: -x[1])[:n]
        return [(w, math.exp(v - exact_align) / tot) for w, v in ranked]


def strategies(lex):
    fz = Fuzzy(lex)

    def fuzzy(bound, fix_bound=None, min_typed=1):
        fix_bound = bound if fix_bound is None else fix_bound

        def f(sc, typed, channel, state):
            r = fz.rank(sc, typed, channel, n=1)
            if not r:
                return None
            w, p = r[0]
            p_low = typed.lower()
            fixes = not w.startswith(p_low)
            if fixes and len(typed) < min_typed:
                return None
            if w == p_low:
                return None
            if p >= (fix_bound if fixes else bound):
                return (w, p)
            return None
        return f

    def sticky(bound, keep):
        base = fuzzy(bound, 0.6, 3)

        def f(sc, typed, channel, state):
            got = base(sc, typed, channel, state)
            last = state.get("last")
            if got is None and last is not None:
                r = dict(fz.rank(sc, typed, channel, n=3))
                if r.get(last, 0.0) >= keep and last != typed.lower():
                    got = (last, r[last])
            state["last"] = got[0] if got else None
            return got
        return f

    def gain(bound, min_gain, fix_bound=0.6, expect=None, keep=None):
        """Only cards worth a look: at least `min_gain` letters left to save (a fix
        always counts), optionally expected saving p * letters >= `expect`, and
        optionally hysteresis - a card on screen stays while p >= `keep`."""
        def f(sc, typed, channel, state):
            r = fz.rank(sc, typed, channel, n=3)
            last = state.get("last")
            got = None
            p_low = typed.lower()
            for i, (w, p) in enumerate(r[:1]):
                fixes = not w.startswith(p_low)
                left = len(w) - len(p_low)
                if w == p_low or (fixes and len(typed) < 3):
                    break
                if not fixes and left < min_gain:
                    break
                if p < (fix_bound if fixes else bound):
                    break
                if expect is not None and not fixes and p * left < expect:
                    break
                got = (w, p)
            if got is None and keep is not None and last is not None:
                d = dict(r)
                if d.get(last, 0.0) >= keep and last != p_low and r and r[0][0] == last:
                    got = (last, d[last])
            state["last"] = got[0] if got else None
            return got
        return f

    return {
        "gain2 @0.5": gain(0.5, 2),
        "gain2 @0.4": gain(0.4, 2),
        "gain2 @0.4 E1.5": gain(0.4, 2, expect=1.5),
        "gain2 @0.35 E2": gain(0.35, 2, expect=2.0),
        "gain2 @0.5 keep0.3": gain(0.5, 2, keep=0.3),
        "gain3 @0.4": gain(0.4, 3),
        "fuzzy@0.5": fuzzy(0.5),
        "fuzzy@0.5 fix@0.6 min3": fuzzy(0.5, 0.6, 3),
        "fuzzy@0.5 fix@0.7 min3": fuzzy(0.5, 0.7, 3),
        "fuzzy@0.6 fix@0.7 min3": fuzzy(0.6, 0.7, 3),
        "sticky 0.5/keep0.3": sticky(0.5, 0.3),
    }


# ------------------------------------------------------------------ lookback

def _left_candidates(ai, ctx, typed, decided, n=3):
    sc = ai._dist(ctx)
    t = typed.lower()
    lp, wanted = sc._scored(t, ai.channel, 3)
    rank = sorted(lp, key=lambda c: lp[c] + ai.channel.log_align(c, t), reverse=True)
    out = [decided, t] + [c for c in rank[:n]] + list(wanted[:1])
    if t in ai.lex.forms:
        out += [f for f in ai.lex.forms[t] if f in sc.tok]
    return [c for c in dict.fromkeys(out) if c and (ai.lex.known(c) or c == t)]


def lookback(ai, items, decisions, margins=(0.0, 1.0, 2.0, 3.0), gate="all"):
    """Re-decide word j once word j+1 is there: left score + log P(next word | ..., c)."""
    import time as _t
    rows = []
    t0 = _t.perf_counter()
    calls = 0
    for k, it in enumerate(items):
        prev = it["prev"]
        if prev is None:
            continue
        j = k - 1
        typed, decided, want = prev["typed"], decisions[j], prev["w"].lower()
        nxt = decisions[k]
        unknown = not ai.lex.known(typed.lower())
        if gate == "suspect" and not (unknown or decided != typed.lower() or typed.lower() in ai.lex.forms):
            continue
        cands = _left_candidates(ai, prev["ctx"], typed, decided)
        if len(cands) < 2:
            continue
        sc = {}
        for c in cands:
            left = ai.word_logp(prev["ctx"], c) + ai.channel.log_align(c, typed.lower())
            if c == typed.lower() and unknown:
                left -= 0.0      # the exact score already prices an unknown word
            right = ai.word_logp(prev["ctx"] + " " + c, nxt)
            calls += 2
            sc[c] = (left, right)
        rows.append((decided, want, sc, typed))
    ms = 1000 * (_t.perf_counter() - t0) / max(1, len(rows))
    out = {"checked": len(rows), "ms_per_check": round(ms), "calls_per_check": round(calls / max(1, len(rows)), 1)}
    for m in margins:
        fixed = broken = changed = 0
        for decided, want, sc, typed in rows:
            tot = {c: l + r for c, (l, r) in sc.items()}
            best = max(tot, key=tot.get)
            if best != decided and tot[best] - tot.get(decided, -1e9) >= m:
                changed += 1
                if best == want and decided != want:
                    fixed += 1
                elif decided == want:
                    broken += 1
        out[f"m{m}"] = {"changed": changed, "fixed": fixed, "broken": broken}
    out["wrong_before"] = sum(1 for d, w, _, _ in rows if d != w)
    return out
