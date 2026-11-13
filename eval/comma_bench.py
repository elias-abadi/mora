"""Commas on the hand-written German sets: restored per class, and commas that do not belong.

    python -m eval.comma_bench                 development part
    python -m eval.comma_bench --part test     held-out part (report this, never tune on it)
    python -m eval.comma_bench --show          every sentence that came out differently

The commas are removed, the sentence is typed key by key into a fresh document and
the commas in the result are compared by position. Anything else the engine changes
(a capital, a typo) does not count here, but a sentence whose letters changed is
listed, because then the positions cannot be compared.
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))


def load(part: str, language: str = "de") -> list[tuple[str, str]]:
    rows = []
    for line in (BASE / "eval" / f"commas_{part}_{language}.tsv").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            kind, sentence = line.split("\t", 1)
            rows.append((kind, sentence.strip()))
    return rows


def offsets(text: str) -> list[int]:
    out, without = [], 0
    for ch in text:
        if ch == ",":
            out.append(without)
        else:
            without += 1
    return out


def measure(system, rows) -> dict:
    per = defaultdict(lambda: [0, 0, 0, 0])     # expected, restored, extra, sentences
    different, changed = [], []
    for kind, target in rows:
        fresh = getattr(system, "new_document", None) or system.reset
        fresh()
        for ch in target.replace(",", ""):
            system.key(ch)
        got = system.text
        want, actual = offsets(target), offsets(got)
        row = per[kind]
        row[0] += len(want)
        row[1] += sum(1 for p in want if p in actual)
        row[2] += sum(1 for p in actual if p not in want)
        row[3] += 1
        if got.replace(",", "").lower() != target.replace(",", "").lower():
            changed.append((kind, target, got))
        elif want != actual:
            different.append((kind, target, got))
    return {"per": dict(per), "different": different, "changed": changed}


def report(result: dict, show: bool) -> str:
    lines = []
    per = result["per"]
    exp = sum(v[0] for v in per.values())
    res = sum(v[1] for v in per.values())
    extra = sum(v[2] for v in per.values())
    for kind in sorted(per):
        e, r, x, n = per[kind]
        lines.append(f"  {kind:<13} {r:>3}/{e:<3} restored   {x:>2} extra   ({n} sentences)")
    lines.append(f"  {'TOTAL':<13} {res:>3}/{exp:<3} restored = {100.0 * res / max(1, exp):.1f} %   "
                 f"{extra} extra   {len(result['changed'])} sentences with other changes")
    if show:
        for kind, target, got in result["different"] + result["changed"]:
            lines.append(f"    [{kind}] {target}\n      -> {got}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", default="dev", choices=("dev", "test"))
    ap.add_argument("--language", default="de")
    ap.add_argument("--show", action="store_true")
    args = ap.parse_args()
    from eval.system_intent import IntentSystem
    result = measure(IntentSystem(args.language), load(args.part, args.language))
    print(f"[{args.language}] commas, {args.part} part")
    print(report(result, args.show))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
