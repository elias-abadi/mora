"""Show the exact completion step by step for one sentence and word.

usage: python eval/debug_complete.py "Die Waschmaschine ist kaputt." Waschmaschine [--model x.gguf]
"""
from __future__ import annotations

import math
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from mora.ai.complete import Completer, ranked  # noqa: E402
from mora.ai.runtime import LocalAI  # noqa: E402
from mora.engine.channel import Channel  # noqa: E402


def main():
    a = sys.argv
    s, w = a[1], a[2]
    model = a[a.index("--model") + 1] if "--model" in a else "mora-v2-q8_0.gguf"
    lang = a[a.index("--lang") + 1] if "--lang" in a else "de"
    ai = LocalAI(BASE / "mora" / "data" / f"dict_{lang}.tsv", Channel(), model=model, threads=4)
    ai.start()
    while not ai.ready:
        time.sleep(0.2)
    c = Completer(ai)
    ctx = s[:s.index(w)].rstrip()
    first = c.next_pieces(ctx, 400)
    print("ctx:", repr(ctx))
    print("top pieces:", [(t, round(math.exp(lp), 3)) for t, lp in first[:12]])
    for k in range(1, len(w) + 1):
        found, pruned = c.complete(ctx, w[:k], first=first)
        r = ranked(found, pruned, w[:k], n=4)
        print(f"{w[:k]:14s} pruned {math.exp(pruned):.3f}  ", [(x, round(p, 2)) for x, p in r],
              " known:", ai.lex.known(w))
    ai.stop()


if __name__ == "__main__":
    main()
