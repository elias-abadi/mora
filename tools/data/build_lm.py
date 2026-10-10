'Build language-model parameters and compound tables from the shipped vocabulary. Compound analysis selects the most likely split into known parts, allowing a German linking s. Runtime users do not need this builder.'
from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path

from mora.engine.lexicon import MIN_RATE

SUFFIXES = ("n", "s", "e", "en", "er", "es", "em", "ns", "ern", "nen", "t", "st", "te", "ten",
            "est", "ste", "sten", "ere", "eren", "erem", "eres", "in", "innen")
# Keyboard transliterations for language-specific characters.
TRANSCRIPTIONS = {
    "de": {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"},
    "en": {},
}
MIN_PART = 3
ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"


def load_words(path: Path) -> dict[str, float]:
    words: dict[str, float] = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            cells = line.rstrip("\n").split("\t")
            if len(cells) != 2 or not cells[0].isalpha():
                continue
            try:
                words[cells[0]] = float(cells[1])
            except ValueError:
                continue
    return words


def split_compound(word: str, known: dict[str, float], linking_s=True) -> tuple[str, str] | None:
    'Return the most likely two-part known compound, including a linking s, or None.'
    low = word.lower()
    best = None
    best_score = 0.0
    for i in range(MIN_PART, len(low) - MIN_PART + 1):
        head, tail = low[:i], low[i:]
        h, t = known.get(head, 0.0), known.get(tail, 0.0)
        if h and t:
            score = math.log(h) + math.log(t)
            if best is None or score > best_score:
                best, best_score = (head, tail), score
        if linking_s and low[i] == "s" and len(tail) - 1 >= MIN_PART:
            t2 = known.get(tail[1:], 0.0)
            if h and t2:
                score = math.log(h) + math.log(t2) - 1.0
                if best is None or score > best_score:
                    best, best_score = (head, tail[1:]), score
    return best


def split_inflection(word: str, known: dict[str, float], suffixes=SUFFIXES) -> tuple[str, str] | None:
    low = word.lower()
    for sfx in sorted(suffixes, key=len, reverse=True):
        if low.endswith(sfx) and len(low) - len(sfx) >= 4:
            base = low[:-len(sfx)]
            if base in known and known[base] >= 2000:
                return base, sfx
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", choices=["de", "en"], default="de")
    args = ap.parse_args()
    suffixes = SUFFIXES if args.lang == "de" else ("s", "es", "ed", "ing", "er", "est", "ly")
    linking_s = args.lang == "de"
    words = load_words(BASE / f"dict_{args.lang}.tsv")
    known_lower: dict[str, float] = defaultdict(float)
    for w, r in words.items():
        if r >= MIN_RATE:
            known_lower[w.lower()] += r
    rare = {w: r for w, r in words.items() if r < MIN_RATE and len(w) >= 6}
    print(f"Lexicon: {len(known_lower)} known words, {len(rare)} rare unknown words with at least 6 characters")

    n_comp = n_infl = n_other = 0
    heads: dict[str, float] = defaultdict(float)
    tails: dict[str, float] = defaultdict(float)
    sfx_counts: dict[str, float] = defaultdict(float)
    for w, r in rare.items():
        c = split_compound(w, known_lower, linking_s)
        if c:
            n_comp += 1
            continue
        i = split_inflection(w, known_lower, suffixes)
        if i:
            n_infl += 1
            continue
        n_other += 1
    total = n_comp + n_infl + n_other
    if not total:
        raise ValueError("No rare dictionary entries available for estimation")
    p_comp, p_infl = n_comp / total, n_infl / total
    # Frequency-weighted casing of unknown words: names and compounds tend to be capitalized.
    upper_mass = sum(r for w, r in rare.items() if w[:1].isupper())
    p_oov_upper = upper_mass / max(1e-9, sum(rare.values()))
    print(f"Capitalized share among unknown words: {100*p_oov_upper:.1f} %")
    print(f"Among unknown words: compounds {100*p_comp:.1f}%, inflections {100*p_infl:.1f}%, other {100*n_other/total:.1f}%")

    # First/last parts from all splittable lexicon words (type-weighted)
    n_all = 0
    for w, r in words.items():
        if len(w) < 6:
            continue
        c = split_compound(w, known_lower, linking_s)
        if c:
            wgt = math.log1p(r)
            heads[c[0]] += wgt
            tails[c[1]] += wgt
            n_all += 1
        else:
            i = split_inflection(w, known_lower, suffixes)
            if i:
                sfx_counts[i[1]] += math.log1p(r)
    print(f"splittable lexicon words: {n_all}, first parts {len(heads)}, last parts {len(tails)}")
    # p_more: proportion of compounds whose final component can itself split, yielding three
    # components.
    three = sum(1 for w in words if len(w) >= 9 and (c := split_compound(w, known_lower, linking_s))
                and split_compound(c[1], known_lower, linking_s))
    p_more = three / max(1, n_all)

    with (BASE / f"compound_{args.lang}.tsv").open("w", encoding="utf-8") as f:
        for part, c in sorted(heads.items(), key=lambda kv: -kv[1]):
            f.write(f"H\t{part}\t{c:.3f}\n")
        for part, c in sorted(tails.items(), key=lambda kv: -kv[1]):
            f.write(f"T\t{part}\t{c:.3f}\n")
        for s, c in sorted(sfx_counts.items(), key=lambda kv: -kv[1]):
            f.write(f"S\t{s}\t{c:.3f}\n")

    # Bigram weight on the historical development sentences
    from mora.engine.charmodel import CharModel
    from mora.engine.lexicon import Lexicon
    from mora.engine.lm import LanguageModel
    lex = Lexicon.from_tsv(BASE / f"dict_{args.lang}.tsv")
    cm = CharModel()
    cm.train(words.items())
    # English evaluation sentences are strictly held out: no weight selection
    # on the new benchmark. Until a separate development corpus exists, use
    # an explicit untuned interpolation prior. Preserve the German build.
    sents = [] if args.lang == "en" else [l.strip() for l in (ROOT / "eval" / f"sentences_{args.lang}.txt").read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.startswith("#")]
    best_w, best_ll = 0.5, -1e18
    for w in ((0.5,) if args.lang == "en" else (0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)):
        lm = LanguageModel(lex, cm, bigram_path=BASE / f"bigrams_{args.lang}.tsv")
        lm.bigram_weight = w
        lm._log_bw = math.log(w)
        lm._log_uw = math.log(1 - w)
        ll = 0.0
        for s in sents:
            prev = "<s>"
            for tok in s.replace(",", " ,").replace(".", "").split():
                ll += lm.logp_next(prev, tok)
                prev = tok
        print(f"  Bigram weight {w}: log-Likelihood {ll:.1f}")
        if ll > best_ll:
            best_w, best_ll = w, ll
    params = {
        "bigram_weight": best_w,
        "oov_char_scale": 1.0,
        "p_compound": round(p_comp, 4),
        "p_inflection": round(p_infl, 4),
        "p_more": round(p_more, 4),
        "p_oov_upper": round(p_oov_upper, 4),
        # ASCII transliterations are channel operations.
        "transcriptions": TRANSCRIPTIONS.get(args.lang, {}),
        # Only genuine sentence adjacency counts support next-word prediction.
        "bigram_kind": "cooccurrence",
        "source": "build_lm.py from dict_%s.tsv; bigram weight estimated on eval/sentences_%s.txt"
                  % (args.lang, args.lang),
    }
    if args.lang == "en":
        params["source"] = "build_lm.py from dict_en.tsv; bigram weight fixed at untuned prior 0.5; no evaluation data used"
    (BASE / f"lm_{args.lang}.json").write_text(json.dumps(params, indent=2), encoding="utf-8")
    print("->", BASE / f"lm_{args.lang}.json", params)


if __name__ == "__main__":
    main()
