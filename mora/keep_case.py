"""Keep the writer's capitalisation (setting `fix_case` off).

Some writers capitalise on purpose - or never - and want mora to leave that
alone everywhere: autocorrection, autofill and the AI revision. Instead of
teaching every rule and model to skip casing, the result is mapped back onto
what was typed, word by word:

- a word that differs only in casing gets the typed spelling back;
- a corrected word ("hasu" -> "Haus") takes the casing pattern of the typed one
  ("haus");
- a word the correction inserted keeps its own spelling (there is no typed
  casing to follow).
"""
from __future__ import annotations

import difflib
import re

_TOKEN = re.compile(r"\w+(?:['’]\w+)*|\W+", re.UNICODE)


def _is_word(token: str) -> bool:
    return bool(token) and (token[0].isalnum() or token[0] == "_")


def follow_case(typed: str, word: str) -> str:
    """`word` in the casing pattern of `typed` (both single words)."""
    if word.lower() == typed.lower():
        return typed
    letters = [c for c in typed if c.isalpha()]
    if not letters:
        return word
    if all(c.islower() for c in letters):
        return word.lower()
    if len(letters) > 1 and all(c.isupper() for c in letters):
        return word.upper()
    if typed[:1].isupper():
        return word[:1].upper() + word[1:]
    return word[:1].lower() + word[1:]


def keep_case(original: str, revised: str) -> str:
    """`revised` with every word that corresponds to a typed word in the typed casing."""
    if not original or not revised or original == revised:
        return revised
    old = _TOKEN.findall(original)
    new = _TOKEN.findall(revised)
    matcher = difflib.SequenceMatcher(None, [t.lower() for t in old], [t.lower() for t in new],
                                      autojunk=False)
    out: list[str] = []
    for op, a1, a2, b1, b2 in matcher.get_opcodes():
        if op == "equal":
            out.extend(old[a1:a2])        # same words: exactly as typed
            continue
        olds = [t for t in old[a1:a2] if _is_word(t)]
        news = new[b1:b2]
        if op == "replace" and len(olds) == sum(1 for t in news if _is_word(t)):
            # one corrected word for one typed word ("hasu" -> "Haus")
            pool = iter(olds)
            out.extend(follow_case(next(pool), t) if _is_word(t) else t for t in news)
        else:
            out.extend(news)
    return "".join(out)
