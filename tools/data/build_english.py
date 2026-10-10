'English spelling-validated principal parts; called via build_paradigms.\n\npython build_paradigms.py --lang en --verify\npython build_paradigms.py --lang en\n\nThe provider validates spellings, not lexical relationships. Suppletive\nrelationships therefore need explicit linguistic seeds below. Neither the\nevaluation sentences nor the independent morphology gold file train the build.\nOutput: lemma, third-person singular, past, past participle, present participle.\nAlternatives use | (be: was|were). This is a data schema, not a core API.\n'
from __future__ import annotations

import argparse
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"

# Principal-part relationships cannot be recovered from spellcheck acceptance:
# both went and goed->good may be valid English words. Validate these seeds,
# never accept arbitrary spelling suggestions as evidence of a verb paradigm.
IRREGULAR = {
    row.split()[0]: tuple(row.split()[1:]) for row in """
be is was|were been being
have has had had having
do does did done doing
go goes went gone going
say says said said saying
make makes made made making
take takes took taken taking
come comes came come coming
see sees saw seen seeing
get gets got got|gotten getting
give gives gave given giving
find finds found found finding
think thinks thought thought thinking
know knows knew known knowing
write writes wrote written writing
read reads read read reading
send sends sent sent sending
leave leaves left left leaving
keep keeps kept kept keeping
meet meets met met meeting
run runs ran run running
begin begins began begun beginning
bring brings brought brought bringing
buy buys bought bought buying
catch catches caught caught catching
choose chooses chose chosen choosing
drink drinks drank drunk drinking
drive drives drove driven driving
eat eats ate eaten eating
fall falls fell fallen falling
feel feels felt felt feeling
forget forgets forgot forgotten forgetting
hear hears heard heard hearing
hold holds held held holding
lose loses lost lost losing
pay pays paid paid paying
put puts put put putting
sell sells sold sold selling
set sets set set setting
sit sits sat sat sitting
sleep sleeps slept slept sleeping
speak speaks spoke spoken speaking
spend spends spent spent spending
stand stands stood stood standing
swim swims swam swum swimming
teach teaches taught taught teaching
tell tells told told telling
understand understands understood understood understanding
wear wears wore worn wearing
win wins won won winning
break breaks broke broken breaking
build builds built built building
cut cuts cut cut cutting
draw draws drew drawn drawing
grow grows grew grown growing
hit hits hit hit hitting
let lets let let letting
mean means meant meant meaning
rise rises rose risen rising
shake shakes shook shaken shaking
show shows showed shown showing
throw throws threw thrown throwing
""".strip().splitlines()
}
# Ambiguous senses (lie/lay, hang/hanged/hung) and defectives require a richer
# lexical schema. Do not silently assign one sense or invent missing forms.
SKIP = frozenset("can could may might must shall should will would ought lie lay hang born".split())
VOWELS = frozenset("aeiou")


def paradigm(lemma, correct):
    if lemma in SKIP or not lemma.isascii() or not lemma.isalpha() or len(lemma) < 2:
        return None
    if not correct(lemma):
        return None
    if lemma in IRREGULAR:
        forms = IRREGULAR[lemma]
        return forms if all(correct(f) for cell in forms for f in cell.split("|")) else None
    consonant_y = lemma.endswith("y") and lemma[-2] not in VOWELS
    third = (lemma[:-1] + "ies" if consonant_y else
             lemma + "es" if lemma.endswith(("s", "x", "z", "ch", "sh", "o")) else lemma + "s")
    past = [lemma[:-1] + "ied"] if consonant_y else [lemma + "d" if lemma.endswith("e") else lemma + "ed"]
    present = [lemma[:-2] + "ying"] if lemma.endswith("ie") else []
    if lemma.endswith("e") and not lemma.endswith(("ee", "ye", "oe")):
        present.append(lemma[:-1] + "ing")
    present.append(lemma + "ing")
    # Stress is not encoded in orthography: prefer ordinary forms when valid,
    # and accept doubled consonants only when the provider validates them.
    if (len(lemma) >= 3 and lemma[-1] not in VOWELS | set("wxy")
            and lemma[-2] in VOWELS and lemma[-3] not in VOWELS):
        past.append(lemma + lemma[-1] + "ed")
        present.append(lemma + lemma[-1] + "ing")
    if lemma.endswith("c"):
        past.insert(0, lemma + "ked")
        present.insert(0, lemma + "king")
    p = next((f for f in past if correct(f)), None)
    ing = next((f for f in present if correct(f)), None)
    # The -ing form disambiguates plan/planned from the valid word planed
    # (plane). Require the same doubled stem in the past when attested.
    if ing == lemma + lemma[-1] + "ing" and correct(lemma + lemma[-1] + "ed"):
        p = lemma + lemma[-1] + "ed"
    if correct(third) and p and ing:
        return third, p, p, ing
    return None


def main():
    from mora.win.spelling_win import WindowsSpeller, _call, _release
    import ctypes as C
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--lang", choices=["en"], default="en")
    ap.add_argument("--provider", choices=["en-US", "en-GB"], default="en-US")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()
    sp = WindowsSpeller(args.provider)
    try:
        @lru_cache(maxsize=None)
        def correct(word):
            # Same Windows Check API as WindowsSpeller.check, but no Suggest:
            # candidate validation needs a yes/no answer. Enumerating spelling
            # suggestions for every rejected suffix dominates a full build.
            errors, error = C.c_void_p(), C.c_void_p()
            try:
                _call(sp.ptr, 4, (C.c_wchar_p, C.POINTER(C.c_void_p)), (word, C.byref(errors)))
                _call(errors, 3, (C.POINTER(C.c_void_p),), (C.byref(error),))
                return not bool(error)
            finally:
                _release(error)
                _release(errors)
        if not correct("running") or correct("runnning"):
            raise RuntimeError("English spelling provider failed its sanity check")
        if args.verify:
            rows = [line.split("\t") for line in (ROOT / "eval/cases_paradigms_en.tsv").read_text(encoding="utf-8").splitlines()
                    if line and not line.startswith("#")]
            failed = 0
            for lemma, *gold in rows:
                expected = None if gold == ["-"] else tuple(gold)
                got = paradigm(lemma, correct)
                if got != expected:
                    failed += 1
                    print(f"FAIL {lemma}: expected {expected}, got {got}")
            print(f"English morphology gold: {len(rows)-failed}/{len(rows)} ({args.provider})")
            return int(bool(failed))
        candidates = dict.fromkeys(IRREGULAR)
        for filename in ("dict_en.tsv", "vocabulary_en.tsv"):
            for line in (BASE / filename).read_text(encoding="utf-8").splitlines():
                word = line.split("\t")[0]
                if word.isascii() and word.isalpha() and word.islower():
                    candidates.setdefault(word, None)
        if args.limit is not None:
            if args.limit < 1:
                ap.error("--limit must be positive")
            candidates = dict.fromkeys(list(candidates)[:args.limit])
        rows = []
        for index, lemma in enumerate(candidates):
            forms = paradigm(lemma, correct)
            if forms:
                rows.append("\t".join((lemma, *forms)))
            if index and index % 10000 == 0:
                print(f"Checked {index}/{len(candidates)}; accepted {len(rows)}", flush=True)
        header = (f"# English principal parts; build_paradigms.py --lang en; provider {args.provider}\n"
                  "# Spelling-validated candidates, not a POS-tagged lexicon. Irregular links are curated.\n"
                  "# lemma<TAB>third_singular<TAB>past<TAB>past_participle<TAB>present_participle; alternatives: |\n")
        (BASE / "paradigms_en.tsv").write_text(header + "\n".join(sorted(rows)) + "\n", encoding="utf-8")
        print(f"Built {len(rows)} paradigms from {len(candidates)} candidates ({args.provider})")
        return 0
    finally:
        sp.close()


if __name__ == "__main__":
    raise SystemExit(main())
