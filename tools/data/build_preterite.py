'Build German preterite verb forms from present-tense paradigms and the installed Windows spell checker. Strong verbs need an unambiguous ablaut stem; weak or ambiguous forms are omitted.'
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

# Ablaut candidates change the last present-tense stem vowel according to strong-verb classes.
# The spell checker determines the applicable class; this table only proposes candidates.
ABLAUT = [
    ("ei", "ie"), ("ei", "i"),
    ("ie", "o"), ("ie", "a"), ("ie", "u"),
    ("i", "a"), ("i", "o"), ("i", "u"),
    ("e", "a"), ("e", "o"), ("e", "i"), ("e", "u"),
    ("ä", "a"), ("ä", "ie"), ("ö", "o"), ("ü", "o"), ("ü", "a"),
    ("a", "ie"), ("a", "u"), ("a", "i"), ("a", "o"),
    ("au", "ie"), ("au", "o"),
    ("o", "ie"), ("o", "a"),
    ("u", "ie"), ("u", "a"),
]
# Final consonants doubled or simplified in past stems, as in griff, ritt and litt.
GEMINATION = {"f": "ff", "t": "tt", "s": "ss", "d": "tt", "ss": "ß",
              "mm": "m", "nn": "n", "ll": "l", "tt": "t", "ff": "f"}


# Highly irregular forms are hand-reviewed and must not be overwritten. In particular, hob
# belongs to heben rather than haben.
IRREGULAR = frozenset(
    "sein haben werden koennen können muessen müssen duerfen dürfen sollen "
    "wollen moegen mögen wissen tun gehen stehen bringen denken "
    "genesen".split())


def stem_of(lemma: str) -> str | None:
    if lemma.endswith("en"):
        return lemma[:-2]
    if lemma.endswith(("eln", "ern", "n")):
        return lemma[:-1]
    return None


def ablaut_candidates(stem: str) -> list[str]:
    """Moegliche Praeteritumstaemme - Vokalwechsel, dann Auslautvarianten."""
    raw_value = []
    for alt, new_value in ABLAUT:
        pos = stem.rfind(alt)
        if pos < 0:
            continue
        # Change only the final vowel and not part of a longer vowel sequence: ei must not use
        # the e rule.
        if alt == "e" and stem[pos:pos + 2] in ("ei", "eu") :
            continue
        if alt in ("i", "e") and pos + 1 < len(stem) and stem[pos + 1] == "e":
            continue
        raw_value.append(stem[:pos] + new_value + stem[pos + len(alt):])
    out = []
    for candidate in raw_value:
        for form in (candidate,) + tuple(
                candidate[:-len(a)] + b for a, b in GEMINATION.items()
                if candidate.endswith(a)):
            if form not in out and form != stem:
                out.append(form)
    return out


# Stem endings requiring an epenthetic e in second-person past: fandest, lasest and assest.
# Shorter alternatives may be unusual or forms of different verbs.
LINKING_E_DU = ("t", "d", "s", "ß", "z", "x")


def forms(v: str) -> tuple[str, ...]:
    """Return six person/number forms for a past-tense stem."""
    du = v + ("est" if v.endswith(LINKING_E_DU) else "st")
    ihr = v + ("et" if v.endswith(("t", "d")) else "t")
    return (v, du, v, v + "en", ihr, v + "en")


def preterite_stem(lemma: str, correct, attested, foreign=lambda v: False,
                     present_tense=lambda v: False) -> str | None:
    'Return the unambiguous ablaut stem, or None for weak or ambiguous forms.'
    stem = stem_of(lemma)
    if stem is None or len(stem) < 2 or lemma in IRREGULAR:
        return None
    # Check regular past formation first. Regular verbs do not belong in this table; otherwise
    # sagen incorrectly acquires sog from saugen.
    link = "e" if stem.endswith(("t", "d", "chn", "ffn", "dn", "gn", "tm")) else ""
    if correct(stem + link + "te"):
        return None
    hits = []
    for v in ablaut_candidates(stem):
        # Reject a changed stem if it belongs to a different verb: bedank is from bedanken,
        # whereas bedenken requires bedachte.
        if foreign(v):
            continue
        # Four checks: the three forms specific to the past stem plus corpus evidence.
        if (correct(v) and correct(forms(v)[1]) and correct(v + "en")
                and attested(v) and attested(v + "en")):
            hits.append(v)
    if len(hits) > 1:
        # Reject candidates that are present-tense forms of other verbs. For halten, holt belongs
        # to holen, leaving hielt as the unique valid stem.
        hits = [v for v in hits if not present_tense(v)]
    return hits[0] if len(hits) == 1 else None


def main() -> int:
    from mora.win.spelling_win import WindowsSpeller
    show = 0
    for i, a in enumerate(sys.argv):
        if a == "--show":
            show = int(sys.argv[i + 1])
    sp = WindowsSpeller("de-DE")
    cache: dict[str, bool] = {}

    def correct(word: str) -> bool:
        value = cache.get(word)
        if value is None:
            value = sp.check(word).correct
            cache[word] = value
        return value

    from mora.engine.german import PARADIGMS
    lex = Lexicon.from_tsv(BASE / "dict_de.tsv")

    def attested(word: str) -> bool:
        return lex.logp_form(word) is not None

    lemmas = []
    for line in (BASE / "paradigms_de.tsv").read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        lemmas.append(line.split("\t")[0])
    # Auxiliary and modal verbs are hand-reviewed in german.py.
    for line in PARADIGMS.strip().splitlines():
        lemma = line.split()[0]
        if lemma not in lemmas:
            lemmas.append(lemma)
    print(f"Verben: {len(lemmas)}")
    known = set(lemmas)

    def foreign(v: str) -> bool:
        return (v + "en") in known or (v + "n") in known

    # Use present forms from both generated and hand-reviewed tables; holen is only in the
    # latter. Do not read GermanContext.forms here: it already includes the last run's past forms
    # and would make validation circular.
    present_forms = set()
    for line in (BASE / "paradigms_de.tsv").read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        present_forms.update(line.split("	")[1:])
    for line in PARADIGMS.strip().splitlines():
        present_forms.update(line.split()[1:])

    def present_tense(v: str) -> bool:
        if v in present_forms:
            return True
        # Also detect verbs absent from both tables: a -t candidate with a known infinitive is
        # another verb's third-person present, such as holt/holen versus nonexistent
        # hielt/hielen. This matches _finite_by_form.
        return v.endswith("t") and attested(v[:-1] + "en")

    t0 = time.perf_counter()
    lines, shown = [], []
    for i, lemma in enumerate(lemmas):
        v = preterite_stem(lemma, correct, attested, foreign, present_tense)
        if v is not None and not all(correct(f) for f in forms(v)):
            # If any generated form is invalid, omit the verb rather than ship a partly false
            # paradigm.
            v = None
        if v is not None:
            lines.append(lemma + "\t" + "\t".join(forms(v)))
            shown.append((lex.logp_form(v) or -99, lemma, v))
        if i and i % 1000 == 0:
            print(f"   {i}/{len(lemmas)}  found {len(lines)}  "
                  f"{time.perf_counter()-t0:.0f}s", flush=True)
    target = BASE / "preterite_de.tsv"
    head = "# Strong-verb past-tense paradigms, generated using Windows spell checking.\n"\
        "# infinitive<TAB>first sg<TAB>second sg<TAB>third sg<TAB>first pl<TAB>second pl<TAB>third pl\n"
    target.write_text(head + "\n".join(sorted(lines)) + "\n", encoding="utf-8")
    print(f"{len(lines)} ablaut stems in {target.name} "
          f"({time.perf_counter()-t0:.0f}s, {len(cache)} queries)")
    if show:
        shown.sort(reverse=True)
        print(f"\nTop {show} by frequency:")
        for _, lemma, v in shown[:show]:
            print(f"    {lemma:20s} -> {' '.join(forms(v))}")
    sp.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
