'Check whether corpus successor counts support each claimed fixed phrase. Prefer the wider configured n-gram source when available; retain untracked and comment lines when updating the file.'
from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"
sys.path.insert(0, str(ROOT))

from mora.engine.writing_patterns import FIXED_PHRASE  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# Minimum observations before measured confidence may replace reviewed confidence.
MIN_COUNT = 1000
# Confidence cannot exceed a fixed phrase. A measured 99% confirms the row without changing its
# value.
MAXIMUM = FIXED_PHRASE


def ngram_file(language: str, level: int) -> Path:
    'Prefer the wider table configured for the language when it exists.'
    wide = BASE / f"ngram{level}_{language}_weit.tsv"
    return wide if wide.exists() else BASE / f"ngram{level}_{language}.tsv"


def load(path: Path, key: set[str]) -> dict[str, tuple[float, dict[str, float]]]:
    'Load the requested data from a disposable folder into the test engine.'
    output_value: dict[str, tuple[float, dict[str, float]]] = {}
    if not path.exists():
        return output_value
    with io.open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            columns_value = line.rstrip("\r\n").split("\t")
            if len(columns_value) < 4:
                continue
            head = columns_value[0].lower()
            if head not in key:
                continue
            try:
                total = float(columns_value[1])
            except ValueError:
                continue
            follows: dict[str, float] = {}
            for i in range(3, len(columns_value) - 1, 2):
                word = columns_value[i].lower()
                try:
                    follows[word] = follows.get(word, 0.0) + float(columns_value[i + 1])
                except ValueError:
                    pass
            output_value[head] = (total, follows)
    return output_value


def lines(language: str) -> list[tuple[int, str, str, float | None, str]]:
    '(number, key, next word, confidence or None, raw line).'
    path = BASE / f"phrases_{language}.tsv"
    output_value = []
    for number, raw_value in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if not raw_value or raw_value.startswith("#"):
            continue
        columns_value = raw_value.split("\t")
        if len(columns_value) < 2:
            continue
        try:
            sure = float(columns_value[2]) if len(columns_value) > 2 else None
        except ValueError:
            sure = None
        output_value.append((number, columns_value[0], columns_value[1], sure, raw_value))
    return output_value


def is_tracked(share: float, promised: float, total: float,
                      min_count: int) -> bool:
    'Use the same tracked-line condition for reporting and writing.'
    return (promised >= FIXED_PHRASE and total >= min_count
            and abs(round(min(share, MAXIMUM), 3) - promised) >= 0.01)


def check(language: str, min_count: int, write: bool) -> int:
    rows = lines(language)
    k1 = {r[1].lower() for r in rows if len(r[1].split()) == 1}
    k2 = {r[1].lower() for r in rows if len(r[1].split()) == 2}
    m1 = load(ngram_file(language, 2), k1)
    m2 = load(ngram_file(language, 3), k2)

    print(f"\n===== {language}: {len(rows)} Wendungen, "
          f"{len(m1) + len(m2)} Schluessel im Korpus belegt")
    changes: dict[int, str] = {}
    reports = []
    for number, key, form, sure, raw_value in rows:
        parts = key.lower().split()
        mess = m1.get(key.lower()) if len(parts) == 1 else (m2.get(key.lower()) if len(parts) == 2 else None)
        promised = FIXED_PHRASE if sure is None else sure
        if mess is None:
            continue
        total, follows = mess
        share = follows.get(form.lower(), 0.0) / total if total else 0.0
        reports.append((share, promised, total, key, form))
        if total < min_count or promised < FIXED_PHRASE:
            # Validate only the fixed-phrase promise, which bypasses the engine's ordinary cost-
            # benefit calculation.
            continue
        new_value = round(min(share, MAXIMUM), 3)
        if abs(new_value - promised) < 0.01:
            continue
        columns_value = raw_value.split("\t")
        changes[number] = "\t".join([columns_value[0], columns_value[1], f"{new_value:g}"])

    reports.sort()
    for share, promised, total, key, form in reports:
        brand = ""
        if is_tracked(share, promised, total, min_count):
            brand = "   <-- pending update"
        elif promised >= FIXED_PHRASE and share < promised - 0.2:
            brand = "   (too little evidence, stays editorial)"
        print(f"  measured {share*100:6.1f} %   promised {promised*100:5.1f} %   "
              f"n={total:>8.0f}   {key!r} -> {form!r}{brand}")

    if not changes:
        print(f"  -> nothing to update (minimum count {min_count}).")
        return 0
    print(f"  -> {len(changes)} rows to update (minimum count {min_count}).")
    if not write:
        print("     (report only; --write updates phrases_%s.tsv)" % language)
        return len(changes)

    path = BASE / f"phrases_{language}.tsv"
    alt = path.read_text(encoding="utf-8").splitlines()
    for number, new_value in changes.items():
        alt[number] = new_value
    path.write_text("\n".join(alt) + "\n", encoding="utf-8")
    print(f"     {path.name} written.")
    return len(changes)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--languages", default="de,en")
    p.add_argument("--min-count", type=int, default=MIN_COUNT)
    p.add_argument("--write", action="store_true")
    args = p.parse_args()
    open_ = 0
    for language in args.languages.split(","):
        open_ += check(language.strip(), args.min_count, args.write)
    if open_ and not args.write:
        print("\nChanges pending. Use --write to apply them.")


if __name__ == "__main__":
    main()
