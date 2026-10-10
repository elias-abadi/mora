'Remove nonverbs from paradigm tables. Validate against corpus noun evidence and spell-checker responses, preserving reviewed verb overrides.'
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from mora.engine.lexicon import Lexicon  # noqa: E402
from mora.engine.sentence_context import ADJECTIVES  # noqa: E402

# Adjective suffixes count only alongside condition 1. Verbs such as erledigen and beruhigen
# share these endings but have attested forms.
ADJECTIVE_ENDING = ("ig", "lich", "isch", "haft", "sam", "bar", "los", "voll")


def explanation(lemma: str, lemmas: set, lex: Lexicon) -> str | None:
    'Explain alternative analyses of this supposed base form.'
    if not lemma.endswith("en"):
        return None
    stem = lemma[:-2]
    if stem.endswith("end") and stem[:-3] + "en" in lemmas:
        return "present participle"
    if stem in ADJECTIVES or stem.endswith(ADJECTIVE_ENDING):
        return "inflected adjective"
    if "zu" in lemma[1:-2] and lemma.replace("zu", "", 1) in lemmas:
        return "zu-infinitive"
    if lex.noun_logp(lemma) is not None:
        # A plural noun needs a known singular. Otherwise nominalized infinitives such as das
        # Shoppen would incorrectly block real verbs.
        for singular in (lemma[:-1], lemma[:-2]):
            if len(singular) > 2 and lex.noun_logp(singular) is not None:
                return "plural noun"
    return None


def clean_up(language: str, write: bool) -> int:
    path = BASE / f"paradigms_{language}.tsv"
    if not path.exists():
        print(f"[{language}] no paradigm table")
        return 0
    lines = path.read_text(encoding="utf-8").splitlines()
    lex = Lexicon.from_tsv(BASE / f"dict_{language}.tsv",
                           bigram_path=BASE / f"bigrams_{language}.tsv")
    lemmas = {z.split("\t")[0] for z in lines if z and not z.startswith("#")}

    keep, removed_values = [], []
    for z in lines:
        if not z or z.startswith("#"):
            keep.append(z)
            continue
        parts = z.split("\t")
        if len(parts) != 7:
            keep.append(z)
            continue
        lemma, du, er = parts[0], parts[2], parts[3]
        if lex.is_known(du) or lex.is_known(er):
            keep.append(z)
            continue
        reason = explanation(lemma, lemmas, lex)
        if reason is None:
            keep.append(z)
            continue
        removed_values.append((lemma, reason))

    print(f"[{language}] retained {len(lemmas) - len(removed_values)}, removed {len(removed_values)}")
    for reason, count in Counter(g for _, g in removed_values).most_common():
        examples = " ".join(l for l, g in removed_values if g == reason)[:110]
        print(f"  {reason:22} {count:4}  {examples}")
    if write:
        path.write_text("\n".join(keep) + "\n", encoding="utf-8")
        print(f"  Written: {path.name}")
    return 0


def main() -> int:
    languages = [a for a in sys.argv[1:] if not a.startswith("--")] or ["de"]
    write = "--verify" not in sys.argv
    for language in languages:
        clean_up(language, write)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
