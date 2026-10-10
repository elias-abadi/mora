"""Recompute completion display thresholds against the quality harness.

The 15 September 2026 table predates fixes to log-sum-exp and channel
opportunity counts. Both affect the confidence used by the threshold.
Measurements h (prefix completion) and g (next-word cards) estimate an upper
bound on savings: they assume every correct offer is accepted. Recorded
acceptance on 15–17 September was only 1.5%. These are separate quantities.

    python -m eval.threshold_sweep --values 0.6 0.7 --language de en

Correction quality is checked separately by eval.benchmark.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.path.insert(0, str(BASE))

from eval import harness                      # noqa: E402
from eval.system_intent import IntentSystem  # noqa: E402

VALUES = (0.60, 0.65, 0.70, 0.75, 0.80)


def one_line(language: str, value: float) -> dict:
    harness.LANGUAGE = language
    system = IntentSystem(language=language, offers=value)
    started = time.time()
    h = harness.measure_h_completion(system)
    g = harness.measure_g_next_word(system)
    return {
        "threshold": value,
        "shown %": h.numbers["words receiving a suggestion %"],
        "correct %": h.numbers["first suggestion correct %"],
        "net/1000": h.numbers["net keystrokes saved per 1000 words"],
        "card shown %": g.numbers["suggestion shown %"],
        "card correct %": g.numbers["of shown, correct %"],
        "s": time.time() - started,
    }


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--values", type=float, nargs="+", default=list(VALUES))
    p.add_argument("--language", nargs="+", default=["de", "en"])
    args = p.parse_args()
    columns = ("threshold", "shown %", "correct %", "net/1000",
               "card shown %", "card correct %", "s")
    for language in args.language:
        print(f"\n[{language}]  " + "  ".join(f"{s:>15}" for s in columns), flush=True)
        for value in args.values:
            line = one_line(language, value)
            print("      " + "  ".join(f"{line[s]:>15.2f}" for s in columns), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
