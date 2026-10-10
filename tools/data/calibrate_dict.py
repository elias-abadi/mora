'Calibrate manually added dictionary frequencies against corpus counts while preserving vocabulary coverage. Keep a configurable floor for reviewed words and support a report-only run.'
from __future__ import annotations

import argparse
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"

# Hand-entered rates are multiples of 10,000 and at least 10,000. On 14 September 2026 there were
# 314 such German entries and none in English, all modern everyday or technical terms.
GRID = 10_000
AB = 10_000

REFERENCE = {"de": "der", "en": "the"}
ARCHIVE = {"de": "deu_news_2024_1M", "en": "eng_news_2024_1M"}


def corpus_counts(language: str) -> dict[str, int]:
    'Read word counts from a Leipzig archive without extracting it.'
    name = ARCHIVE[language]
    path = ROOT / "corpus" / f"{name}.tar.gz"
    if not path.exists():
        raise SystemExit(f"{path} is missing; a corpus is required for measurement.")
    tally: dict[str, int] = {}
    with tarfile.open(path, "r:gz") as tar:
        source = tar.extractfile(f"{name}/{name}-words.txt")
        if source is None:
            raise SystemExit(f"{name}-words.txt fehlt im Archiv.")
        for raw_line in source:
            cells = raw_line.decode("utf-8", "replace").rstrip("\n").split("\t")
            if len(cells) == 3:
                try:
                    tally[cells[1]] = int(cells[2])
                except ValueError:
                    continue
    return tally


def read_list(path: Path) -> list[tuple[str, str]]:
    'Read ordered word and textual-rate pairs.'
    lines = []
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        word, tab, rate = raw_line.partition("\t")
        lines.append((word, rate) if tab else (raw_line, ""))
    return lines


def is_hand_entered(rate: str) -> bool:
    try:
        value = float(rate)
    except ValueError:
        return False
    return value >= AB and value % GRID == 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="de", choices=("de", "en"))
    ap.add_argument("--floor", type=float, default=2000.0,
                    help="minimum rate per billion (calibration from 14 September 2026)")
    ap.add_argument("--probe", action="store_true", help="report without writing")
    ap.add_argument("--show", type=int, default=15)
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    path = BASE / f"dict_{args.lang}.tsv"
    lines = read_list(path)
    tally = corpus_counts(args.lang)
    reference = REFERENCE[args.lang]
    rates = {w: r for w, r in lines if r}
    if reference not in rates or reference not in tally:
        raise SystemExit(f"Bezugswort {reference!r} fehlt in Liste oder Korpus.")
    scale = float(rates[reference]) / tally[reference]

    changes: list[tuple[float, str, float, float, float]] = []
    new_value: list[tuple[str, str]] = []
    for word, rate in lines:
        if not rate or not is_hand_entered(rate):
            new_value.append((word, rate))
            continue
        alt = float(rate)
        measured = tally.get(word, 0) * scale
        target = max(measured, args.floor)
        if target >= alt:                      # Do not increase rates during calibration.
            new_value.append((word, rate))
            continue
        changes.append((alt / max(target, 1e-9), word, alt, measured, target))
        new_value.append((word, f"{target:.0f}"))

    changes.sort(reverse=True)
    print(f"Reference {reference!r}: corpus {tally[reference]}, list {rates[reference]} -> scale {scale:.2f}")
    print(f"Editorial entries found: {sum(1 for _, r in lines if r and is_hand_entered(r))}")
    print(f"Withdrawn: {len(changes)} (floor {args.floor:.0f})")
    if changes:
        factors = [f for f, _, _, _, _ in changes]
        print(f"Faktor: groesster {factors[0]:.0f}, kleinster {factors[-1]:.1f}")
        print(f"\n{'Word':24s} {'previous':>10s} {'measured':>10s} {'new':>9s}  Factor")
        for f, w, alt, measured_value, target in changes[:args.show]:
            print(f"{w:24s} {alt:10.0f} {measured_value:10.0f} {target:9.0f}  {f:7.0f}")
        if len(changes) > args.show:
            print(f"... and {len(changes) - args.show} more")
    if args.probe:
        print("\n(Dry run; no changes written)")
        return 0
    text = "".join(f"{w}\t{r}\n" if r else f"{w}\n" for w, r in new_value)
    tmp = path.with_suffix(".tsv.neu")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    print(f"\n{path.name} written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
