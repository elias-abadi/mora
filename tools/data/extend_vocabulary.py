'Add hand-reviewed everyday and technical words to vocabulary tables with a conservative frequency floor. Support dry runs and show the changes before writing.'
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"
sys.path.insert(0, str(ROOT))

from tools.data.calibrate_dict import REFERENCE, corpus_counts  # noqa: E402
from mora.engine.lexicon import is_word_form  # noqa: E402

# Use the same lower rate bound as dictionary calibration.
RATE_FLOOR = 2000.0

HEADER = "# Editorial vocabulary: everyday life, office and software; rates per billion."


def existing(path: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    if not path.exists():
        return entries
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line or line.startswith("#"):
            continue
        word, tab, rate = line.partition("\t")
        if tab:
            entries[word] = rate
    return entries


def candidates(path: Path | None) -> list[str]:
    if path is None:
        return []
    words_: list[str] = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            words_.append(line)
    return words_


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="de", choices=("de", "en"))
    ap.add_argument("--file", type=Path, default=None,
                    help="word list, one form per line")
    ap.add_argument("--floor", type=float, default=RATE_FLOOR)
    ap.add_argument("--all", dest="all_", action="store_true",
                    help="also recompute existing entries")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--show", type=int, default=20)
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    target = BASE / f"vocabulary_{args.lang}.tsv"
    dict_path = BASE / f"dict_{args.lang}.tsv"
    alt = existing(target)
    new_words = candidates(args.file)

    dict_rates: dict[str, float] = {}
    for line in dict_path.read_text(encoding="utf-8-sig").splitlines():
        word, tab, rate = line.partition("\t")
        if tab:
            try:
                dict_rates[word] = float(rate)
            except ValueError:
                continue
    tally = corpus_counts(args.lang)
    reference = REFERENCE[args.lang]
    scale = dict_rates[reference] / tally[reference]

    def rate(word: str) -> float:
        return max(tally.get(word, 0) * scale, args.floor)

    result = dict(alt)
    discarded: list[str] = []
    add: list[tuple[str, float]] = []
    for word in new_words:
        if not is_word_form(word):
            discarded.append(word)
            continue
        if word in result:
            continue
        r = rate(word)
        result[word] = f"{r:.0f}"
        add.append((word, r))

    recomputed: list[tuple[str, float, float]] = []
    if args.all_:
        for word in list(result):
            new_value = rate(word)
            try:
                so_far = float(result[word])
            except ValueError:
                so_far = 0.0
            if abs(new_value - so_far) >= 1.0:
                recomputed.append((word, so_far, new_value))
                result[word] = f"{new_value:.0f}"

    print(f"Reference {reference!r}: scale {scale:.2f}, floor {args.floor:.0f}")
    print(f"previously {len(alt)} entries, now {len(result)}")
    if discarded:
        print(f"invalid word forms, discarded ({len(discarded)}): {', '.join(discarded[:12])}")
    already_known = [w for w, _ in add if w in dict_rates]
    if already_known:
        print(f"Already in dict_{args.lang}.tsv ({len(already_known)}); preserve word-list rates and add protection")
    if add:
        print(f"\nneu ({len(add)}):")
        for word, r in sorted(add, key=lambda t: -t[1])[:args.show]:
            measured = tally.get(word, 0) * scale
            source = "gemessen" if measured >= r else "Boden"
            print(f"   {word:26s} {r:8.0f}  ({source})")
        if len(add) > args.show:
            print(f"   ... and {len(add) - args.show} more")
    if recomputed:
        print(f"\nrecomputed ({len(recomputed)}):")
        for word, so_far, new_value in sorted(recomputed, key=lambda t: -t[2])[:args.show]:
            print(f"   {word:26s} {so_far:8.0f} -> {new_value:8.0f}")
        if len(recomputed) > args.show:
            print(f"   ... and {len(recomputed) - args.show} more")

    if args.probe:
        print("\n(Dry run; no changes written)")
        return 0
    lines = [HEADER] + [f"{w}\t{result[w]}" for w in sorted(result, key=str.casefold)]
    tmp = target.with_suffix(".tsv.neu")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(target)
    print(f"\n{target.name} written ({len(result)} entries).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
