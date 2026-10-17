"""Autofill offers on the product code: how many are shown at a bound, how many right.

For every word (index >= 1) of the test sentences and 1..3 typed letters, the
top completion of mora.ai.scorer.Scorer.complete is shown if its confidence
reaches the bound. Compares the honest confidence (mass outside the top-k
counts) with the old one (normalised over the list only).

usage: python eval/local_ai_offers.py
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from mora.ai.runtime import LocalAI  # noqa: E402
from mora.engine.channel import Channel  # noqa: E402

WORD = re.compile(r"[A-Za-z][A-Za-z']*")


def main():
    model = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else None
    ai = LocalAI(BASE / "mora" / "data" / "dict_en.tsv", Channel(), model=model)
    ai.start()
    while not ai.ready:
        time.sleep(0.2)
    sents = [l.strip() for l in (BASE / "eval" / "sentences_en.txt").read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.startswith("#")]
    rows = []
    for s in sents:
        for m in list(WORD.finditer(s))[1:]:
            w = m.group(0)
            sc = ai._dist(s[:m.start()].rstrip())
            for p in (1, 2, 3):
                if len(w) <= p + 1:
                    break
                new = sc.complete(w[:p], n=1)
                rest, sc.rest = sc.rest, 0.0
                old = sc.complete(w[:p], n=1)
                sc.rest = rest
                rows.append((w.lower(), new[0] if new else None, old[0] if old else None))
    ai.stop()
    for name, k in (("honest", 1), ("old", 2)):
        for bound in (0.4, 0.5, 0.6, 0.7):
            shown = [r for r in rows if r[k] is not None and r[k][1] >= bound]
            right = sum(r[k][0] == r[0] for r in shown)
            print(f"{name:6} bound {bound}: shown {100 * len(shown) / len(rows):5.1f} %  "
                  f"right {100 * right / max(1, len(shown)):5.1f} %  wrong offers {len(shown) - right}")


if __name__ == "__main__":
    main()
