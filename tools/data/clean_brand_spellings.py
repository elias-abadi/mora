'Remove misspelled brand variants from dictionaries while retaining their canonical spelling. A lower-frequency incorrect variant must not compete with a known brand.'
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"
sys.path.insert(0, str(ROOT))

MIN_LEN = 4        # as in core._brand_form


def is_brand_form(form: str) -> bool:
    'An internal lowercase-to-uppercase transition; the same rule as core._brand_form.'
    return len(form) >= MIN_LEN and any(
        a.islower() and b.isupper() for a, b in zip(form, form[1:]))


def read_rates(path: Path) -> dict[str, float]:
    rates: dict[str, float] = {}
    if not path.exists():
        return rates
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if line.startswith("#"):
            continue
        word, tab, rate = line.partition("\t")
        if not tab:
            continue
        try:
            rates[word] = float(rate)
        except ValueError:
            continue
    return rates


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="de", choices=("de", "en"))
    ap.add_argument("--probe", action="store_true")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    dict_path = BASE / f"dict_{args.lang}.tsv"
    # The correct brand form may come from either vocabulary source; remove variants only from
    # the main dictionary.
    all_ = dict(read_rates(BASE / f"vocabulary_{args.lang}.tsv"))
    all_.update({w: r for w, r in read_rates(dict_path).items() if w not in all_})
    in_dict = read_rates(dict_path)

    after_key: dict[str, list[tuple[float, str]]] = {}
    for word, rate in all_.items():
        after_key.setdefault(word.lower(), []).append((rate, word))

    remove: dict[str, tuple[str, float, float]] = {}
    for forms in after_key.values():
        if len(forms) < 2:
            continue
        forms.sort(reverse=True)
        brand = forms[0][1]
        if not is_brand_form(brand):
            continue
        for rate, word in forms[1:]:
            if word == brand or word.islower() or word not in in_dict:
                continue
            remove[word] = (brand, rate, forms[0][0])

    print(f"dict_{args.lang}.tsv: {len(in_dict)} entries")
    print(f"Fehlschreibungen von Marken: {len(remove)}")
    for word, (brand, rate, brand_rate) in sorted(remove.items(),
                                                   key=lambda kv: -kv[1][1]):
        print(f"   {word:16s} {rate:9.0f}   weicht {brand} ({brand_rate:.0f})")
    if args.probe:
        print("\n(Dry run; no changes written)")
        return 0
    if not remove:
        print("Nothing to do.")
        return 0
    lines = []
    for line in dict_path.read_text(encoding="utf-8-sig").splitlines():
        word, tab, _ = line.partition("\t")
        if tab and word in remove:
            continue
        lines.append(line)
    tmp = dict_path.with_suffix(".tsv.neu")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(dict_path)
    print(f"\n{dict_path.name} geschrieben ({len(lines)} rows).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
