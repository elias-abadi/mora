'Estimate comma tables from corpus evidence rather than handwritten rates. Read the same configured n-gram sources as the runtime language model and report changes before writing.'
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"
COMMA = ","

# Minimum corpus observations for a stable rate. At five observations, 0%, 20% and 100% are only
# a few samples apart.
MIN_EVIDENCE = 200
# Only words clearly above the base comma rate need an entry. Near-baseline words provide no
# evidence and use the default factor 1.0.
MIN_SHARE = 0.25
# Number of stored comma followers; the hand-reviewed table has 38.
TOP_FOLLOWERS = 200


def read_value(path: Path):
    """(context, N, T, [(form, count)]) per line."""
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            cells = line.rstrip("\n").split("\t")
            if len(cells) < 3:
                continue
            try:
                n, t = int(cells[1]), int(cells[2])
            except ValueError:
                continue
            pairs = []
            rest = cells[3:]
            for i in range(0, len(rest) - 1, 2):
                try:
                    pairs.append((rest[i], int(rest[i + 1])))
                except ValueError:
                    pass
            yield cells[0], n, t, pairs


def measure_(path: Path) -> dict:
    base_counter = 0
    base_denominator = 0
    after_word: dict[str, float] = {}
    follows: dict[str, int] = {}
    n_comma = 0
    as_follower: dict[str, int] = {}
    after_comma: dict[str, int] = {}
    for context, n, _t, pairs in read_value(path):
        base_denominator += n
        if context == COMMA:
            n_comma = n
            for form, c in pairs:
                if form == COMMA:
                    continue
                # Aggregate case-insensitively because _compute_raw queries form.lower().
                # _share_of_form later distributes casing; The and the provide the same evidence
                # here.
                k = form.lower()
                follows[k] = follows.get(k, 0) + c
                after_comma[k] = after_comma.get(k, 0) + c
            continue
        for form, c in pairs:
            if form == COMMA:
                base_counter += c
                if n >= MIN_EVIDENCE:
                    after_word[context] = c / n
            else:
                as_follower[form.lower()] = as_follower.get(form.lower(), 0) + c
    # A comma cannot follow itself. The base counter counts word boundaries; the comma counter
    # checks that each noninitial comma has one predecessor.
    basis = base_counter / max(1, base_denominator)
    without = {}
    for word, c in after_comma.items():
        total = as_follower.get(word, 0) + c
        if total < MIN_EVIDENCE:
            continue
        share = c / total
        if share >= MIN_SHARE:
            without[word] = round(max(0.001, 1.0 - share), 4)
    best = sorted(follows.items(), key=lambda kv: -kv[1])[:TOP_FOLLOWERS]
    return {
        "basis": round(basis, 5),
        "komma_folger_gesamt": n_comma,
        "wortgrenzen": base_denominator,
        "folgt": {f: round(c / max(1, n_comma), 6) for f, c in best},
        "ohne": dict(sorted(without.items(), key=lambda kv: kv[1])),
        "nach": {w: round(p, 5) for w, p in sorted(after_word.items(), key=lambda kv: -kv[1])[:TOP_FOLLOWERS]},
    }


def source(lang: str) -> Path:
    'Read the same configured comma or n-gram source as the runtime language model.'
    description = BASE / f"ngrams_{lang}.json"
    if description.exists():
        try:
            data = json.loads(description.read_text(encoding="utf-8"))
            for q in data.get("sources", []):
                if float(q.get("weight", 1.0)) <= 0:
                    continue
                file = q.get("file", f"ngram{{n}}_{lang}_{q['name']}.tsv").format(n=2)
                path = BASE / file
                if path.exists():
                    return path
        except Exception:
            pass
    return BASE / f"ngram2_{lang}.tsv"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="en")
    ap.add_argument("--probe", action="store_true", help="report without writing")
    ap.add_argument("--write", dest="write_", action="store_true")
    args = ap.parse_args()
    path = source(args.lang)
    print(f"Quelle: {path.name}")
    data = measure_(path)
    print(f"  Commas per word boundary: {data['basis']:.4f} (one per {1/max(data['basis'],1e-9):.1f} words)")
    print(f"  Words meeting comma share >= {MIN_SHARE:.0%}: {len(data['ohne'])}")
    print("  Strongest signals (value = P(follows WITHOUT comma)):")
    for w, v in list(data["ohne"].items())[:25]:
        print(f"    {w:16} {v:.4f}")
    print("  Most frequent comma followers:")
    for w, v in list(data["folgt"].items())[:15]:
        print(f"    {w:16} {v:.4f}")
    if args.write_ and not args.probe:
        target = BASE / f"commas_{args.lang}.json"
        target.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"Written: {target.name}")


if __name__ == "__main__":
    main()
