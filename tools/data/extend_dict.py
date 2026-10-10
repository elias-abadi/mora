'Restore valid forms that earlier dictionary builders dropped, using corpus successor counts and the current normalization. Keep existing lines and counts unchanged unless explicitly updating them.'
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"
sys.path.insert(0, str(ROOT))

from mora.engine.lexicon import ONE_LETTER_BY_LANGUAGE  # noqa: E402

TAB = "\t"
# A frequent, unambiguous reference word present in both dictionary and n-grams for each
# language.
REFERENCE = {"de": ("der", "Der"), "en": ("the", "The")}


def load_dict(path: Path) -> tuple[list[str], list[int], dict[str, int]]:
    'Preserve original lines and rate text while indexing word frequencies.'
    lines: list[str] = []
    rates: list[int] = []
    after_word_: dict[str, int] = {}
    for raw_value in path.read_text(encoding="utf-8").splitlines():
        if not raw_value.strip():
            continue
        parts = raw_value.split(TAB)
        if len(parts) < 2:
            continue
        try:
            rate = int(float(parts[1]))
        except ValueError:
            continue
        lines.append(raw_value)
        rates.append(rate)
        after_word_[parts[0]] = rate
    return lines, rates, after_word_


def count_in_corpus(path: Path, wanted_: set[str]) -> dict[str, int]:
    'Count occurrences as a successor over all bigram contexts.'
    hits = {w: 0 for w in wanted_}
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            z = line.rstrip("\n").split(TAB)
            for i in range(3, len(z) - 1, 2):
                if z[i] in hits:
                    try:
                        hits[z[i]] += int(z[i + 1])
                    except ValueError:
                        pass
    return hits


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="en")
    ap.add_argument("--probe", action="store_true", help="report without writing")
    ap.add_argument("--factor", type=float, default=1.0,
                    help="multiply the measured rate by this factor. For I, "
                         "the news-derived rate is a lower bound (see module documentation).")
    args = ap.parse_args()

    dict_path = BASE / f"dict_{args.lang}.tsv"
    ngram_path = BASE / f"ngram2_{args.lang}.tsv"
    for path in (dict_path, ngram_path):
        if not path.exists():
            print(f"fehlt: {path.name}")
            return 1
    if args.lang not in REFERENCE:
        print(f"No reference word for {args.lang!r}; add one to REFERENCE.")
        return 1

    leads = ONE_LETTER_BY_LANGUAGE.get(args.lang, frozenset())
    if not leads:
        print(f"lexicon.ONE_LETTER_BY_LANGUAGE has no single-letter word for {args.lang!r}; nothing to do.")
        return 0

    lines, rates, after_word_ = load_dict(dict_path)
    reference_forms = REFERENCE[args.lang]
    reference_rate = sum(after_word_.get(f, 0) for f in reference_forms)
    if reference_rate <= 0:
        print(f"Reference word {reference_forms[0]!r} is absent from {dict_path.name}")
        return 1

    corpus = count_in_corpus(ngram_path, set(leads) | set(reference_forms))
    reference_corpus = sum(corpus.get(f, 0) for f in reference_forms)
    if reference_corpus <= 0:
        print(f"Reference word {reference_forms[0]!r} is absent from {ngram_path.name}")
        return 1

    print(f"Reference {'+'.join(reference_forms)}: rate {reference_rate} in {dict_path.name}, {reference_corpus} occurrences in {ngram_path.name}")
    new_value: list[tuple[str, int]] = []
    for word in sorted(leads):
        present = after_word_.get(word)
        count = corpus.get(word, 0)
        rate = int(round(args.factor * reference_rate * count / reference_corpus))
        if present is not None:
            print(f"  {word!r:<5} already present with {present}; unchanged")
            continue
        if count <= 0:
            print(f"  {word!r:<5} absent from this language corpus; skipped")
            continue
        print(f"  {word!r:<5} {count:>8} Vorkommen -> Rate {rate}")
        new_value.append((word, rate))

    if not new_value:
        print("Nothing to do")
        return 0
    if args.probe:
        print(f"\n--probe: {dict_path.name} unchanged. Without --probe, {len(new_value)} rows would be inserted.")
        return 0

    # Insert stably before the first lower-rate row; preserve all other text byte for byte.
    for word, rate in sorted(new_value, key=lambda z: z[1]):
        position = next((i for i, r in enumerate(rates) if r < rate), len(rates))
        lines.insert(position, word + TAB + str(rate))
        rates.insert(position, rate)
        print(f"  Inserted {word!r} at line {position + 1} with rate {rate}")
    dict_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n{dict_path.name}: {len(lines)} rows ({len(new_value)} new)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
