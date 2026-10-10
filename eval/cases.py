'Regression cases collected from real use. Type each sentence character by character, warm asynchronous spelling first, and compare the visible result with its expected text.'
from __future__ import annotations

import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.path.insert(0, str(BASE))

from mora.engine.core import Engine
from mora.settings import DEFAULTS as SETTINGS_DEFAULTS  # noqa: E402


def load_cases(path: Path = BASE / "eval" / "cases_de.tsv"):
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        typed, wanted, category = line.split("\t")
        out.append((typed, wanted, category))
    return out


def build_engine(spelling: bool = True):
    cfg = dict(SETTINGS_DEFAULTS, language="de")
    sp = None
    if spelling:
        try:
            from mora.win.spelling_win import SpellingWorker
            sp = SpellingWorker(str(cfg.get("language", "de")))
            sp.ready.wait(5)
        except Exception:
            sp = None
    return Engine(DATA, language=str(cfg.get("language", "de")), get_setting=cfg.get,
                  load_personal=False, spelling=sp), sp


def run_case(engine, typed: str, warm) -> str:
    'Type a sentence character by character and return the visible document.'
    warm(typed)
    # Simulate mid-paragraph input: the user's initial casing is retained so each fixture does
    # not also measure sentence-start capitalization.
    engine.reset(start_certain=False, clean_start=True)
    doc = ""
    for ch in typed + " ":
        for action in engine.key(ch):
            if action[0] == "edit":
                back, text = action[1], action[2]
                doc = doc[:-back] if back else doc
                doc += text
        doc += ch
    return doc.strip()


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    show_ = "--shown" in sys.argv
    engine, sp = build_engine()

    def warm(sentence: str) -> None:
        'Wait for asynchronous spelling while warming measurement fixtures.'
        if sp is None:
            return
        # Split on every punctuation character. Otherwise spaeter;heute was never queried
        # separately and spell checking blocked correction.
        for word in re.split(r"[\s,.;:!?]+", sentence):
            if not word:
                continue
            for _ in range(60):
                if sp.lookup(word) is not None:
                    break
                time.sleep(0.01)

    cases = [c for c in load_cases() if not args or c[2] in args]
    per = defaultdict(lambda: [0, 0])
    errors = []
    t0 = time.perf_counter()
    for typed, wanted, category in cases:
        got = run_case(engine, typed, warm)
        ok = got == wanted
        per[category][0] += ok
        per[category][1] += 1
        if ok and show_:
            print(f"  ok   [{category}] {got}")
        if not ok:
            errors.append((category, typed, wanted, got))
    print(f"\nFallsammlung ({time.perf_counter() - t0:.0f} s)")
    total = [0, 0]
    for category in sorted(per):
        valid_count, n = per[category]
        total[0] += valid_count
        total[1] += n
        print(f"  {category:14s} {valid_count:2d}/{n:2d}")
    print(f"  {'TOTAL':14s} {total[0]:2d}/{total[1]:2d}")
    if errors:
        print("\nUnresolved:")
        for category, typed, wanted, got in errors:
            print(f"  [{category}] {typed}")
            print(f"      gewuenscht: {wanted}")
            print(f"      bekommen  : {got}")
    if sp is not None:
        sp.close()
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
