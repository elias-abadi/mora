"""German commas the rules in german.py did not reach (13 November 2026).

Measured on hand-written everyday sentences (eval/commas_dev_de.tsv), the comma
rules set 57 % of the obligatory commas. What was missing falls into a few
classes, each recognisable by a closed pattern, and most of them only once the
END of the clause is typed - the finite verb of a German subordinate clause
comes last:

  infinitive groups   "Ich gehe früher, um den Bus zu erwischen."
  relative clauses    "Sie hat einen Hund, der ständig bellt."
                      "Das Buch, das du mir geliehen hast, ist gut."
  ambiguous openers   "Wir warten, bis alle da sind." (bis/als/seit/während/damit
                      are also prepositions or part of a comparison)
  answer particles    "Ja, das passt." / "Danke, das hilft mir." / "Schön, dass ..."
  greeting            "Hallo Anna, hast du kurz Zeit?"
  contrast            "Das Hotel war teuer, aber sehr schön."
  noun enumerations   "Bring bitte Teller, Gläser und Besteck mit."

Two things make the late evidence usable:

* `comma_limit` keeps the position before such a cue open for commas (only for
  commas - the words around it are fixed as before) until the clause can have
  ended, at most OPEN_WORDS words;
* every rule here asks for the finished clause: the closing verb followed by
  the end of the sentence, by a comma or by the main clause's own finite verb.

Every rule prefers no comma to a doubtful one: a missing comma is a typo the
writer made, a wrong one is a mistake mora made.

`ctx` is german.GermanContext; nothing here keeps state.
"""
from __future__ import annotations

import re
from typing import Optional

WORDS = re.compile(r"[^\W\d_]+", re.UNICODE)

# A comma position stays open this many words behind the cue.
OPEN_WORDS = 9
# The verb that closes a clause is looked for this many words after its opener.
CLAUSE_WORDS = 8

INFINITIVE_CUES = frozenset("um ohne statt anstatt außer".split())
# Also a preposition, an adverb or half of a comparison: only the finished
# verb-final clause after them makes a comma.
AMBIGUOUS_OPENERS = frozenset("bis als seit während damit".split())
RELATIVE = frozenset("der die das den dem denen deren dessen".split())
RELATIVE_AFTER_PREPOSITION = frozenset("der die das den dem denen".split())
PREPOSITIONS = frozenset("in mit auf über von für an bei zu aus nach um durch gegen unter vor "
                         "hinter neben zwischen".split())
# Heads that take "was": "alles, was du sagst", "das, was ich meine".
WAS_HEADS = frozenset("alles das etwas nichts vieles einiges manches".split())
PERSON_HEADS = frozenset("jemand jemanden jemandem niemand niemanden niemandem einer eine einen "
                         "keiner keinen".split())
# Words that open a clause of their own; a relative clause does not run across them.
CLAUSE_BREAK = frozenset("und oder aber sondern denn doch dass weil wenn ob obwohl falls sobald "
                         "bevor nachdem sodass als bis seit während damit wie was wer wo wann "
                         "warum".split())
# In front of a subordinator these belong to it: "so dass", "kurz bevor", "auch wenn".
GROUP_HEADS = frozenset("so ohne statt anstatt auch selbst nur erst immer je kurz lange noch "
                        "gleich schon bereits genau besonders vor außer".split())
COMPARISON = frozenset("so genauso ebenso genau sowohl".split())

SEPARABLE = ("zusammen zurück weiter wieder vorbei heraus herein hinaus hinein herum herunter "
             "hinunter runter rüber rauf raus rein durch nach fest fort hoch teil über unter "
             "ab an auf aus bei ein her hin los mit vor weg zu um").split()
_ZU_INSIDE = re.compile(r"^(" + "|".join(sorted(SEPARABLE, key=len, reverse=True)) + r")zu(.{3,})$")
# -en words that are no infinitive.
NOT_INFINITIVE = frozenset(
    "den einen meinen deinen seinen ihren unseren euren keinen diesen jenen allen denen ihnen "
    "welchen manchen einigen vielen anderen beiden wenigen zwischen neben gegen wegen hinten "
    "unten oben außen innen morgen gestern zusammen sondern".split())

ANSWERS = frozenset("ja nein doch".split())
# After an answer particle these make one short reply with it: "Ja klar", "Nein danke".
ANSWER_ECHO = frozenset("ja nein doch klar genau und oder gut danke bitte schon sicher gerne gern "
                        "natürlich stimmt okay ok aber sowieso eben wohl nee ne mei".split())
REMARKS = frozenset("danke klar okay ok sorry super schade stimmt genau gut schön toll prima "
                    "cool blöd komisch perfekt alles".split())
REMARKS_BEFORE_DASS = REMARKS - {"alles", "genau"} | frozenset("wichtig seltsam typisch logisch "
                                                               "kein".split())
GREETINGS = frozenset("hallo hi hey moin servus".split())
TITLES = frozenset("herr frau".split())

# Between "aber" and the adjective it contrasts.
INTENSIFIERS = frozenset("sehr ganz ziemlich recht manchmal auch trotzdem dafür nicht immer oft "
                         "wirklich total echt etwas zu eher leider durchaus".split())
# Lowercase words before "aber" that are no adjective: there "aber" is a particle
# ("Das ist jetzt aber blöd").
NOT_ADJECTIVE = frozenset(
    "jetzt hier da dort damals heute morgen gestern nun so doch schon noch immer auch nur eben "
    "halt ja mal dann danach vorher trotzdem dafür dabei damit davon dazu sonst allerdings "
    "natürlich leider vielleicht wahrscheinlich wirklich eigentlich überhaupt sowieso irgendwie "
    "irgendwann manchmal oft selten meistens bisher inzwischen mittlerweile gerade bald gleich "
    "endlich zuerst zuletzt zwar nicht nie sehr ganz mehr weniger viel wenig etwas nichts alles "
    "mir dir ihm ihr ihnen uns euch mich dich ihn sich es das dies man wir ich du er sie und "
    "oder wie als wenn weil dass ob zu um mit von für auf in an bei nach".split())

ENUMERATION_STOP = frozenset("herr frau familie professor doktor anfang ende mitte hallo liebe "
                             "lieber sehr guten".split())
END_OF_CLAUSE = ".!?,;:"


class _Token:
    __slots__ = ("word", "low", "start", "end", "done")

    def __init__(self, m, done: bool) -> None:
        self.word = m.group()
        self.low = self.word.lower()
        self.start = m.start()
        self.end = m.end()
        self.done = done


def _tokens(text: str) -> list[_Token]:
    return [_Token(m, m.end() < len(text)) for m in WORDS.finditer(text)]


def _gap(text: str, a: _Token, b: _Token) -> str:
    return text[a.end:b.start]


def _clause_start(text: str, toks: list[_Token], k: int) -> int:
    """Index of the first word of the clause toks[k] stands in (after the last comma)."""
    i = k
    while i > 0 and "," not in _gap(text, toks[i - 1], toks[i]):
        i -= 1
    return i


def _strictly_finite(ctx, tok: _Token) -> bool:
    """A typed-lowercase finite verb that is not also a base form or a noun."""
    if tok.word[:1].isupper() or not tok.done:
        return False
    return _finite_form(ctx, tok.low)


_PARTICIPLE = re.compile(r"^(?:\w{2,6})?ge\w{2,}(?:t|en)$")
_FINITE_ENDINGS = (("est", "en"), ("st", "en"), ("et", "en"), ("t", "en"), ("e", "en"),
                   ("te", "en"), ("ten", "en"), ("test", "en"), ("tet", "en"))


def _finite_form(ctx, low: str) -> bool:
    """A finite verb form that is not also a base form.

    Stricter than german._clearly_finite, whose ending inference accepts any word
    whose stem plus -en exists ("gesucht" through "Gesuchen", "andere" through
    "anderen", "lange" through "langen"): here the verb table decides, and for a
    verb it does not list the inferred base form must itself be a verb.
    """
    from mora.engine.german import FINITE_EXTRA, MODALS
    if low in ctx.lemmas:
        return False
    if low in FINITE_EXTRA or low in MODALS or low in ctx.forms or low in ctx.preterite_forms:
        return True
    if len(low) < 5 or _PARTICIPLE.match(low):
        return False
    for ending, base in _FINITE_ENDINGS:
        if low.endswith(ending) and low[:-len(ending)] + base in ctx.lemmas:
            return True
    # The second person is unmistakable: "kennst", "brauchst".
    return low.endswith("st") and ctx._clearly_finite(low)


def _finite_here(ctx, tok: _Token) -> bool:
    """A finite verb where one is expected (it may look like the base form: "wir gehen")."""
    if tok.word[:1].isupper() or not tok.done:
        return False
    return ctx._possibly_finite(tok.low)


def _has_verb(ctx, words: list[_Token], sentence_start: bool) -> bool:
    """Does this stretch have its finite verb - also a Konjunktiv ("wäre"), a modal, a
    preterite or an imperative at the start of the sentence ("Schick mir die Datei")?"""
    lows = [t.word for t in words]
    if not lows:
        return False
    if ctx.has_finite(lows) or any(_finite_form(ctx, t.low) for i, t in enumerate(words)
                                   if not t.word[:1].isupper() or (sentence_start and i == 0)):
        return True
    return sentence_start and _imperative(ctx, words[0])


def _imperative(ctx, tok: _Token) -> bool:
    low = tok.low
    if low in ctx._imperative_forms:
        return True
    return any(c in ctx.lemmas for c in (low + "en", low + "n", low + "eln", low + "ern"))


def _infinitive(ctx, tok: _Token) -> bool:
    if tok.word[:1].isupper() or tok.low in NOT_INFINITIVE:
        return False
    if tok.low in ctx.lemmas:
        return True
    return (len(tok.low) >= 5 and tok.low.endswith(("en", "eln", "ern"))
            and tok.low in ctx.forms)


def _zu_infinitive(ctx, toks: list[_Token], j: int) -> int:
    """If a zu-infinitive stands at j ("zu erwischen", "durchzugehen"): the index of its
    last word, else -1."""
    tok = toks[j]
    if tok.low == "zu":
        if j + 1 < len(toks) and toks[j + 1].done and _infinitive(ctx, toks[j + 1]):
            return j + 1
        return -1
    if tok.word[:1].isupper() or not tok.done:
        return -1
    m = _ZU_INSIDE.match(tok.low)
    if m is None:
        return -1
    verb = m.group(2)
    if verb in ctx.lemmas or m.group(1) + verb in ctx.lemmas or (
            verb.endswith(("en", "eln", "ern")) and ctx.lex.logp_form(m.group(1) + verb) is not None):
        return j
    return -1


def _ends_clause(text: str, toks: list[_Token], j: int) -> bool:
    """Is toks[j] followed by the end of the sentence or by a comma?"""
    return text[toks[j].end:toks[j].end + 1] in END_OF_CLAUSE and text[toks[j].end:toks[j].end + 1] != ""


def _breaks_clause(toks: list[_Token], j: int) -> bool:
    """Does another clause start at toks[j]? "damit", "bis", "seit" and "während" only
    with a subject after them ("der sich damit auskennt" goes on)."""
    from mora.engine.german import ARTICLES, PERSON
    low = toks[j].low
    if low in AMBIGUOUS_OPENERS and low != "als":
        return j + 1 < len(toks) and (toks[j + 1].low in PERSON or toks[j + 1].low in ARTICLES)
    return low in CLAUSE_BREAK


def _closing_verb(ctx, text: str, toks: list[_Token], first: int) -> int:
    """Index of the finite verb that closes a verb-final clause whose words start at
    `first`, or -1. The verb closes it if the sentence ends there, a comma follows, or
    the main clause goes on with its own finite verb ("..., der neu ist, kommt ...")."""
    from mora.engine.german import PERSON
    for j in range(first, min(len(toks), first + CLAUSE_WORDS)):
        tok = toks[j]
        if j > first and "," in _gap(text, toks[j - 1], tok):
            return -1
        if _breaks_clause(toks, j):
            return -1
        if not _strictly_finite(ctx, tok):
            # "die wir gesehen haben": the plural form looks like the base form; with its
            # pronoun in the clause and the clause ending here it is the finite verb.
            if (_ends_clause(text, toks, j) and _finite_here(ctx, tok)
                    and any(t.low in PERSON and ctx._fits_pronoun(t.low, tok.low)
                            for t in toks[max(0, first - 1):j])):
                return j
            continue
        if _ends_clause(text, toks, j):
            return j
        if j + 1 < len(toks) and _gap(text, tok, toks[j + 1]) == " " and _finite_here(ctx, toks[j + 1]):
            # "geliehen hast ist": the clause's verb, then the main clause's verb. A verb
            # cluster ("machen können sind") ends at its last member.
            if _strictly_finite(ctx, toks[j + 1]) and j + 2 < len(toks) and toks[j + 2].done \
                    and _finite_here(ctx, toks[j + 2]) and _gap(text, toks[j + 1], toks[j + 2]) == " ":
                continue
            return j
        return -1
    return -1


def _free(text: str, left: _Token, right: _Token, fixed: int) -> bool:
    """May a comma go between these two words?"""
    return _gap(text, left, right) == " " and left.end >= fixed


# ------------------------------------------------------------------ the rules

def _infinitive_group(ctx, text, toks, fixed) -> Optional[int]:
    for k, cue in enumerate(toks):
        if cue.low not in INFINITIVE_CUES or not cue.done:
            continue
        if k + 1 < len(toks) and toks[k + 1].low == "dass":
            continue                                    # "ohne dass": german.py
        end = -1
        for j in range(k + 1, min(len(toks), k + 1 + CLAUSE_WORDS)):
            if "," in _gap(text, toks[j - 1], toks[j]):
                break
            end = _zu_infinitive(ctx, toks, j)
            if end >= 0 or _breaks_clause(toks, j):
                break
        if end < 0:
            continue
        start = _clause_start(text, toks, k)
        if start == k:
            # Fronted: "Um pünktlich zu sein, bin ich früher losgefahren."
            if (end + 1 < len(toks) and _finite_here(ctx, toks[end + 1])
                    and _free(text, toks[end], toks[end + 1], fixed)):
                return toks[end].end
            continue
        if not (_ends_clause(text, toks, end)
                or (end + 1 < len(toks) and toks[end + 1].low in {"und", "oder"})):
            continue
        left = toks[start:k]
        if len(left) >= 2 and _has_verb(ctx, left, start == 0) and _free(text, toks[k - 1], cue, fixed):
            return toks[k - 1].end
    return None


_NO_GE = ("be", "ge", "er", "ver", "zer", "ent", "emp", "miss", "über", "unter", "wider", "hinter")


def _participle_doubt(ctx, main: list[_Token], clause: list[_Token], verb: _Token) -> bool:
    """"Ich habe dem Kunden die Ware bestellt": after an auxiliary the last word is the
    main clause's participle, even though "bestellt" is also "er bestellt". Only verbs
    whose participle has no ge- look like that."""
    from mora.engine.german import _AUXILIARY_FORMS, PERSON
    if not any(t.low in _AUXILIARY_FORMS for t in main):
        return False
    low = verb.low
    if not low.endswith("t"):
        return False
    stems = [low[len(p):] for p in _NO_GE if low.startswith(p)]
    prefixed = any(stem[:-1] + "en" in ctx.lemmas or stem[:-2] + "en" in ctx.lemmas for stem in stems)
    if not (prefixed or low.endswith("iert")):
        return False
    return not any(t.low in PERSON for t in clause)


def _relative_clause(ctx, text, toks, fixed) -> Optional[int]:
    from mora.engine.german import SUBORDINATORS
    # The LAST candidate first: in "dem Mann das Buch das er sucht" the clause belongs to
    # the pronoun nearest to its verb.
    for k in range(len(toks) - 2, 0, -1):
        rel = toks[k]
        if not rel.done:
            continue
        opener = k                                      # the comma goes before toks[opener]
        head = toks[k - 1]
        if head.low in PREPOSITIONS and k >= 2 and rel.low in RELATIVE_AFTER_PREPOSITION:
            opener, head = k - 1, toks[k - 2]
        if rel.low == "was":
            if head.low not in WAS_HEADS:
                continue
        elif rel.low in RELATIVE:
            noun = head.word[:1].isupper() and ctx.lex.noun_logp(head.word) is not None
            if not (noun or head.low in PERSON_HEADS):
                continue
            if opener - 1 == 0 and head.low not in PERSON_HEADS and not noun:
                continue
        else:
            continue
        if "," in _gap(text, toks[opener - 1], toks[opener]):
            closing = _closing_verb(ctx, text, toks, k + 1)
            if (closing >= 0 and closing + 1 < len(toks) and _finite_here(ctx, toks[closing + 1])
                    and _free(text, toks[closing], toks[closing + 1], fixed)):
                return toks[closing].end                # the closing comma of an inserted clause
            continue
        verb = _closing_verb(ctx, text, toks, k + 1)
        if verb < 0:
            continue
        start = _clause_start(text, toks, opener)
        main = toks[start:opener]
        if any(t.low in SUBORDINATORS for t in main) or any(_breaks_clause(main, i) for i in range(len(main))):
            continue                                    # inside another subordinate clause
        if main and main[0].low in CLAUSE_BREAK:
            continue
        inserted = verb + 1 < len(toks) and _finite_here(ctx, toks[verb + 1]) \
            and not _ends_clause(text, toks, verb)
        if _has_verb(ctx, main, start == 0):
            if _participle_doubt(ctx, main, toks[k + 1:verb], toks[verb]):
                continue
        elif not inserted:
            continue                                    # subject without a verb: a fragment
        if _free(text, toks[opener - 1], toks[opener], fixed):
            return toks[opener - 1].end
    return None


def _ambiguous_opener(ctx, text, toks, fixed) -> Optional[int]:
    from mora.engine.german import ARTICLES, PERSON
    for k, cue in enumerate(toks):
        if cue.low not in AMBIGUOUS_OPENERS or not cue.done or k + 2 >= len(toks) + 1:
            continue
        if k + 1 >= len(toks):
            continue
        subject = toks[k + 1]
        if not (subject.low in PERSON or subject.low in ARTICLES or subject.low in {"alle", "alles", "man", "niemand", "jemand"}
                or (subject.word[:1].isupper() and ctx.lex.noun_logp(subject.word) is not None)):
            continue
        verb = _closing_verb(ctx, text, toks, k + 2)
        if verb < 0:
            continue
        start = _clause_start(text, toks, k)
        if start == k:
            # Fronted: "Als ich ankam, war niemand mehr da." Only with a pronoun as
            # subject: "Als Lehrer arbeitet er", "Während der Pause haben wir".
            if (subject.low in PERSON and verb + 1 < len(toks) and _finite_here(ctx, toks[verb + 1])
                    and _free(text, toks[verb], toks[verb + 1], fixed)):
                return toks[verb].end
            continue
        prev = toks[k - 1]
        if prev.low in GROUP_HEADS or prev.low in COMPARISON:
            continue
        if cue.low == "als" and any(t.low in COMPARISON for t in toks[max(start, k - 3):k]):
            continue
        left = toks[start:k]
        if len(left) >= 2 and _has_verb(ctx, left, start == 0) and _free(text, prev, cue, fixed):
            return prev.end
    return None


def _imperative_main_clause(ctx, text, toks, fixed) -> Optional[int]:
    """"Ruf mich an, falls du Hilfe brauchst": german.py asks for a finite verb on the
    left and does not see the imperative."""
    from mora.engine.german import PERSON, QUESTION, SUBORDINATORS
    if len(toks) < 3 or not _imperative(ctx, toks[0]) or ctx.has_finite([t.word for t in toks[:1]]):
        return None
    # "weil" looks like the imperative of "weilen", "wenn", "als", "in" ... open a clause
    # of their own: "weil ich sie gehen sehe" got a comma after "ich"
    if (toks[0].low in SUBORDINATORS or toks[0].low in CLAUSE_BREAK or toks[0].low in QUESTION
            or toks[0].low in PREPOSITIONS or toks[0].low in PERSON):
        return None
    for k in range(2, len(toks)):
        cue = toks[k]
        if not cue.done or "," in text[:cue.start]:
            return None
        left = [t.word for t in toks[:k]]
        if ctx.has_finite(left):
            return None                                 # german.py has what it needs
        if cue.low in SUBORDINATORS or cue.low == "damit":
            if toks[k - 1].low in GROUP_HEADS:
                return None
            if cue.low == "damit" and not (k + 1 < len(toks) and toks[k + 1].low in PERSON):
                continue
            if ctx.comma_allowed(text, toks[k - 1].end) and _free(text, toks[k - 1], cue, fixed):
                return toks[k - 1].end
            return None
        if cue.low in QUESTION and k + 2 < len(toks):
            if _closing_verb(ctx, text, toks, k + 1) >= 0 and _free(text, toks[k - 1], cue, fixed):
                return toks[k - 1].end
        if (cue.low in PERSON and k + 1 < len(toks) and toks[k + 1].done
                and ctx._fits_pronoun(cue.low, toks[k + 1].low)
                and toks[k - 1].low not in CLAUSE_BREAK and toks[k - 1].low not in PREPOSITIONS
                and not _finite_here(ctx, toks[k - 1])
                and _free(text, toks[k - 1], cue, fixed)):
            return toks[k - 1].end                      # "Mach dir keine Sorgen, wir schaffen das."
    return None


def _sentence_opening(ctx, text, toks, fixed) -> Optional[int]:
    """Answer particle, short remark or greeting at the very start."""
    from mora.engine.german import PERSON
    if len(toks) < 2 or toks[0].start != len(text) - len(text.lstrip()) or not toks[1].done:
        return None
    first, second = toks[0], toks[1]
    if _gap(text, first, second) != " " or first.end < fixed:
        if not (first.low in GREETINGS):
            return None
    if first.low in ANSWERS:
        # Only before a clause: "Ja, das passt." / "Nein, kann ich nicht." - "ja so was"
        # and "Ja klar" stay as they are.
        if second.low in ANSWER_ECHO or len(toks) < 3 or not toks[2].done:
            return None
        third = toks[2]
        if (second.low in PERSON or second.low in {"das", "dies"}) and _finite_here(ctx, third):
            return first.end
        if _strictly_finite(ctx, second) and third.low in PERSON:
            return first.end
        return None
    if first.low in REMARKS_BEFORE_DASS and second.low == "dass":
        return first.end
    if first.low in REMARKS and len(toks) >= 3 and toks[2].done:
        third = toks[2]
        if second.low in PERSON and ctx._fits_pronoun(second.low, third.low):
            return first.end                            # "Danke, ich komme gern."
        if second.low == "das" and _finite_here(ctx, third) and third.low not in ctx.lemmas:
            return first.end                            # "Klar, das mache ich."
        return None
    if first.low in GREETINGS:
        # "Hallo Anna, hast du Zeit?" - one name, or Herr/Frau and a name, as typed with
        # a capital; then a lowercase word that is not "und".
        i = 1
        if toks[i].low in TITLES:
            i += 1
        if i >= len(toks) or not toks[i].word[:1].isupper() or toks[i].low in TITLES:
            return None
        name = toks[i]
        if i + 1 >= len(toks) or not toks[i + 1].done:
            return None
        after = toks[i + 1]
        if after.word[:1].isupper() or after.low in {"und", "oder", "sowie"}:
            return None
        if any(_gap(text, a, b) != " " for a, b in zip(toks[:i + 1], toks[1:i + 2])):
            return None
        return name.end if name.end >= fixed else None
    return None


def _adjective(ctx, tok: _Token) -> bool:
    from mora.engine.german import ARTICLES
    return (tok.done and tok.word[:1].islower() and len(tok.low) >= 3
            and tok.low not in NOT_ADJECTIVE and tok.low not in ARTICLES
            and tok.low not in ctx.forms and not ctx._finite(tok.low))


def _contrast(ctx, text, toks, fixed) -> Optional[int]:
    """"teuer, aber sehr schön": adjective, "aber", adjective, end of the clause."""
    for k in range(1, len(toks) - 1):
        if toks[k].low != "aber" or not _adjective(ctx, toks[k - 1]):
            continue
        j = k + 1
        while j < len(toks) and toks[j].low in INTENSIFIERS:
            j += 1
        if j >= len(toks) or not _adjective(ctx, toks[j]) or not _ends_clause(text, toks, j):
            continue
        if _free(text, toks[k - 1], toks[k], fixed):
            return toks[k - 1].end
    return None


def _noun_enumeration(ctx, text, toks, fixed) -> Optional[int]:
    """"Teller, Gläser und Besteck": two nouns side by side, then und/oder and a third."""
    from mora.engine.german import ARTICLES

    def noun(tok: _Token) -> bool:
        return (tok.done and tok.word[:1].isupper() and tok.low not in ENUMERATION_STOP
                and ctx.lex.noun_logp(tok.word) is not None)

    for k in range(1, len(toks) - 3):
        a, b, joiner = toks[k], toks[k + 1], toks[k + 2]
        if joiner.low not in {"und", "oder"} or not noun(a) or not noun(b):
            continue
        if toks[k - 1].low in ENUMERATION_STOP or (toks[k - 1].word[:1].isupper() and k - 1 > 0):
            continue                                    # a longer name: "Anna Maria Müller und"
        j = k + 3
        if toks[j].low in ARTICLES and j + 1 < len(toks):
            j += 1
        if not noun(toks[j]):
            continue
        if _gap(text, b, joiner) == " " and _free(text, a, b, fixed):
            return a.end
    return None


RULES = (_sentence_opening, _infinitive_group, _relative_clause, _ambiguous_opener,
         _imperative_main_clause, _contrast, _noun_enumeration)


def comma_edit(ctx, text: str, fixed: int) -> Optional[int]:
    """Position of a comma one of these rules is sure of, else None."""
    if any(c in text for c in "@/\\_`\"\n\r"):
        return None
    toks = _tokens(text)
    if len(toks) < 2:
        return None
    for rule in RULES:
        position = rule(ctx, text, toks, fixed)
        if position is not None and text[position:position + 1] == " ":
            return position
    return None


# Cues of german.py whose clause can be longer than its four open words.
_LATE_CUES = frozenset("aber und oder dass weil obwohl sodass falls sobald bevor nachdem seitdem "
                       "sofern zumal indem wenn ob solange wann warum wieso weshalb weswegen wo "
                       "wohin woher wer was wie".split())


def comma_limit(ctx, text: str, position: int) -> int:
    """Keep the comma position before a cue open while its clause may still end.

    Only the comma barrier: words are fixed as before. The position before a cue
    within the last OPEN_WORDS words stays open, and the start of the sentence as
    long as the sentence is that short (greeting, answer particle, fronted clause).
    """
    toks = _tokens(text)
    if not toks:
        return position
    recent = toks[-OPEN_WORDS:]
    first = len(toks) - len(recent)
    for i, tok in enumerate(recent, first):
        if i == 0:
            if tok.low in ANSWERS or tok.low in REMARKS or tok.low in GREETINGS:
                position = min(position, tok.end)
            continue
        cue = (tok.low in INFINITIVE_CUES or tok.low in AMBIGUOUS_OPENERS or tok.low in RELATIVE
               or tok.low in _LATE_CUES)
        if not cue:
            continue
        back = toks[i - 1]
        if back.low in PREPOSITIONS and i >= 2:
            back = toks[i - 2]
        if tok.low in {"und", "oder"} and i >= 2:
            back = toks[i - 2]                          # the comma between the two nouns before
        position = min(position, back.end)
    return position
