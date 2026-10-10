'Compare offer confidence floors 0 and 0.40 on rare, common and generated words. Check that the display threshold does not alter correction or protection.'
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval import harness
from eval.system_intent import IntentSystem


def tsv(path: Path, width: int):
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) == width:
            yield parts


def cases(language: str, rare_count: int, common_count: int,
          built_count: int) -> list[dict]:
    harness.LANGUAGE = language
    suffix = harness.trailing()
    out = []

    def word(group, context, typed, expected, casefold=False):
        out.append(dict(group=group, context=context, typed=typed,
                        expected=expected, suffix=suffix, kind="word",
                        casefold=casefold))

    def sentence(group, typed, expected):
        out.append(dict(group=group, context="", typed=typed,
                        expected=expected, suffix="", kind="sentence",
                        casefold=False))

    for prev, typed, target, cls in harness.load_gold():
        word("gold_" + cls, prev, typed, target, casefold=cls != "gross")
    for typed, wanted, cls in tsv(ROOT / "eval" / f"cases_correction_{language}.tsv", 3):
        sentence("korrektur_" + cls, typed, wanted)
    for typed, cls in tsv(ROOT / "eval" / f"cases_protection_{language}.tsv", 2):
        sentence("schutz_" + cls, typed, typed)
    for lang, label, context, typed, expected in tsv(
            ROOT / "eval" / "irregular_words.tsv", 5):
        if lang == language:
            word("unregelmaessig_" + label, context, typed, expected)

    rare = sorted(harness.load_dict(0, 400))
    rng = random.Random(7)
    for w in rng.sample(rare, min(rare_count, len(rare))):
        word("selten", "", w, w)
    common = sorted(harness.load_dict(20_000))
    rng = random.Random(8)
    for w in rng.sample(common, min(common_count, len(common))):
        word("haeufig", "", w, w)
    if language == "de" and built_count:
        for w in harness.built_words(built_count):
            word("kompositum_und_beugung", harness.article(), w, w)
    return out


def run_one(system: IntentSystem, case: dict) -> str:
    if case["kind"] == "sentence":
        harness.new_sample(system)
        harness.type_string(system, case["typed"] + " ")
        return system.text.strip()
    got = harness.run_word(system, case["context"],
                           case["typed"] + case["suffix"], " ")
    return got.rstrip().rsplit(case["suffix"], 1)[0].strip()


def same(got: str, expected: str, case: dict) -> bool:
    return (got.casefold() == expected.casefold()) if case["casefold"] else got == expected


def measure(language: str, items: list[dict]) -> dict:
    harness.LANGUAGE = language
    old = IntentSystem(language=language, offer_floor=0.0)
    new = IntentSystem(language=language, offer_floor=0.4)
    assert old.e.decoder.min_p == 0.0
    assert new.e.decoder.min_p == 0.4
    stats = defaultdict(lambda: dict(count=0, old_ok=0, new_ok=0,
                                     old_unchanged=0, new_unchanged=0,
                                     old_wrong=0, new_wrong=0, changed=0))
    differences, failures = [], []
    t0 = time.perf_counter()
    for i, case in enumerate(items, 1):
        before = run_one(old, case)
        after = run_one(new, case)
        row = stats[case["group"]]
        row["count"] += 1
        for label, got in (("old", before), ("new", after)):
            if same(got, case["expected"], case):
                row[label + "_ok"] += 1
            elif same(got, case["typed"], case):
                row[label + "_unchanged"] += 1
            else:
                row[label + "_wrong"] += 1
        if before != after:
            row["changed"] += 1
            differences.append(dict(case=case, floor_0=before, floor_04=after))
        if not same(after, case["expected"], case):
            failures.append(dict(case=case, got=after,
                                 result="ausgelassen" if same(after, case["typed"], case)
                                        else "falsch"))
        if i % 250 == 0:
            print(f"{language}: {i}/{len(items)} Faelle, {len(differences)} A/B-Abweichungen",
                  flush=True)
    return dict(language=language, seconds=round(time.perf_counter() - t0, 2),
                total=len(items), differences=differences,
                failures=failures, stats=dict(sorted(stats.items())))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rare", type=int, default=4000)
    ap.add_argument("--common", type=int, default=1500)
    ap.add_argument("--built", type=int, default=1200)
    ap.add_argument("--language", choices=("de", "en", "both"), default="both")
    ap.add_argument("--output", type=Path,
                    default=ROOT / "eval" / "offer_floor_check.json")
    args = ap.parse_args()
    result = dict(inputs={name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                          for name in ("core.py", "decoder.py", "eval/harness.py")},
                  floors=[0.0, 0.4], rare=args.rare, common=args.common,
                  built=args.built, languages=[])
    for language in (("de", "en") if args.language == "both" else (args.language,)):
        items = cases(language, args.rare, args.common, args.built)
        print(f"{language}: {len(items)} Faelle", flush=True)
        data = measure(language, items)
        result["languages"].append(data)
        print(f"{language}: {len(data['differences'])} A/B-Abweichungen, "
              f"{len(data['failures'])} aktuelle Abweichungen vom Soll, "
              f"{data['seconds']} s", flush=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Report: {args.output}", flush=True)


if __name__ == "__main__":
    main()
