"""English words in a German sentence - and vice versa.

## Why this exists

With the Windows spell checker enabled, English loanwords inside a German
sentence used to be "corrected":

    translate    -> 'tran Slate'
    translated   -> 'translatier'
    screenshot   -> 'screenst'
    placeholder  -> 'place holder'
    handover     -> 'hand Over'

The decoder is not the cause. Without the spell checker all fifty words of
the probe stay untouched; with it, five change. The de-DE checker knows no
English word but readily suggests something for every unknown word - and
`core._native_edit` accepted it.

The same pattern caused en-US to split "OpenAI" into "Open AI" (brand names
are handled separately); the general case is the loanword.

## The rule

A word is protected when all four conditions hold:

1. The **other** project language has it in its word list - with at least
   `lexicon.MIN_RATE`, exactly the threshold at which the other engine would
   know the word itself.
2. The **own** language does not know it. If it does, the existing paths
   decide (`lexicon.reviewed`, grammar, channel model); this protection has
   nothing to add and could only do harm.
3. It is at least `MIN_LENGTH` characters long. Below that, overlaps between
   the languages are mostly coincidence ("das"/"was" in English, "den"/"war"
   in German), and a short word is cheap to retype.
4. It is about the **word**, not its casing. "commit" may still become
   "Commit" - that is German spelling for a noun, not a correction.

## What the rule costs

Measured against the project's four error collections:

    eval/cases_correction_en.tsv   0 endangered typos
    eval/cases_correction_de.tsv   0
    eval/gold_typos_en.tsv         0
    eval/gold_typos.tsv            0

"Endangered" means: a word that MUST be corrected, unknown to its own
language and known to the other. There is none. The closest candidate was
"wich" (German past tense of "weichen", and a common typo for "which") - it
falls under condition 2 because `dict_en.tsv` lists "wich" as well.

## What it does not do

It makes no suggestions. Typing "transl" in a German sentence does not offer
"translate" - that would require the other word list in the candidate
search, which is a different question with a different price. This is only
about a correctly typed word staying correct.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from mora.engine.lexicon import MIN_RATE

# The other language. With a third language this becomes a list.
OTHER = {"de": "en", "en": "de"}

# Condition 3. Four rather than three, because "das", "was", "den", "war",
# "ist" and "die" are in both word lists and unrelated there.
MIN_LENGTH = 4


@lru_cache(maxsize=4)
def _vocabulary(file: str, threshold: float, min_length: int) -> frozenset:
    """Lowercase words of a word list with at least `threshold`.

    Takes 0.07 s for `dict_en.tsv` (118,198 words). Built on first use, not at
    start-up: it is only needed when the spell checker wants to change an
    unknown word.
    """
    words = set()
    with Path(file).open("r", encoding="utf-8") as f:
        for line in f:
            cells = line.rstrip("\n").split("\t")
            if len(cells) != 2 or len(cells[0]) < min_length:
                continue
            try:
                rate = float(cells[1])
            except ValueError:
                continue
            if rate >= threshold:
                words.add(cells[0].lower())
    return frozenset(words)


@lru_cache(maxsize=8)
def loanwords(base_dir: Path, language: str) -> frozenset:
    """The words of the other project language. Empty if there is none.

    Cached because the caller sits on the typing path (`core._allow_edit`);
    without the cache every query would read a file. Building it takes 53 ms
    (dict_en) or 75 ms (dict_de) - once per language and process, and only when
    the spell checker wants to change an unknown word at all.
    """
    other = OTHER.get(language)
    if not other:
        return frozenset()
    path = Path(base_dir) / f"dict_{other}.tsv"
    if not path.exists():
        return frozenset()
    return _vocabulary(str(path), float(MIN_RATE), MIN_LENGTH)


def is_loanword(word: str, own_known: bool, foreign: frozenset) -> bool:
    """Conditions 1 to 3. Condition 4 belongs to the caller."""
    if own_known or len(word) < MIN_LENGTH or not word.isalpha():
        return False
    return word.lower() in foreign
