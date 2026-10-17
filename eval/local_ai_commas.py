"""Commas from the model: P(',') after each word, on sentences with their commas removed.

Every word end of every sentence (commas stripped from the input) gets the
model's probability that a comma comes next. Precision/recall per bound
against the original commas.

usage: python eval/local_ai_commas.py [sentences...]
"""
from __future__ import annotations

import math
import re
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from mora.ai.runtime import LocalAI  # noqa: E402
from mora.engine.channel import Channel  # noqa: E402


def main():
    files = [Path(a) for a in sys.argv[1:]] or [BASE / "eval" / "sentences_en.txt",
                                                 Path("C:/idee/lokal-ki/eval/en_dev.txt")]
    ai = LocalAI(BASE / "mora" / "data" / "dict_en.tsv", Channel())
    ai.start()
    while not ai.ready:
        time.sleep(0.2)
    rows = []
    for f in files:
        for s in [l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]:
            words = s.split(" ")
            plain = []
            for i, w in enumerate(words[:-1]):
                core = w.rstrip(",")
                plain.append(core)
                if not re.search(r"[A-Za-z]$", core):
                    continue
                sc = ai._dist(" ".join(plain))
                rows.append((sc.comma, w.endswith(",")))
    ai.stop()
    total = sum(1 for _, gold in rows if gold)
    print(f"{len(rows)} word ends, {total} with a comma")
    for bound in (0.3, 0.4, 0.5, 0.6, 0.7, 0.8):
        chosen = [g for p, g in rows if p >= bound]
        right = sum(chosen)
        print(f"bound {bound}: set {len(chosen):3d}  right {right:3d}  precision "
              f"{100 * right / max(1, len(chosen)):5.1f} %  recall {100 * right / max(1, total):5.1f} %")


if __name__ == "__main__":
    main()
