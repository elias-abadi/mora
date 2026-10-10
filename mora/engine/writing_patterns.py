"""Reviewed phrase continuations and unambiguous lexical enumerations.

These are explicit writing patterns, not probabilities inferred from
co-occurrence counts. No network or user text is stored here.
"""
import re
from functools import lru_cache
from pathlib import Path

from mora.app_paths import data_dir

WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")


# Confidence of a fixed phrase. A key of ONE word ("guten", "viel") does not
# determine the next word; there the share measured in the corpus is in the
# third column, and the engine's display threshold decides whether the
# suggestion is worth a glance.
FIXED_PHRASE = 0.98


@lru_cache(maxsize=4)
def phrases(language):
    """{key: [(next word, confidence), ...]} from phrases_<lang>.tsv.

    Several lines for the same key are allowed: "guten Morgen", "guten Tag",
    "guten Abend". The typed start of the next word then decides which one is
    meant.
    """
    path = data_dir() / f"phrases_{language}.tsv"
    rows: dict[tuple, list] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            cells = line.split("\t")
            if len(cells) < 2:
                continue
            try:
                sure = float(cells[2]) if len(cells) > 2 else FIXED_PHRASE
            except ValueError:
                sure = FIXED_PHRASE
            rows.setdefault(tuple(cells[0].lower().split()), []).append((cells[1], sure))
    for entries in rows.values():
        entries.sort(key=lambda e: -e[1])
    return rows


def continuation(language, text, typed=""):
    """(next word, confidence) for a known phrase at the end of the text, else None.

    `typed` is the already typed start of the next word. It chooses among
    several continuations of the same key and turns an uncertain key into a
    certain one: "guten" is open, "guten Mo" is not.
    """
    if not text or not text[-1].isspace():
        return None
    clause = re.split(r"[.!?;:\n\r]", text)[-1]
    if any(c in clause for c in "@/\\_`\""):
        return None
    low = typed.lower()
    matches = list(WORD.finditer(clause))
    for count in range(min(5, len(matches)), 0, -1):
        group = matches[-count:]
        if any(clause[a.end():b.start()] != " " for a, b in zip(group, group[1:])):
            continue
        if clause[group[-1].end():].strip():
            continue
        key = tuple(m.group().lower() for m in group)
        matching = [e for e in phrases(language).get(key, ())
                   if e[0].lower().startswith(low)]
        if not matching:
            continue
        form, sure = matching[0]
        if low and len(matching) == 1:
            # The typed start resolved the ambiguity.
            sure = max(sure, FIXED_PHRASE)
        return form, sure
    return None


_GROUPS = {
    "de": (
        "brot milch eier butter käse obst gemüse äpfel birnen bananen orangen tomaten kartoffeln reis nudeln fleisch fisch salz pfeffer zucker mehl wasser tee kaffee saft",
        "rot grün blau gelb orange violett schwarz weiß grau braun rosa lila",
        "montag dienstag mittwoch donnerstag freitag samstag sonntag",
        "januar februar märz april mai juni juli august september oktober november dezember",
    ),
    "en": (
        "bread milk eggs butter cheese fruit vegetables apples pears bananas oranges tomatoes potatoes rice pasta meat fish salt pepper sugar flour water tea coffee juice",
        "red green blue yellow orange purple black white gray grey brown pink violet",
        "monday tuesday wednesday thursday friday saturday sunday",
        "january february march april may june july august september october november december",
    ),
}
GROUPS = {lang: tuple(frozenset(row.split()) for row in rows) for lang, rows in _GROUPS.items()}


def enumeration_positions(language, text):
    """Three same-category items, optionally with and/or before the last.

    Never infer commas just from adjacent words: 'New York City' and
    'a large red car' are not enumerations. Wait for the third whole item.
    """
    if any(c in text for c in "@/\\_`\"\n\r"):
        return ()
    matches = [m for m in WORD.finditer(text) if m.end() < len(text)]
    positions = set()
    conjunctions = {"und", "oder"} if language == "de" else {"and", "or"}
    for group in GROUPS.get(language, ()):
        run = []
        joins = []
        for index, match in enumerate(matches):
            low = match.group().lower()
            if low in conjunctions and run:
                # A conjunction is allowed only immediately before an item.
                if index + 1 < len(matches) and matches[index + 1].group().lower() in group:
                    joins.append(index)
                    continue
            if low not in group:
                run, joins = [], []
                continue
            if run:
                gap = text[run[-1].end():match.start()]
                if not re.fullmatch(r"(?:,? | (?:und|oder|and|or) )", gap):
                    run, joins = [], []
            run.append(match)
            if len(run) >= 3 and len({m.group().lower() for m in run}) >= 3:
                for left, right in zip(run, run[1:]):
                    if text[left.end():right.start()] in {" ", ", "}:
                        positions.add(left.end())
    return tuple(sorted(positions))


def revision_limit(language, text, position):
    """Keep at most six recent category words available for a list comma."""
    matches = list(WORD.finditer(text))[-6:]
    vocabulary = frozenset().union(*GROUPS.get(language, ()))
    for m in matches:
        if m.group().lower() in vocabulary:
            position = min(position, m.end())
            break
    return position
