"""Run the held-out English cases without modifying the German harness."""
from __future__ import annotations

import sys
import time
from collections import defaultdict
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.path.insert(0, str(BASE))
from mora.engine.core import DEFAULTS, Engine
from eval.cases import load_cases, run_case
from mora.win.spelling_win import SpellingWorker


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    values = dict(DEFAULTS, language="en")
    sp = SpellingWorker("en")
    sp.ready.wait(5)
    engine = Engine(DATA, language="en", get_setting=values.get,
                    load_personal=False, spelling=sp)
    def warm(text):
        for word in text.replace(",", " ").replace(".", " ").split():
            for _ in range(60):
                if sp.lookup(word) is not None:
                    break
                time.sleep(0.01)
    per = defaultdict(lambda: [0, 0])
    try:
        for typed, wanted, kind in load_cases(BASE / "eval/cases_en.tsv"):
            engine.recent.reset()
            got = run_case(engine, typed, warm)
            per[kind][0] += got == wanted
            per[kind][1] += 1
            if got != wanted:
                print(f"FAIL [{kind}] {typed!r} -> {got!r}; expected {wanted!r}", flush=True)
        for kind, (ok, total) in sorted(per.items()):
            print(f"{kind}: {ok}/{total}")
        return int(any(ok != total for ok, total in per.values()))
    finally:
        sp.close()


if __name__ == "__main__":
    raise SystemExit(main())
