"""Conservative German syntax hints alongside the statistical decoder.

This is a small, explicit grammar, not a full parser. It constrains known
verb paradigms, retains ambiguous constructions, and inserts only supported
clause boundaries. It never invents verb forms from arbitrary word endings.
"""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

from mora.app_paths import data_dir
from typing import Optional
from mora.engine import german_commas
from mora.engine.writing_patterns import enumeration_positions, revision_limit as list_revision_limit

WORDS = re.compile(r"[^\W\d_]+", re.UNICODE)
PERSON = {"ich": {0}, "du": {1}, "er": {2}, "sie": {2, 5}, "es": {2},
          "man": {2}, "wir": {3}, "ihr": {4}, "Sie": {5}}
ADVERBS = frozenset("heute morgen gestern jetzt gerade noch schon auch wirklich vielleicht bestimmt immer oft gerne gern endlich einfach nicht nie bald dort hier zusammen selbst wohl leider natürlich deshalb deswegen trotzdem dann nun wieder mal bitte".split())
# A/B for "dass wir das schaffen": MORA_VERB_FINAL=0.
_VERB_AT_END = os.environ.get("MORA_VERB_FINAL", "1") != "0"
# A/B: coordinated subject ("du und ich gehen") and capitalisation after
# "die"/"beim" with a following word (forbids_capital). =0 switches it off.
_COORDINATED_SUBJECT = os.environ.get("MORA_COORDINATED_SUBJECT", "1") != "0"
_UPPER_FOLLOWER = os.environ.get("MORA_CAPITALIZE_NEXT_WORD", "1") != "0"
# A/B: MORA_DIE_VERB=0 ("die sehen es anders" -> "die Sehen").
_DIE_VERB = os.environ.get("MORA_DIE_VERB", "1") != "0"
# Closing comma after an inserted subordinate clause. A/B: MORA_SUBCLAUSE_END=0.
_SUBCLAUSE_END = os.environ.get("MORA_SUBCLAUSE_END", "1") != "0"
MODALS = frozenset("kann kannst können könnt konnte konnten könnte könnten muss musst müssen müsst musste mussten müsste müssten darf darfst dürfen dürft durfte durften soll sollst sollen sollt sollte sollten will willst wollen wollt wollte wollten möchte möchtest möchten möchtet mag magst mögen mögt".split())
ARTICLES = frozenset("der die das den dem des ein eine einen einem einer eines kein keine keinen keinem keiner keines mein meine meinen meinem meiner meines dein deine deinen deinem deiner deines sein seine seinen seinem seiner seines unser unsere unseren unserem unserer unseres ihr ihre ihren ihrem ihrer ihres dieser diese dieses diesen diesem jener jene jenes jenen jenem".split())
# Abbreviations whose period is no sentence end. Without them "z.B. morgen"
# became "z.B. Morgen" and "bzw. wir" became "bzw. Wir".
ABBREVIATIONS = frozenset(
    "bzw usw ca evtl ggf inkl exkl max min bspw vgl zzgl abzgl sog dgl "
    "dr prof nr str abs bd hrsg jh mio mrd tel fax mwst nr pos ggfs "
    "ff bzgl entspr einschl allg insb urspr versch zzt zt uvm ua ia dh zb "
    # "etc. das" used to become "etc. Das".
    "etc usf mind ggue uu idr zhd resp engl dt frz ital techn wiss ehem "
    "dipl ing univ std sek jhd chr kap abb tab aufl anm forts tsd zw".split())
# Abbreviations that are abbreviations only when CAPITALISED. Abbreviated
# weekdays and months are always capitalised ("Mo.", "So."); lowercase "so" is
# an ordinary word, and "Ich denke das ist so. das war es" lost its capital
# because of that.
ABBREVIATIONS_CAPITAL = frozenset(
    "mo di mi do fr sa so jan feb mrz apr mai jun jul aug sep okt nov dez".split())

# Words whose capital is spelling, not statistics: weekdays and months are
# always capitalised. Unlike English there is no exception - no German month
# name is also a lowercase word. The adverbs ("montags", "dienstags") are words
# of their own and therefore not in the list.
ALWAYS_CAPITAL = frozenset(
    "montag dienstag mittwoch donnerstag freitag samstag sonnabend sonntag "
    "januar februar märz april mai juni juli august september oktober "
    "november dezember".split())

SUBORDINATORS = frozenset("dass weil obwohl sodass falls sobald bevor nachdem seitdem sofern zumal indem wenn ob solange".split())
QUESTION = frozenset("wann warum wieso weshalb weswegen wo wohin woher wer was wie".split())
# Coordinating conjunctions: a comma precedes them when they join two parts.
# "aber", "denn" and "doch" are also particles inside a sentence ("Das ist
# aber schön") - no comma may stand there.
COORDINATORS = frozenset("aber sondern denn doch".split())
# Conjunctive adverbs open a new main clause and invert it: "..., dennoch würde
# ich ...". Without the inversion they are plain adverbs ("Es regnet
# trotzdem") and need no comma.
CONNECTORS = frozenset("dennoch trotzdem jedoch allerdings deshalb deswegen darum daher "
                       "somit folglich stattdessen andernfalls also".split())
# Closed word classes that are never the head of a noun phrase. In the corpus
# they occur at sentence start and therefore have an attested capital form;
# without this block "das je nachdem" became "das Je nachdem" (see
# Lexicon.noun_form_logp).
PARTICLES = frozenset(
    "je nur sehr viel mehr weniger etwas nichts alles alle beide manche einige paar "
    "man jemand niemand sonst eben halt zwar eher lieber ganz fast kaum bereits "
    "erst immerhin dabei dazu davon daran darauf ja nein oder und als bis her hin "
    "genau ziemlich ebenfalls ebenso jeweils sowie nunmehr keineswegs".split())
# Finite forms the paradigm table does not list (Konjunktiv II).
FINITE_EXTRA = frozenset("würde würdest würden würdet wäre wärst wären wärt hätte hättest "
                         "hätten hättet gäbe gäben käme kämen".split())
# Pronouns in the midfield: "Ich habe dir aber gesagt" is no conjunction.
OBJECT_PRONOUNS = frozenset("mir dir ihm ihr ihnen uns euch mich dich ihn sich es das".split())
# Words whose right form only the rest of the sentence decides. They stay
# revisable longer (revision_limit) and are checked by _homophone_edit.
_OPEN_WORDS = frozenset("das dass seit seid sum".split())
# Auxiliary and basic verbs. They are never the head of a noun phrase - without
# the inflected forms "sein Englisch ist" became "sein Englisch Ist".
# Time expressions preceded by "seit" and never by the finite form "seid".
_TIME_WORDS = frozenset(
    "gestern vorgestern heute morgen jahren monaten wochen tagen stunden "
    "minuten sekunden jahr monat woche tag stunde langem kurzem "
    "montag dienstag mittwoch donnerstag freitag samstag sonntag "
    "januar februar märz april mai juni juli august september oktober "
    "november dezember dem der einer einem".split())
_AUXILIARY_FORMS = frozenset(
    "sein bin bist ist sind seid war warst waren wart gewesen "
    "haben habe hast hat habt hatte hattest hatten hattet gehabt "
    "werden werde wirst wird werdet wurde wurdest wurden wurdet geworden "
    "tun tue tust tut getan".split())


# First-person verb forms that are nearly always the adverb or the particle: "lange"
# (langen), "bitte", "danke", "weile". As the supposed last verb of a subordinate
# clause they put the comma into the clause: "obwohl ich lange, geschlafen habe",
# "Dass das so lange, dauert ...".
ADVERB_NOT_VERB = frozenset("lange bitte danke weile".split())


# Adverbs of place and time that ADVERBS does not list. Like every closed class they
# are capitalised in the corpus only at sentence start: after a quantifier "Er ist
# nicht mehr da." became "... mehr Da."
_PLACE_ADVERBS = frozenset("da dann danach davor damals drin drinnen draußen oben unten vorne "
                           "hinten weg los daheim drüben".split())


def _as_typed(template: str, target: str) -> str:
    """Transfer the casing of the typed word to the target."""
    return target[:1].upper() + target[1:] if template[:1].isupper() else target


# Words after which a pronoun belongs to the same clause.
CLAUSE_OPENERS = frozenset("als wie und oder sowie aber denn sondern doch dass weil ob wenn "
                           "obwohl damit bis während sobald falls nachdem bevor zu für mit von "
                           "an auf in bei nach über um durch gegen ohne seit".split()) | QUESTION

QUESTION_VERBS = frozenset("weiß wissen wusste wussten frage fragen fragte fragten fragt sagen sage sagt sagen erklären erkläre erklärt verstehen verstehe versteht sehen sehe sieht erfahren erfahre erfährt zeigen zeige zeigt prüfen prüfe prüft überlegen überlege überlegt gespannt unklar klar egal".split())
# Imperatives stand at the start of the sentence, not within the last five
# words: "Schau dir den letzten Satz an, was da für Probleme sind." Without
# these forms the comma before the indirect question was missing. Separated
# prefixes ("an", "nach") count too because they mark the end of the main
# clause.
QUESTION_VERBS = QUESTION_VERBS | frozenset(
    "schau schaue schaust schaut schauen anschauen ansehen sieh seht "
    "guck gucke guckst guckt gucken erzähl erzähle erzählst erzählt erzählen "
    "sag sagst überleg überlegst hör höre hörst hört hören "
    "merke merkst merkt merken beachte beachtest beachtet beachten "
    "prüfe prüfst prüft entscheide entscheidest entscheidet entscheiden "
    "vergiss vergesse vergisst überlegt notiere notiert bedenke bedenkt "
    # Participles and second person: "sie hat gefragt, wo ...", "du weisst, wie
    # das ist". Without them the comma before the indirect question was missing.
    "gefragt gesagt gewusst gesehen gehört erklärt gezeigt geprüft verstanden "
    "weißt weisst kennst kenne kennt wissen erzählt überlegt entschieden "
    "geschaut geguckt gemerkt beachtet bedacht notiert vergessen".split())

# Verbs after which a subordinate clause can follow without "dass": "Ich
# glaube, du musst das machen." The clause then has main-clause word order, and
# the comma is still required. It can only be recognised by this closed verb
# list plus an own subject with an own finite verb - so "Ich glaube dir" and
# "Ich finde das gut" get none.
OPINION_VERBS = frozenset(
    "glaube glaubst glaubt glauben denke denkst denkt denken "
    "meine meinst meint meinen finde findest findet finden "
    "hoffe hoffst hofft hoffen weiß weißt wissen "
    "sage sagst sagt sagen vermute vermutest vermutet vermuten "
    "fürchte fürchtest fürchtet fürchten befürchte befürchtet "
    "vermeine schätze schätzt merke merkt bemerke bemerkt "
    "sehe siehst sieht verstehe verstehst versteht "
    "hörte sagte sagten dachte dachten glaubte glaubten meinte meinten "
    "wusste wussten hoffte hofften fand fanden".split())
# Words such a clause can start with: a subject. The personal pronouns are in
# PERSON; here are the demonstratives with the person they can take ("Ich
# glaube, das ist gut").
OPINION_SUBJECTS = {"das": {2}, "dies": {2}, "dieser": {2},
                    "diese": {2, 5}, "dieses": {2}}

# Language names. Uninflected they cannot be an attribute - after a preposition
# they are therefore always the noun: "auf Englisch", "in Deutsch". Inflected
# ("beim englischen") the next word decides.
LANGUAGES = frozenset(
    "deutsch englisch französisch spanisch italienisch russisch türkisch "
    "polnisch niederländisch portugiesisch chinesisch japanisch arabisch "
    "griechisch lateinisch schwedisch dänisch norwegisch finnisch "
    "tschechisch ungarisch koreanisch rumänisch kroatisch serbisch".split())
# Prepositions after which a language name is the noun.
LANGUAGE_HEADS = frozenset(
    "auf in bei nach von aus über zu für mit ohne um mein meine dein deine "
    "sein seine ihr ihre unser unsere euer eure".split())
# Contractions of preposition and article. What follows them is a noun - even
# an adjective becomes a noun here as soon as no noun follows: "beim
# Englischen", "im Allgemeinen", "zum Guten". "am" is missing on purpose: the
# superlative follows it ("am besten") and stays lowercase.
CONTRACTIONS_NOMINAL = frozenset("beim im vom zum ins ans aufs fürs durchs ums".split())

# Preterite of the verbs no rule forms and no ablaut finds. The weak preterite
# is a rule (`_finite_by_form`), the strong ablaut stems are built into
# preterite_de.tsv (build_preterite.py). Here is the rest: mixed verbs
# ("bringen" -> "brachte"), modal verbs, and stems that do not follow from the
# spelling of the present tense ("gehen" -> "ging", "stehen" -> "stand", "tun"
# -> "tat"). Every form is checked against the Windows spell checker.
PRETERITE = """
gehen ging gingst ging gingen gingt gingen
stehen stand standest stand standen standet standen
tun tat tatest tat taten tatet taten
ziehen zog zogst zog zogen zogt zogen
liegen lag lagst lag lagen lagt lagen
sitzen saß saßest saß saßen saßt saßen
bringen brachte brachtest brachte brachten brachtet brachten
denken dachte dachtest dachte dachten dachtet dachten
kennen kannte kanntest kannte kannten kanntet kannten
nennen nannte nanntest nannte nannten nanntet nannten
brennen brannte branntest brannte brannten branntet brannten
rennen rannte ranntest rannte rannten ranntet rannten
senden sandte sandtest sandte sandten sandtet sandten
wenden wandte wandtest wandte wandten wandtet wandten
wissen wusste wusstest wusste wussten wusstet wussten
können konnte konntest konnte konnten konntet konnten
müssen musste musstest musste mussten musstet mussten
dürfen durfte durftest durfte durften durftet durften
sollen sollte solltest sollte sollten solltet sollten
wollen wollte wolltest wollte wollten wolltet wollten
mögen mochte mochtest mochte mochten mochtet mochten
heißen hieß hießest hieß hießen hießt hießen
schließen schloss schlossest schloss schlossen schlosst schlossen
schießen schoss schossest schoss schossen schosst schossen
genießen genoss genossest genoss genossen genosst genossen
genesen genas genasest genas genasen genast genasen
gießen goss gossest goss gossen gosst gossen
fließen floss flossest floss flossen flosst flossen
sterben starb starbst starb starben starbt starben
bitten bat batest bat baten batet baten
lügen log logst log logen logt logen
"""

# Infinitive followed by ich/du/er/wir/ihr/sie in the present tense.
PARADIGMS = """
sein bin bist ist sind seid sind
haben habe hast hat haben habt haben
werden werde wirst wird werden werdet werden
können kann kannst kann können könnt können
müssen muss musst muss müssen müsst müssen
dürfen darf darfst darf dürfen dürft dürfen
sollen soll sollst soll sollen sollt sollen
wollen will willst will wollen wollt wollen
mögen mag magst mag mögen mögt mögen
wissen weiß weißt weiß wissen wisst wissen
gehen gehe gehst geht gehen geht gehen
kommen komme kommst kommt kommen kommt kommen
sehen sehe siehst sieht sehen seht sehen
lesen lese liest liest lesen lest lesen
geben gebe gibst gibt geben gebt geben
nehmen nehme nimmst nimmt nehmen nehmt nehmen
sprechen spreche sprichst spricht sprechen sprecht sprechen
helfen helfe hilfst hilft helfen helft helfen
essen esse isst isst essen esst essen
fahren fahre fährst fährt fahren fahrt fahren
laufen laufe läufst läuft laufen lauft laufen
schlafen schlafe schläfst schläft schlafen schlaft schlafen
halten halte hältst hält halten haltet halten
lassen lasse lässt lässt lassen lasst lassen
tragen trage trägst trägt tragen tragt tragen
treffen treffe triffst trifft treffen trefft treffen
vergessen vergesse vergisst vergisst vergessen vergesst vergessen
finden finde findest findet finden findet finden
stehen stehe stehst steht stehen steht stehen
verstehen verstehe verstehst versteht verstehen versteht verstehen
bleiben bleibe bleibst bleibt bleiben bleibt bleiben
schreiben schreibe schreibst schreibt schreiben schreibt schreiben
tun tue tust tut tun tut tun
heißen heiße heißt heißt heißen heißt heißen
gefallen gefalle gefällst gefällt gefallen gefallt gefallen
empfehlen empfehle empfiehlst empfiehlt empfehlen empfehlt empfehlen
laden lade lädst lädt laden ladet laden
messen messe misst misst messen messt messen
schließen schließe schließt schließt schließen schließt schließen
beschreiben beschreibe beschreibst beschreibt beschreiben beschreibt beschreiben
versprechen verspreche versprichst verspricht versprechen versprecht versprechen
beginnen beginne beginnst beginnt beginnen beginnt beginnen
verlieren verliere verlierst verliert verlieren verliert verlieren
bekommen bekomme bekommst bekommt bekommen bekommt bekommen
raten rate rätst rät raten ratet raten
empfangen empfange empfängst empfängt empfangen empfangt empfangen
"""
REGULAR = "arbeiten antworten warten starten testen retten reden melden bilden kosten bedeuten bieten bitten öffnen rechnen zeichnen ordnen ändern verbessern liefern erinnern kümmern wandern sammeln handeln lächeln machen sagen fragen spielen lernen hören suchen brauchen kaufen glauben hoffen denken zeigen erklären funktionieren korrigieren kritisieren programmieren installieren kontrollieren reparieren akzeptieren probieren entwickeln benutzen erstellen löschen setzen trennen tippen passen beachten lösen prüfen ergänzen speichern öffnen schließen fühlen wünschen planen kochen wohnen leben lieben lachen feiern merken fehlen zählen nutzen schauen schauen bearbeiten vorbereiten verarbeiten bekommen verlieren versuchen erlauben erkennen ersetzen regnen scheinen meinen wirken passieren klappen dauern beginnen enden stellen legen setzen holen schicken senden zahlen bezahlen buchen laden speichern kopieren markieren klicken drucken erzählen berichten entscheiden vergleichen messen wiegen rufen warten gehören führen ziehen bringen zeigen melden klingen wundern freuen ärgern stören helfen danken gratulieren begruessen begrüßen verabschieden mitteilen erwarten vermuten behaupten betonen erwähnen erledigen schaffen versprechen verlangen fordern empfehlen raten warnen erinnern vergessen bemerken beobachten entdecken untersuchen testen messen starten stoppen beenden fortsetzen wiederholen üben trainieren studieren unterrichten erklären beschreiben definieren berechnen schätzen runden sortieren filtern suchen finden".split()
# Prefix-separable verbs are useful as infinitives, but their full present
# forms are not offered after a main-clause subject ("ich vorbereite").
SEPARABLE = frozenset("vorbereiten mitteilen fortsetzen".split())


def _question_verb(words) -> bool:
    """Does the current clause contain a verb that an indirect question can follow?

    The last five words AND the first are checked: an imperative stands at the
    front ("Schau dir den letzten Satz an, was ..."), and any number of phrases
    can lie between it and the question word.
    """
    deep = [w.lower() if hasattr(w, "lower") else str(w).lower() for w in words]
    if not deep:
        return False
    return any(w in QUESTION_VERBS for w in deep[-5:]) or deep[0] in QUESTION_VERBS


# ---------------------------------------------------------- noun phrase
# Cells: "s" + case + gender ("sAm" = accusative singular masculine) or "p" +
# case (the plural has no gender).
def _z(spec: str) -> frozenset:
    return frozenset(spec.split())


_ALL_CELLS = frozenset("s" + k + g for k in "NADG" for g in "mfn") | frozenset("p" + k for k in "NADG")
_PLURAL = frozenset(z for z in _ALL_CELLS if z[0] == "p")


def _build_article_words() -> dict:
    """Article word -> (cells, kind). The kind determines the adjective ending after it."""
    t: dict = {}
    for form, spec in (("der", "sNm sDf sGf pG"), ("die", "sNf sAf pN pA"), ("das", "sNn sAn"),
                       ("den", "sAm pD"), ("dem", "sDm sDn"), ("des", "sGm sGn")):
        t[form] = (_z(spec), "def")
    input_value = {"e": "sNf sAf", "en": "sAm", "em": "sDm sDn", "er": "sDf sGf", "es": "sGm sGn"}
    plural_input = {"e": "pN pA", "en": "pD", "er": "pG"}
    for stem, without in (("ein", "ein"), ("kein", "kein"), ("mein", "mein"), ("dein", "dein"),
                        ("sein", "sein"), ("ihr", None), ("unser", "unser"), ("eur", "euer")):
        if without:
            t[without] = (_z("sNm sNn sAn"), "ein0")
        for ending, spec in input_value.items():
            if stem != "ein":
                spec += " " + plural_input.get(ending, "")
            t[stem + ending] = (_z(spec), "ein")
    der = {"er": "sNm sDf sGf pG", "e": "sNf sAf pN pA", "es": "sNn sAn sGm sGn",
           "en": "sAm pD", "em": "sDm sDn"}
    for stem in ("dies", "jen", "jed", "welch", "manch", "solch"):
        for ending, spec in der.items():
            cells = _z(spec)
            if stem == "jed":
                cells = cells - _PLURAL
            t[stem + ending] = (cells, "def")
    amount = {"e": "pN pA sNf sAf", "en": "pD sAm", "er": "pG sNm sDf sGf", "es": "sNn sAn", "em": "sDm sDn"}
    for stem in ("einig", "viel", "wenig", "mehrer", "beid", "all", "etlich", "sämtlich"):
        for ending, spec in amount.items():
            cells = _z(spec)
            if stem in ("mehrer", "beid"):
                cells = cells & _PLURAL
            if cells:
                t[stem + ending] = (cells, "menge")
    for form in ("im", "am", "vom", "beim", "zum"):
        t[form] = (_z("sDm sDn"), "def")
    t["zur"] = (_z("sDf"), "def")
    for form in ("ins", "ans", "aufs", "fürs", "durchs", "ums"):
        t[form] = (_z("sAn"), "def")
    for form in ("zwei drei vier fünf sechs sieben acht neun zehn elf zwölf "
                 "zwanzig dreißig hundert tausend").split():
        t[form] = (_PLURAL, "menge")
    return t


_ARTICLE_WORD = _build_article_words()

_PREP_CASE = {}
for _p in "mit aus bei nach seit von zu gegenüber außer samt".split():
    _PREP_CASE[_p] = "D"
for _p in "für durch gegen ohne um".split():
    _PREP_CASE[_p] = "A"
for _p in "in an auf über unter vor hinter neben zwischen".split():
    _PREP_CASE[_p] = "AD"
for _p in "wegen trotz während statt anstatt innerhalb außerhalb aufgrund".split():
    _PREP_CASE[_p] = "GD"          # colloquially also with dative

_ADJ_STARK = {"e": _z("sNf sAf pN pA"), "en": _z("sAm sGm sGn pD"),
              "er": _z("sNm sDf sGf pG"), "es": _z("sNn sAn"), "em": _z("sDm sDn")}
_ADJ_WEAK_E = _z("sNm sNf sNn sAf sAn")
_ADJ_WEAK = {"e": _ADJ_WEAK_E, "en": _ALL_CELLS - _ADJ_WEAK_E}
_ADJ_MIXED = {"er": _z("sNm"), "es": _z("sNn sAn")}


def _adj_allowed(kind: str, ending: str) -> frozenset:
    """Cells in which an adjective with this ending can stand after this article kind."""
    if kind in ("def", "ein"):
        return _ADJ_WEAK.get(ending, frozenset())
    if kind == "ein0":
        return _ADJ_MIXED.get(ending, frozenset())
    if kind == "menge":
        return _ADJ_STARK.get(ending, frozenset()) | _ADJ_WEAK.get(ending, frozenset())
    return _ADJ_STARK.get(ending, frozenset())


# Dative -e in fixed phrases: "im Grunde", "nach Hause", "im Laufe".
_DATIV_E = frozenset("Hause Grunde Laufe Zuge Sinne Falle Jahre Tage Tode Munde "
                     "Walde Rande Stande Bilde Kreise Rahmen".split())


def _umlaut(the_word: str) -> Optional[str]:
    """Umlaut of the last stem vowel ("Vorschlag" -> "Vorschläg"), else None."""
    for i in range(len(the_word) - 1, -1, -1):
        c = the_word[i]
        if c == "u" and i > 0 and the_word[i - 1] == "a":
            return the_word[:i - 1] + "äu" + the_word[i + 1:]
        if c in "aou":
            return the_word[:i] + {"a": "ä", "o": "ö", "u": "ü"}[c] + the_word[i + 1:]
        if c in "eiäöüyAEIOUÄÖÜ":
            return None
    return None


def _deumlaut(the_word: str) -> Optional[str]:
    """Counterpart of _umlaut ("Vorschläg" -> "Vorschlag"), else None."""
    for i in range(len(the_word) - 1, -1, -1):
        c = the_word[i]
        if c == "u" and i > 0 and the_word[i - 1] == "ä":
            return the_word[:i - 1] + "au" + the_word[i + 1:]
        if c in "äöü":
            return the_word[:i] + {"ä": "a", "ö": "o", "ü": "u"}[c] + the_word[i + 1:]
        if c in "aeiouyAEIOUÄÖÜ":
            return None
    return None


class GermanContext:
    def __init__(self, lexicon):
        self.lex = lexicon
        self.forms = {}
        self._paradigms = []
        self.lemmas = {}
        for row in PARADIGMS.strip().splitlines():
            lemma, *forms = row.split()
            self._add(lemma, forms)
        for lemma in REGULAR:
            if lemma in self.lemmas:
                continue
            stem = lemma[:-2] if lemma.endswith("en") else lemma[:-1]
            first = stem + "e"
            if lemma.endswith("eln"):
                first = stem[:-2] + "le"
            extra = "e" if stem.endswith(("t", "d", "chn", "ffn", "dn")) else ""
            second = stem + extra + ("t" if stem.endswith(("s", "ß", "z")) else "st")
            third = stem + extra + "t"
            self._add(lemma, [first, second, third, lemma, third, lemma])
        # The hand-maintained verbs - the frequent ones. The clause test "is the main
        # verb already there?" uses only these: with 5,000 built verbs a rare verb
        # reading of an adjective ("an diesem schönen Morgen" - "schönen" is a verb)
        # would count as a main verb and close the modal verb too early.
        self.hand_lemmas = frozenset(self.lemmas)
        # Built paradigms (build_paradigms.py). They only fill in what is not already
        # listed by hand above: the hand table stays authoritative, especially for the
        # strong verbs ending in a sibilant (lesen, essen, messen, lassen, vergessen),
        # which cannot be derived from the spelling alone.
        built = data_dir() / "paradigms_de.tsv"
        if built.exists():
            for line in built.read_text(encoding="utf-8").splitlines():
                if not line or line.startswith("#"):
                    continue
                lemma, *word_forms = line.split("	")
                if len(word_forms) == 6 and lemma not in self.lemmas:
                    self._add(lemma, word_forms)
        for lemma, forms in [("sein", "war warst war waren wart waren"),
                             ("haben", "hatte hattest hatte hatten hattet hatten"),
                             ("werden", "wurde wurdest wurde wurden wurdet wurden"),
                             ("mögen", "möchte möchtest möchte möchten möchtet möchten")]:
            self._add(lemma, forms.split(), replace=False)
        # Preterite: a SEPARATE set, not `self.forms`.
        #
        # Without the preterite forms "gingen" in "nachdem wir gegessen hatten, gingen
        # wir" is no finite verb, and the comma rule sees no statement in the main
        # clause. Only one question is asked of them: "is this a finite verb?"
        # (`_finite`).
        #
        # They must NOT be in `self.forms`: there the same set also decides
        # capitalisation, and "stand" is the preterite of "stehen" AND the noun
        # "Stand". With the forms in `self.forms` "der aktuelle stand ist gut" stayed
        # lowercase. The agreement rule would also inflect them, turning "obwohl es
        # regnete, gingen wir" into "ging wir".
        self.preterite_forms: set[str] = set()
        for entry_line in PRETERITE.strip().splitlines():
            self.preterite_forms.update(entry_line.split()[1:])
        strong_value = data_dir() / "preterite_de.tsv"
        if strong_value.exists():
            for line in strong_value.read_text(encoding="utf-8").splitlines():
                if not line or line.startswith("#"):
                    continue
                word_forms = line.split("	")[1:]
                if len(word_forms) == 6:
                    self.preterite_forms.update(word_forms)
        # What is a present-tense form anyway stays decided by the present tense.
        self.preterite_forms -= set(self.forms)
        # Imperative singular of the HAND-maintained verbs: the present stem ("geh",
        # "ruf", "sag") and, for strong verbs, the second person without "-st" ("gibst"
        # -> "gib", "nimmst" -> "nimm"). Only the hand verbs, because every stem can
        # also be a noun ("Ruf", "Halt", "Schlag") - with 5,000 built verbs the list
        # would be full of nouns. It is used in exactly one place: as a main clause
        # after a fronted subordinate clause ("bevor du gehst, ruf mich an"), where the
        # other side must clearly be a finite verb anyway.
        self._imperative_forms = set()
        for lemma in self.hand_lemmas:
            word_forms = self.lemmas[lemma]
            if lemma.endswith("en") and len(lemma) > 4:
                self._imperative_forms.add(lemma[:-2])
            du = word_forms[1]
            if du.endswith("est"):
                self._imperative_forms.add(du[:-3])
            elif du.endswith("st"):
                self._imperative_forms.add(du[:-2])
        self._imperative_forms -= set(self.forms) | set(self.lemmas)
        self._agreement_forms = {}
        for lemma, forms in self._paradigms:
            for form in forms:
                self._agreement_forms.setdefault(form, []).append((lemma, forms))
        # Index plausible erroneous endings separately from valid forms.
        # Only an attested lemma can supply the replacement paradigm.
        self._ending_forms = {}
        for lemma, forms in self.lemmas.items():
            if not lemma.endswith(("en", "ern", "eln")):
                continue
            stem = lemma[:-2] if lemma.endswith("en") else lemma[:-1]
            for ending in ("", "e", "st", "t", "en", "et", "est", "ts", "s"):
                wrong = stem + ending
                if wrong not in self.forms:
                    self._ending_forms.setdefault(wrong, []).append((lemma, forms))
        self._index()

    # ---------------------------------------------------------- interface
    # What the engine requires from a language module lives ON THE OBJECT - not as
    # a module constant. Otherwise decoder.py would have to know which language is
    # running.

    @property
    def abbreviations(self) -> frozenset:
        """Words after whose period no sentence ends ("z.B.", "bzw.")."""
        return ABBREVIATIONS

    @property
    def always_capital(self) -> frozenset:
        """Words whose capital is spelling (weekday, month)."""
        return ALWAYS_CAPITAL

    @property
    def abbreviations_capital(self) -> frozenset:
        """Abbreviations that are abbreviations only when capitalised ("So." = Sonntag)."""
        return ABBREVIATIONS_CAPITAL

    @property
    def subjects(self) -> dict:
        """Subjektpronomen -> Person (0 ich ... 5 sie/Sie)."""
        return PERSON

    @property
    def modals(self) -> frozenset:
        """Modal verbs - they are not nominalised."""
        return MODALS

    def _index(self):
        """Bundle forms by their first three letters.

        `_completions` used to scan ALL forms. With 815 hand forms that was cheap;
        with the built paradigms there are well over a hundred thousand, and an
        uncached prefix would have overrun the input path.
        """
        self._prefix = self._bundle(self.forms)
        self._lemma_prefix = self._bundle(self.lemmas)

    @staticmethod
    def _bundle(words):
        """Bundles for prefix length 1, 2 and 3 - no scan over everything."""
        index: dict[str, list[str]] = {}
        for the_word in words:
            for n in (1, 2, 3):
                if len(the_word) >= n:
                    index.setdefault(the_word[:n], []).append(the_word)
        return index

    @staticmethod
    def _candidates(index, prefix):
        return index.get(prefix[:3], ()) if prefix else ()

    def _add(self, lemma, forms, replace=True):
        self._paradigms.append((lemma, tuple(forms)))
        if replace:
            self.lemmas[lemma] = tuple(forms)
        for person, form in enumerate(forms):
            people, lemmas = self.forms.setdefault(form, (set(), set()))
            people.add(person)
            lemmas.add(lemma)

    @lru_cache(maxsize=2048)
    def expectation(self, before: str):
        analysis = self.sentence_analysis(before)
        return analysis.kind, analysis.people

    @lru_cache(maxsize=2048)
    def sentence_analysis(self, before):
        from mora.engine.sentence_context import analyse
        return analyse(before, self)

    @lru_cache(maxsize=8192)
    def factor(self, before: str, form: str) -> float:
        agreement = self.agreement(before, form)
        kind, people = self.expectation(before)
        low = form.lower()
        entry = self.forms.get(low)
        if kind == "finite":
            if entry:
                if not people.intersection(entry[0]):
                    return 0.001 * agreement
                if entry[1] <= SEPARABLE and not self.sentence_analysis(before).subordinate:
                    return 0.001 * agreement
                return (2.0 if form[:1].islower() else 0.1) * agreement
            # In a verb-final subordinate clause the gap before the finite verb is the
            # midfield: "wenn du zeit hast", "weil ich hunger habe". The same question
            # applies there as after the finite verb in a main clause
            # (`_noun_in_midfield`) - otherwise the expectation penalises every noun and
            # "Zeit" stays lowercase.
            if (self.sentence_analysis(before).subordinate
                    and self._noun_in_midfield(low)):
                return (2.0 if form[:1].isupper() else 0.15) * agreement
            # Nouns can occur after a subject ("wir Kinder"), so do not ban
            # them, but do not let news-corpus noun frequencies dominate verbs.
            if self.lex.noun_logp(low) is not None and form[:1].isupper():
                return 0.05 * agreement
        elif kind == "infinitive":
            if entry:
                return 2.0 if low in self.lemmas and form[:1].islower() else 0.001
            if form[:1].isupper():
                return 0.05 * agreement
        elif kind == "nominal":
            if entry or self.may_capitalise(before, form):
                if form[:1].isupper():
                    return 2.0 * agreement  # German accusative noun and nominalized-infinitive examples: den Bericht, das Spielen.
                return 0.15 * agreement
        elif kind == "mittelfeld":
            # Subject and finite verb are already there ("du hast zeit", "hast du zeit").
            # Capitalise only what `may_capitalise` allows as a noun without article;
            # statistics decide everything else.
            if self.may_capitalise(before, form):
                return (2.0 if form[:1].isupper() else 0.15) * agreement
        return agreement

    @lru_cache(maxsize=2048)
    def _accompanied_infinitive(self, before: str) -> bool:
        """Is there a word before the infinitive that can make it a noun?

        "weiter machen," used to become **"weiter Machen,"**. At the start of the
        text no modal verb waits for its infinitive (`_infinitive_open`), and a comma
        instead of a word follows that would settle the question - so statistics
        alone decided, and "Machen" is attested as a noun.

        The rule behind it is German grammar: a nominalised infinitive needs a
        determiner. "das Machen", "beim Machen", "ohne Nachdenken", "langes Warten" -
        article, preposition or an inflected adjective. "weiter" is none of these;
        "weiter Machen" would be wrong as an adjective too, because the infinitive is
        neuter ("weites").

        Only asked when punctuation closes the infinitive (see `forbids_capital`).
        If a verb follows ("Schwimmen macht Spass"), the infinitive is the subject
        and needs no determiner - statistics still decide there.
        """
        from mora.engine.sentence_context import PREPOSITIONS
        part = re.split(r"[;.!?\n,]", before)[-1]
        words = [w.lower() for w in WORDS.findall(part)]
        if not words:
            return False
        last = words[-1]
        if last in ARTICLES or last in self._ARTICLE_ONLY or last in PREPOSITIONS:
            return True
        # An inflected adjective carries the infinitive: "langes Warten", "mit lautem
        # Lachen", "beim schnellen Laufen". Strong neuter in -es, dative in -em, weak
        # after an article in -en.
        return len(last) > 3 and last.endswith(("es", "em", "en"))

    def _infinitive_open(self, before: str) -> bool:
        """Is a modal verb in the current SENTENCE still waiting for its infinitive?

        The search runs to the start of the sentence, not just to the last comma: the
        modal verb is in the main clause, its infinitive often behind an inserted
        subordinate clause. "Zudem könnte man, wenn er Aufzählungen erkennt, diese
        trennen." - without the whole sentence it became "diese Trennen".
        """
        words = [w.lower() for w in WORDS.findall(re.split(r"[;.!?\n]", before)[-1])]
        for i in range(len(words) - 1, -1, -1):
            if words[i] in MODALS:
                return not any(w in self.lemmas for w in words[i + 1:])
        return False

    _WERDEN_FORMS = frozenset("werde wirst wird werden werdet würde würdest würden würdet".split())
    # Subjects whose finite verb looks like the infinitive ("wir schaffen").
    _PLURAL_SUBJECT = frozenset(("wir", "sie"))

    def _verb_at_end(self, before: str) -> bool:
        """Must the word before the punctuation be the verb of the clause?

        "ich denke dass wir das schaffen." became "das Schaffen.", as did "wir werden
        das schaffen". Two cases in which only the verb can be missing at the end of
        the clause:

        * "werden" (future/subjunctive) waits for its infinitive like a modal verb
          ("wir werden das schaffen", "ich würde das machen").
        * In a subordinate clause the verb comes last. With "wir"/"sie" as subject
          and no finite verb yet, the last word is exactly the finite verb - and it
          looks like the infinitive ("dass wir das schaffen", "weil sie das essen").

        Only asked when punctuation follows (`forbids_capital`): with a word after it
        ("dass wir das Essen genießen") statistics still decide.
        """
        part = re.split(r"[;.!?\n,]", before)[-1]
        words = [w.lower() for w in WORDS.findall(part)]
        for i in range(len(words) - 1, -1, -1):
            if words[i] in self._WERDEN_FORMS:
                return not any(w in self.lemmas for w in words[i + 1:])
        # "ich denke das wir das schaffen": the subordinate clause starts after the
        # verb of thinking, even while "das" still stands instead of "dass".
        for k in range(len(words) - 2):
            if words[k] in OPINION_VERBS and words[k + 1] in ("das", "dass"):
                words = words[k + 1:]
                break
        if not words or (words[0] not in SUBORDINATORS and words[0] != "das"):
            return False
        rest = words[1:]
        if not any(w in self._PLURAL_SUBJECT for w in rest):
            return False
        return not any(self._finite(w) for w in rest if w not in ARTICLES)

    # Article words that can ONLY be articles. "der", "die", "das", "den" and
    # "dem" are missing: they are also relative and demonstrative pronouns ("das
    # machen wir"), and then a finite verb follows.
    _ARTICLE_ONLY = frozenset(
        "ein eine einen einem einer eines kein keine keinen keinem keiner keines "
        "mein meine meinen meinem meiner meines dein deine deinen deinem deiner deines "
        "sein seine seinen seinem seiner seines unser unsere unseren unserem unserer unseres "
        "euer eure euren eurem eurer eures ihre ihren ihrem ihrer ihres "
        "dieser diese dieses diesen diesem jener jene jenes jenen jenem "
        "im am zum zur vom beim ins ans aufs fürs".split())

    # Quantifiers that can also stand alone as a subject: "einige kommen", "viele
    # arbeiten", "die meisten wissen es". After an article they are harmless ("die
    # vielen Fragen") - alone they carry no noun phrase in which an infinitive would
    # become a noun.
    _QUANTIFIERS = frozenset(
        "einige einigen einiger einiges wenige wenigen weniger wenig "
        "mehrere mehreren viele vielen viel manche manchen mancher "
        "alle allen andere anderen beide beiden meisten wenigsten "
        "einzelne einzelnen etliche etlichen diverse zahlreiche "
        "genug etwas mehr paar".split())

    def _quantifier_only(self, before: str) -> bool:
        """Does the noun expectation rest on a quantifier alone?

        The last word of the current phrase is checked. If an article precedes it
        ("die meisten Fragen"), the article carries the phrase and not the
        quantifier - then the answer is no.
        """
        words = WORDS.findall(re.split(r"[,;.!?\n]", before)[-1])
        if not words or words[-1].lower() not in self._QUANTIFIERS:
            return False
        prev = words[-2].lower() if len(words) > 1 else ""
        return prev not in ARTICLES and prev not in self._ARTICLE_ONLY

    def _after_article(self, before: str) -> bool:
        """Is there an unambiguous article word right before it (possibly with
        adjectives)?

        Only LOWERCASE adjectives are skipped. A word already capitalised is the head
        of the phrase, and what follows no longer belongs to it: otherwise "sein
        Englisch ist" became "sein Englisch Ist".
        """
        from mora.engine.sentence_context import ADJECTIVES
        words = WORDS.findall(re.split(r"[,;.!?\n]", before)[-1])
        while words and words[-1][:1].islower() and words[-1].lower() in ADJECTIVES:
            words.pop()
        return bool(words) and words[-1].lower() in self._ARTICLE_ONLY

    def governs_infinitive(self, word: str) -> bool:
        """Does this word require an infinitive BEFORE it?

        In a verb-final subordinate clause the modal verb comes last: "wie du diese
        lösen kannst". Without this question the noun expectation after "diese" made
        the infinitive a noun ("diese Lösen kannst").
        """
        low = word.lower()
        return low in MODALS or low in _AUXILIARY_FORMS or low in FINITE_EXTRA

    def forbids_capital(self, before: str, form: str, after: str = "") -> bool:
        """Is this word positively ATTESTED here as something other than a noun?

        The counter-question to `may_capitalise`, and it is not its negation:
        "grafikfehler" is a noun, but a compound no list has - there the language
        knows nothing and leaves the decision to statistics. Only what is positively
        recognised as a verb, adjective or closed word class is forbidden ("Dem
        Stimme ich zu", "das Ganze Mal", "deine Schnelle Antwort").
        """
        from mora.engine.sentence_context import ADJECTIVES, PREPOSITIONS
        low = form.lower()
        if low in MODALS or low in FINITE_EXTRA or low in _AUXILIARY_FORMS:
            return True
        if low in ARTICLES or low in PERSON or low in ADJECTIVES:
            return True
        if (low in PARTICLES or low in ADVERBS or low in SUBORDINATORS
                or low in COORDINATORS or low in CONNECTORS or low in QUESTION
                or low in PREPOSITIONS or low in OBJECT_PRONOUNS):
            return True
        prev = WORDS.findall(re.split(r"[,;.!?\n]", before)[-1])
        if (_UPPER_FOLLOWER and low in self.lemmas and prev and prev[-1].lower() in {"beim", "zum", "vom"}
                and after and not (after.isalpha() and after.islower()
                                   and (after in self.lemmas or self.lex.noun_logp(after) is not None))):
            # After "beim", "zum", "vom" the infinitive is nominalised ("beim Laufen habe
            # ich mir wehgetan"). A verb complex cannot stand here - the question about the
            # next word below would otherwise make "habe" a reason to stay lowercase. If a
            # possible noun follows, the word was an adjective ("beim schnellen Laufen")
            # and the rule stays silent.
            return False
        if (_UPPER_FOLLOWER and low in self.forms and low not in self.lemmas and prev
                and prev[-1].lower() in {"der", "die", "das", "den", "dem"}
                and after.isalpha() and after.islower()
                and (self.governs_infinitive(after) or self._finite(after))):
            # "die frage ist berechtigt": two finite verbs in a row do not exist, so
            # "frage" is the noun. Without the next word "die" stays ambiguous ("die frage
            # ich").
            return False
        if _DIE_VERB and low in self.lemmas and prev and prev[-1].lower() == "die":
            # "die sehen es anders" used to become "die Sehen es anders", as did "die
            # wissen das", "die kommen gleich". After "die" the infinitive is almost always
            # the finite verb of a demonstrative pronoun ("die" = sie). The nominalised
            # infinitive is neuter and singular ("das Sehen") - "die Sehen" does not exist.
            # Only where the capital form is really attested in the corpus
            # (`noun_form_logp`) is there a real plural ("die Fragen", "die Arbeiten", "die
            # Reisen").
            if self.lex.noun_form_logp(low) is None:
                return True
            # Also then: if "die" opens the sentence and a complement follows that only a
            # verb can have ("die fragen immer nach", "die arbeiten zusammen", "die essen
            # gerne pizza"), it is the verb.
            if after and self._die_as_subject(before) and self._verb_complement(after):
                return True
        if (_DIE_VERB and low in self.lemmas and prev
                and prev[-1].lower() in ("das", "die") and after.isalpha() and after.islower()
                and self._die_as_subject(before)
                and (after in _AUXILIARY_FORMS or after in FINITE_EXTRA or after in MODALS
                     or self._clearly_finite(after))):
            # "das essen war gut", "die fragen sind schwer": in a main clause the finite
            # verb comes SECOND - so the word between article and finite verb is the
            # subject, a noun. In a subordinate clause ("dass wir das essen können")
            # something else comes first, so the rule does not apply.
            return False
        if low in self.lemmas:
            # Nominalised or infinitive - what comes AFTER decides. In a verb-final
            # subordinate clause the modal verb follows the infinitive ("wie du diese
            # lösen kannst"), and `before` does not see it. While nothing stands there yet,
            # wait: a keystroke costs nothing, a wrong capital costs trust.
            if not after:
                return True
            if self.governs_infinitive(after):
                return True
            if after in ".,;:!?" and not self._accompanied_infinitive(before):
                return True
            if after in ".,;:!?" and _VERB_AT_END and self._verb_at_end(before):
                return True
            return self._infinitive_open(before)
        if low in self.forms:
            # Finite verb - unless an unambiguous article word precedes it, then it is the
            # homonymous noun ("eine Frage").
            return not self._after_article(before)
        return False

    # What may precede a sentence-opening "die"/"das" without it ceasing to be the
    # start of the sentence ("und die sehen das anders").
    _BEFORE_SENTENCE_START = frozenset(
        "und oder aber sondern denn doch naja na ja nein also ok okay tja "
        "achso ach egal jedenfalls".split())

    @staticmethod
    def _die_as_subject(before: str) -> bool:
        """Does the last word ("die"/"das") open the clause?"""
        words = [w.lower() for w in WORDS.findall(re.split(r"[,;:.!?\n]", before)[-1])]
        if not words or words[-1] not in ("die", "das"):
            return False
        return all(w in GermanContext._BEFORE_SENTENCE_START for w in words[:-1])

    @staticmethod
    def _verb_complement(after: str) -> bool:
        """Cannot continue like this after a noun as subject."""
        low = after.lower()
        return (low in ADVERBS or low in PARTICLES or low in OBJECT_PRONOUNS
                or low in ("es", "sich", "nicht", "nichts", "alles", "viel", "gut",
                           "mal", "ja", "eh", "halt", "echt", "total", "voll"))

    # Words that stay lowercase after the finite verb although they exist as
    # nouns: predicatives ("es tut mir leid", "er ist schuld", "sie ist reich",
    # "das ist klasse") and separated verb particles ("er nimmt teil", "sie ist
    # weg", "wir gehen heim", "es findet statt"). Each of these words is mostly
    # capitalised in the corpus (`noun_logp`) and would otherwise be capitalised in
    # the midfield.
    _MIDFIELD_LOWER = frozenset(
        "leid schuld pleite not wert klasse spitze top feind gram bange arm "
        "reich elend recht ernst "
        "teil heim weg preis statt acht stand halt los fest kopf "
        # Adverb, a noun only with an article ("mein Zuhause"): "ich bin zuhause",
        # "wenn ich zuhause bin".
        "zuhause".split())

    def _noun_in_midfield(self, low: str) -> bool:
        """A noun WITHOUT article after subject and finite verb?

        "du hast zeit", "hast du zeit", "ich habe hunger". Without an article there is
        no noun phrase carrying the word - so only what the corpus mostly lists
        capitalised and is no verb form, no adjective and no closed word class.
        Participle and infinitive ("hast du gegessen", "kannst du kommen") stay
        lowercase this way.
        """
        from mora.engine.sentence_context import ADJECTIVES, PREPOSITIONS
        if low in self._MIDFIELD_LOWER or low in self.lemmas or low in self.forms:
            return False
        if (low in MODALS or low in FINITE_EXTRA or low in _AUXILIARY_FORMS
                or low in ARTICLES or low in PERSON or low in ADJECTIVES
                or low in PARTICLES or low in ADVERBS or low in SUBORDINATORS
                or low in COORDINATORS or low in CONNECTORS or low in QUESTION
                or low in PREPOSITIONS or low in OBJECT_PRONOUNS):
            return False
        return self.lex.noun_logp(low) is not None

    def may_capitalise(self, before: str, form: str) -> bool:
        """A noun in an open noun phrase, not an arbitrary word of the sentence.

        The word class also decides after the ambiguous article/relative pronoun
        'den'. Adjectives and inflected verbs do not become nouns this way; for
        infinitives the engine also checks the next word.
        """
        kind = self.expectation(before)[0]
        if kind == "mittelfeld" or (kind == "finite" and self.sentence_analysis(before).subordinate):
            # After the finite verb in a main clause ("du hast zeit") and before it in a
            # verb-final subordinate clause ("wenn du zeit hast").
            return self._noun_in_midfield(form.lower())
        if kind != "nominal":
            return False
        low = form.lower()
        if low in MODALS or low in FINITE_EXTRA or low in _AUXILIARY_FORMS:
            return False
        if low in self.lemmas:
            # A nominalised infinitive is possible ("das Machen fällt schwer"), but not
            # while a modal verb is still waiting for its infinitive: "wir können das
            # machen." Without this block it became "wir können das Machen."
            #
            # And not when the noun expectation rests on a quantifier alone. "einige",
            # "wenige", "mehrere", "viele" do open a noun phrase ("einige Fragen"), but they
            # just as often stand as the subject themselves - and then the finite verb
            # follows, not the noun. Without this block "einige kommen später" became
            # "einige Kommen später" and "viele arbeiten daran" became "viele Arbeiten
            # daran". A nominalised infinitive needs an article.
            if self._quantifier_only(before):
                return False
            return not self._infinitive_open(before)
        from mora.engine.sentence_context import ADJECTIVES, PREPOSITIONS
        # Closed word classes first: an adjective stays an adjective even if the form
        # table lists it as a verb form. Otherwise "deine schnelle Antwort" became
        # "deine Schnelle Antwort".
        if low in ARTICLES or low in PERSON or low in ADJECTIVES:
            return False
        if low in self.forms:
            # No finite verb can follow an unambiguous article: "eine frage" is the noun,
            # not "ich frage". Without this exception exactly the words that are also verbs
            # stayed lowercase - Frage, Antwort, Bericht, Anruf, Dank.
            return self._after_article(before)
        if self.lex.noun_logp(low) is not None:
            return True                     # mostly capitalised: a noun
        # Otherwise an attested capital form in the corpus is enough inside an open
        # noun phrase - `noun_logp` requires the more frequent casing and therefore
        # left "der aktuelle stand" and "der gute grund" lowercase. This weaker
        # evidence does not apply to closed word classes: they are capitalised in the
        # corpus only at sentence start.
        if (low in PARTICLES or low in ADVERBS or low in SUBORDINATORS
                or low in COORDINATORS or low in CONNECTORS or low in QUESTION
                or low in PREPOSITIONS or low in OBJECT_PRONOUNS or low in _PLACE_ADVERBS):
            return False
        return self.lex.noun_form_logp(low) is not None

    # Endings that reliably reveal the gender (standard grammar rules).
    FEMININE_SUFFIXES = ("ung", "heit", "keit", "schaft", "tion", "sion", "tät")
    NEUTER_SUFFIXES = ("chen", "lein")
    # Articles that only occur in the singular, with the allowed gender.
    ARTICLE_NUMBER = {
        "das": "n", "dieses": "n", "dem": "mn", "des": "mn",
        "ein": "mn", "einen": "m", "einem": "mn", "eines": "mn",
        "eine": "f", "einer": "f", "diesem": "mn", "kein": "mn", "mein": "mn",
    }

    def _gender_of(self, form: str) -> str:
        low = form.lower()
        exceptions = {"sprung": "m", "ursprung": "m", "schwung": "m",
                      "junge": "m", "mädchen": "n", "spiel": "n", "haus": "n",
                      "wort": "n", "feld": "n", "fenster": "n", "programm": "n",
                      "problem": "n", "ergebnis": "n", "beispiel": "n", "konto": "n",
                      "satz": "m", "text": "m", "bericht": "m", "termin": "m",
                      "vorschlag": "m", "punkt": "m", "auftrag": "m", "plan": "m",
                      "frage": "f", "arbeit": "f", "datei": "f", "liste": "f",
                      "antwort": "f", "zeit": "f", "sprache": "f", "software": "f"}
        if low in exceptions:
            return exceptions[low]
        if low.endswith(self.NEUTER_SUFFIXES):
            return "n"
        if low.endswith(self.FEMININE_SUFFIXES):
            return "f"
        return ""

    def _is_plural(self, form: str) -> bool:
        """Only productive, unambiguous noun plurals justify a hard filter.

        Removing arbitrary -e/-en mistakes Reise (Reis) or Rasen (Ras)
        for plurals. Ambiguous forms must remain available.
        """
        if not form[:1].isupper() or not form.lower().endswith(
                ("ungen", "heiten", "keiten", "schaften", "tionen", "sionen", "täten")):
            return False
        return self.lex.noun_logp(form[:-2]) is not None

    def agreement(self, before: str, form: str) -> float:
        """Does the word fit the article before it? "das Verbesserung" and "eine
        Herausforderungen" are impossible - exactly the kind of suggestion users
        reported as "wrong agreement".
        """
        if not form[:1].isupper():
            return 1.0
        tokens = WORDS.findall(re.split(r"[,;:.!?]", before)[-1])
        if not tokens:
            return 1.0
        from mora.engine.sentence_context import ADJECTIVES
        article_index = len(tokens) - 1
        while article_index >= 0 and tokens[article_index].lower() in ADJECTIVES:
            article_index -= 1
        if article_index < 0:
            return 1.0
        article = tokens[article_index].lower()
        if article == "die" and form.lower() not in {"mädchen", "fenster"}:
            gender = self._gender_of(form)
            if gender in {"m", "n"} and not form.lower().endswith(self.NEUTER_SUFFIXES):
                return 0.001
        allowed = self.ARTICLE_NUMBER.get(article)
        if allowed is None:
            return 1.0
        if self._is_plural(form):
            return 0.001                     # Singularartikel, Pluralwort
        gender = self._gender_of(form)
        if gender and gender not in allowed:
            return 0.001
        return 1.0

    # ------------------------------------------------------ noun phrase
    #
    # After "einigen großen fortschr" the suggestion was "Fortschritte", likewise
    # after "einen großen", "ein großer", "mit einem großen". `agreement` only
    # knows the gender through endings and the plural only for -ungen;
    # "Fortschritt/Fortschritte" was the same word to it.
    #
    # `nominal_fit` reads the noun phrase before the word - preposition, article
    # word, adjective endings - as a set of possible cells (number, case, gender)
    # and checks whether the candidate fits one of them. The form of the noun comes
    # from the word list: if it has "Fortschritt", "Fortschritte", "Fortschritten"
    # and "Fortschritts", it is clear which is which. Unknown words stay neutral.
    #
    # For SUGGESTIONS only (decoder.suggest), not in `factor`: the factor also
    # decides casing and correction, where a misreading could rewrite a typed word.

    NOMINAL_PENALTY = 0.02

    def nominal_fit(self, before: str, form: str) -> float:
        group = self._noun_phrase(before)
        if group is None:
            return 1.0
        cells, kind = group
        if form[:1].isupper():
            noun = self._noun_cells(form)
            if noun is None:
                return 1.0
            word_forms, gender_value = noun
            for z in cells:
                if z[:2] in word_forms and (not gender_value or z[0] == "p" or z[2] == gender_value):
                    return 1.0
            return self.NOMINAL_PENALTY
        ending = self._adj_ending(form)
        if ending is None:
            return 1.0
        return 1.0 if cells & _adj_allowed(kind, ending) else self.NOMINAL_PENALTY

    @lru_cache(maxsize=4096)
    def _noun_phrase(self, before: str):
        """(cells, article kind) of the open noun phrase before the caret, else None."""
        tokens = WORDS.findall(re.split(r"[,;:.!?\n()\"]", before)[-1])
        i = len(tokens) - 1
        adjectives: list[str] = []
        while i >= 0:
            ending = self._adj_ending(tokens[i])
            if ending is None:
                break
            adjectives.append(ending)
            i -= 1
        cells, kind, article = _ALL_CELLS, "", False
        if i >= 0:
            entry = _ARTICLE_WORD.get(tokens[i].lower())
            if entry is not None and (tokens[i][:1].islower() or i == 0):
                cells, kind = entry
                article = True
                i -= 1
        prep = tokens[i].lower() if i >= 0 else ""
        grammatical_case = _PREP_CASE.get(prep)
        if not article and not adjectives and grammatical_case is None:
            return None
        if grammatical_case is not None:
            cells = frozenset(z for z in cells if z[1] in grammatical_case)
        if adjectives:
            cells = cells & _adj_allowed(kind, adjectives[0])
        if not cells:
            return None                      # own reading is contradictory
        return cells, kind

    @lru_cache(maxsize=8192)
    def _adj_ending(self, word: str) -> Optional[str]:
        """Ending of an inflected adjective ("großen" -> "en"), else None."""
        if len(word) < 4 or not word[:1].islower():
            return None
        from mora.engine.sentence_context import ADJECTIVES, PREPOSITIONS
        if (word in _ARTICLE_WORD or word in ARTICLES or word in PREPOSITIONS
                or word in PERSON or word in ADVERBS or word in PARTICLES
                or word in self.forms or word in self.lemmas or word in MODALS
                or word in _AUXILIARY_FORMS or word in FINITE_EXTRA):
            return None
        for ending in ("em", "en", "er", "es", "e"):
            if word.endswith(ending):
                stem = word[:-len(ending)]
                if word in ADJECTIVES or (len(stem) >= 3 and self.lex.logp_form(stem) is not None):
                    return ending
                return None
        return None

    def _known(self, form: str) -> bool:
        return self.lex.logp_form(form) is not None

    @lru_cache(maxsize=8192)
    def _strong(self, basis: str) -> bool:
        """A noun with a strong plural (-e, umlaut+e, umlaut+er)?

        A plural in plain -e only counts with genitive evidence (-s/-es): otherwise
        "Reise" would be the plural of "Reis".
        """
        if (len(basis) < 3 or not basis[:1].isupper()
                or basis.lower().endswith(("e", "el", "er", "en"))):
            return False
        if self.lex.noun_logp(basis.lower()) is None:
            return False
        u = _umlaut(basis)
        if u and (self._known(u + "e") or self._known(u + "er")):
            return True
        genitive = self._known(basis + "s") or self._known(basis + "es")
        return genitive and self._known(basis + "e")

    def _plural_basis(self, form: str) -> Optional[str]:
        """Base form if `form` is a plural in -e / umlaut+e / umlaut+er."""
        for ending in ("er", "e"):
            if not form.endswith(ending):
                continue
            stem = form[:-len(ending)]
            if ending == "e" and self._strong(stem):
                return stem
            basis = _deumlaut(stem)
            if basis and self._strong(basis) and _umlaut(basis) == stem:
                return basis
        return None

    @lru_cache(maxsize=8192)
    def _noun_cells(self, form: str):
        """({"sN", "pD", ...}, gender or "") for a noun, else None."""
        if len(form) < 3 or not self._known(form):
            return None
        low = form.lower()
        gender_value = self._gender_of(form)
        if low.endswith(self.FEMININE_SUFFIXES):
            return frozenset(("sN", "sA", "sD", "sG")), "f"
        if low.endswith(("ungen", "heiten", "keiten", "schaften", "tionen", "sionen", "täten")):
            return frozenset(("pN", "pA", "pD", "pG")), ""
        if low.endswith("nisse"):
            return frozenset(("pN", "pA", "pG")), ""
        if low.endswith("nissen"):
            return frozenset(("pD",)), ""
        if self._strong(form):
            word_forms = {"sN", "sA", "sD"} | ({"sG"} if gender_value == "f" else set())
            return frozenset(word_forms), gender_value
        if self._plural_basis(form):
            word_forms = {"pN", "pA", "pG"} | ({"sD"} if form in _DATIV_E else set())
            return frozenset(word_forms), ""
        if form.endswith("n") and self._plural_basis(form[:-1]):
            return frozenset(("pD",)), ""
        for ending in ("es", "s"):
            basis = form[:-len(ending)]
            if form.endswith(ending) and basis[-1:] not in "aeiouäöüy" and self._strong(basis):
                return frozenset(("sG",)), self._gender_of(basis)
        return None

    @lru_cache(maxsize=8192)
    def _noun_siblings(self, form: str) -> tuple:
        """The known forms of the same noun ("Fortschritte" -> Fortschritt,
        Fortschritten, Fortschritts).
        """
        basis = form if self._strong(form) else self._plural_basis(form)
        if basis is None and form.endswith("n"):
            basis = self._plural_basis(form[:-1])
        if basis is None:
            for ending in ("es", "s"):
                if form.endswith(ending) and self._strong(form[:-len(ending)]):
                    basis = form[:-len(ending)]
                    break
        if basis is None:
            return ()
        candidates = [basis, basis + "e", basis + "en", basis + "s", basis + "es"]
        u = _umlaut(basis)
        if u:
            candidates += [u + "e", u + "en", u + "er", u + "ern"]
        return tuple(k for k in candidates
                     if k != form and self._known(k) and self._noun_cells(k) is not None)

    def alternatives(self, before, form):
        if form[:1].isupper():
            # Unfitting form of a noun: let the fitting form of the same word compete. The
            # search only returns the most frequent words of a prefix - after "mit großen
            # Fortschr", "Fortschritten" was missing.
            if self.nominal_fit(before, form) < 1.0:
                return tuple(g for g in self._noun_siblings(form)
                             if self.nominal_fit(before, g) >= 1.0)
            return ()
        kind, people = self.expectation(before)
        low = form.lower()
        entry = self.forms.get(low)
        if not entry:
            return ()
        if kind == "infinitive":
            return tuple(entry[1])
        if kind == "finite":
            # `.get`: since the preterite there are base forms that ONLY occur there
            # ("giessen" -> "goss"). No table has their present paradigm, so there is no
            # replacement form for this person either.
            return tuple({self.lemmas[l][p] for l in entry[1]
                          if l in self.lemmas for p in people})
        return ()

    def completions(self, before, prefix):
        kind, people = self.expectation(before)
        return self._completions(kind, people, prefix, self.sentence_analysis(before).subordinate)

    @lru_cache(maxsize=4096)
    def _completions(self, kind, people, prefix, subordinate=False):
        if kind == "finite":
            out = []
            for form in self._candidates(self._prefix, prefix):
                if not form.startswith(prefix):
                    continue
                persons, lemmas = self.forms[form]
                if people.intersection(persons) and (subordinate or not lemmas <= SEPARABLE):
                    out.append(form)
            out.sort(key=lambda f: -max(self.lex.logp_key(l) for l in self.forms[f][1]))
            return tuple(out)
        if kind == "infinitive":
            return tuple(form for form in self._candidates(self._lemma_prefix, prefix)
                         if form.startswith(prefix))
        return ()

    # Penalty of a built form against its base form.
    #
    # Measured, this is a real trade-off. A larger penalty improves benchmark h
    # (single sentences with common verbs): 1.1 -> 62.4 %, 2.0 -> 63.0 %, 3.0 ->
    # 63.2 %. But it worsens the conjugation of verbs OUTSIDE the hand table much
    # more: 1.1 -> 89.3 %, 2.0 -> 75.0 %, 3.0 -> 69.0 %. The hand table covers
    # exactly the verbs the benchmark contains; the gain lies in the long tail it
    # does not measure. So it stays at 1.1.
    GENERATED_PENALTY = 1.1

    @lru_cache(maxsize=16384)
    def generated_logp(self, form):
        entry = self.forms.get(form)
        if entry and not self.lex.is_known(form):
            return max(self.lex.logp_key(lemma) for lemma in entry[1]) - self.GENERATED_PENALTY
        return -60.0

    def protects(self, before, typed):
        return typed.lower() in self.forms and self.factor(before, typed.lower()) >= 1.0

    def has_finite(self, words):
        if any(w.lower() in self.forms and w.lower() not in self.lemmas for w in words):
            return True
        if any(w.lower() in FINITE_EXTRA for w in words):
            return True         # "Es wäre toll, wenn ...": the Konjunktiv is not in the table
        return any(a.lower() in PERSON and b.lower() in self.forms
                   and set(PERSON[a.lower()]).intersection(self.forms[b.lower()][0])
                   for a, b in zip(words, words[1:])) or any(
                       self.lex.noun_logp(a) is not None and b in self.forms
                       for a, b in zip(words, words[1:])) or any(
                       # Colloquial without final -e: "ich schreib dir", "ich hab", "ich mach".
                       # Otherwise the clause lacked a finite verb, and the comma before "wenn"/"weil"
                       # was missing.
                       a.lower() == "ich" and 0 in (self.forms.get(b.lower() + "e") or ((),))[0]
                       for a, b in zip(words, words[1:]))

    def _finite(self, word: str) -> bool:
        """A finite verb (not a mere base form)."""
        w = word.lower()
        if w in FINITE_EXTRA or w in MODALS:
            return True
        if w in self.forms and w not in self.lemmas:
            return True
        if w in self.preterite_forms:
            return True
        return self._finite_by_form(w)

    @lru_cache(maxsize=4096)
    def _finite_by_form(self, w: str) -> bool:
        """No entry in the table: infer from the ending. "regnet" -> "regnen" is in the
        lexicon, so it is a finite verb. A word that is also listed as a noun
        ("Arbeit", "Gericht") stays out - there the inference would be too unsafe.
        """
        if len(w) < 5 or not w.isalpha():
            return False
        if self.lex.noun_logp(w.capitalize()) is not None:
            return False
        candidates = []
        if w.endswith("est") or w.endswith("st"):
            candidates.append(w[:-3] + "en" if w.endswith("est") else w[:-2] + "en")
        if w.endswith("et"):
            candidates.append(w[:-2] + "en")
        if w.endswith("t"):
            candidates.append(w[:-1] + "en")
        if w.endswith("e"):
            candidates.append(w + "n")
        # Weak preterite: stem + te/test/te/ten/tet/ten. Without these endings the main
        # clause after a fronted subordinate clause has no finite verb - and the comma
        # is missing ("nachdem wir gegessen hatten, sagten wir nichts"). The linking e
        # is dropped: "arbeitete" -> "arbeiten", "regnete" -> "regnen". A word that is
        # also a noun ("Seite", "Karte", "Ernte") is excluded above.
        for ending in ("te", "ten", "tet", "test"):
            if w.endswith(ending):
                stem = w[:-len(ending)]
                candidates.append(stem + "en")
                if stem.endswith("e"):
                    candidates.append(stem[:-1] + "en")
        for cand in candidates:
            if len(cand) > 3 and self.lex.logp_form(cand) is not None:
                return True
        return False

    def _own_subject(self, lead: str, verb: str) -> bool:
        """Do subject and finite verb agree?

        Not "any verb form after it": "Ich finde es schade" has no subordinate
        clause, and "schade" is no finite verb either - the ending inference only
        wrongly takes it for one ("schaden" is in the lexicon). Only agreement in
        person makes the subordinate clause recognisable: "Ich glaube, du musst ..."
        has "du" and "musst" in the same person.
        """
        persons = set(PERSON.get(lead) or OPINION_SUBJECTS.get(lead, ()))
        if not persons:
            return False
        entry = self.forms.get(verb)
        return bool(entry and persons & set(entry[0]))

    def _verb_final(self, right) -> bool:
        """Do the words on the right start a verb-final subordinate clause?

        Pattern: question word, own subject, and the finite verb at the very end of
        the clause ("wann du willst", "wo das Buch ist").
        """
        part = []
        for w in right[1:]:
            if w.lower() in {"und", "oder", "aber", "denn"}:
                break
            part.append(w.lower())
        if len(part) < 2 or not self._possible_subject(part[0]):
            return False
        return self._clearly_finite(part[-1]) and not any(
            self._clearly_finite(w) for w in part[:-1])

    def _fits_pronoun(self, pronoun: str, verb: str) -> bool:
        """Finite verb for exactly this pronoun - even if it looks like the infinitive
        ("wir machen") or lacks the final -e ("ich schick").

        For two main clauses without a conjunction: "das klingt gut wir machen das
        so", "die Präsentation ist fertig ich schick sie dir".
        """
        if self._own_subject(pronoun, verb):
            return True
        return pronoun == "ich" and 0 in (self.forms.get(verb + "e") or ((),))[0]

    def _inserted_subclause_ends(self, text: str, matches, i: int) -> bool:
        """Does an inserted subordinate clause end before matches[i]?

        "Zudem könnte man, wenn er Aufzählungen erkennt diese trennen." - the opening
        comma came, the closing one never did. The rule for a subordinate clause at
        the start of the sentence (`_boundary_after_prefield`) requires a finite verb
        after it; after an INSERTED subordinate clause, however, the rest of the main
        clause continues ("diese trennen").

        Pattern: ", <subordinator> <pronoun> … <finite verb>" followed by a finished
        word that does not continue the subordinate clause. The finite verb must
        agree with the pronoun and be lowercase; only pronouns as subject, where the
        agreement is certain.
        """
        if i < 3:
            return False
        lead = matches[i].group().lower()
        if lead in COORDINATORS or lead in {"und", "oder", "sowie", "zu", "als", "wie"}:
            return False
        # The verb complex continues: "dass wir das machen müssen", "dass er recht
        # hat" - another verb follows, not the rest of the sentence. Only the safe
        # lists: the ending rule (`_finite_by_form`) also takes "diese" for a verb
        # form.
        if (lead in MODALS or lead in _AUXILIARY_FORMS or lead in FINITE_EXTRA
                or lead in self.forms or lead in self.preterite_forms):
            return False
        verb = matches[i - 1].group()
        if (not verb[:1].islower() or verb in ADVERB_NOT_VERB
                or not self._possibly_finite(verb.lower())):
            return False
        for k in range(i - 2, 0, -1):
            between = text[matches[k].end():matches[k + 1].start()]
            if any(z in between for z in ",;.!?:"):
                return False
            if matches[k].group().lower() in SUBORDINATORS:
                if not text[:matches[k].start()].rstrip().endswith(","):
                    return False
                subject = matches[k + 1].group()
                if k + 1 >= i - 1 or subject.lower() not in PERSON:
                    return False
                return self._own_subject(subject if subject in PERSON else subject.lower(),
                                             verb.lower())
        return False

    def _clearly_finite(self, word: str) -> bool:
        """A finite verb that cannot also be a base form."""
        return self._finite(word) and word not in self.lemmas

    def _boundary_after_prefield(self, links: str, right: str) -> bool:
        """Does the fronted subordinate clause end here and the main clause start?

        The subordinate clause is verb-final; after the fronted part the main clause
        starts with its finite verb. Two finite verbs next to each other are
        therefore the boundary: "Wenn du willst | können wir gehen."

        Not both may be ambiguous. In "wenn wir das machen können sind wir fertig",
        "machen" and "können" are both also base forms - there the boundary only
        comes after "können". So at least one of the two forms must be clearly
        finite.

        A participle ("weil ich das gemacht habe") is no finite verb; no comma arises
        there this way.
        """
        if not self._possibly_finite(links):
            return False
        if not self._possibly_finite(right):
            # The main clause may be an imperative: "bevor du gehst, ruf mich an." Then the
            # LEFT side carries all the certainty - the imperative itself carries none,
            # because its stem is also a noun ("Ruf", "Halt").
            return right.lower() in self._imperative_forms and self._clearly_finite(links)
        return self._clearly_finite(links) or self._clearly_finite(right)

    def _possibly_finite(self, word: str) -> bool:
        """Can be a finite verb - even if it looks like the base form.

        "wir gehen" and "zu gehen" are the same string. For the clause boundary the
        possibility is enough, as long as the other side is unambiguous.
        """
        return word.lower() in self.forms or self._finite(word)

    def _opens_clause(self, following: list[str]) -> bool:
        """Does a new clause start here: subject and finite verb?"""
        if not following:
            return False
        head = following[0]
        rest = following[1:]
        if head in PERSON or head in ARTICLES or self.lex.noun_logp(head.capitalize()) is not None:
            return any(self._finite(w) for w in following[:4]) or self.has_finite(following[:4])
        # Inversion: the finite verb comes first ("..., dennoch würde ich")
        return self._finite(head) and bool(rest) and rest[0] in PERSON

    @staticmethod
    def _person_of(word: str, sentence_start: bool = False):
        """Person of the subject. At sentence start a capitalised "Sie" is ambiguous: it
        is the polite form but equally the capitalised "sie". Without this
        distinction "Sie geht heute" became "Sie gehen heute" - making correct text
        worse.
        """
        if word == "Sie" and sentence_start:
            return {2, 5}
        return PERSON.get(word, PERSON.get(word.lower()))

    @staticmethod
    def _at_sentence_start(text: str, start: int) -> bool:
        """Is the word at position `start` the first word of its sentence?"""
        return not WORDS.findall(re.split(r"[.!?\n]", text[:start])[-1])

    # Distance in nat by which the base form may be rarer than the form itself.
    # 4.0 lets every measured real verb form through and drops every measured
    # misreading.
    READING_GAP = 4.0

    @lru_cache(maxsize=4096)
    def _verb_reading_too_rare(self, form: str, lemma: str) -> bool:
        f = self.lex.logp_form(form)
        l = self.lex.logp_form(lemma)
        if f is None or l is None:
            return False
        return f - l > self.READING_GAP

    def _verb_edit(self, text, fixed):
        """Repair unique attested agreement errors, preserving tense/mood."""
        all_ = list(WORDS.finditer(text))
        for position, m in enumerate(all_):
            word = m.group()
            if m.start() < fixed or m.end() == len(text) or not word.islower():
                continue
            paradigms = self._agreement_forms.get(word) or self._ending_forms.get(word)
            if not paradigms:
                continue
            # If a FINISHED auxiliary or modal verb follows, THAT is the finite verb of the
            # clause; the word before belongs to the verb complex ("du recht hast", "du
            # gearbeitet hast") and is not inflected. Without this question "du recht hast"
            # became "du rechst hast": "recht" is the third person of "rechen" (to rake),
            # and the rule only looked left. It must be finished, because a word being
            # typed can still become anything - `forbids_capital` asks the same question
            # through `governs_infinitive`.
            after = all_[position + 1] if position + 1 < len(all_) else None
            if (after is not None and after.end() < len(text)
                    and text[m.end():after.start()] == " "
                    and self.governs_infinitive(after.group())):
                continue
            # A verb reading that exists almost only in the form table is none. "recht" is
            # the third person of "rechen" (to rake) - but "rechen" is 640 times rarer in
            # the corpus than "recht", and the adverb is meant. That is how "du recht hast"
            # became "du rechst hast". Measured: for real verb forms the base form lies at
            # most 3.5 nat below the form, usually above it; the outliers are "hause",
            # "lost", "längst", "recht", "verdammt", "upgrade".
            paradigms = [(lemma, forms) for lemma, forms in paradigms
                         if not self._verb_reading_too_rare(word, lemma)]
            if not paradigms:
                continue
            if word not in self._agreement_forms and self.lex.is_known(word) and word not in {"machts"}:
                continue
            before = text[:m.start()]
            tokens = WORDS.findall(re.split(r"[,;.!?\n]", before)[-1])
            if not tokens:
                continue
            # Cross known adverbs only. Distant agreement across objects is
            # still scored by the parser, which cannot disambiguate them.
            while tokens and tokens[-1].lower() in ADVERBS:
                tokens.pop()
            if not tokens:
                continue
            subject = tokens[-1]
            # Coordinated subject: "du und ich gehen", "meine Frau und ich haben". The
            # pronoun is only the last part; the verb agrees with the whole series
            # (plural). The rule only saw the pronoun and produced "du und ich gehe". If a
            # finite verb precedes "und", there are two clauses ("ich komme und ich gehe")
            # - there the rule stays.
            if (_COORDINATED_SUBJECT and len(tokens) >= 3 and tokens[-2].lower() in {"und", "oder", "sowie"}
                    and not self._finite(tokens[-3])):
                continue
            # Likewise the two-part series "weder du noch ich wissen", "sowohl du als auch
            # ich haben" - "noch" and "auch" are otherwise adverbs in the list and went
            # unnoticed.
            if _COORDINATED_SUBJECT and any(w.lower() in {"weder", "sowohl"} for w in tokens[:-1]):
                continue
            subject_at = before.rfind(subject)
            people = self._person_of(
                subject, subject_at >= 0 and self._at_sentence_start(text, subject_at))
            if not people or (len(tokens) > 1 and tokens[-2].lower() not in
                              SUBORDINATORS | ADVERBS | QUESTION | {"und", "aber", "denn", "oder"}):
                # Verb-final subordinate clause: cross an object only when
                # a subject directly follows the subordinator and no finite
                # verb/auxiliary has already opened a verb complex.
                people = None
                clause = WORDS.findall(re.split(r"[,;.!?\n]", before)[-1])
                if len(clause) >= 2 and clause[0].lower() in SUBORDINATORS:
                    people = self._person_of(clause[1])
                    tail = clause[2:]
                    if any(w.lower() in PERSON or w.lower() in MODALS or
                           (w.islower() and w.lower() in self.forms and
                            any(l in {"sein", "haben", "werden"} for l in self.forms[w.lower()][1]))
                           for w in tail):
                        people = None
                    elif any(self._finite(w) or (w.islower() and people and w.lower() in self.forms
                                                 and people & set(self.forms[w.lower()][0]))
                             for w in tail):
                        # (Second part: the plural form looks like the base form. "Bevor wir
                        # gehen muss ich" - "gehen" IS the finite verb of "wir", the clause is
                        # over, and "muss" belongs to "ich". It became "müssen ich".)
                        # A clause has ONE finite verb. If it is already there, the subordinate clause
                        # is over and the word belongs to the main clause - whose subject only follows
                        # it ("obwohl es regnete, gingen WIR raus"). Before the preterite was known
                        # this went unnoticed: "regnete" was no finite verb, and "gingen" became "ging"
                        # - agreeing with the subject of the subordinate clause.
                        people = None
                if not people:
                    continue
            if before[-1:] != " " or any(c in text for c in "@/\\_`"):
                continue
            if any(word == forms[p] for _, forms in paradigms for p in people):
                continue
            # Konjunktiv I of indirect speech: er komme, sie habe, er gehe. The form is
            # that of the first person - correct, not an error. ("Er sagte, er komme später
            # nach.")
            if people <= {2, 5} and any(word == forms[0] for _, forms in paradigms):
                continue
            # A separable verb is not a single finite word in a main clause.
            # An indirect question is verb-final too: "..., was ich kochen soll" became
            # "was ich koche soll" before the modal was typed. A question word directly
            # followed by its subject is no direct question ("was koche ich").
            subordinate = bool(tokens and (tokens[0].lower() in SUBORDINATORS or (
                len(tokens) > 1 and tokens[0].lower() in QUESTION and tokens[1].lower() in PERSON)))
            if subordinate and word in self.lemmas and text[m.end():m.end()+1] not in {".", ",", ";", "!", "?"}:
                # 'weil du heute kommen kannst': an infinitive may still
                # acquire its modal. Only terminal punctuation resolves it.
                continue
            candidates = {forms[p] for lemma, forms in paradigms
                          if lemma not in SEPARABLE or subordinate for p in people}
            if len(candidates) == 1:
                target = candidates.pop()
                if target != word:
                    return m.start(), m.end(), target
        # Verb-first questions and inversion after a known adverb:
        # 'gehst wir', 'heute geht wir'. Wait for the whole subject.
        matches = list(WORDS.finditer(text))
        for i, m in enumerate(matches[:-1]):
            right = matches[i + 1]
            if (m.start() < fixed or right.end() == len(text)
                    or text[m.end():right.start()] != " "):
                continue
            prefix = WORDS.findall(re.split(r"[,;.!?\n]", text[:m.start()])[-1])
            if prefix and not all(w.lower() in ADVERBS | QUESTION for w in prefix):
                continue
            people = self._person_of(
                right.group(), self._at_sentence_start(text, right.start()))
            paradigms = self._agreement_forms.get(m.group().lower())
            if not people or not paradigms or any(c in text for c in "@/\\_`"):
                continue
            the_word = m.group().lower()
            if any(the_word == forms[p] for _, forms in paradigms for p in people):
                continue
            # Only an unambiguously wrong form. The first person singular ("nutze er") and
            # the base form ("wissen es") can both be the rest of a larger sentence whose
            # start the engine no longer sees - there "Sie wissen es" is correct and the
            # inversion only a guess. Measured (benchmark c): with this block the rate of
            # wrongly changed real pairs drops from 0.9 % back to the level before the
            # rule.
            if the_word in self.lemmas or any(the_word == forms[0] for _, forms in paradigms):
                continue
            candidates = {forms[p] for lemma, forms in paradigms if lemma not in SEPARABLE for p in people}
            if len(candidates) == 1:
                target = candidates.pop()
                if m.group()[0].isupper():
                    target = target[0].upper() + target[1:]
                return m.start(), m.end(), target
        return None

    def revision_limit(self, text, position):
        """Keep positions open that only the rest of the sentence decides.

        Sparingly: "das" is one of the most frequent German words. If every one
        stayed open, nothing would ever be fixed - and the current text would not
        learn new words any more (core._harvest).
        """
        matches = list(WORDS.finditer(text))
        for i, m in enumerate(matches):
            if i < len(matches) - 8:
                continue
            the_word = m.group().lower()
            if i < len(matches) - 4 and not (
                    the_word == "das" and i and matches[i - 1].group().lower() in OPINION_VERBS):
                # Only "das" after a verb of thinking stays open longer: its subordinate clause
                # is often longer than four words ("ich hoffe das es dir gut geht") - only its
                # finite verb decides "dass".
                continue
            if the_word in COORDINATORS or the_word in CONNECTORS or the_word in QUESTION:
                # Whether a comma comes before "aber", "also" or a question word is decided by
                # the clause AFTER it: "ich bin müde aber ich arbeite weiter", "kommen, wann du
                # willst". Its finite verb comes last - until then the position before it must
                # not be fixed.
                position = min(position, matches[max(0, i - 1)].start())
                continue
            if the_word not in _OPEN_WORDS:
                continue
            if the_word == "das" and not (i and matches[i - 1].group().lower() in OPINION_VERBS):
                continue    # ordinary article, no confusion in sight
            # The word BEFORE also stays open: if "das" becomes "dass", the comma belongs
            # before the preceding verb ("ich hoffe, dass ..."). Two back because of
            # multi-word conjunctions ("so dass"), before which the comma belongs in front
            # of the group.
            position = min(position, matches[max(0, i - 2)].start())
        return list_revision_limit("de", text, position)

    def _homophone_edit(self, text: str, fixed: int):
        """The two most frequent German confusions, both recognisable by an unambiguous
        context - not by the word form itself.

        das/dass ("dass" introduces a subordinate clause; "das" is an article,
        demonstrative or relative pronoun):

        * After a verb of thinking or knowing ("hoffe", "glaube", "sehe") with an own
          subject after it, the subordinate clause follows: "ich hoffe das es
          klappt" -> "... dass es klappt".
        * Conversely, "dass" without an own subject introduces no subordinate clause:
          "er hat dass gemacht" -> "er hat das gemacht".

        seit/seid ("seit" is a preposition and temporal conjunction, "seid" the
        finite form of "sein" for "ihr"):

        * "seid" without "ihr" in the clause is the time expression. The start of
          the sentence is exempt - there it is the imperative ("Seid bitte leise").
        * "seit ihr" at sentence start is the question "Seid ihr ...?".
        """
        for m in WORDS.finditer(text):
            the_word = m.group().lower()
            if m.start() < fixed or m.end() == len(text) or the_word not in _OPEN_WORDS:
                continue
            if any(c in text for c in "@/\\_`"):
                return None
            prev = WORDS.findall(re.split(r"[,;.!?\n]", text[:m.start()])[-1])
            # Only finished words count. Otherwise the first typed character decided:
            # "dass e" became "das e" before "er" was even there.
            after = [w.group() for w in WORDS.finditer(text[m.end():])
                      if m.end() + w.end() < len(text)]
            sentence_start = self._at_sentence_start(text, m.start())
            if the_word == "das" and prev and prev[-1].lower() in OPINION_VERBS:
                # Own subject after it: a pronoun - or an article, because two articles in a
                # row do not exist ("ich glaube das der zug verspätung hat").
                subject = after and (after[0].lower() in PERSON or (
                    _VERB_AT_END and after[0].lower() in ARTICLES))
                if subject and self._clause_finite(after):
                    target = _as_typed(m.group(), "dass")
                    # The comma belongs to the same edit. There is only one per keystroke, and
                    # after the word change no further trigger comes - the sentence is over then.
                    if text[:m.start()].rstrip()[-1:] not in ",;:":
                        links = self._word_end_before(text, m.start())
                        if links is not None and self.comma_allowed(
                                text[:links] + ", " + text[m.start():], links):
                            return links, m.end(), ", " + target
                    return m.start(), m.end(), target
            elif the_word == "dass":
                # A "dass" clause is verb-final. If the finite verb follows directly, it is
                # none - "dass ist das Problem" does not exist, "das ist das Problem" is
                # meant. The form must be unambiguous: "dass machen wir" would be a correct
                # subordinate clause with "machen" as base form.
                if after and self._clearly_finite(after[0].lower()):
                    return m.start(), m.end(), _as_typed(m.group(), "das")
                # Without an own subject there is no subordinate clause.
                # A subordinate clause has its own subject and its own finite verb - both
                # possibly only at the end ("dass hier etwas nicht stimmt"). Only where
                # neither appears in the whole rest was "dass" a misspelled "das": "er hat
                # dass gemacht".
                # Decide only at the punctuation: the finite verb of the subordinate clause
                # often comes last ("dass hier etwas nicht stimmt"), and before that the rest
                # looks empty.
                if (after and re.search(r"[,;.!?]", text[m.end():])
                        and not any(self._possible_subject(w)
                                    or self._possibly_finite(w) for w in after)):
                    target = _as_typed(m.group(), "das")
                    # A comma that only exists because of the supposed subordinate clause goes
                    # with it: "er hat, dass gemacht" -> "er hat das gemacht".
                    links = self._word_end_before(text, m.start())
                    if links is not None and text[links:m.start()] == ", ":
                        return links, m.end(), " " + target
                    return m.start(), m.end(), target
            elif the_word == "seid":
                if "ihr" in {w.lower() for w in prev + after[:2]}:
                    continue
                # At sentence start "Seid" is the imperative ("Seid leise"). Not before a
                # question word or a time expression, though: "Seid wann bist du hier?" means
                # "Seit wann".
                if sentence_start and not (after and after[0].lower() in
                                       QUESTION | _TIME_WORDS):
                    continue
                return m.start(), m.end(), _as_typed(m.group(), "seit")
            elif the_word == "seit" and sentence_start:
                if after and after[0].lower() == "ihr" and len(after) > 1:
                    return m.start(), m.end(), _as_typed(m.group(), "seid")
        return None

    @staticmethod
    def _word_end_before(text: str, position: int):
        """End of the word left of `position`, or None."""
        previous = [m for m in WORDS.finditer(text[:position])]
        return previous[-1].end() if previous else None

    def _clause_finite(self, words) -> bool:
        """Does the following clause have its own finite verb?"""
        part = []
        for w in words:
            if w.lower() in {"und", "oder", "aber"}:
                break
            part.append(w)
        if self.has_finite(part) or any(self._finite(w) for w in part):
            return True
        # "ich denke das wir das schaffen": after "wir"/"sie" the finite verb looks like
        # the infinitive and does not count above. In a verb-final clause it comes at
        # the end.
        return (_VERB_AT_END and len(part) >= 2 and part[0].lower() in self._PLURAL_SUBJECT
                and part[-1].lower() in self.lemmas and part[-1][:1].islower())

    def _possible_subject(self, the_word: str) -> bool:
        low = the_word.lower()
        return (low in PERSON or low in ARTICLES or low in OPINION_SUBJECTS
                or low in {"man", "jemand", "niemand", "alle", "viele", "einige"}
                or the_word[:1].isupper() or self.lex.noun_logp(low) is not None)

    def word_edit(self, text: str, fixed: int):
        """Capitalisation only the next word decides: (start, end, text).

        Two cases:

        * An uninflected language name after a preposition. Uninflected it cannot be
          an attribute, so it is the noun: "auf englisch" -> "auf Englisch", "von
          deutsch nach englisch".
        * An inflected adjective after a contraction of preposition and article.
          There it stands for a noun, PROVIDED no noun follows: "beim englischen
          wird" -> "beim Englischen wird", while "im englischen Text" stays
          lowercase. So only the next word decides: a finite verb (or punctuation)
          means the noun phrase ends here.

        One edit per call, as in english.word_edit. Nothing changes while the word is
        still being typed.
        """
        from mora.engine.sentence_context import ADJECTIVES
        matches = list(WORDS.finditer(text))
        for left, right in zip(matches, matches[1:]):
            if (left.start() >= fixed and left.group().lower() == "sum"
                    and right.group().lower() == "beispiel" and right.end() < len(text)
                    and text[left.end():right.start()] == " "):
                return left.start(), right.end(), ("Zum" if left.group()[0].isupper() else "zum") + " Beispiel"
            # A capitalised finite auxiliary inside a sentence is not a nominalised
            # infinitive: 'Im Deutschen Wird' -> '... wird'.
            word = right.group()
            if (right.start() >= fixed and right.end() < len(text)
                    and word[0].isupper() and word[1:].islower()
                    and word.lower() in {"ist", "sind", "bist", "seid", "bin", "hat", "hast", "habt",
                                         "wird", "wirst", "werdet", "kann", "kannst", "könnt",
                                         "muss", "musst", "müsst", "darf", "darfst", "dürft",
                                         "soll", "sollst", "sollt", "will", "willst", "wollt"}
                    and text[left.end():right.start()] == " "):
                return right.start(), right.end(), word.lower()
        repair = self._verb_edit(text, fixed)
        if repair is not None:
            return repair
        repair = self._homophone_edit(text, fixed)
        if repair is not None:
            return repair
        matches = list(WORDS.finditer(text))
        for i, m in enumerate(matches):
            if i == 0 or m.start() < fixed or m.end() == len(text):
                continue
            the_word = m.group()
            if len(the_word) < 5 or not the_word[:1].islower() or not the_word.isalpha():
                continue
            links = matches[i - 1]
            if text[links.end():m.start()] != " ":
                continue
            prev, low = links.group().lower(), the_word.lower()
            upper_value = the_word[:1].upper() + the_word[1:]
            if low in LANGUAGES and prev in LANGUAGE_HEADS:
                return m.start(), m.end(), upper_value
            # Second element of an enumeration: "bei Deutsch oder englisch". The
            # preposition precedes the first element; the second only hangs on the
            # conjunction.
            if (low in LANGUAGES and prev in {"und", "oder", "sowie", "bzw"}
                    and i >= 2 and matches[i - 2].group().lower() in LANGUAGES
                    and matches[i - 2].group()[:1].isupper()):
                return m.start(), m.end(), upper_value
            if (prev in CONTRACTIONS_NOMINAL and low in ADJECTIVES
                    and low not in self.forms and self.lex.noun_logp(low) is None):
                if text[m.end():m.end() + 1] in ".,;:!?":
                    return m.start(), m.end(), upper_value
                if i + 1 < len(matches) and text[m.end():matches[i + 1].start()] == " ":
                    after = matches[i + 1].group().lower()
                    if after in MODALS or after in FINITE_EXTRA or self._finite(after):
                        return m.start(), m.end(), upper_value
        return None

    def comma_allowed(self, text: str, position: int) -> bool:
        if position in enumeration_positions("de", text):
            return True
        left = WORDS.findall(text[:position])
        right = WORDS.findall(text[position:])
        if not left or not right:
            return False
        lead = right[0].lower()
        if lead in {"wie", "als"} and left[-1].lower() in {"so", "ebenso", "genauso", "mehr", "weniger", "besser", "schlechter", "anders"}:
            return False
        if lead == "wie" and any(w.lower() in {"so", "ebenso", "genauso"} for w in left[-2:]):
            return False        # "genauso gut wie das andere"
        if lead == "dass":
            # "dass" introduces a subordinate clause with its own subject. Without one it
            # is a misspelled "das" ("er hat dass gemacht") and gets no comma. Wait for the
            # FINISHED word: a started "ge" is no evidence against a subject yet.
            after_word = [m for m in WORDS.finditer(text[position:])][1:2]
            if not after_word or position + after_word[0].end() >= len(text):
                # No finished word after it yet. After a verb of thinking ("ich glaube dass")
                # the subordinate clause is certain anyway; after an auxiliary ("er hat dass")
                # it may be the misspelled "das" - wait there.
                return not (left and left[-1].lower() in _AUXILIARY_FORMS)
            return self._possible_subject(after_word[0].group())
        if lead in SUBORDINATORS or lead == "sondern":
            return True
        if lead in QUESTION:
            if len(left) >= 2 and [w.lower() for w in left[-2:]] == ["je", "nachdem"]:
                return True
            # A verb of asking/knowing before it - or a complete verb-final subordinate
            # clause after it: "du kannst kommen, wann du willst". Without the second case
            # the engine put the comma one position too far right ("kommen wann, du
            # willst").
            return _question_verb(left) or self._verb_final(right)
        # 'als' and 'wie' in comparisons do not establish a clause on their own.
        # 'während'/'bis'/'damit' can be a preposition or an adverb.
        if lead == "als":
            # "als" is mostly the second part of a comparison ("größer als ich", "mehr als
            # er"). It only becomes a subordinate clause with its own finite verb - a bare
            # pronoun after it is not enough, otherwise "Er ist größer als ich" got a
            # comma.
            # One word after it is the rest of the comparison ("schneller als erwartet",
            # "besser als gedacht"), whatever verb form it looks like.
            return len(right) > 2 and self.has_finite(right[1:])
        if lead in {"während", "bis", "damit"}:
            return (len(right) > 1 and right[1].lower() in PERSON) or self.has_finite(right[1:])
        return True

    def comma_edit(self, text: str, fixed: int):
        for position in enumeration_positions("de", text):
            if position >= fixed and text[position:position+1] == " ":
                return position
        """Return an insertion position only once clause evidence exists."""
        matches = list(WORDS.finditer(text))
        if len(matches) < 3:
            return None
        for i, token in enumerate(matches[1:], 1):
            if token.end() == len(text):
                continue  # unfinished word
            lead = token.group().lower()
            left = matches[:i]
            position = left[-1].end()
            if position < fixed or text[position:token.start()] != " ":
                continue
            words = [m.group().lower() for m in left]
            following = [m.group().lower() for m in matches[i + 1:]]
            # Verb-final introductory clause followed by a finite main-clause verb: "Wenn
            # du willst, kann ...", "Obwohl ... hat, war ...".
            if (matches[0].group().lower() in SUBORDINATORS
                    and "," not in text[:position] and len(words) >= 3
                    and following and matches[i + 1].end() < len(text)
                    # A capital is a noun, not the clause's verb: "Falls du Fragen hast,
                    # schreib ..." got its comma after "Fragen".
                    and not left[-1].group()[:1].isupper()
                    and words[-1] not in ADVERB_NOT_VERB
                    and self._boundary_after_prefield(words[-1], lead)):
                return position
            prev = words[-1]
            if lead in COORDINATORS and prev not in {"und", "oder", "sowie"} and "," not in text[position - 1:position]:
                # "sondern" always connects. For "aber/denn/doch" what follows decides: a new
                # clause (comma) or the rest of the same one ("Das ist aber schön" - particle,
                # no comma). If there is no finite verb on the left at all, it is an
                # enumeration of sentence parts ("nicht so wirklich, aber mal schauen").
                if lead == "sondern":
                    return position
                if self._opens_clause(following) or not self.has_finite(words):
                    if not (prev in OBJECT_PRONOUNS and len(words) > 1 and self._finite(words[-2])):
                        return position
            # Conjunctive adverb with inversion: "..., dennoch würde ich", "..., trotzdem
            # arbeitet sie". Without the inversion it is a plain adverb ("Es regnet
            # trotzdem") and gets no comma.
            if (lead in CONNECTORS and len(following) > 1 and following[1] in (PERSON.keys() | ARTICLES)
                    and (following[0] in self.forms or following[0] in FINITE_EXTRA
                         or following[0] in MODALS or self._finite(following[0]))):
                return position
            if (_SUBCLAUSE_END and self._inserted_subclause_ends(text, matches, i)
                    and text[position - 1:position] != ","):
                return position
            if not self.has_finite(words):
                continue
            if prev in {"und", "oder", "sowie"}:
                continue

            # Two main clauses without a conjunction: "Es gefällt mir, es macht seinen
            # Job." Only if the current clause already has a verb (otherwise the pronoun is
            # in the same clause) and the word before introduces nothing ("besser als du
            # denkst" stays intact).
            clause = WORDS.findall(text[:position].rsplit(",", 1)[-1])
            if (lead in PERSON and following
                    and (self._finite(following[0])
                         or (_SUBCLAUSE_END and self._fits_pronoun(lead, following[0])))
                    and prev not in CLAUSE_OPENERS
                    # "wir haben es zusammengefügt": after a verb form the pronoun belongs to the
                    # same clause. self.forms also catches the forms that look like the base form
                    # ("haben", "gehen").
                    and prev not in self.forms and not self._finite(prev)
                    and prev not in ARTICLES
                    and self.has_finite(clause) and len(clause) > 1
                    and self.comma_allowed(text, position)):
                return position
            # A new sentence as a question, without punctuation before it (chat): "ich hab
            # das nicht verstanden kannst du das nochmal erklären". The finite verb comes
            # first and agrees with the pronoun after it; the current clause already has
            # its own. Only modal and auxiliary verbs: with full verbs the inversion is too
            # ambiguous.
            if (_SUBCLAUSE_END and (lead in MODALS or lead in _AUXILIARY_FORMS)
                    and following and following[0] in PERSON
                    and self._fits_pronoun(following[0], lead)
                    and prev not in CLAUSE_OPENERS and prev not in ARTICLES
                    and prev not in PERSON and prev not in {"und", "oder", "aber", "als", "wie"}
                    and prev not in self.forms and not self._finite(prev)
                    and self.has_finite(clause) and len(clause) > 2):
                return position
            # Subordinate clause without "dass": "Ich glaube, du musst das machen." The
            # rule above excludes it because the word before is a finite verb ("glaube") -
            # but that is exactly the evidence here. Required: a verb from the closed list,
            # an own subject and its own finite verb; "Ich glaube dir" and "Ich finde das
            # gut" have none.
            if (prev in OPINION_VERBS and following
                    and not (prev in {"sehe", "siehst", "sieht"} and following[0] in self.lemmas)
                    and self._own_subject(lead, following[0])
                    and text[position - 1:position] != ","
                    and self.comma_allowed(text, position)):
                return position
            if lead in SUBORDINATORS and self.comma_allowed(text, position):
                # Multiword conjunction: comma goes before the whole group.
                # "je nachdem", "auch wenn", "so dass": the comma belongs before the whole
                # group, not between its parts. Without "je", "je nachdem, ob" became the
                # three-part "je, nachdem, ob".
                if prev in {"so", "ohne", "statt", "anstatt", "auch", "selbst",
                            "nur", "erst", "immer", "je"}:
                    if len(left) < 2:
                        continue
                    position = left[-2].end()
                    if text[position:left[-1].start()] != " ":
                        continue  # comma before the whole group already exists
                # An already placed group must not stop the search, or the comma before the
                # following subordinate clause is lost ("je nachdem ob" instead of "je
                # nachdem, ob"). Skip a finished position, do not give up the whole line.
                if position >= fixed:
                    return position
                continue
            # "je nachdem, ob/wie/was ...": a subordinate clause always follows the group;
            # no verb is needed in the prefield here.
            if lead in QUESTION and prev == "nachdem" and self.comma_allowed(text, position):
                return position
            # comma_allowed checks both: the verb of asking before and the verb-final
            # subordinate clause after.
            if lead in QUESTION and self.comma_allowed(text, position):
                return position
            if lead in {"während", "als", "damit", "bis"} and following and following[0] in PERSON:
                if self.comma_allowed(text, position):
                    return position
            # A relative pronoun followed by an explicit subject, after a
            # noun: "Fehler, die wir ...". Articles in objects remain intact.
            if (lead in {"der", "die", "das", "den", "dem", "deren", "dessen"}
                    and following and following[0] in PERSON
                    and self.lex.noun_logp(words[-1]) is not None):
                return position
        # Commas that only the finished clause shows (german_commas.py).
        return german_commas.comma_edit(self, text, fixed)

    def comma_limit(self, text: str, position: int) -> int:
        return german_commas.comma_limit(self, text, position)

    def second_comma(self, text: str, position: int, fixed: int):
        """With a comma at `position`: is another one due right away (the closing comma
        of an inserted clause)? Its position in `text`, behind the first, or None."""
        after = self.comma_edit(text[:position] + "," + text[position:], fixed)
        if after is None or after <= position + 1:
            return None
        return after - 1
