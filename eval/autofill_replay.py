"""Display bounds from a real-time log: which cards would a bound have shown?

eval/autofill_e2e.py --noaccept --log X.jsonl types every word in full and logs
the card on screen before each key, with the model's confidence p, where it came
from (kind) and how many letters were typed. Every display rule can then be
replayed on the same log: the typist takes the first shown card whose first word
is the word meant (Tab = one key for the rest of the word and the space), and a
shown card with another word counts as wrong once per word and form.

This is an estimate (taking a card early changes what the model computes next,
and phrases are only followed one word ahead); confirm a chosen rule with a real
eval/autofill_e2e.py run.

usage: python eval/autofill_replay.py X.jsonl [--grid]
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict


def load(path):
    words = defaultdict(list)          # (sentence, word) -> events
    meta = {}
    for line in open(path, encoding="utf-8"):
        e = json.loads(line)
        if e.get("meta"):
            meta = e
            continue
        words[(e["s"], e["w"])].append(e)
    return words, meta


def replay(words, chars, rule):
    """rule(event) -> bool. Returns (saved %, wrong cards per 100 words, taken)."""
    saved = wrong = taken = 0
    carried = {}                       # (s, w) -> True: taken as the rest of a phrase
    for key in sorted(words):
        evs = sorted(words[key], key=lambda e: e["pos"])
        if not evs:
            continue
        word = evs[0]["word"]
        if carried.get(key):
            saved += len(word) + 1 - 1
            taken += 1
            continue
        seen = set()
        for e in evs:
            if e.get("form") is None or not rule(e):
                continue
            first = e["form"].split()[0] if e["form"].split() else ""
            if first == word:
                saved += len(word) - e["pos"]          # letters + space typed, minus the Tab
                taken += 1
                nxt = e.get("next") or []
                more = e["form"].split()[1:]
                for k, w in enumerate(more):
                    if k < len(nxt) and nxt[k] == w:
                        carried[(key[0], key[1] + 1 + k)] = True
                    else:
                        break
                break
            if first.lower() != word.lower() and first not in seen:
                seen.add(first)
                wrong += 1
    n = len(words)
    return 100 * saved / max(1, chars), 100 * wrong / max(1, n), taken


def main():
    path = sys.argv[1]
    words, meta = load(path)
    chars = meta.get("chars") or sum(len(v[0]["word"]) + 1 for v in words.values())
    print(f"{path}: {len(words)} words, {chars} chars")
    kinds = sorted({e.get("kind") for v in words.values() for e in v if e.get("kind")})
    print("kinds:", kinds)
    # calibration: shown p against right, per kind and letters typed (0, 1, 2, 3+)
    cal = defaultdict(lambda: [0, 0])
    for v in words.values():
        for e in v:
            if e.get("form") is None:
                continue
            ok = (e["form"].split() or [""])[0] == e["word"]
            b = (e.get("kind"), min(e["pos"], 3), min(9, int(10 * e["p"])))
            cal[b][0] += 1
            cal[b][1] += ok
    print("calibration (kind, letters, p decile): shown, right %")
    for b in sorted(cal, key=lambda x: (str(x[0]), x[1], x[2])):
        n, ok = cal[b]
        if n >= 5:
            print(f"  {b}: {n:4d}  {100 * ok / n:5.1f} %")
    base = replay(words, chars, lambda e: True)
    print(f"everything shown: saved {base[0]:.1f} %  wrong {base[1]:.1f}/100w  taken {base[2]}")
    if "--grid" in sys.argv:
        for t0 in (0.3, 0.4, 0.5, 0.6, 0.7, 0.8):
            for t1 in (0.2, 0.3, 0.4, 0.5, 0.6):
                for t3 in (0.2, 0.3, 0.45, 0.6):
                    rule = (lambda a, b, c: lambda e: e["p"] >= (a if e["pos"] == 0 else b if e["pos"] <= 2 else c))(t0, t1, t3)
                    s, w, t = replay(words, chars, rule)
                    print(f"  card>={t0:.2f} 1-2>={t1:.2f} 3+>={t3:.2f}: saved {s:5.1f} %  wrong {w:5.1f}  taken {t}")


if __name__ == "__main__":
    main()
