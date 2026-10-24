"""The shortcut revision on held-out teacher pairs (lokal-ki/train/data/r1/holdout.jsonl).

Real typed English (WildChat) with the refine teacher's revision as reference,
never trained on. Each text goes through AiImprover.improve with the given
model (mora's real pipeline: engine, model, meaning guard). Reported:
  gain     similarity to the reference minus that of the typed text (character
           similarity, mean; positive = closer to the reference than typed)
  worse    revisions further from the reference than the typed text
  exact    revisions identical to the reference
  kept     texts returned unchanged
  s/text   median seconds

usage: python eval/refine_holdout.py [model.gguf] [--n 150] [--show 10]
"""
from __future__ import annotations

import difflib
import json
import logging
import statistics
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from mora.ai.editor import REWRITE_MODEL, LocalEditor  # noqa: E402
from mora.ai_improver import AiError, AiImprover  # noqa: E402

HOLDOUT = Path("C:/idee/lokal-ki/train/data/r1/holdout.jsonl")


def sim(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def main(argv: list[str]) -> None:
    logging.basicConfig(level=logging.WARNING)
    model = next((a for a in argv if a.endswith(".gguf")), REWRITE_MODEL)
    n = int(argv[argv.index("--n") + 1]) if "--n" in argv else 150
    show = int(argv[argv.index("--show") + 1]) if "--show" in argv else 10
    pairs = [json.loads(l) for l in open(HOLDOUT, encoding="utf-8")][:n]
    editor = LocalEditor(model=model, threads=8)
    settings = {"ai_backend": "local", "language": "en"}

    class _Local:
        ready = True

    ai = AiImprover(Path(tempfile.mkdtemp()), get_setting=settings.get)
    ai.local, ai.editor = _Local(), editor
    editor.endpoint()
    closed, exact, kept, times, rows = [], 0, 0, [], []
    try:
        for p in pairs:
            src, ref = p["src"], p["tgt"]
            t = time.perf_counter()
            try:
                out = ai.improve(src)
            except AiError:
                out = src
            times.append(time.perf_counter() - t)
            base, got = sim(src, ref), sim(out, ref)
            closed.append(got - base)
            exact += out == ref
            kept += out == src
            rows.append((closed[-1], src, ref, out))
    finally:
        editor.stop()
    for c, src, ref, out in sorted(rows)[:show]:          # the worst first
        print(f"  [{c:+.2f}] typed: {src}\n          ref:   {ref}\n          got:   {out}\n")
    worse = sum(c < -0.01 for c in closed)
    print(f"{model}: gain {statistics.mean(closed):+.3f}  worse {worse}  exact {exact}/{len(pairs)}  kept {kept}  "
          f"median {statistics.median(times):.2f} s")


if __name__ == "__main__":
    main(sys.argv[1:])
