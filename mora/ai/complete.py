"""Exact word completion: a small beam search over the model's own tokens.

The scorer (scorer.py) estimates a word the model splits into several tokens as
P(first token | ctx) * P_lexicon(word | first token): the rest of the word comes
from corpus frequency, not from the context ("Werk" -> the most frequent "werk*"
word, whatever the sentence is about), and a word's END is never asked - so the
short reading "Werk" carries the mass of every longer word behind it.

Here the model spells the word itself:

    hypotheses = the tokens consistent with the typed letters
    each step  : ask the model what follows ctx + hypothesis (one cached forward
                 pass): a space/punctuation ends the word (P_end), letters extend it
    a word     : log P(tokens) + log P_end - exact, context-aware, any word

Case variants (" Werk", " werk") are one word: their probabilities add up.
The lexicon is not needed for the ranking (it may still veto unknown words).
"""
from __future__ import annotations

import math
import re
from typing import Optional

from mora.ai.runtime import _prompt

LETTERS = re.compile(r"[A-Za-zÄÖÜäöüß']+")
TOPN = 40          # pieces read per step
import os as _os
# open hypotheses per step: 4 = the server's parallel slots (runtime.SLOTS); 6 needed two
# passes per round - in real time (eval/autofill_e2e.py) 4 saved more keys than 6
BEAM = int(_os.environ.get("MORA_BEAM", "4"))
DEPTH = 4          # expansions per word (pieces after the first)
PRUNE = 9.0        # a hypothesis this far (log) below the best open one is dropped
HEAL_N = 200       # pieces read while the typed letters are not covered yet
HEAL_FROM = 3      # typed letters from which word starts are also seeded from the lexicon
SEED_WORDS = 6     # lexicon words whose first tokens seed the search
STOP_GAP = 3.0     # stop once the best word is e^3 likelier than everything still open
SHALLOW = ((4, 2), (5, 3))   # (beam, depth) after one and after two typed letters


def _lse_all(xs) -> float:
    xs = list(xs)
    m = max(xs)
    return m + math.log(sum(math.exp(x - m) for x in xs))


def _lse(a: float, b: float) -> float:
    if a < b:
        a, b = b, a
    return a + math.log1p(math.exp(b - a))


class Completer:
    def __init__(self, ai) -> None:
        self.ai = ai
        self._cache: dict[str, tuple[int, list[tuple[str, float]]]] = {}
        self._tok: dict[str, Optional[tuple[str, int]]] = {}
        self._piece: dict[tuple[str, int], Optional[float]] = {}
        self.calls = 0

    def next_pieces(self, prompt: str, n: int = TOPN) -> list[tuple[str, float]]:
        hit = self._cache.get(prompt)
        if hit is not None and hit[0] >= n:
            return hit[1]
        r = self.ai._post("/completion", {"prompt": prompt, "n_predict": 1, "n_probs": n,
                                          "temperature": 0, "cache_prompt": True,
                                          "post_sampling_probs": False})
        self.calls += 1
        got = [(x["token"], x["logprob"]) for x in r["completion_probabilities"][0]["top_logprobs"]]
        if len(self._cache) > 4000:
            self._cache.clear()
        self._cache[prompt] = (n, got)
        return got

    def first_token(self, word: str) -> Optional[tuple[str, int]]:
        """The first token of " word" as the tokenizer splits it: (text without the
        space, id), or None if it is the bare space."""
        if word in self._tok:
            return self._tok[word]
        r = self.ai._post("/tokenize", {"content": " " + word, "add_special": False, "with_pieces": True})
        toks = r.get("tokens") or []
        got = None
        if toks and isinstance(toks[0], dict):
            piece = toks[0].get("piece")
            if isinstance(piece, str) and piece.startswith(" ") and len(piece) > 1:
                got = (piece[1:], toks[0].get("id"))
        if len(self._tok) > 4000:
            self._tok.clear()
        self._tok[word] = got
        return got

    def piece_logp(self, prompt: str, pid: int) -> Optional[float]:
        """Exact log P(piece | prompt): the raw softmax (temperature -1), the piece
        forced by its bias (as LocalAI.word_logp)."""
        key = (prompt, pid)
        if key in self._piece:
            return self._piece[key]
        r = self.ai._post("/completion", {"prompt": prompt, "n_predict": 1, "temperature": -1,
                                          "cache_prompt": True, "n_probs": 1, "logit_bias": [[pid, 100]]})
        self.calls += 1
        probs = r.get("completion_probabilities") or []
        lp = probs[0].get("logprob") if probs else None
        if len(self._piece) > 4000:
            self._piece.clear()
        self._piece[key] = lp
        return lp

    def _seeds(self, typed: str) -> list[tuple[str, int]]:
        """Canonical first tokens of the words the user may be typing: of the likeliest
        lexicon words with these letters (in their usual spelling) and of the typed
        letters in both spellings."""
        p = typed.lower()
        forms = [typed]
        if typed[:1].islower():
            forms.append(typed[:1].upper() + typed[1:])
        lex = getattr(self.ai, "lex", None)
        if lex is not None:
            import bisect
            i = bisect.bisect_left(lex.sorted, p)
            j = bisect.bisect_left(lex.sorted, p + "\uffff")
            for w in sorted(lex.sorted[i:min(j, i + 3000)], key=lambda x: -lex.freq[x])[:SEED_WORDS]:
                forms.append(lex.case.get(w, w))
        out = {}
        forms = list(dict.fromkeys(forms))
        for f, ft in zip(forms, self.ai._pool.map(self.first_token, forms)):
            if ft is None or ft[1] is None:
                continue
            fl = ft[0].lower()
            if fl.startswith(p) or p.startswith(fl):
                out[ft[0]] = ft[1]
        return list(out.items())

    def complete(self, ctx: str, typed: str, first: Optional[list[tuple[str, float]]] = None,
                 beam: int = BEAM, depth: int = DEPTH,
                 cased: Optional[dict] = None, publish=None) -> tuple[dict[str, float], float]:
        """{word (lower case): log P(word | ctx)} for words that start with `typed`
        (case-insensitive), and the log mass of what was pruned unexplored.

        `cased`, if given, receives the split the sum hides: {word (lower case):
        {form as the model wrote it: log P}} - " Essen" against " essen" after "wir
        gehen heute" (core.Engine.card_spelling).

        The word starts come from the first list (the 400 likeliest pieces) and, from
        HEAL_FROM letters on, also from the first tokens of the likeliest lexicon words
        and of the typed letters themselves, each scored exactly: "Wasch..." after
        "vergessen, die" is not even among the 8000 likeliest pieces, and continuing
        the typed letters as text puts the model on token boundaries it never saw
        (" Waschmas" + "c" -> "waschmascara")."""
        p = typed.lower()
        base = _prompt(ctx)
        if not p:
            # the word start (mora asks right after the space): every likely next word,
            # spelled out once - each letter then only filters it (completion_near)
            depth = min(depth, 3)
        elif len(p) <= len(SHALLOW):
            # after one or two letters nearly every word start fits: a flatter search
            # (one letter took 326 ms in the median with the full one, 3 threads)
            beam, depth = min(beam, SHALLOW[len(p) - 1][0]), min(depth, SHALLOW[len(p) - 1][1])
        if first is None:
            first = self.next_pieces(base, 400)
        # open hypotheses: written text -> logp
        open_: dict[str, float] = {}
        for t, lp in first:
            if not t.startswith(" "):
                continue
            w = t[1:]
            if not w or not LETTERS.fullmatch(w):
                continue
            wl = w.lower()
            if wl.startswith(p) or (p.startswith(wl) and len(wl) < len(p)):
                open_[w] = _lse(open_[w], lp) if w in open_ else lp
        if len(p) >= HEAL_FROM and LETTERS.fullmatch(typed):
            seeds = [(piece, pid) for piece, pid in self._seeds(typed) if piece not in open_]
            for (piece, _), lp in zip(seeds, self.ai._pool.map(lambda s: self.piece_logp(base, s[1]), seeds)):
                if lp is not None:
                    open_[piece] = lp
        return self._beam(base, p, open_, beam, depth, cased=cased, publish=publish)

    def _beam(self, base: str, p: str, open_: dict[str, float], beam: int, depth: int, first_n: int = 0,
              cased: Optional[dict] = None, publish=None):
        """publish(words, pruned) after every round that found a word (the open
        hypotheses counted into `pruned`); False from it stops the search - a newer
        key waits, and this one's expansions stay cached for it (self.aborted)."""
        first_n = first_n or HEAL_N
        words: dict[str, float] = {}
        pruned = -1e9
        self.aborted = False
        for step in range(depth + 1):
            if step and publish is not None:
                rest = _lse(pruned, _lse_all(open_.values())) if open_ else pruned
                if not publish(words, rest):
                    self.aborted = True
                    break
            if not open_:
                break
            ranked = sorted(open_.items(), key=lambda x: -x[1])
            top = ranked[0][1]
            # no distance pruning in the first round: a likely start (" Was") may die on
            # the next letters while the unlikely one that fits (" Wasch") lives
            keep = [(w, lp) for w, lp in ranked[:beam] if step == 0 or lp >= top - PRUNE]
            for w, lp in ranked[len(keep):]:
                pruned = _lse(pruned, lp)
            prompts = [base + " " + w for w, _ in keep]
            # a hypothesis still short of the typed letters reads deeper: the pieces that
            # fit them may be unlikely ones (" Was" + "ch" after "die")
            ns = [first_n if len(w) < len(p) else TOPN for w, _ in keep]
            nexts = list(self.ai._pool.map(self.next_pieces, prompts, ns))
            open_ = {}
            for (w, lp), nxt in zip(keep, nexts):
                wl = w.lower()
                end = -1e9
                listed = 0.0
                for t, q in nxt:
                    listed += math.exp(q)
                    if t and (t[0].isspace() or not (t[0].isalpha() or t[0] == "'")):
                        if len(wl) >= len(p):
                            end = _lse(end, q)
                        continue
                    if not LETTERS.fullmatch(t):
                        continue
                    nw = w + t
                    nl = nw.lower()
                    if nl.startswith(p) or (p.startswith(nl) and len(nl) < len(p)):
                        v = lp + q
                        open_[nw] = _lse(open_[nw], v) if nw in open_ else v
                if end > -1e9:
                    words[wl] = _lse(words[wl], lp + end) if wl in words else lp + end
                    if cased is not None:
                        forms = cased.setdefault(wl, {})
                        forms[w] = _lse(forms[w], lp + end) if w in forms else lp + end
            # Stop when no open hypothesis can overturn the best word any more: all its
            # longer words together are no likelier than its own prefix.
            if words and open_ and max(words.values()) - STOP_GAP >= _lse_all(open_.values()):
                break
        for w, lp in open_.items():
            pruned = _lse(pruned, lp)
        return words, pruned


def ranked(words: dict[str, float], pruned: float, typed: str, n: int = 3) -> list[tuple[str, float]]:
    """Posterior over the completions (the typed word itself excluded), pruned mass
    counted as 'something else'."""
    low = typed.lower()
    cands = {w: v for w, v in words.items() if w != low and len(w) > len(low)}
    if not cands:
        return []
    tot = sum(math.exp(v) for v in words.values()) + math.exp(pruned)
    out = sorted(cands.items(), key=lambda x: -x[1])[:n]
    return [(w, math.exp(v) / tot) for w, v in out]
