"""How long the exact completion takes per key, as the product calls it.

Each word of the sentences is typed letter by letter; per key LocalAI._dist (cached
after the first letter) and LocalAI._complete run in order, like the worker does.
Reported: ms per key (median, p90, max) and model calls per key.

usage: python eval/complete_latency.py --lang de [--n 20] [--threads 3] [--model x.gguf]
"""
from __future__ import annotations

import re
import statistics
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from mora.ai.runtime import LocalAI  # noqa: E402
from mora.engine.channel import Channel  # noqa: E402

WORD = re.compile(r"[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß']*")


def main():
    a = sys.argv
    get = lambda k, d: type(d)(a[a.index(k) + 1]) if k in a else d
    lang, n, threads = get("--lang", "de"), get("--n", 20), get("--threads", 3 if get("--lang", "de") == "de" else 2)
    model = get("--model", "mora-v2-q8_0.gguf" if lang == "de" else "")
    ai = LocalAI(BASE / "mora" / "data" / f"dict_{lang}.tsv", Channel(), model=model or None, threads=threads)
    ai.lang = lang
    ai.start()
    while not ai.ready:
        time.sleep(0.2)
    sents = [l.strip() for l in (BASE / "eval" / f"sentences_{lang}.txt").read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.startswith("#")][-n:]
    ms_key, ms_dist, calls = [], [], []
    by_k: dict[int, list[float]] = {}
    for s in sents:
        for m in list(WORD.finditer(s))[1:]:
            ctx = s[:m.start()].rstrip()
            w = m.group(0)
            for k in range(1, len(w) + 1):
                c0 = ai.completer.calls if ai.completer else 0
                t = time.perf_counter()
                d0 = time.perf_counter()
                ai._dist(ctx)
                d1 = time.perf_counter()
                ai._complete(ctx, w[:k])
                ms_key.append(1000 * (time.perf_counter() - t))
                by_k.setdefault(min(k, 6), []).append(ms_key[-1])
                if k == 1:
                    ms_dist.append(1000 * (d1 - d0))
                calls.append(ai.completer.calls - c0)
    q = statistics.quantiles(ms_key, n=10)
    print(f"lang={lang} model={ai.model} threads={threads} keys={len(ms_key)}")
    print(f"ms per key: median {statistics.median(ms_key):.0f}  p90 {q[8]:.0f}  max {max(ms_key):.0f}   "
          f"(first letter incl. distribution {statistics.median(ms_dist):.0f} ms for the distribution)")
    print(f"model calls per key: {sum(calls) / len(calls):.2f}")
    for k, v in sorted(by_k.items()):
        print(f"  letter {k}{'+' if k == 6 else ' '}: median {statistics.median(v):4.0f}  "
              f"p90 {sorted(v)[int(.9 * len(v))]:4.0f} ms  (n={len(v)})")
    ai.stop()


if __name__ == "__main__":
    main()
