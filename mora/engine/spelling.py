"""Platform independent policy for native spelling suggestions."""
def distance(a, b):
    """Damerau-Levenshtein (adjacent transpositions), short words only."""
    rows = [list(range(len(b) + 1))]
    for i, ca in enumerate(a, 1):
        row = [i]
        for j, cb in enumerate(b, 1):
            value = min(row[-1] + 1, rows[-1][j] + 1, rows[-1][j-1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j-2] and a[i-2] == cb:
                value = min(value, rows[-2][j-2] + 1)
            row.append(value)
        rows.append(row)
    return rows[-1][-1]


def ambiguous(word, target, choices):
    d = distance(word.lower(), target.lower())
    return any(s != target.lower() and distance(word.lower(), s) <= d + 1
               and s[:max(2, len(word) - 3)] != target.lower()[:max(2, len(word) - 3)]
               for s in choices)


def unique_replacement(word, result):
    options = list(result.suggestions)
    if result.replacement:
        options = [result.replacement]
    if not options:
        return None
    # Capitalisation variants are one lexical choice; preserve the provider's
    # order (typically the lowercase verb, or the correctly capitalised noun).
    unique = {}
    for s in options:
        unique.setdefault(s.lower(), s)
    if len(unique) != 1:
        return None
    target = next(iter(unique.values()))
    if (len(word) < 3 or len(target) > 64 or len(target.split()) > 3
            or not all(c.isalpha() or c == " " for c in target)
            or distance(word.lower(), target.lower()) > 2):
        return None
    return target


# Characters a spell checker may INSERT into a word without changing a
# letter: the missing space and the missing apostrophe.
_INSERTABLE = " '’"


def _separated_only(suggestion: str, word: str) -> bool:
    """Is the suggestion the typed word with inserted separators - and nothing
    else?

    The first letter is exempt: `separator_only` resets its casing to the
    user's anyway ("youre" -> "You're" -> "you're"). Every other letter must
    stay as it is.
    """
    # Not via `_without_separator`: that lowercases and would swallow exactly the
    # difference that matters here.
    without = _raw_without_separator(suggestion)
    return (len(without) == len(word) and without[1:] == word[1:]
            and without[:1].lower() == word[:1].lower())


def _raw_without_separator(word: str) -> str:
    for c in _INSERTABLE:
        word = word.replace(c, "")
    return word


def _without_separator(word: str) -> str:
    return _raw_without_separator(word).lower()


def separator_only(word, result):
    """A suggestion that is exactly the typed word with inserted separators - not
    a single letter changes.

    This is the safest of all corrections, and one the engine cannot find on
    its own:

    * Joined forms such as "vorallem" or "garnicht" occur in the news corpus and
      therefore in dict_de.tsv. A known word is never corrected - so they would
      stay, although the spell checker rejects them.
    * English contractions without apostrophe: "dont" -> "don't",
      "youre" -> "you're", "isnt" -> "isn't". The word list does not even
      contain them.

    Because no letter changes, there is no competing word stem to be wrong
    about.

    The casing of the first letter stays the user's.

    Not split:

    * a word with a lower-to-upper change ("OpenAI", "MarketBeat") - that is a
      name. en-US suggests "Open AI" for the correctly written "OpenAI".
    * into a one-letter piece ("kinda" -> "kind a", "usa" -> "us a"), the same
      rule as clean_dict.separator_form.
    * a suggestion that changes the casing in addition to inserting a separator:
      de-DE suggests "Auto Fill" for "autofill", and with the user's casing in
      front that became "auto Fill" - neither German nor English. The safety of
      this function rests on no letter changing; where one does, it does not
      apply. Affected are compound technical words the checker does not know
      ("backendcode" -> "backend Code"); "vor allem", "gar nicht", "don't" and
      "mit ansehen" change no letter and are unaffected.
    """
    if any(a.islower() and b.isupper() for a, b in zip(word, word[1:])):
        return None
    hits = [s for s in result.suggestions
               if any(c in s for c in _INSERTABLE) and _separated_only(s, word)
               and all(len(part) >= 2 for part in s.split())]
    if not hits:
        return None
    for s in hits:
        if s[:1].isupper() == word[:1].isupper():
            return s
    target = hits[0]
    return (word[:1] + target[1:]) if word[:1].isalpha() else target


def spacing_only(word, result):
    """Former name of separator_only; kept for callers."""
    return separator_only(word, result)
