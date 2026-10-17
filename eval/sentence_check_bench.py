"""Sentence check on finished sentences: what typing left, what the check fixes.

1. Each test sentence is corrupted (typos, missing commas, lowercase start,
   grammar cases) and typed through mora's own engine - the text as it stands
   on screen after typing.
2. The repair model (mora-v2) looks at the sentence; only safe edits survive
   (mora.ai.sentence.safe_edits).
Reported: errors before/after the check, sentences made worse, and clean
sentences that were changed at all (should be ~0).

usage: python eval/sentence_check_bench.py [--lang en] [--n 50]
"""
from __future__ import annotations

import difflib
import random
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from eval.local_editor_bench import GRAMMAR, errors, replay  # noqa: E402
from eval.noise import NoiseModel  # noqa: E402
from mora.ai.editor import LocalEditor  # noqa: E402
from mora.ai.sentence import safe_edits  # noqa: E402


def main():
    lang = sys.argv[sys.argv.index("--lang") + 1] if "--lang" in sys.argv else "en"
    n = int(sys.argv[sys.argv.index("--n") + 1]) if "--n" in sys.argv else 50
    sents = [l.strip() for l in (BASE / "eval" / f"sentences_{lang}.txt").read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.startswith("#")][:n]
    rng = random.Random(11)
    nm = NoiseModel(seed=11, per_char=0.03, case_omit=0.0, comma_omit=1.0, space_omit=0.0)
    noisy_cases = []
    for s in sents:
        t = nm.corrupt(s)
        if rng.random() < 0.4:
            t = t[:1].lower() + t[1:]
        noisy_cases.append((t, s))
    noisy_cases += GRAMMAR[lang]
    ed = LocalEditor()
    ed.endpoint()
    before = after = worse = 0
    secs = []
    shown = []
    for noisy, gold in noisy_cases:
        typed = replay(noisy, lang)
        t = time.perf_counter()
        fixed = safe_edits(typed, ed.revise(typed))
        secs.append(time.perf_counter() - t)
        eb, ea = errors(typed, gold), errors(fixed, gold)
        before += eb
        after += ea
        worse += ea > eb
        if fixed != typed and len(shown) < 12:
            shown.append((typed, fixed, gold))
    changed_clean = 0
    for s in sents:
        if safe_edits(s, ed.revise(s)) != s:
            changed_clean += 1
    ed.stop()
    secs.sort()
    print(f"{lang}: errors left after typing {before} -> after sentence check {after}  "
          f"made worse {worse}/{len(noisy_cases)}  clean sentences changed {changed_clean}/{len(sents)}  "
          f"median {1000 * secs[len(secs) // 2]:.0f} ms")
    for typed, fixed, gold in shown:
        print(f"   TYPED {typed}\n   CHECK {fixed}\n   GOLD  {gold}")


if __name__ == "__main__":
    main()
