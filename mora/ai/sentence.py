"""Sentence check: when a sentence is finished, the repair model looks at it once.

Only small, safe edits survive (`safe_edits`): commas, capitalisation,
apostrophes, a word's ending or one of a few known confusions (has/have,
their/they're ...), a missing sentence end. Anything that inserts, drops or
reorders words is thrown away - the sentence keeps its wording.
"""
from __future__ import annotations

import difflib
import re

TOK = re.compile(r"[A-Za-zÄÖÜäöüß0-9]+(?:['’][A-Za-z]+)?|[^\sA-Za-zÄÖÜäöüß0-9]")
WORDLIKE = re.compile(r"[A-Za-zÄÖÜäöüß0-9]")

# Word pairs a repair may swap although they differ by more than an ending.
CONFUSIONS = {frozenset(p) for p in [
    ("has", "have"), ("is", "are"), ("was", "were"), ("does", "do"), ("doesn't", "don't"),
    ("their", "there"), ("their", "they're"), ("there", "they're"), ("your", "you're"),
    ("its", "it's"), ("then", "than"), ("to", "too"), ("a", "an"), ("lose", "loose"),
    ("affect", "effect"), ("fewer", "less"), ("who", "whom"),
    ("das", "dass"), ("seit", "seid"), ("wider", "wieder"),
]}


# Small words a repair may add or drop once per sentence ("I am agree" -> "I agree").
FUNCTION = {"a", "an", "the", "am", "is", "are", "to", "of", "der", "die", "das", "ein", "eine", "zu"}


def _plain(w: str) -> str:
    return w.replace("'", "").replace("’", "").lower()


def _tokens(text: str) -> list[str]:
    return TOK.findall(text)


def _word_ok(a: str, b: str) -> bool:
    """May word a become word b?"""
    if a.lower() == b.lower():
        return True                                   # case only
    if a.replace("'", "").replace("’", "").lower() == b.replace("'", "").replace("’", "").lower():
        return True                                   # apostrophe only (dont -> don't)
    if frozenset((a.lower(), b.lower())) in CONFUSIONS or \
            frozenset((_plain(a), _plain(b))) in {frozenset(map(_plain, c)) for c in CONFUSIONS}:
        return True
    # an ending: same stem, at most 3 letters differ at the end (live -> lives, Kollege -> Kollegen)
    k = 0
    while k < min(len(a), len(b)) and a[k].lower() == b[k].lower():
        k += 1
    return k >= 3 and len(a) - k <= 3 and len(b) - k <= 3


def safe_edits(original: str, repaired: str, max_edits: int = 4) -> str:
    """`original` with only the safe changes from `repaired` applied."""
    a, b = _tokens(original), _tokens(repaired)
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    out: list[str] = []
    edits = 0
    function_used = False
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            out.extend(a[i1:i2])
            continue
        old, new = a[i1:i2], b[j1:j2]
        if not all(t in ",.!?;:" for t in old + new if not WORDLIKE.match(t)):
            out.extend(old)
            continue
        old_words = [t for t in old if WORDLIKE.match(t)]
        new_words = [t for t in new if WORDLIKE.match(t)]
        if len(old_words) == len(new_words):
            # word by word: keep each pair the user meant, take each safe repair
            if not old_words:
                out.extend(new)                       # punctuation only
                edits += 1
                continue
            for x, y in zip(old_words, new_words):
                if _word_ok(x, y):
                    out.append(y)
                    edits += x != y
                else:
                    out.append(x)
            # punctuation inside the block follows the repair
            if any(not WORDLIKE.match(t) for t in new) or any(not WORDLIKE.match(t) for t in old):
                tail = [t for t in new if not WORDLIKE.match(t)]
                out.extend(tail)
                edits += tail != [t for t in old if not WORDLIKE.match(t)]
            continue
        extra = [w.lower() for w in (old_words if len(old_words) > len(new_words) else new_words)]
        rest = [w.lower() for w in (new_words if len(old_words) > len(new_words) else old_words)]
        diff = list(extra)
        for w in rest:
            if w in diff:
                diff.remove(w)
        if (not function_used and len(diff) == 1 and diff[0] in FUNCTION
                and abs(len(old_words) - len(new_words)) == 1):
            out.extend(new)                           # one small word added or dropped
            function_used = True
            edits += 1
        else:
            out.extend(old)                           # rewording: keep the user's words
    if edits == 0 or edits > max_edits:
        return original
    return _join(original, out)


def _join(original: str, toks: list[str]) -> str:
    """Rebuild text from tokens with the original's spacing style."""
    text = ""
    for t in toks:
        if not text:
            text = t
        elif t in ",.!?;:)" or text.endswith("("):
            text += t
        else:
            text += " " + t
    lead = original[:len(original) - len(original.lstrip())]
    trail = original[len(original.rstrip()):]
    return lead + text + trail
