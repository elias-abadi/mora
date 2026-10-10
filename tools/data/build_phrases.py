'Validate fixed-phrase tables against measured neighboring-word counts. A claimed fixed phrase must be supported by its corpus continuation probability.'
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

MARGE = 2.0


def neighbours(language: str) -> dict[str, list[tuple[str, float]]]:
    path = BASE / f"bigrams_{language}.tsv"
    table: dict[str, list[tuple[str, float]]] = {}
    if not path.exists():
        return table
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        if len(parts) < 4:
            continue
        head = parts[0].lower()
        pairs = []
        for i in range(2, len(parts) - 1, 2):
            try:
                pairs.append((parts[i], float(parts[i + 1])))
            except ValueError:
                continue
        if pairs:
            table[head] = pairs
    return table


def check(language: str, write: bool) -> int:
    path = BASE / f"phrases_{language}.tsv"
    lines = path.read_text(encoding="utf-8").splitlines()
    table = neighbours(language)
    continuations: dict[tuple, set] = defaultdict(set)
    for z in lines:
        if z and not z.startswith("#") and "\t" in z:
            cells = z.split("\t")
            continuations[tuple(cells[0].lower().split())].add(cells[1])

    keep, discarded, seen = [], [], set()
    for z in lines:
        if not z or z.startswith("#") or "\t" not in z:
            keep.append(z)
            continue
        cells = z.split("\t")
        k, v = cells[0], cells[1]
        key = tuple(k.lower().split())
        if len(cells) > 2:
            # Hand-reviewed confidence for greetings and closings absent from news corpora, such
            # as besten Dank and bis bald.
            seen.add(key)
            keep.append(z)
            continue
        reason, sure = None, None
        if key in seen:
            reason = "duplicate"
        elif len(continuations[key]) > 1:
            # Allow several continuations only when each has measured or reviewed confidence;
            # otherwise the engine cannot choose.
            reason = "multiple continuations without confidence values"
        elif len(key) == 1:
            # A single word rarely determines its follower. Store the measured probability and
            # let the engine's display threshold decide.
            hits = {w.lower(): n for w, n in table.get(key[0], [])}
            own = hits.get(v.lower(), 0.0)
            total = sum(hits.values())
            if not own:
                reason = "not attested in the corpus"
            else:
                sure = round(min(0.95, own / total), 3)
        if reason:
            discarded.append((k, v, reason))
            continue
        seen.add(key)
        keep.append(z if sure is None else f"{k}	{v}	{sure}")

    print(f"[{language}] retained {len(seen)}, discarded {len(discarded)}")
    for k, v, reason in discarded:
        print(f"  - {k} -> {v}: {reason}")
    if write:
        path.write_text("\n".join(keep) + "\n", encoding="utf-8")
        print(f"  Written: {path.name}")
    return 0


def main() -> int:
    languages = [a for a in sys.argv[1:] if not a.startswith("--")] or ["de", "en"]
    write = "--verify" not in sys.argv
    for language in languages:
        check(language, write)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
