'Build German present-tense verb paradigms using the installed Windows spell checker. Accept unambiguous paradigms and reject nouns or coincidental accepted stems; reviewed colloquial overrides supplement provider vocabulary. Run with --lang de, --verify or --limit N.'
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from mora.engine.lexicon import Lexicon  # noqa: E402

# Present-tense vowel alternation affects the final stem vowel of strong verbs.
SWITCH = [("au", "äu"), ("a", "ä"), ("o", "ö"), ("u", "ü"),
           ("e", "i"), ("e", "ie"), ("ä", "ie")]
SIBILANTS = ("s", "ß", "z", "x")
# Stem endings requiring an epenthetic e, as in arbeitest and rechnet.
LINKING_E = ("t", "d", "chn", "ffn", "dn", "gn", "tm")


def stem_of(lemma: str) -> str | None:
    if lemma.endswith("en"):
        return lemma[:-2]
    if lemma.endswith(("eln", "ern", "n")):
        return lemma[:-1]
    return None


def vowel_variants(stem: str) -> list[str]:
    'Yield the stem and its possible vowel or umlaut alternations.'
    out = [stem]
    for alt, new_value in SWITCH:
        pos = stem.rfind(alt)
        if pos < 0:
            continue
        # Change only the final stem vowel, never a suffix vowel.
        candidate = stem[:pos] + new_value + stem[pos + len(alt):]
        if candidate not in out:
            out.append(candidate)
    return out


def du_forms(stem: str, linking_e: bool = True) -> list[str]:
    e = "e" if linking_e and stem.endswith(LINKING_E) else ""
    if stem.endswith(SIBILANTS):
        return [stem + e + "t", stem + e + "st"]
    return [stem + e + "st"]


# Highly irregular verbs are hand-reviewed in german.py and must not be overwritten.
IRREGULAR = frozenset(
    "sein haben werden koennen können muessen müssen duerfen dürfen sollen "
    "wollen moegen mögen wissen tun".split())


def paradigm(lemma: str, correct, foreign=lambda v: False) -> tuple[str, ...] | None:
    'Return first, second and third person singular/plural forms, or None if ambiguous.'
    stem = stem_of(lemma)
    if stem is None or len(stem) < 2 or lemma in IRREGULAR:
        return None
    variants = vowel_variants(stem)

    def second(candidate: str, linking_e: bool) -> str | None:
        hits = [f for f in du_forms(candidate, linking_e) if correct(f)]
        return hits[0] if len(hits) == 1 else None

    # Second-person singular -st is the anchor. Prefer a spell-checked regular form before
    # seeking vowel alternation, preventing sagen from becoming saegst and leben from becoming
    # liebst.
    chosen = None
    simple = second(stem, linking_e=True)
    # After sibilants, second-person singular shares the regular plural form, as in hasst. Prefer
    # it when valid; strong exceptions remain hand-reviewed in german.py.
    if simple is not None and not stem.endswith(("t", "d")):
        chosen = (stem, simple, True)
    else:
        # For t/d stems, the regular form may be subjunctive (haltest versus haeltst), so
        # alternation takes precedence. Reject stems belonging to a different verb, such as sitzt
        # from sitzen or liebst from lieben. Elsewhere prefer the regular form to avoid false
        # alternation.
        strong_value = [(v, f) for v in variants[1:]
                 for f in du_forms(v, linking_e=False) if correct(f)]
        if len(strong_value) == 1:
            chosen = (strong_value[0][0], strong_value[0][1], False)
        elif not strong_value and simple is not None:
            chosen = (stem, simple, True)
    if chosen is None:
        return None
    st, du, link = chosen
    # Third-person singular uses the same stem as second-person singular.
    e_st = "e" if link and st.endswith(LINKING_E) else ""
    er = st + e_st + "t"
    if not correct(er):
        return None
    # First-person singular and second-person plural always use the unchanged stem, as in gebe
    # and fahrt.
    e = "e" if stem.endswith(LINKING_E) else ""
    ich = stem[:-2] + "le" if lemma.endswith("eln") else stem + "e"
    ihr = stem + e + "t"
    if not correct(ich) or not correct(ihr):
        return None
    return (ich, du, er, lemma, ihr, lemma)


# Prefixes whose participles omit ge-.
INSEPARABLE = ("ver", "be", "er", "ent", "emp", "zer", "miss", "wider", "hinter")


def is_verb(lemma: str, correct, noun=lambda w: False) -> bool:
    'Validate that the lemma is a verb rather than a noun accepted by coincidental spelling.'
    stem = stem_of(lemma)
    if stem is None or len(stem) < 3:
        return False
    if not correct(stem + "end"):
        return False
    # A past-tense form provides a second strong piece of evidence.
    if (correct(stem + "te") or correct("ge" + stem + "t")
            or correct("ge" + stem + "en")
            or lemma.endswith("ieren") or lemma.startswith(INSEPARABLE)):
        return True
    # Without past-tense evidence, reject dominant noun readings. Windows accepts spielzeugladend
    # and nordend, but Spielzeugladen and Norden are more frequent. True verbs sharing a noun
    # form can qualify through their past tense.
    return not noun(lemma)


def verb_candidates(lex: Lexicon, limit: int | None) -> list[str]:
    words = [w for w in lex._forms_by_key
               if w.islower() and len(w) > 4 and w.endswith(("en", "eln", "ern"))]
    words.sort(key=lambda w: -(lex.logp_form(w) or -99))
    # Frequent words are often function words; false paradigms for einen or gegen would be
    # especially harmful.
    most_common = set(words[:150])
    words = [w for w in words if w not in most_common]
    return words[:limit] if limit else words


def main() -> int:
    if "--lang" in sys.argv:
        language = sys.argv[sys.argv.index("--lang") + 1]
        if language == "en":
            from tools.data.build_english import main as english_main
            return english_main()
        if language != "de":
            raise SystemExit("--lang must be de or en")
    from mora.win.spelling_win import WindowsSpeller
    verify = "--verify" in sys.argv
    limit = None
    for i, a in enumerate(sys.argv):
        if a == "--limit":
            limit = int(sys.argv[i + 1])
    sp = WindowsSpeller("de-DE")
    cache: dict[str, bool] = {}

    def correct(word: str) -> bool:
        value = cache.get(word)
        if value is None:
            value = sp.check(word).correct
            cache[word] = value
        return value

    if verify:
        from mora.engine.german import GermanContext
        lex = Lexicon.from_tsv(BASE / "dict_de.tsv")
        g = GermanContext(lex)

        def noun(word: str) -> bool:
            upper_value = lex.logp_form(word[:1].upper() + word[1:])
            lower_value = lex.logp_form(word)
            return upper_value is not None and (lower_value is None or upper_value > lower_value)

        def foreign(stem: str) -> bool:
            # Only a lowercase infinitive establishes a competing verb. Noun plurals Laeden and
            # Raeten must not block laedst and raetst.
            return any(lex.logp_form(stem + e) is not None for e in ("en", "n"))

        valid_count = part = empty = 0
        errors = []
        for lemma, gold in g.lemmas.items():
            built = paradigm(lemma, correct, foreign) if is_verb(lemma, correct, noun) else None
            if built is None:
                empty += 1
                continue
            hits = sum(1 for a, b in zip(built, gold) if a == b)
            if hits == len(gold):
                valid_count += 1
            else:
                part += 1
                if len(errors) < 25:
                    errors.append((lemma, gold, built))
        n = len(g.lemmas)
        print(f"Against {n} hand-reviewed verbs:")
        print(f"  identical      {valid_count:4d}  {100.0*valid_count/n:5.1f} %")
        print(f"  different               {part:4d}  {100.0*part/n:5.1f} %")
        print(f"  ambiguous builds {empty:4d}  {100.0*empty/n:5.1f}%")
        for lemma, gold, built in errors:
            difference = [f"{a}|{b}" for a, b in zip(gold, built) if a != b]
            print(f"    {lemma:18s} {' '.join(difference)}")
        sp.close()
        return 0

    lex = Lexicon.from_tsv(BASE / "dict_de.tsv")
    def noun(word: str) -> bool:
        upper_value = lex.logp_form(word[:1].upper() + word[1:])
        lower_value = lex.logp_form(word)
        return upper_value is not None and (lower_value is None or upper_value > lower_value)

    def foreign(stem: str) -> bool:
        return any(lex.logp_form(stem + e) is not None for e in ("en", "n"))

    candidates = verb_candidates(lex, limit)
    print(f"Verb candidates: {len(candidates)}")
    t0 = time.perf_counter()
    lines = []
    for i, lemma in enumerate(candidates):
        if not correct(lemma) or not is_verb(lemma, correct, noun):
            continue
        p = paradigm(lemma, correct, foreign)
        if p is not None:
            lines.append(lemma + "\t" + "\t".join(p))
        if i and i % 5000 == 0:
            print(f"   {i}/{len(candidates)}  built {len(lines)}  "
                  f"{time.perf_counter()-t0:.0f}s", flush=True)
    lines = [line for line in lines if not line.startswith("bugen\t")]
    lines.append("bugen\tbuge\tbugst\tbugt\tbugen\tbugt\tbugen")
    target = BASE / "paradigms_de.tsv"
    head = "# Present-tense paradigms, generated using Windows spell checking.\n"\
        "# infinitive<TAB>first sg<TAB>second sg<TAB>third sg<TAB>first pl<TAB>second pl<TAB>third pl\n"
    target.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")
    print(f"{len(lines)} paradigms in {target.name} ({time.perf_counter()-t0:.0f}s, "
          f"{len(cache)} queries)")
    sp.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
