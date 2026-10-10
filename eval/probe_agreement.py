'Probe grammatical agreement against collected fixtures and report individual failures.'
from __future__ import annotations

import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "eval"))

from benchmark import Tipper, load  # noqa: E402


def main() -> int:
    list_ = "--liste" in sys.argv
    strict = "--streng" in sys.argv
    language = sys.argv[sys.argv.index("--language") + 1] if "--language" in sys.argv else "de"
    cases = load(BASE / "eval" / f"cases_agreement_{language}.tsv")
    t = Tipper(language)
    valid_count = 0
    for case_value in cases:
        prefix, should = case_value[0], case_value[1]
        v = t.suggestion(prefix)
        form = getattr(v, "form", None)
        if strict:
            # Inspect the highest-ranked candidate rather than the displayed suggestion. Silence
            # below the threshold would hide an incorrect ordering.
            scored = getattr(t.e.decoder, "last_scored", {}) or {}
            form = max(scored, key=lambda f: scored[f][0]) if scored else None
        if should.startswith("!"):
            ok = form != should[1:]
        else:
            ok = form == should
        valid_count += ok
        print(f"{'ok ' if ok else 'XX '} {prefix!r:58} soll {should:14} ist {form}")
        if list_:
            scored = getattr(t.e.decoder, "last_scored", {}) or {}
            best = sorted(scored.items(), key=lambda kv: -kv[1][0])[:5]
            print("      " + ", ".join(f"{f} {p:.2f}" for f, (p, _) in best))
    print(f"\nKongruenz: {valid_count}/{len(cases)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
