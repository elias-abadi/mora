'Expand hand-reviewed German technical terms into inflected word forms. Input is technical_terms_de.txt; output supplements the runtime vocabulary without changing common corpus words.'
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"
SOURCE = BASE / "technical_terms_de.txt"


def _verb_forms(stem: str, partizip: str | None) -> list[str]:
    # t/d stems require an epenthetic e: updat becomes updatet and updatete.
    e = "e" if stem[-1] in "td" else ""
    # s/x/z stems use fixt rather than fixst.
    du = stem + ("t" if stem[-1] in "sxz" else e + "st")
    p = partizip or f"ge{stem}{e}t"
    forms = [stem + "en", stem + "e", du, stem + e + "t",
              stem + e + "te", stem + e + "test", stem + e + "ten", stem + e + "tet",
              p]
    # Participle as adjective: "der gefixte Bug", "die gemergten Branches".
    if p.endswith("t"):
        forms += [p + "e", p + "en", p + "er", p + "es"]
    return forms


def _capital_dominates() -> set[str]:
    """Lowercase keys whose capitalized forms lead in dict_de.tsv."""
    upper_value: dict[str, float] = {}
    lower_value: dict[str, float] = {}
    for line in (BASE / "dict_de.tsv").read_text(encoding="utf-8-sig").splitlines():
        word, tab, rate = line.partition("\t")
        if not tab or not word:
            continue
        try:
            r = float(rate)
        except ValueError:
            continue
        target = upper_value if word[0].isupper() else lower_value
        target[word.lower()] = max(target.get(word.lower(), 0.0), r)
    return {k for k, r in upper_value.items() if r > lower_value.get(k, 0.0)}


def expand(text: str) -> list[str]:
    noun: list[str] = []
    single: list[str] = []
    verbs: list[str] = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].split()
        if len(line) < 2:
            continue
        kind_value, rest = line[0], line[1:]
        if kind_value == "N":
            head = rest[0]
            noun += [head] + [head + t[1:] if t.startswith("-") else t for t in rest[1:]]
        elif kind_value == "V":
            verbs += _verb_forms(rest[0], rest[1] if len(rest) > 1 else None)
        elif kind_value == "W":
            single += rest
        else:
            raise ValueError(f"unbekannte Zeilenart: {kind_value!r}")
    blocked = {w.lower() for w in noun} | _capital_dominates()
    verbs = [v for v in verbs if v.lower() not in blocked]
    return list(dict.fromkeys(noun + single + verbs))


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    for word in expand(SOURCE.read_text(encoding="utf-8")):
        print(word)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
