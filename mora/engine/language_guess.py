"""Which language is being typed right now?

Why this is needed: the language rules (commas, capitalisation, agreement)
belong to the SELECTED language. Someone with German selected who writes an
English sentence would otherwise get no comma and no capital "I". That is
not a flaw of the English rules but a missing switch.

How: by function words. They are the most frequent words of every
language, they form a closed class, and they occur in every sentence. Words
that exist in both languages ("in", "is", "war", "die", "man", "hat", "so",
"an") do NOT count - they are no evidence. Content words do not count
either: technical terms and names in German text are often English ("Das
Deployment ist durchgelaufen"), which is exactly where detection by word
list fails.

This is not general language identification but a decision between exactly
the languages mora knows.
"""
from __future__ import annotations

import re
from collections import deque

WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*", re.UNICODE)

# Function words that exist ONLY in this language. Shared forms are
# deliberately in neither set.
_GERMAN_WORDS = frozenset("""
der den dem des eine einen einem einer eines und oder aber sondern denn
nicht nichts noch schon auch nur sehr mehr weniger etwas
ich du wir ihr sie mich dich uns euch mir dir ihm ihnen sich
mein meine meinen meinem meiner dein deine deinen deinem
unser unsere unseren unserem euer eure euren
ist sind bin bist seid war warst waren wart gewesen
habe hast hat haben habt hatte hatten gehabt
wird werden wirst werdet wurde wurden geworden
kann kannst koennen können könnt konnte konnten
muss musst muessen müssen müsst musste mussten
darf duerfen dürfen soll sollen sollte will wollen wollte
moechte möchte moechten möchten
dass weil wenn obwohl damit sobald falls bevor nachdem seitdem waehrend während
auf fuer für mit nach von zu zum zur bei aus ueber über unter vor hinter neben
zwischen gegen ohne durch um seit trotz wegen
schon wieder immer nie jetzt heute gestern morgen dann dort hier
sehr wirklich vielleicht leider natuerlich natürlich trotzdem deshalb
wie wo wann warum wieso weshalb wer welche welcher welches
bitte danke gerne alles alle beide jeder jede jedes kein keine keinen
""".split())

_ENGLISH_WORDS = frozenset("""
the and but or nor because although while unless whenever if
not never nothing already still only very much many few
i you he she it we they me him her them us
my your his their our its mine yours theirs
am are was were been being
have has had having
will would shall should can could may might must
do does did doing done went
of to for with from into onto about above below between through during
against without within upon toward towards
this that these those there here then when where why how what which who whom
please thanks thank sorry maybe really actually however therefore
something anything everything nothing somebody anybody everybody
always sometimes usually often rarely never
been isn aren wasn weren don doesn didn won wouldn couldn shouldn
let get got make made take took give gave
""".split())

# Whatever is in both sets is no evidence. On top of that, the German forms
# that are also common English words ("war", "hat", "will", "man", "bald",
# "hell", "fast", "gift", "rat", "list", "kind", "brand"). Removing them from
# the sets is cheaper than handling them while counting - and keeps the rule
# readable: evidence is unambiguous.
#
# Checked against `dict_de.tsv` and `dict_en.tsv`: an evidence word must be at
# least five times as frequent in ITS language as in the other. Two words
# used to violate that:
#
#   "am"    German 2593 per million, English 782 - three times MORE frequent
#           in German. Every "am Dienstag", "am Ende", "am besten" switched
#           the rules off until the next evidence word arrived (see
#           `core.key`).
#   "falls" German 99 per million, English 34 - only three times as
#           frequent, and "falls" is an ordinary English verb.
#
# `test_language_guess.py` checks the ratio.
_FALSE_FRIENDS = frozenset("""
war hat will was man also bald fast hell kind list rat arm hut boot band
brand die so an in is not get got let make made take took give gave
sie hier dann tag dank stark blank wand herd rock hose gut mist bad rot
am falls
""".split())
_SHARED = (_GERMAN_WORDS & _ENGLISH_WORDS) | _FALSE_FRIENDS
_GERMAN_WORDS = _GERMAN_WORDS - _SHARED
_ENGLISH_WORDS = _ENGLISH_WORDS - _SHARED

# Minimum number of evidence words before any decision is made.
#
# Measured on 60 held-out sentences per language - delay is the number of
# keystrokes typed in the WRONG language before the switch:
#
#     evidence   delay de->en   delay en->de   never switched   false switch
#       2            46             25            2 / 60            0
#       3            66             44           11 / 60            0
#       4            84             62           15 / 60            0
#
# "False switch" counts switches although the language was already right -
# none in 120 sentences, not even with two pieces of evidence. Two is strict
# enough: `MAJORITY` 0.8 requires unanimity with two words, and only function
# words that do not exist in the other language count at all.
#
# The delay matters in practice: while the wrong language is active, English
# contractions stay uncorrected ("dont"), and in the worst case the wrong word
# list gets to act.
MIN_EVIDENCE = 2
# Share of the evidence the winning language needs.
MAJORITY = 0.8


# Contractions without apostrophe: unambiguously English, and unambiguously
# repairable. Both live here because it is the same knowledge - whoever knows
# that "dont" is English evidence also knows it should read "don't".
#
# Only forms that are an ordinary word in NEITHER language are included
# (checked against `dict_de.tsv` and `dict_en.tsv`). That is why "im" (German,
# 4,871 per million), "id", "wed", "hes", "shes", "lets", "well", "were",
# "shed", "shell" and "hell" are missing - they are too close to other words,
# and the lattice decides about them with the whole sentence
# (english.word_edit), not this table.
#
# "cant" and "wont" are borderline: both exist as English words ("such cant is
# unbearable", "wont to do"). As EVIDENCE they are fine, because the spelling
# without apostrophe means nothing in German; as a repair they only apply
# where nothing else would happen - while English is not yet selected
# (`core._contraction_edit`). Once it is, the sentence decides
# (`english._is_modal`).
APOSTROPHE_REPAIRS = dict(pair.split(":") for pair in (
    "dont:don't doesnt:doesn't didnt:didn't isnt:isn't arent:aren't "
    "wasnt:wasn't werent:weren't couldnt:couldn't shouldnt:shouldn't "
    "wouldnt:wouldn't hasnt:hasn't havent:haven't hadnt:hadn't "
    "thats:that's whats:what's theres:there's youre:you're theyre:they're "
    "ive:I've youve:you've weve:we've theyve:they've "
    "youll:you'll theyll:they'll cant:can't wont:won't mustnt:mustn't "
    "shouldve:should've couldve:could've wouldve:would've "
    "youd:you'd hed:he'd theyd:they'd "
    # "shes": in neither list, and the spell checker's first suggestion is
    # "she's". "hes" stays out: there the first suggestion is "has", with "his"
    # and "hers" next to it.
    "shes:she's"
).split())

# Contractions that are not the END of any other word.
#
# Why: the first word of a message is often typed where the application does
# not expose the text left of the caret - in Chrome and Electron that is
# normal. The engine then cannot tell whether the typed text stands alone or
# continues an existing word (`decoder.unsafe_first`) and leaves it alone to
# be safe. But that is exactly where "dont know what to do" is typed.
#
# For most contractions the concern does not apply: no word of either list
# ends with them. Measured on `dict_de.tsv` + `dict_en.tsv` (217,909 forms),
# total rate of longer words against the rate of the contraction itself:
#
#     29 forms        0                 doesnt, isnt, thats, youre, wont, ...
#     dont           82 : 110,908       only "hybodont"         0.07 %
#     -------------------------------------------------------------------
#     arent      47,645 : 168,730       parent, apparent           28 %
#     shes      110,468 :  15,780       wishes, dishes, crashes   700 %
#     cant      117,178 :  40,025       significant, vacant       293 %
#     hed       866,595 :   6,575       finished, reached          he'd
#     ive     3,811,784 :  33,399       give, live, five           I've
#
# No grey zone: either zero or a multiple. The five below keep the block -
# "signifi|cant" could otherwise become "signifi can't". They are still
# repaired, just not as the very first fragment after an unknown caret
# position.
NEVER_WORD_END = frozenset(APOSTROPHE_REPAIRS) - {"arent", "cant", "shes", "hed", "ive"}


def evidence(word: str) -> str | None:
    """"de", "en" or None - what this single word is evidence for."""
    low = word.lower()
    # The engine reports whole words, including apostrophes. These clear English
    # forms must count both before and after apostrophe repair.
    #
    # All common contractions without apostrophe are included, not only
    # negations. Being evidence also protects them: while the evidence points to
    # the other language no rules run (`core.key`), and the German word list
    # cannot turn "thats" into "chats".
    #
    # Only forms that are no German word are included - checked against
    # `dict_de.tsv`. "im" is therefore missing: 4,871 occurrences per million in
    # German ("im Haus"), none in English. The same trap as "am".
    if low.replace("\u2019", "'").replace("'", "") in APOSTROPHE_REPAIRS:
        return "en"
    if low in _GERMAN_WORDS:
        return "de"
    if low in _ENGLISH_WORDS:
        return "en"
    return None


class LanguageGuess:
    """Rolling window over the most recently typed function words."""

    def __init__(self, window: int = 6) -> None:
        self.evidence: deque = deque(maxlen=window)

    def reset(self) -> None:
        self.evidence.clear()

    def note(self, word: str) -> None:
        """Report a finished word. Only evidence enters the window."""
        brand = evidence(word)
        if brand is not None:
            self.evidence.append(brand)

    def note_text(self, text: str) -> None:
        for m in WORD.finditer(text):
            self.note(m.group())

    def guess(self) -> str | None:
        """The language, if the window clearly supports it - otherwise None."""
        if len(self.evidence) < MIN_EVIDENCE:
            return None
        de = sum(1 for b in self.evidence if b == "de")
        en = len(self.evidence) - de
        if de >= MAJORITY * len(self.evidence):
            return "de"
        if en >= MAJORITY * len(self.evidence):
            return "en"
        return None

    def other_language(self, current: str) -> str | None:
        """The language, if it is a DIFFERENT one than the current."""
        guessed = self.guess()
        return guessed if guessed is not None and guessed != current else None
