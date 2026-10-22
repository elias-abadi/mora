"""Where autofill loses keys, from a --noaccept log (eval/autofill_e2e.py --log).

Per word: the first letter count at which a card showed the right word (any
confidence), and what was on screen before. Groups: right at 0 letters, after
1, 2, 3+, never; the keys left in each group show where the upside is.

usage: python eval/autofill_gaps.py X.jsonl
"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict


def main():
    words = defaultdict(list)
    for line in open(sys.argv[1], encoding="utf-8"):
        e = json.loads(line)
        if not e.get("meta"):
            words[(e["s"], e["w"])].append(e)
    first_ok = Counter()
    keys_left = Counter()
    never_len = Counter()
    kinds_before = Counter()
    examples = defaultdict(list)
    for key in sorted(words):
        evs = sorted(words[key], key=lambda e: e["pos"])
        w = evs[0]["word"]
        hit = None
        for e in evs:
            if e["form"] and e["form"].split()[0] == w:
                hit = e
                break
        if hit is None:
            first_ok["never"] += 1
            keys_left["never"] += len(w)
            never_len[min(len(w), 8)] += 1
            if len(examples["never"]) < 25 and len(w) > 3:
                examples["never"].append((w, [(e["pos"], e["form"], e["p"], e["kind"]) for e in evs[:3]]))
        else:
            g = str(min(hit["pos"], 3))
            first_ok[g] += 1
            keys_left[g] += len(w) - hit["pos"]
            kinds_before[hit["kind"]] += 1
    n = len(words)
    print(f"{n} words")
    for g in ("0", "1", "2", "3", "never"):
        print(f"  right card first at {g:>5}: {first_ok[g]:4d} words ({100 * first_ok[g] / n:4.1f} %)  "
              f"letters still to type then: {keys_left[g]}")
    print("  never, by length:", dict(sorted(never_len.items())))
    print("  kind of the first right card:", dict(kinds_before))
    for w, evs in examples["never"]:
        print("   ", w, evs)


if __name__ == "__main__":
    main()
