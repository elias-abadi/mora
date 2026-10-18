"""Sentence check on real typed English: held-out teacher pairs (never trained on).

The pairs come from lokal-ki/train/data/v3/holdout.jsonl - real messages
(WildChat, OpenAssistant) and their minimal correction by the teacher model.
Each source goes straight to the repair model; only safe edits survive
(mora.ai.sentence.safe_edits). The engine replay is left out on purpose: this
measures the model on the real error distribution, not mora's typing rules.

Reported: word errors before/after, texts made worse, texts fixed completely,
and correct texts (src == tgt) that were changed at all - the number that
must stay at 0.

usage: MORA_LOCAL_EDITOR_MODEL=<gguf> python eval/teacher_holdout_bench.py [--n 300] [--show 10]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from eval.local_editor_bench import errors  # noqa: E402
from mora.ai.editor import LocalEditor  # noqa: E402
from mora.ai.sentence import safe_edits  # noqa: E402

HOLDOUT = Path("C:/idee/lokal-ki/train/data/v3/holdout.jsonl")


def main():
    n = int(sys.argv[sys.argv.index("--n") + 1]) if "--n" in sys.argv else 300
    show = int(sys.argv[sys.argv.index("--show") + 1]) if "--show" in sys.argv else 10
    pairs = [json.loads(l) for l in open(HOLDOUT, encoding="utf-8")][:n]
    ed = LocalEditor()
    ed.endpoint()
    before = after = worse = fixed_all = clean = clean_changed = clean_first_only = 0
    secs, bad, outs = [], [], []
    for p in pairs:
        src, gold = p["src"], p["tgt"]
        t = time.perf_counter()
        out = safe_edits(src, ed.revise(src))
        secs.append(time.perf_counter() - t)
        outs.append(out)
        eb, ea = errors(src, gold), errors(out, gold)
        before += eb
        after += ea
        if src == gold:
            clean += 1
            if out != src:
                clean_changed += 1
                # the teacher keeps a lowercase first letter now and then; count that apart
                clean_first_only += out[:1].lower() + out[1:] == src[:1].lower() + src[1:]
                bad.append(("CLEAN", src, out, gold))
        else:
            fixed_all += ea == 0
            if ea > eb:
                worse += 1
                bad.append(("WORSE", src, out, gold))
    ed.stop()
    if "--dump" in sys.argv:                          # every output, for comparing two models
        with open(sys.argv[sys.argv.index("--dump") + 1], "w", encoding="utf-8") as f:
            for p, o in zip(pairs, outs):
                f.write(json.dumps({"src": p["src"], "tgt": p["tgt"], "out": o}, ensure_ascii=False) + "\n")
    secs.sort()
    print(f"model {ed.model}: word errors {before} -> {after}  fixed completely {fixed_all}/{len(pairs) - clean}  "
          f"made worse {worse}  correct texts changed {clean_changed}/{clean} "
          f"(only the first letter: {clean_first_only})  "
          f"median {1000 * secs[len(secs) // 2]:.0f} ms")
    for kind, src, out, gold in bad[:show]:
        print(f"   {kind}\n   SRC  {src}\n   OUT  {out}\n   GOLD {gold}")


if __name__ == "__main__":
    main()
