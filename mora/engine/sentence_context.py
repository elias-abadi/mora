"""Incremental-friendly analysis of the whole sentence prefix.

This is a conservative clause state machine, not a dependency parser.
It preserves pending modal/auxiliary constructions across intervening
phrases and returns to the outer clause after an embedded relative clause.
"""
import os
import re
from dataclasses import dataclass

TOKENS = re.compile(r"[^\W\d_]+|[,;.!?]", re.UNICODE)
PREPOSITIONS = frozenset("mit ohne für gegen bei von nach seit aus in auf unter über vor hinter neben zwischen während trotz wegen durch um zum zur beim vom im am ins ans".split())
_ADJECTIVE_BASE = "gut gute guten guter gutes neue neuen neuer neues alte alten alter altes große großen kleiner kleine kleinen wichtige wichtigen nächsten letzte letzten freundlichen gesamten ausführlichen gemeinsame gemeinsamen technischen".split()
# Any number of adjectives may stand between article and noun. A hand-written
# list of thirty forms meant "der aktuelle stand" was no open noun phrase and
# the capital was missing. The endings cover weak and strong declension;
# invented forms do no harm because nobody types them. "meisten", "anderen",
# "ersten" and "letzten" are not here: they are often the head of the phrase
# themselves ("die meisten wissen es"), and then no noun expectation may arise.
_ADJECTIVE_STEMS = (
    "aktuell lang kurz schnell langsam schön hässlich hoch tief breit schmal "
    "stark schwach hart weich warm kalt heiß hell dunkel sauber schmutzig "
    "richtig falsch einfach schwierig leicht schwer klar unklar sicher unsicher "
    "möglich unmöglich nötig nützlich teuer billig jung frisch müde ruhig laut "
    "leise offen geschlossen voll leer fertig genau ungenau interessant spannend "
    "höflich ehrlich nett klug dumm schlecht weit nah direkt indirekt digital "
    "persönlich beruflich privat öffentlich deutsch englisch praktisch theoretisch "
    "wirtschaftlich rechtlich politisch sozial medizinisch wissenschaftlich "
    "wesentlich zusätzlich bisherig heutig damalig jetzig eigen fremd bekannt "
    "unbekannt üblich normal besonder allgemein konkret abstrakt echt komplett "
    "vollständig gesamt gemeinsam ausführlich freundlich technisch ernst "
    "gemein billig knapp still bloß"
    # Quantities stand before the noun like adjectives ("vielen Dank").
    " viel mehrer einig wenig"
    # Colours. Without them "das rote grosse Auto" was a chain of noun candidates,
    # and ranking turned it into "das Rote Grosse Auto". The corpus contains "die
    # Rote Armee", so the attested capital form (Lexicon.noun_form_logp) was
    # enough for a capital letter.
    " rot grün blau gelb schwarz weiß grau braun rosa lila violett orange"
    " hellblau dunkelblau hellgrün dunkelgrün bunt farbig"
    # More everyday adjectives that ran into the same error.
    " gross groß klein dick dünn rund eckig glatt rau nass trocken süß sauer"
    " salzig bitter scharf mild frei besetzt fest locker gerade schief"
    " zuverlässig verlässlich pünktlich unpünktlich aufwendig einfacher"
    " sinnvoll sinnlos hilfreich verständlich unverständlich dringend"
    " zufrieden unzufrieden gesund krank fit lebendig tot leer voll"
    " modern altmodisch klassisch modernst günstig teuerer wertvoll"
    # "die ganze zeit", "den ganzen tag" (lowercase at sentence start otherwise).
    " ganz"
).split()
# The uninflected form belongs here too ("das ist ernst gemeint"): otherwise
# "ernst" in "dass er das ernst gemeint hat" counted as a noun, because the
# corpus also has "der Ernst".
ADJECTIVES = frozenset(_ADJECTIVE_BASE) | frozenset(_ADJECTIVE_STEMS) | frozenset(
    stem + ending for stem in _ADJECTIVE_STEMS
    for ending in ("e", "en", "er", "es", "em"))
RELATIVE = frozenset("der die das den dem deren dessen".split())
# Quantifiers open a noun phrase like an article: "mehr Zeit", "ein bisschen
# Zeit", "genug Platz". Without them the following noun stayed lowercase
# because no noun expectation arose.
QUANTIFIERS = frozenset(
    "mehr weniger viel wenig etwas genug bisschen paar mehrere einige "
    "keinerlei allerlei jede jeder jedes jeden jedem".split())


@dataclass(frozen=True)
class Analysis:
    kind: str | None = None
    people: frozenset = frozenset()
    subordinate: bool = False


def analyse(before, grammar):
    from mora.engine.german import PERSON, ARTICLES, MODALS, SUBORDINATORS, ADVERBS
    sentence = re.split(r"[.!?]", before)[-1]
    tokens = TOKENS.findall(sentence)
    if not tokens:
        return Analysis()
    # Keep the main clause when an embedded clause closes. A comma itself
    # does not erase the modal at the beginning of the sentence.
    active = []
    outer = []
    subordinate = False
    for i, token in enumerate(tokens):
        if token == ";":
            active, outer, subordinate = [], [], False
        elif token == ",":
            following = tokens[i + 1].lower() if i + 1 < len(tokens) else ""
            if following in SUBORDINATORS | RELATIVE:
                outer.append((active, subordinate))
                active, subordinate = [], True
            elif subordinate and outer:
                active, subordinate = outer.pop()
            else:
                active = []
        else:
            active.append(token)
            if len(active) == 1 and token.lower() in SUBORDINATORS:
                subordinate = True
    if not active:
        return Analysis()
    low = [w.lower() for w in active]
    if low[-1] == "zu":
        return Analysis("infinitive", subordinate=subordinate)
    # An unfinished noun phrase takes precedence over an earlier modal.
    end = len(low) - 1
    while end >= 0 and low[end] in ADJECTIVES:
        end -= 1
    if end < 0:
        # So far the clause consists only of inflected adjectives. They then stand
        # attributively before their noun - greetings and thanks start exactly like
        # that: "vielen Dank", "guten Morgen", "schönes Wochenende", "herzlichen
        # Glückwunsch". Without this branch the noun stayed lowercase.
        return Analysis("nominal", subordinate=subordinate)
    if end >= 0 and (low[end] in ARTICLES | PREPOSITIONS or low[end] in QUANTIFIERS):
        # "ihr" is both: possessive article ("ihr Auto") and second person plural
        # subject ("ihr macht"). Deciding for the noun here penalised the verb form by
        # a factor of thirteen - 12 of 13 errors in main clauses came from it. With
        # real ambiguity neither expectation applies; the corpus and the case model
        # decide.
        if low[end] in PERSON and end == len(low) - 1:
            return Analysis(subordinate=subordinate)
        return Analysis("nominal", subordinate=subordinate)
    # A modal still governs the final infinitive after arbitrarily many
    # object/adverbial words, until an infinitive actually closes it.
    for i in range(len(low) - 1, -1, -1):
        if low[i] in MODALS:
            if not any(w in grammar.hand_lemmas and active[j][:1].islower()
                       for j, w in enumerate(low[i + 1:], i + 1)):
                return Analysis("infinitive", subordinate=subordinate)
            break
    # Finite agreement can span the object in a verb-final subordinate clause.
    # In a main clause cross adverbial words only; objects make the parse
    # ambiguous and must not create a hard agreement constraint.
    for i, word in enumerate(active):
        if word not in PERSON and word.lower() not in PERSON:
            continue
        if i and low[i - 1] in PREPOSITIONS:
            continue
        people = frozenset(PERSON.get(word, PERSON.get(word.lower())))
        following = low[i + 1:]
        # The finite verb can also come BEFORE the subject: in questions ("hast du
        # zeit") and after a fronted element ("morgen hast du zeit"). Then no finite
        # verb is pending any more - treating it as "finite" penalised every noun, and
        # "hast du zeit" never became "hast du Zeit". A modal verb before it has
        # already demanded its infinitive above; an auxiliary allows the participle,
        # because the midfield only capitalises attested nouns
        # (german.may_capitalise).
        verb_before = any(w in grammar.forms and people.intersection(grammar.forms[w][0])
                         for w in low[:i])
        if verb_before or any(w in grammar.forms and people.intersection(grammar.forms[w][0])
                             for w in following):
            # Subject and finite verb are in place - what follows is the midfield:
            # objects, adverbials, and in a main clause also a noun without article ("du
            # hast zeit", "ich habe hunger"). In a verb-final subordinate clause the
            # finite verb is the end.
            if subordinate and not verb_before:
                return Analysis(subordinate=subordinate)
            return Analysis("mittelfeld", people, subordinate)
        if subordinate or all(w in ADVERBS for w in following):
            return Analysis("finite", people, subordinate)
        break
    nominal = (_noun_phrase_as_subject(active, low, subordinate, grammar)
               if _NP_SUBJECT else None)
    if nominal is not None:
        return nominal
    return Analysis(subordinate=subordinate)


# A/B: MORA_NP_SUBJECT=0 (23.09.2026).
_NP_SUBJECT = os.environ.get("MORA_NP_SUBJECT", "1") != "0"
_LEXICAL_VERBS = frozenset("heißt heisst heißen heissen hieß hiess nennt nennen".split())
# Article words that can open a subject (nominative).
_NOMINATIV = frozenset(
    "der die das ein eine kein keine mein meine dein deine sein seine unser "
    "unsere euer eure dieser diese dieses jeder jede jedes".split())


def _noun_phrase_as_subject(active, low, subordinate, grammar):
    """The subject is a noun phrase rather than a pronoun.

    "der zug hat verspätung" and "weil der zug verspätung hat" used to stay
    lowercase while "ich habe Verspätung" did not - the analysis only knew
    pronouns as subjects. Recognised: (subordinator) article [adjectives] noun,
    then
      * in a main clause the third person finite verb -> midfield;
      * in a subordinate clause no finite verb yet -> it is still pending.
    """
    from mora.engine.german import SUBORDINATORS
    s = 1 if subordinate and low and low[0] in SUBORDINATORS else 0
    if s >= len(low) or low[s] not in _NOMINATIV:
        return None
    n = s + 1
    while n < len(low) and low[n] in ADJECTIVES:
        n += 1
    if n >= len(low):
        return None
    word = active[n]
    if not (word[:1].isupper() or grammar.lex.noun_logp(low[n]) is not None):
        return None
    if low[n] in grammar.forms or low[n] in ADJECTIVES:
        return None
    rest = low[n + 1:]
    third = frozenset((2, 5))
    if subordinate:
        if any(w in grammar.forms for w in rest):
            return None
        return Analysis("finite", third, subordinate)
    if not rest:
        return None
    if rest[0] in _LEXICAL_VERBS:
        # After "heisst" comes a name, often a file name ("die Datei heisst
        # bericht.txt") - no noun expectation there.
        return None
    verb = grammar.forms.get(rest[0])
    if verb and third.intersection(verb[0]):
        return Analysis("mittelfeld", third.intersection(verb[0]), subordinate)
    return None
