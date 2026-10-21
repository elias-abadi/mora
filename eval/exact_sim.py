"""Autofill: lexicon-estimated completion (suggest.offer) against the model spelling
the word itself (mora.ai.complete). Clean typing, clean left context.

Simulated user: at each word start the next-word card (same for all variants),
then letter by letter; Tab as soon as the card shows the intended word.
Reported: keys saved, wrong cards per 100 words, model calls per word.

usage: python eval/exact_sim.py --lang de|en [--n 60] [--model x.gguf]
"""
from __future__ import annotations

import json
import math
import re
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from mora.ai import suggest  # noqa: E402
from mora.ai.complete import Completer, ranked  # noqa: E402
from mora.ai.runtime import LocalAI  # noqa: E402
from mora.engine.channel import Channel  # noqa: E402

WORD = re.compile(r"[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß']*")


def sentences(path: Path) -> list[str]:
    return [l.strip() for l in path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]


def main():
    a = sys.argv
    lang = a[a.index("--lang") + 1] if "--lang" in a else "en"
    n = int(a[a.index("--n") + 1]) if "--n" in a else 60
    model = a[a.index("--model") + 1] if "--model" in a else ("mora-v2-q8_0.gguf" if lang == "de" else None)
    bounds = [float(x) for x in (a[a.index("--bounds") + 1].split(",") if "--bounds" in a else ["0.45"])]
    ai = LocalAI(BASE / "mora" / "data" / f"dict_{lang}.tsv", Channel(), model=model, threads=4)
    ai.lang = lang
    ai.start()
    while not ai.ready:
        time.sleep(0.2)
    comp = Completer(ai)
    sents = sentences(BASE / "eval" / f"sentences_{lang}.txt")[:n]
    variants = ["lex"] + [f"exact@{b}" for b in bounds] + [f"exact+lexveto@{b}" for b in bounds] + [f"exact,oldcard@{b}" for b in bounds]
    res = {v: {"keys": 0, "chars": 0, "wrong": 0} for v in variants}
    misses = []
    t0 = time.perf_counter()
    n_words = 0
    for s in sents:
        words = [m.group(0) for m in WORD.finditer(s)]
        starts = [m.start() for m in WORD.finditer(s)]
        for i, w in enumerate(words):
            n_words += 1
            if i == 0:
                for v in variants:
                    res[v]["keys"] += len(w) + 1
                    res[v]["chars"] += len(w) + 1
                continue
            ctx = s[:starts[i]].rstrip()
            sc = ai._dist(ctx)
            first = comp.next_pieces(ctx if ctx.strip() else "\n", 400)
            want = w.lower()
            top = sc.words()
            card0 = top[0][0] if top and math.exp(top[0][1]) >= 0.5 else None
            # exact variants: the next-word card is a whole word with its end, too
            f0, pr0 = comp.complete(ctx, "", first=first)
            r0 = [(x, p) for x, p in ranked(f0, pr0, "", n=3) if ai.lex.known(x)]
            card0x = r0[0][0] if r0 and r0[0][1] >= 0.5 else None
            per = {v: None for v in variants}
            shown = {v: (card0 if v == "lex" or "oldcard" in v else card0x) for v in variants}
            wrong = {v: (1 if shown[v] and shown[v] != want else 0) for v in variants}
            for v in variants:
                if shown[v] == want:
                    per[v] = 0
            for k in range(1, len(w) + 1):
                if all(per[v] is not None for v in variants):
                    break
                typed = w[:k]
                cards = {}
                if per["lex"] is None:
                    o = suggest.offer(sc, typed, ai.channel, ai.lex, bound=0.45)
                    cards["lex"] = o[0] if o else None
                if any(per[v] is None for v in variants if v != "lex"):
                    found, pruned = comp.complete(ctx, typed, first=first)
                    r = ranked(found, pruned, typed, n=3)
                    rv = [(x, p) for x, p in r if ai.lex.known(x)]
                    for b in bounds:
                        cards[f"exact@{b}"] = r[0][0] if r and r[0][1] >= b else None
                        cards[f"exact+lexveto@{b}"] = rv[0][0] if rv and rv[0][1] >= b else None
                        cards[f"exact,oldcard@{b}"] = rv[0][0] if rv and rv[0][1] >= b else None
                for v, c in cards.items():
                    if per[v] is not None:
                        continue
                    if c == want:
                        per[v] = k
                    elif c is not None and c != shown[v]:
                        wrong[v] += 1
                    shown[v] = c
            for v in variants:
                k = per[v]
                res[v]["keys"] += (k + 1) if k is not None else len(w) + 1
                res[v]["chars"] += len(w) + 1
                res[v]["wrong"] += wrong[v]
            if per["lex"] is None and per[f"exact@{bounds[0]}"] is None and len(w) >= 5:
                misses.append(w)
    dt = time.perf_counter() - t0
    print(f"lang={lang} model={ai.model} sentences={len(sents)} words={n_words} ({dt:.0f} s, "
          f"{comp.calls / max(1, n_words):.1f} completer calls/word)")
    for v, r in res.items():
        print(f"{v:22s} saved {100 * (1 - r['keys'] / r['chars']):5.1f} %   wrong/100w {100 * r['wrong'] / n_words:5.1f}")
    print("long words never offered:", " ".join(misses[:40]))
    ai.stop()


if __name__ == "__main__":
    main()
