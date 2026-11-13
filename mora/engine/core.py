"""The core of mora: pure logic, no Windows code, fully testable without
Windows (test_core.py).

`Engine` combines lexicon, language model, channel, decoder and personal
model into one interface for the input pipeline (hook.py) and the benchmarks
(eval/):

    engine.key(ch)      -> actions, BEFORE ch reaches the screen
    engine.backspace()  -> actions (undo of an edit, or nothing)
    engine.accept()     -> actions for Tab
    engine.reset()      -> the caret jumped, context is gone

An action is a tuple:
    ("edit", back, text)   delete `back` characters before the caret, type
                           `text`, then the triggering key
    ("suggest", s)         suggestion (decoder.Suggestion) or None

The order is part of the protocol: the caller swallows the physical key and
sends backspaces + text + key as one block. Afterwards `engine.text` is
exactly the text of the current sentence before the caret.
"""
from __future__ import annotations

import importlib
import logging
import math
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from mora.engine import mixed_language
from mora.engine import snapshot
from mora.engine.channel import Channel
from mora.engine.charmodel import CharModel
from mora.engine.decoder import SENTENCE_END, Decoder, Edit, Suggestion
from mora.engine.lexicon import APOSTROPHES, Lexicon, is_word_form
from mora.engine.lm import LanguageModel
from mora.engine.personal import PersonalModel
from mora.engine.recent import RecentWords
from mora.engine.language_guess import APOSTROPHE_REPAIRS, NEVER_WORD_END, LanguageGuess
from mora.engine.writing_patterns import FIXED_PHRASE, continuation, enumeration_positions
from mora.keep_case import follow_case, keep_case

log = logging.getLogger(__name__)

_WORD_CHAR_RE = re.compile(r"^[^\W\d_]$", re.UNICODE)


# The last complete word of a text (at least two letters).
# At the space after a sentence end the engine also asks the lattice for a due
# edit (Engine.key). A/B: MORA_SENTENCE_END_LATTICE=0.
_SENTENCE_END_LATTICE = os.environ.get("MORA_SENTENCE_END_LATTICE", "1") != "0"
# Enter as sentence end for the lattice: "ich warte auf den bus" + Enter used to
# stay lowercase, with a period it became "Bus.". A/B: MORA_ENTER_SENTENCE_END=0.
_ENTER_SENTENCE_END = os.environ.get("MORA_ENTER_SENTENCE_END", "1") != "0"
# "das" -> "dass" up to the comma barrier. A/B: MORA_DASS_PAST_BARRIER=0.
_DASS_BEHIND_BARRIER = os.environ.get("MORA_DASS_PAST_BARRIER", "1") != "0"
# Enumeration comma + word correction as ONE edit. A/B: MORA_ENUMERATION_COMBINED=0.
_ENUMERATION_TOGETHER = os.environ.get("MORA_ENUMERATION_COMBINED", "1") != "0"
# Do not split a known word, even with punctuation in the region
# (`_allow_edit`). A/B: =0 switches it off.
_SPLIT_BLOCK = os.environ.get("MORA_SPLIT_LOCK", "1") != "0"

# The first word of a sentence, just finished (space or punctuation).
_FIRST_WORD_DONE = re.compile(r"([^\W\d_]+)[ ,;:!?]$")

# Real articles and article words after which an English -ing word in a German
# sentence may be a noun ("das Debugging", "beim Recruiting"). "am" is missing
# on purpose: "wir sind am winning" is the progressive form.
_ARTICLE_BEFORE_LOANWORD = frozenset(
    "der die das den dem des ein eine einen einem einer eines kein keine keinen "
    "keinem keiner keines beim im zum zur vom ins ans aufs fürs mein meine "
    "meinen meinem dein deine deinen deinem sein seine seinen seinem ihr ihre "
    "ihren ihrem unser unsere unseren unserem euer eure euren eurem dieses "
    "diese dieser diesem diesen jedes jede jeder jedem jeden".split())
_LAST_WORD = re.compile(r"([^\W\d_](?:[^\W\d_]|['’][^\W\d_])+)$")
_LANGUAGE_WORD = re.compile(r"([^\W\d_](?:[^\W\d_]|['’][^\W\d_])*)$")
# A word right after a sentence end that is already completely typed.
_SENTENCE_START = re.compile(r"([.!?]) ([^\W\d_]+(?:['’][^\W\d_]+)*)(?=[\s.,;:!?])")
@dataclass(frozen=True)
class UnsureWord:
    """A word the system is not sure about (core.uncertain_words)."""
    text: str
    start: int          # Index in decoder.text
    end: int
    from_end: int       # the same position, counted from the end of the text
    reason: str          # "unbekannt" | "rechtschreibung"
    correction: Optional[str]


_FINAL_WORD = re.compile(r"[^\W\d_]+$")
# A date's period is no sentence end: "until 15.11. the numbers" (became "The"),
# German also an ordinal: "am 3. mai" (with a year, "15.11.2026." still ends one).
_DATE_END = re.compile(r"(?<![\d.])\d{1,2}\.\d{1,2}\.$")
_ORDINAL_END = re.compile(r"(?<![\d.])\d{1,2}\.$")
# First word of an edit, directly followed by a period ("mind.").
_ABBREVIATION_FRONT = re.compile(r"\s*([^\W\d_]+)\.")
# A whole word in the text, including apostrophes inside.
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
# A single letter with a period: initial or abbreviation ("H. Meier", "z. B.",
# "o. ä."). It stands on its own, not at the end of a longer word.
_INITIAL = re.compile(r"(?<![^\W\d_])([^\W\d_])\.")
# Abbreviation with a period and a capital: "So." (Sonntag), "Nr.", "Dr.",
# "Str.". Its capitalisation belongs to the user. With the sentence model in the
# lattice, the corpus only knows the more frequent lowercase word ("uns so"
# instead of "uns So.") and produced "uns so. Das passt" - two errors at once,
# because the period then counts as a sentence end.
_ABBREVIATION = re.compile(r"(?<![^\W\d_])[A-ZÄÖÜ][^\W\d_]{0,3}\.")


# Characters that form one connected identifier: addresses, file names,
# abbreviations with periods.
_ADDRESS_CHARS = r".@/\_-:"
# A word including an apostrophe ("don't", "i'm") - for the repairs below.
_WORD_WITH_APOSTROPHE = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")

# Endings of addresses and file names: there the period never ends a sentence,
# even if both parts look like words ("meine.de").
_ENDINGS = frozenset(
    "de com net org eu at ch io ai co uk fr it es info biz dev app "
    "txt md py js ts jsx tsx html htm css json csv tsv pdf png jpg jpeg gif svg "
    "zip rar tar gz doc docx xls xlsx ppt pptx exe msi log yml yaml xml ini cfg "
    "mp3 mp4 mov avi wav bat cmd ps1 sh".split())


def _deumlaut_forms(word: str) -> str:
    """Umlauts and eszett in their ASCII spelling, lowercase."""
    deep = word.lower()
    for high, flat in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        deep = deep.replace(high, flat)
    return deep


def _same_word_form(a: str, b: str) -> bool:
    """The same word, just spelled differently? ("muessen" / "müssen")

    Typing without umlauts writes the same word - a spelling variant like upper
    against lower case, not a word replacement. Both directions count, because
    which side carries the umlaut is not fixed.
    """
    return _deumlaut_forms(a) == _deumlaut_forms(b)


def _following_character(rest: str) -> str:
    """What follows a word: the next FINISHED word, punctuation, or "" for "nothing
    typed yet".

    The language needs the difference: punctuation closes the noun phrase, a
    following word decides the word class, and while nothing is there both are
    open.
    """
    without = rest.lstrip()
    if without[:1] and without[0] in ".,;:!?":
        return without[0]
    hits = _WORD.search(rest)
    if hits is None or hits.end() == len(rest):
        return ""
    return hits.group()


def _is_inside_address(text: str, start: int, end: int) -> bool:
    """Is this word part of an address, a file name or an abbreviation?

    The word search splits "www.beispiel.de" into three words, and the spell
    checker then suggests something for each of them - producing
    "WWW.Beispiel.de", or "test@Beispiel.de" from "test@beispiel.de". Such strings
    belong to the user.
    """
    # Split at ANY whitespace, not only at the space. With `rfind(" ")` alone the
    # identifier reached across the line break: "Hallo." and the first word of the
    # next line counted as ONE piece, the period sat in the middle, and the word of
    # the new line became untouchable - no "I", no correction, no capitalisation.
    links, right = start, end
    while links > 0 and not text[links - 1].isspace():
        links -= 1
    while right < len(text) and not text[right].isspace():
        right += 1
    whole = text[links:right]
    if any(c.isdigit() for c in whole):
        return True
    if whole and whole[-1] in _ADDRESS_CHARS and text.endswith(whole):
        # The identifier is not finished yet: "www." may become an address or be a
        # sentence end. Waiting one key costs nothing.
        return True
    for i, c in enumerate(whole):
        # A separator in the MIDDLE of the word (not at the end) glues the parts
        # together: "z.B", "www.beispiel", "test@beispiel". A period at the end is
        # ordinary punctuation.
        if c in _ADDRESS_CHARS and 0 < i < len(whole) - 1:
            return True
    return False


# Language -> (module, class). A new language is one line here plus a module
# implementing the same interface as german.py and english.py.
_LANGUAGES = {"de": ("mora.engine.german", "GermanContext"),
              "en": ("mora.engine.english", "EnglishContext")}


def _language_context(language: str, lexicon):
    """The language module for a language - or None.

    Without it the engine runs without language rules: typos, word boundaries and
    suggestions still work; commas, casing by word class and conjugation do not.
    """
    entry = _LANGUAGES.get(language)
    if entry is None:
        return None
    module, category = entry
    try:
        return getattr(importlib.import_module(module), category)(lexicon)
    except ImportError:
        log.info("no language module %s - %s runs without language rules", module, language)
        return None


def is_word_char(ch: str) -> bool:
    """A character that continues a word. The apostrophe is one: otherwise "don"
    would end in the middle of "don't" and the suggestion would start again.
    """
    if not ch or len(ch) != 1:
        return False
    return ch in APOSTROPHES or _WORD_CHAR_RE.match(ch) is not None


# How certain a suggestion must be to appear WITHOUT a typed prefix - as the
# "next word" card. ONE bound for both sources, the phrase list and the n-grams:
# the user only sees one card and cannot tell where it comes from.
#
# Measured on 5,784 (de) and 7,736 (en) word boundaries of held-out text;
# "correct" means the word really stood there:
#
#     bound    cards per 1,000 boundaries        of those correct
#      none      40 (de)     50 (en)              47 %    50 %
#      0.50      13          19                   75 %    70 %
#      0.60       7          10                   86 %    85 %
#      0.70       4           6                   84 %    87 %
#
# Below 0.6 accuracy drops steeply; above it, it does not improve any more, the
# card just disappears. 0.6 is where it is rare enough not to distract and
# right often enough to be trusted.
#
# With a typed prefix the computation is different: a suggestion is shown
# anyway, and a phrase at most replaces another one.
CARD_WITHOUT_PREFIX = 0.6
PHRASE_WITHOUT_PREFIX = CARD_WITHOUT_PREFIX   # old name, same threshold


DEFAULTS: dict[str, Any] = {
    "autocorrect": True,
    "autofill": True,
    "commas": True,
    "fix_case": True,
    "caution": 20.0,      # a destroyed word weighs as much as N missed errors
    # Attention cost of showing something, in keystrokes. Whatever stays below is
    # not shown (`decoder.show_cost`).
    #
    # Measured with harness h, 400 sentences each. CORRECTIONS are not affected -
    # benchmarks a, b and i are identical across the whole series; only the display
    # is cut:
    #
    # | offers | shown % de | correct % de | correct % en | test suite |
    # |--------|-----------|--------------|--------------|-----------|
    # |  0.50  |   66.2    |    67.9      |    50.7      | green     |
    # |  0.55  |   64.4    |    68.3      |    51.5      | green     |
    # |**0.60**| **61.9**  |  **68.9**    |  **53.1**    | **green** |
    # |  0.65  |   60.4    |    69.8      |    54.0      | 1 failure |
    # |  0.70  |   57.4    |    70.0      |    54.5      | 2 failures|
    # |  0.75  |   54.9    |    69.8      |    53.3      | 3 failures|
    #
    # Accuracy keeps rising up to 0.70. From 0.65 on, however, "die Fra" -> "Frage"
    # disappears (test_regressions): an obviously right suggestion that saves only
    # a single keystroke and therefore fails at the bound. 0.60 is the last value
    # where both work, and it captures most of the gain.
    #
    # Why higher than 0.5 at all: in real use only 4.8 % of displayed suggestions
    # are accepted, so one is worth 0.10 keystrokes - a wrong suggestion costs more
    # trust than the benchmark credits it in keystrokes.
    "offers": 0.60,
    # Minimum confidence: below this probability NO suggestion appears, however
    # much it would save (`decoder.min_p`).
    #
    # Measured in real use, buckets w_p* (only displayed suggestions):
    #
    # | p         | de shown | de correct | en shown | en correct |
    # |-----------|----------|-----------|----------|-----------|
    # | < 0.2     |    105   |   22 %    |    20    |   15 %    |
    # | 0.2 - 0.4 |    200   |   33 %    |    45    |   31 %    |
    # | 0.4 - 0.6 |    195   |   45 %    |    44    |   48 %    |
    # | 0.6 - 0.8 |    218   |   65 %    |    53    |   57 %    |
    # | >= 0.8    |    308   |   71 %    |    66    |   70 %    |
    #
    # Below 0.4 the bubble is wrong two to three times as often as right - with an
    # acceptance rate of 4 %, each of those costs attention and nothing else. From
    # 0.4 on: de 62 % instead of 51 % correct, en 60 % instead of 51 %, with 30 % and
    # 28 % fewer displays. "die Fra" -> "Frage" (p = 0.31 against "Frau" 0.29)
    # disappears with this - a coin toss.
    # A/B: MORA_OFFER_FLOOR=0 is the old behaviour.
    "offer_floor": 0.40,
    # How many letters must be typed before anything appears at all. NOT a second
    # knob for the same threshold - that assumption was measured and is wrong.
    # `offers` cuts by expected SAVING, this one by EVIDENCE, and they are not the
    # same: a suggestion after one letter can save a lot and still be a guess. At
    # the same display frequency:
    #
    # | min_prefix | offers | shown % | correct % de | correct % en |
    # |------------|--------|---------|--------------|--------------|
    # |     1      |  1.00  |  63.6   |     53.9     |     36.4     |
    # |   **3**    |  0.50  |  66.2   |   **67.9**   |   **50.7**   |
    #
    # Fourteen points difference at the same number of displays. Three stays.
    "min_prefix": 3,
    "tab_space": False,
    # "neutral" leaves contractions as typed. "informal" contracts them ("I am" ->
    # "I'm"), "formal" expands them ("we'll" -> "we will"). Only where the
    # resolution is unambiguous: "he's" can mean "he is" or "he has" and stays in
    # both directions.
    "style": "neutral",
    # Detect the language and switch when the text clearly is the other one.
    # Without that the rules of the wrong language run along: an English sentence
    # got no comma and no capital "I" because German was selected.
    "auto_language": True,
    # Backspace right after a correction undoes it (legacy behaviour). Off by
    # default: someone who only wants to delete one character too many should not
    # lose the correction. Backspace deletes one character; Ctrl+Z undoes
    # (`Engine.undo`).
    "backspace_undo": False,
}


class Shortcuts:
    """User shorthands (autocorrect.txt): 'short=target'. These are lexicon entries
    with a target text, not correction rules - the user defined them, their
    probability is 1.
    """

    def __init__(self, path: Optional[Path] = None, language: Optional[str] = None,
                 mapping: Optional[dict[str, str]] = None) -> None:
        self.map: dict[str, str] = {}
        if mapping:
            self.map.update({k.lower(): v for k, v in mapping.items() if k.lower() != v.lower()})
        if path and path.exists():
            section = None
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("[") and line.endswith("]"):
                    section = line[1:-1].strip().lower()
                    continue
                if "=" not in line or (language and section and section != language):
                    continue
                wrong, right = (s.strip() for s in line.split("=", 1))
                if wrong and wrong.lower() != right.lower():
                    self.map[wrong.lower()] = right

    def expand(self, word: str) -> Optional[str]:
        target = self.map.get(word.lower())
        if target is None:
            return None
        if word[:1].isupper():
            target = target[:1].upper() + target[1:]
        return target


def _dict_rows(path: Path):
    """All entries of the word list, including the rare ones below the load
    threshold: exactly those are the distribution of the words the lexicon does
    not know. Training data of the character model.
    """
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            cells = line.rstrip("\n").split("\t")
            if len(cells) == 2 and cells[0].isalpha():
                try:
                    rate = float(cells[1])
                except ValueError:
                    continue
                yield cells[0], rate


def _load_models(base_dir: Path, language: str) -> tuple[Lexicon, CharModel, LanguageModel]:
    """Lexicon, character model and language model - from the snapshot if it
    matches, otherwise built and stored.

    Measured for German:

        built from the files   5.2 s   (trie 3.4 · character model 1.6 · sentence model 0.7)
        read from the snapshot 0.8 s

    If anything about the snapshot looks wrong - wrong format, half a file,
    changed source code - it is quietly rebuilt. A slow start is an annoyance; a
    lexicon that does not match its data would be a bug nobody notices.

    The language model's tuning parameters (lm_<lang>.json, environment
    variables) are applied fresh in both cases - only the tables are stored, not
    the settings.
    """
    dict_path = base_dir / f"dict_{language}.tsv"
    bigram_path = base_dir / f"bigrams_{language}.tsv"
    params_path = base_dir / f"lm_{language}.json"
    sources = [dict_path, bigram_path,
               base_dir / f"vocabulary_{language}.tsv",
               base_dir / f"sentence_start_{language}.tsv",
               base_dir / f"compound_{language}.tsv",
               base_dir / f"ngrams_{language}.json"]
    sources += sorted(base_dir.glob(f"ngram[23]_{language}*.tsv"))
    here_value = Path(__file__).resolve().parent
    fp = snapshot.fingerprint(
        sources,
        code=(here_value / "lexicon.py", here_value / "charmodel.py", here_value / "lm.py"),
        extra=("modelle", language),
        base=base_dir,
    )
    name = f"models_{language}"
    state = snapshot.load(base_dir, name, fp)
    if state is not None:
        try:
            lexicon = Lexicon.from_state(state["lexicon"])
            charmodel = CharModel()
            charmodel.load_state(state["charmodel"])
            lm = LanguageModel(lexicon, charmodel, bigram_path=bigram_path,
                               params_path=params_path, tables=state["lm"])
            return lexicon, charmodel, lm
        except Exception:
            log.warning("snapshot for %s unusable, rebuilding", language,
                        exc_info=True)

    lexicon = Lexicon.from_tsv(dict_path, bigram_path=bigram_path)
    charmodel = CharModel()
    charmodel.train(_dict_rows(dict_path))
    lm = LanguageModel(lexicon, charmodel, bigram_path=bigram_path,
                       params_path=params_path)
    try:
        snapshot.save(base_dir, name, fp,
                      {"lexicon": lexicon.dump_state(),
                       "charmodel": charmodel.dump_state(),
                       "lm": lm.dump_tables()})
    except Exception:
        log.debug("snapshot for %s not stored", language, exc_info=True)
    return lexicon, charmodel, lm


class Engine:
    def __init__(self, base_dir: Path, language: str = "de",
                 get_setting: Optional[Callable[[str], Any]] = None,
                 personal_path: Optional[Path] = None, load_personal: bool = True, spelling=None) -> None:
        self.base_dir = Path(base_dir)
        self.language = language
        self.spelling = spelling
        self._get = get_setting or (lambda key: DEFAULTS.get(key))
        self.lexicon, self.charmodel, self.lm = _load_models(self.base_dir, language)
        ppath = personal_path if personal_path is not None else self.base_dir / f"personal_{language}.json"
        self.personal = PersonalModel(self.lexicon, ppath if load_personal else None)
        self.channel = Channel(self.personal.channel_counts or None)
        self.shortcuts = Shortcuts(self.base_dir / "autocorrect.txt", language=language)
        self.lm.personal_logp = self.personal.logp
        self.lm.personal_weight = self.personal.weight
        self.personal.on_trie_change = self.lm.invalidate
        # Words ignored for this session only (core.ignore_word). They are deliberately
        # NOT saved: "ignore" means "not now", "add to dictionary" means "always".
        self._ignored: set[str] = set()
        # The words of the current text (recent.py). They survive resetting the
        # lattice - that is exactly their value.
        self.recent = RecentWords()
        # Which language is really being typed here (language_guess.py). The engine
        # itself does not switch - it cannot, its models are bound to one language. It
        # only REPORTS.
        self.guess = LanguageGuess()
        self.decoder = Decoder(self.lexicon, self.lm, self.channel, theta=self._theta(),
                               commas=bool(self._get("commas")), show_cost=self._show_cost())
        self.decoder.recent = self.recent
        self.decoder.min_p = self._min_p()
        # The prefix memory of earlier sessions ("Rech" -> "Rechnung").
        self.recent.import_prefix(self.personal.prefixes)
        self.decoder.grammar = _language_context(language, self.lexicon)
        self.decoder.comma_line_continuation = language == "de"
        self._apply_style()
        self.decoder.edit_guard = self._allow_edit
        # Addresses, file names and identifiers belong to the user - also where the
        # decoder decides itself (brand names).
        self.decoder.inside_address = _is_inside_address
        # (o_a, old text from o_a, new text from o_a, old region, new region)
        self._last_edit: Optional[tuple[int, str, str, str, str]] = None
        # Edits the user deleted and then retyped as before: (old region, new region).
        # Valid for the session; see `_discarded`.
        self._rejected: dict[tuple[str, str], None] = {}
        self._since_invalidate = 0
        self.stats = self.personal.stats
        # Backspace + retyping = training pair for the channel
        self._deleted: list[str] = []
        self._retyped: list[str] = []
        # Observation of suggestions in real use (see _score_offer): (form, length of
        # the typed prefix, confidence p) of the FIRST suggestion for this word, and
        # whether it was accepted.
        self._word_offer: Optional[tuple[str, int, float]] = None
        self._word_offer_ai = False
        self._word_taken = False
        # The card without prefix claims the NEXT word. It is therefore not scored
        # here but at the next word end: (form, confidence p).
        self._card_offer: Optional[tuple[str, float]] = None
        self._card_taken = False
        # Local AI (mora/ai): set by main.py, None without the runtime. The screen
        # text since the last hard reset is `ai_screen()`: earlier sentences of the
        # same field stay context although the decoder starts afresh after each one.
        self.ai = None
        self.ai_cookie = None          # (target window, cursor epoch) - set by the hook per key
        self._ai_prev = ""
        self._ai_cut = 0
        self._ai_gen = 0
        # mora's own word edits by absolute position: (typed, replaced). The model may
        # overrule them - a wrong "lik" -> "like" becomes "link" - but never a rule edit.
        self._ai_mora: dict[int, tuple[str, str]] = {}
        self._ai_pending = False

    # Still reachable: `eval/` and some tests call this through the class. The work
    # is in `_dict_rows` because the snapshot path needs it too, and that runs
    # before the first Engine object exists.
    _lexicon_rows = staticmethod(_dict_rows)

    # ---------------------------------------------------------- Settings

    def _theta(self) -> float:
        try:
            ratio = float(self._get("caution") or DEFAULTS["caution"])
        except (TypeError, ValueError):
            ratio = DEFAULTS["caution"]
        ratio = max(1.0, ratio)
        return ratio / (ratio + 1.0)

    def _show_cost(self) -> float:
        try:
            return max(0.05, min(2.0, float(self._get("offers") or DEFAULTS["offers"])))
        except (TypeError, ValueError):
            return DEFAULTS["offers"]

    def _min_p(self) -> float:
        raw_value = os.environ.get("MORA_OFFER_FLOOR")
        try:
            value = float(raw_value) if raw_value not in (None, "") else float(
                self._get("offer_floor") if self._get("offer_floor") is not None
                else DEFAULTS["offer_floor"])
        except (TypeError, ValueError):
            value = DEFAULTS["offer_floor"]
        return max(0.0, min(0.95, value))

    def refresh_settings(self) -> None:
        self.decoder.min_p = self._min_p()
        self.decoder.theta = self._theta()
        self.decoder.commas = bool(self._get("commas"))
        self.decoder.show_cost = self._show_cost()
        self._apply_style()

    def _apply_style(self) -> None:
        """Pass the writing style to the language module (neutral/informal/formal)."""
        grammar = self.decoder.grammar
        if grammar is not None:
            style_ = self._get("style")
            grammar.style = style_ if style_ in {"informal", "formal"} else "neutral"

    @property
    def text(self) -> str:
        return self.decoder.text

    # --------------------------------------------------------------- Input

    def _learn_phrases(self, text: str) -> None:
        """The user's own recurring phrases (mora/engine/phrase_memory.py), only with
        their consent (setting learn_phrases). `text` is what ended up on screen."""
        mem = getattr(self.ai, "phrases", None) if self.ai is not None else None
        if mem is None or not text.strip() or not self._get("learn_phrases"):
            return
        target = self.ai_cookie[0] if self.ai_cookie else None
        now = time.monotonic()
        last = getattr(self, "_phrase_last", None)
        # the same window within ten minutes: the end of the last text is context
        continues = bool(last and target is not None and last[0] == target and now - last[1] < 600)
        try:
            mem.learn(text, continues=continues)
        except Exception:
            log.debug("phrase learning failed", exc_info=True)
        self._phrase_last = (target, now)

    def reset(self, start_certain: bool = False, clean_start: bool = True) -> None:
        self._learn_phrases(self.decoder.text)
        self._harvest()
        if self._deleted and self._retyped:
            self._finish_pair()
        self._deleted = []
        self._retyped = []
        self._pair_invalid = False
        self._word_offer = None
        self._word_taken = False
        self._card_offer = None
        self._card_taken = False
        self.decoder.reset(start_certain=start_certain, clean_start=clean_start)
        self._last_edit = None
        self._ai_prev = ""
        self._ai_cut = 0
        self._ai_gen += 1
        self._ai_mora.clear()

    def inherit_context(self, previous: "Engine") -> None:
        """Keep the current input suffix across a language switch, without edits."""
        old = previous.decoder
        self.guess.reset()
        self.reset(start_certain=old.start_certain, clean_start=not old.unsafe_first)
        self.decoder.context_prefix = old.context_prefix
        self.decoder.refeed(old.text)
        # Existing completed words are immutable; pending punctuation and the
        # word currently being typed still belong to this same document.
        last = _LAST_WORD.search(old.text)
        self.decoder.o_fixed = last.start(1) if last and is_word_char(old.text[-1]) else len(old.text)
        self.decoder.o_comma = old.o_comma

    def _precheck(self, ch: str) -> None:
        """Have the word being typed checked WHILE it is typed.

        Words right before punctuation used to stay lowercase or uncorrected.
        Reproduced with a cold spell checker at human speed (80 ms per key):

            das ist ein zelt und gut   ->  das ist ein Zelt und gut
            das ist ein zelt!          ->  das ist ein zelt!        lowercase
            das ist ein zelt?          ->  das ist ein zelt?        lowercase
            das ist ein zelt.          ->  das ist ein zelt.        lowercase

        The Windows checker answers asynchronously (`SpellingWorker.lookup`): the
        first question about a word returns "no answer yet", and `_allow_edit` then
        refuses every edit. The question used to be asked only when the word was
        decided. With a space and another word after it the decision comes later and
        the answer is there by then. With punctuation right after it the decision is
        immediate - and the answer is still missing.

        The check takes 1.6 ms median and at most 6.4 ms. Asked at the last letter,
        the answer is ready long before the punctuation. On the key path the question
        costs only a cache lookup and a `put_nowait`; nothing waits.

        Every intermediate piece is asked ("h", "ha", "hau", "haus") - which one is
        the last is only known afterwards. That is why this goes through
        `SpellingWorker.prefetch` and not `lookup`: an early question never displaces
        a real one and does not fill the main cache.
        """
        o = self.decoder.O
        i = len(o)
        while i > 0 and is_word_char(o[i - 1]):
            i -= 1
        word = "".join(o[i:]) + ch
        early = getattr(self.spelling, "prefetch", None)
        if early is not None and len(word) >= 2:
            early(word)

    def key(self, ch: str, defer_suggestion: bool = False) -> list[tuple]:
        """One key (one character). Actions apply BEFORE the character."""
        actions: list[tuple] = []
        if len(ch) != 1:
            return actions
        dec = self.decoder
        screen_before = self.ai_screen() if self.ai is not None else ""
        if self.spelling is not None and is_word_char(ch):
            self._precheck(ch)
        # Bound lattice history in long paragraphs at a word boundary, keeping
        # three complete words. The shadow remains a suffix of the document.
        if len(dec.O) > 384 and dec.O[-1:] == [" "]:
            tail = " ".join(dec.text.split(" ")[-4:])
            sentence_prefix = re.split(r"[.!?]", dec.context_prefix + dec.text[:-len(tail)])[-1]
            self._harvest()
            dec.reset(start_certain=False, clean_start=True)
            dec.context_prefix = sentence_prefix
            dec.refeed(tail)
            self._last_edit = None
            if self.ai is not None:
                self._ai_keep(screen_before[:len(screen_before) - len(dec.context_prefix) - len(dec.text)])
        # A sentence end followed by a space: new sentence, certain start.
        if ch == " " and dec.O and dec.O[-1] in SENTENCE_END and not self._abbreviation_end():
            # A pending grammar edit on the last word of the sentence ("auf englisch." ->
            # "auf Englisch.") waits here for the period to be decided: sentence end or
            # address. Now it is decided. Without this call the edit was lost, because this
            # branch returns immediately.
            prev = dec.text
            # The language lock applies here too: "we are winning. " in the German engine
            # became "we Are winning." - the lattice read "are" as the plural of "Ar". The
            # key path below locks the German rules while the last evidence is English;
            # this branch used to bypass that. Pronouns and contractions ("i", "dont") stay,
            # they are built exactly for this period.
            blocked = self._language_lock()
            # The lattice also gets its last chance here. At the punctuation itself there
            # is only one edit per key: in "hast du heute abend zeit?", "abend" -> "Abend"
            # took it, and "zeit" -> "Zeit" was due but never came, because this branch
            # fixes everything afterwards. A/B: MORA_SENTENCE_END_LATTICE=0.
            lattice = dec.feed(" ", decide=bool(self._get("autocorrect")) and _SENTENCE_END_LATTICE
                              and not blocked)
            # The same three sources as on the key path and in `finish_line`. At the period
            # itself the word may still be an address ("freitag." could become
            # "freitag.de"); with the space the period is decided, and the last word of the
            # sentence gets its only remaining chance here.
            if blocked:
                open_ = self._pronoun_edit() or self._contraction_edit()
            else:
                open_ = (self._grammar_word_edit() or self._pronoun_edit()
                         or self._contraction_edit() or self._mandatory_capital_edit() or lattice)
            open_ = self._case_kept(open_, prev)
            if open_ is not None:
                actions.append(self._apply(open_, prev))
            dec.fix_all()
            # This space is a keystroke too. Without this line `stats["keys"]` - and with
            # it the denominator of the channel model - missed every sentence end: 38
            # instead of 41 keystrokes for "this is one. this is two. this is three. ",
            # about three percent short in ordinary prose. The channel's error rates were
            # too high by the same share. The call belongs before the `return`, not after
            # the `reset` - `_stats_key` only touches counters.
            self._stats_key(ch)
            self._harvest()
            self._learn_phrases(dec.text + ("" if dec.text.endswith(ch) else ch))
            if self.ai is not None:
                start = self._ai_cut + len(self._ai_prev)
                screen = self.ai_screen()
                self._ai_keep(screen)
                self._ai_sentence(start, screen[start - self._ai_cut:])
            dec.reset(start_certain=True)
            self._last_edit = None
            if self._ai_on():
                self.ai.request_dist(self.ai_screen().rstrip())
            actions.append(("suggest", None))
            return actions
        # A word is finished: from now on it belongs to the current text (recent.py).
        # Not only when it is fixed - the lattice needs up to ten more words for that,
        # and exactly in that time the user types the word a second time.
        if not is_word_char(ch) and dec.O and is_word_char(dec.O[-1]):
            if self._ai_on():
                self._ai_boundary(screen_before, ch)
            self._note_last_word()
            done = _LAST_WORD.search(dec.text)
            self._score_offer(done.group(1) if done else "")
        before = dec.text
        if self._language_lock():
            # Do not turn English words into German ones while recognition gathers
            # evidence. Keep pending comma positions for the switch.
            #
            # Only between the two languages `language_guess` distinguishes at all. With a
            # third language selected, English evidence says nothing about it - and the
            # lock would hold forever because the switch never comes.
            comma_limit = dec.o_comma
            dec.feed(ch, decide=False)
            dec.o_comma = comma_limit
            pronoun = self._case_kept(self._pronoun_edit() or self._contraction_edit(), before)
            if pronoun is not None and not self._discarded(pronoun, before):
                actions.append(self._apply(pronoun, before))
            self._stats_key(ch)
            return actions + [("suggest", None)]
        self._track_retype(ch)
        comma_before = dec.o_comma
        edit = dec.feed(ch, decide=bool(self._get("autocorrect")))
        # These rules require completed words. Interior letters cannot
        # add evidence; avoid rescanning the sentence on every such key.
        grammar_boundary = not is_word_char(ch) or not before or not is_word_char(before[-1])
        suggestion = self._grammar_word_edit() if grammar_boundary else None
        if suggestion is None and grammar_boundary:
            # Fixed spellings come BEFORE the comma: `o_comma` survives an edit of the word
            # (see below), a missed "I" does not - once the word is fixed it stays
            # lowercase.
            suggestion = (self._pronoun_edit() or self._contraction_edit()
                         or self._mandatory_capital_edit() or self._sentence_start_loanword_edit())
        if suggestion is not None:
            edit = suggestion
            if (grammar_boundary and not suggestion.comma and bool(self._get("autocorrect"))
                    and bool(self._get("commas"))):
                # "…dienstag und mittwoch ": capitalisation AND enumeration comma in one edit -
                # otherwise the comma only came with the next word, i.e. never at the end of a
                # message.
                if _ENUMERATION_TOGETHER:
                    edit = self._enumeration_edit(suggestion) or suggestion
        if edit is None and ch in " ,.;:!?" and bool(self._get("autocorrect")):
            edit = self._shortcut_edit()
        # Only at the space: then the word piece is certainly finished, and an
        # identifier such as "www.beispiel.de" cannot be confused any more.
        if edit is None and ch == " " and bool(self._get("autocorrect")):
            edit = self._spacing_edit()
        if edit is None and ch == " " and bool(self._get("autocorrect")):
            edit = self._sentence_case_edit()
        if edit is None and bool(self._get("autocorrect")):
            edit = self._native_edit()
        if (grammar_boundary and bool(self._get("autocorrect")) and bool(self._get("commas"))
                and (edit is None or edit.comma)):
            enumeration = self._enumeration_edit()
            if enumeration is not None:
                edit = enumeration
        if edit is None and grammar_boundary and bool(self._get("autocorrect")) and bool(self._get("commas")) and dec.grammar:
            # dec.o_comma, not dec.o_fixed: an edit of the word ("i" -> "I", "wiel" ->
            # "weil") fixes the words but not the comma position before them. Otherwise
            # exactly the sentence in which something was just corrected loses its comma.
            position = dec.grammar.comma_edit(dec.text, dec.o_comma)
            if position is not None and not (dec.unsafe_first and position == 0):
                edit = Edit(position, position, ",", 1.0, comma=True)
                # An inserted clause needs both commas, and there is one edit per key: at
                # the end of the sentence no later key would bring the second.
                second = getattr(dec.grammar, "second_comma", None)
                second = second(dec.text, position, dec.o_comma) if second else None
                if second is not None and dec.text[second:second + 1] == " ":
                    edit = Edit(position, second, "," + dec.text[position:second] + ",", 1.0, comma=True)
        if edit is not None and grammar_boundary and bool(self._get("autocorrect")):
            edit = self._together_with_dass(edit, comma_before)
        if edit is not None and self._discarded(edit, before):
            edit = None
        if edit is not None and self._capital_before_open_period(edit, before, ch):
            edit = None
        undo = self._undo_period_capital(ch, before)
        if undo is not None:
            edit = undo
        if edit is not None and self._abbreviation_capital(edit, before, ch):
            edit = None
        edit = self._case_kept(edit, before)
        if edit is not None:
            actions.append(self._apply(edit, before))
            alt = before[edit.o_a:edit.o_b]
            if (ch == "." and not edit.comma and edit.o_b == len(before)
                    and alt != edit.text and alt.lower() == edit.text.lower()):
                # For `_undo_period_capital`: position, old and new text, and how the text
                # looks afterwards (with the period).
                self._period_capital = (edit.o_a, alt, edit.text, dec.text)
        self._last_key_was_edit = edit is not None
        self._stats_key(ch)
        self._harvest()
        if defer_suggestion:
            # Keep the previous candidate for ranking stability. The hook's
            # display/epoch checks independently prevent stale acceptance.
            return actions
        return actions + self.suggestion_actions(ch)

    # The English "I" - typed lowercase, written capitalised. Contractions with
    # straight and typographic apostrophe.
    _PRONOUN_I = frozenset(["i", "i'm", "i've", "i'll", "i'd",
                             "i’m", "i’ve", "i’ll", "i’d"])

    def finish_line(self) -> list[tuple]:
        """Enter: the line is finished - here is the due edit.

        Some corrections are decided only by the WORD END: the English "i" -> "I",
        "auf englisch" -> "auf Englisch", every rule from `grammar.word_edit`. They
        are normally triggered by the space. Whoever ends a line with Enter types no
        space - so exactly at the end of a line each of these corrections was lost.

        The caller MUST reset afterwards (`reset(start_certain=True)`): this method
        pushes an imagined space into the lattice so that the word is closed there.
        It is not on the screen. It returns the same actions as `key` - the edit is
        checked with the same guards (hook._may_delete).
        """
        dec = self.decoder
        actions: list[tuple] = []
        if not dec.O or not bool(self._get("autocorrect")):
            return actions
        if is_word_char(dec.O[-1]):
            self._note_last_word()
            done = _LAST_WORD.search(dec.text)
            self._score_offer(done.group(1) if done else "")
        prev = dec.text
        comma_before = dec.o_comma
        lattice = None
        virtual = 1
        blocked = self._language_lock()
        if (_ENTER_SENTENCE_END and not blocked and is_word_char(prev[-1:] or " ")
                and not self._abbreviation_end()):
            # An imagined sentence end: whoever sends a message with Enter usually types no
            # period - the last word then never got the decision the period triggers
            # ("hast du morgen zeit" stayed lowercase, "hast du morgen zeit." became
            # "Zeit."). Nothing of this appears on screen; the caller resets afterwards.
            dec.feed(".", decide=False)
            lattice = dec.feed(" ", decide=True)
            virtual = 2
            if lattice is not None and (lattice.o_b > len(prev) or lattice.comma):
                lattice = None
        elif (_ENTER_SENTENCE_END and not blocked and prev[-1:] in SENTENCE_END
              and not self._abbreviation_end()):
            # Punctuation already typed ("den bericht." + Enter): the word before has been
            # waiting since the period (`_capital_before_open_period`) for the decision the
            # space would otherwise bring.
            lattice = dec.feed(" ", decide=True)
            if lattice is not None and (lattice.o_b > len(prev) or lattice.comma):
                lattice = None
        else:
            dec.feed(" ", decide=False)
        if blocked:
            edit = self._pronoun_edit() or self._contraction_edit()
        else:
            edit = self._grammar_word_edit()
            if edit is None:
                edit = self._pronoun_edit() or self._mandatory_capital_edit() or lattice
        if edit is not None and edit.o_b > len(prev):
            edit = None
        if (_ENUMERATION_TOGETHER and not blocked and bool(self._get("commas"))
                and (edit is None or not edit.comma)):
            # Enter after an enumeration without a period ("…dienstag und mittwoch" in a
            # chat): the comma would never come otherwise, because no following word
            # triggers it. The hook takes only ONE edit, hence combined.
            edit = self._enumeration_edit(edit) or edit
            if edit is not None and edit.o_b > len(prev):
                edit = None
        if (edit is not None and lattice is not None and edit is not lattice
                and edit.o_b <= lattice.o_a and not lattice.comma):
            # "ich hoffe, dass du morgen zeit hast" + Enter: "dass" took the only edit, and
            # "Zeit" (from the lattice) was lost.
            between = dec.text[edit.o_b:lattice.o_a]
            edit = Edit(edit.o_a, lattice.o_b, edit.text + between + lattice.text,
                        edit.p, comma=edit.comma)
        if edit is not None and not blocked:
            edit = self._together_with_dass(edit, comma_before)
        edit = self._case_kept(edit, prev)
        if edit is not None:
            actions.append(self._apply(edit, prev, virtual=virtual))
        return actions

    def _together_with_dass(self, edit: Edit, barrier: int) -> Edit:
        """Put a due "das" -> ", dass" before it into the same edit.

        "ich hoffe das du morgen zeit hast": at the last word "Zeit" took the key's
        only edit, moved the comma barrier, and "dass" never came. Like
        `_enumeration_edit` it is combined - only if the two do not overlap.
        """
        dec = self.decoder
        if not _DASS_BEHIND_BARRIER or edit.comma or dec.grammar is None:
            return edit
        homophone = getattr(dec.grammar, "_homophone_edit", None)
        if homophone is None:
            return edit
        prefix = dec.context_prefix
        # `barrier`: the comma barrier BEFORE this key - feeding the key into the
        # lattice already moves it.
        candidate = homophone(prefix + dec.text, len(prefix) + barrier)
        if candidate is None or "dass" not in candidate[2].lower():
            return edit
        start, end, replacement = candidate[0] - len(prefix), candidate[1] - len(prefix), candidate[2]
        if start < barrier or end > edit.o_a or (start == 0 and dec.unsafe_first):
            return edit
        text = replacement + dec.text[end:edit.o_a] + edit.text
        return Edit(start, edit.o_b, text, edit.p, comma=replacement.startswith(","))

    def _enumeration_edit(self, word: Optional[Edit] = None) -> Optional[Edit]:
        """Enumeration commas as ONE edit, optionally together with a word correction.

        `word`: an edit of a word behind the last comma ("mittwoch" -> "Mittwoch"); it
        is placed into the same replacement. If it lies before or in between, there
        is no combination (None). Weekdays and months in the region are capitalised
        right away: before the period the address caution holds them back, and after
        the comma the word was fixed ("mittwoch." stayed lowercase).
        """
        dec = self.decoder
        positions = [p for p in enumeration_positions(self.language, dec.text)
                     if p >= dec.o_comma and dec.text[p:p+1] == " "]
        if not positions:
            return None
        start, end = positions[0], positions[-1]
        if word is not None and (word.o_a < end or word.comma):
            return None
        always = getattr(dec.grammar, "always_capital", None) or frozenset()
        for m in _WORD_WITH_APOSTROPHE.finditer(dec.text, end):
            if m.end() >= len(dec.text):
                break
            if m.group()[:1].islower() and m.group().lower() in always:
                end = m.end()
        if word is not None:
            end = max(end, word.o_b)
        replacement = dec.text[start:end]
        if word is not None:
            a, b = word.o_a - start, word.o_b - start
            replacement = replacement[:a] + word.text + replacement[b:]
        for m in _WORD_WITH_APOSTROPHE.finditer(replacement):
            if m.group()[:1].islower() and m.group().lower() in always:
                replacement = (replacement[:m.start()] + m.group()[:1].upper()
                               + replacement[m.start() + 1:])
        for position in reversed(positions):
            offset = position - start
            replacement = replacement[:offset] + "," + replacement[offset:]
        return Edit(start, end, replacement, 1.0, comma=True)

    def _pronoun_edit(self) -> Optional[Edit]:
        """The one word that even the wrong language can spell correctly.

        While language detection gathers evidence, no rules run (see `key`): with
        German selected and English typed, the German word list would turn English
        words into German ones. But that cost the whole first English sentence every
        time - and that is where the word that stands out most when it is wrong
        usually appears: "i" instead of "I".

        This one word is safe because a standalone lowercase "i" is a word in
        NEITHER language: `dict_de.tsv` does not list it, `dict_en.tsv` only
        capitalised. So it does not matter which language applies - the spelling is
        the same in both.

        And the one exception to invariant 3
        ------------------------------------
        If the word stands at the very start of the shadow buffer and the application
        did not reveal what is left of the caret (`unsafe_first`), the engine
        otherwise NEVER touches it: the first typed piece could continue an existing
        word ("mult" is there, "i" is typed). Exactly that state is normal in real
        use - Chrome and Electron do not expose the text left of the caret - so the
        first "i" after every click into a field stayed lowercase.

        For this one word the guard is lifted, under three conditions that together
        limit the damage:

        * it is EXACTLY one token,
        * it changes ONLY the casing - the same letters, only the first capitalised,
        * it is the English pronoun, no other word.

        The worst case is therefore a wrong capital INSIDE a word the user continued
        ("multI"). No character is lost, nothing is merged, nothing becomes another
        word - exactly what invariant 3 protects against. And Ctrl+Z undoes it like
        any other edit. In return, the "I" appears wherever the user expects it.

        All other guards stay: nothing fixed, no address, no identifier - and the
        hook still checks the edit against the real text (`_may_delete`).
        """
        dec = self.decoder
        if not bool(self._get("autocorrect")):
            return None
        # Only if English is in play at all - selected or currently evidenced.
        # Otherwise the letter has nothing to do with the pronoun (an enumeration "a,
        # b, i", a loop variable).
        #
        # And only between the two languages `language_guess` distinguishes: English
        # evidence says nothing about how a third language writes a single "i".
        if not self._english_in_play():
            return None
        text = dec.text
        # The word must be finished: a character already follows it.
        hits = None
        for m in _WORD_WITH_APOSTROPHE.finditer(text):
            if m.end() >= len(text):
                break          # being typed
            if m.group() in self._PRONOUN_I:
                hits = m
        if hits is None:
            return None
        start, end = hits.start(), hits.end()
        if start < dec.o_fixed:
            return None
        # `dec.unsafe_first` is deliberately NOT checked here - see above.
        if _is_inside_address(text, start, end):
            return None
        target = "I" + hits.group()[1:]
        if target == hits.group():
            return None
        return Edit(start, end, target, 1.0)

    def _english_in_play(self) -> bool:
        """Is English in play here at all - selected or evidenced?

        Otherwise a single "i" has nothing to do with the pronoun (an enumeration "a,
        b, i", a loop variable). And only between the two languages `language_guess`
        distinguishes: English evidence says nothing about how a third language
        writes.
        """
        if self.language not in ("de", "en"):
            return False
        if self.language == "en":
            return True
        return bool(self.guess.evidence) and self.guess.evidence[-1] == "en"

    def _english_progressive_capital(self, typed: str, target: str, before: str) -> bool:
        """Would an English -ing word be capitalised in a German sentence?

        "winning" used to be capitalised although it was a verb: "wir sind am
        winning" -> "am Winning", likewise "am coding", "am gaming". The German
        engine does not know "winning"; after "am" it expects a noun ("am Gewinnen")
        and capitalises the unknown word.

        Germanised nouns are in the German vocabulary ("Meeting", "Training",
        "Shopping") and are not affected. Only a word is blocked that the German
        vocabulary does NOT have, the English one does (mixed_language), ending in
        -ing - and only if no real article precedes it: "das Debugging" stays
        possible, "am" does not count (German uses the progressive form there too).
        At sentence start the sentence rule decides, not this one.
        """
        if self.language != "de" or typed == target or typed.lower() != target.lower():
            return False
        alt = list(_WORD.finditer(typed))
        new_value = list(_WORD.finditer(target))
        if len(alt) != len(new_value):
            return False
        for a, b in zip(alt, new_value):
            w = a.group()
            if not (w.islower() and b.group()[:1].isupper() and len(w) >= 5
                    and w.endswith("ing")):
                continue
            if self.lexicon.base_forms(w) or w not in self._loanwords():
                continue
            front = (self.decoder.context_prefix + before + typed[:a.start()]).rstrip()
            if not front or self.is_sentence_end(front):
                continue
            if front.split()[-1].lower() not in _ARTICLE_BEFORE_LOANWORD:
                return True
        return False

    def _sentence_start_loanword_edit(self) -> Optional[Edit]:
        """A word of the OTHER language at a certain sentence start: capitalise.

        The decoder only capitalises what it knows at sentence start. A word only the
        other project language has stayed lowercase: "Gut. winning ist alles".
        Unknown words without evidence in either language ("mora", a name, an
        identifier) deliberately stay as typed.
        """
        dec = self.decoder
        if not (bool(self._get("autocorrect")) and dec.start_certain):
            return None
        m = _FIRST_WORD_DONE.match(dec.text)
        if m is None or m.start(1) < dec.o_fixed:
            return None
        word = m.group(1)
        if (len(word) < mixed_language.MIN_LENGTH or not word.islower()
                or self.lexicon.base_forms(word) or word not in self._loanwords()):
            return None
        return Edit(0, len(word), word[:1].upper() + word[1:], 1.0)

    def _language_lock(self) -> bool:
        """The last language evidence belongs to the OTHER language: no own rules."""
        return bool(self._get("auto_language") and self.language in ("de", "en")
                    and self.guess.evidence and self.guess.evidence[-1] != self.language)

    def _contraction_edit(self) -> Optional[Edit]:
        """The missing apostrophe in "dont", "cant", "thats" - BEFORE the switch.

        With German selected and language detection on:

            "i dont know what to do"  ->  "I dont know what to do"
            "you cant be serious"     ->  "you cant be serious"

        The cause is a pair of scissors. The word that TRIGGERS the language switch
        is exactly the word that needs the correction - and when the switch comes it
        is already finished. `inherit_context` fixes everything finished (`o_fixed`),
        so the English engine no longer touches it. The switch itself also only runs
        in the diagnostics tick (`main.check_language`), never on the key path; by
        then more words are usually typed. Measured at the switching point: for "i
        dont know" it came after seven characters - four too late.

        Hence here, at the same moment the evidence appears. It is the same path as
        the pronoun ("i" -> "I", `_pronoun_edit`), with the same scope:

        * it is EXACTLY one token,
        * the table is closed and unambiguous (`language_guess.APOSTROPHE_REPAIRS` - only
          what is an ordinary word in neither language),
        * and it only applies while English is NOT selected.

        The last condition is the important one. With English selected the whole
        sentence decides about "cant" and "wont" - "such cant is unbearable" then
        stays (`english.word_edit`, `eval/cases_protection_en.tsv`). This repair
        only steps in where NOTHING would happen otherwise, because a foreign
        language is running and the engine suspends its rules anyway (`Engine.key`,
        `decide=False`).
        """
        dec = self.decoder
        if not bool(self._get("autocorrect")):
            return None
        if self.language == "en" or not self._english_in_play():
            return None
        text = dec.text
        hits = target = None
        for m in _WORD_WITH_APOSTROPHE.finditer(text):
            if m.end() >= len(text):
                break          # being typed
            form = APOSTROPHE_REPAIRS.get(m.group().lower())
            if form is not None:
                hits, target = m, form
        if hits is None:
            return None
        start, end = hits.start(), hits.end()
        if start < dec.o_fixed:
            return None
        if start == 0 and dec.unsafe_first and hits.group().lower() not in NEVER_WORD_END:
            # At an unknown start the typed text might continue an existing word. For most
            # contractions that does not matter - no word of either list ends with them
            # (`NEVER_WORD_END`). For "cant", "shes", "arent", "hed" and "ive" it does, and
            # there the block stays: "signifi|cant" could otherwise become "signifi
            # can't". Without this distinction the FIRST word of a message stayed
            # uncorrected, and in Chrome the unknown start is the normal case ("dont know
            # what to do").
            return None
        if _is_inside_address(text, start, end):
            return None
        # The casing belongs to the user, the apostrophe to the language. "Dont"
        # becomes "Don't", not "don't"; "I've" stays "I've".
        if hits.group()[:1].isupper():
            target = target[:1].upper() + target[1:]
        if target == hits.group():
            return None
        return Edit(start, end, target, 1.0)

    def _mandatory_capital_edit(self) -> Optional[Edit]:
        """Words whose capital is spelling: weekdays, months.

        The lattice decides the casing by mass, and for a weekday that gave
        unpredictable results: "bis montag" became "bis Montag", "am dienstag kommt
        er" stayed lowercase, and in a list only the first element got its capital
        ("on Monday, tuesday and friday"). A weekday is always capitalised in both
        languages - there is nothing to weigh.

        The decoder knows the list too (`_mandatory_form`) and applies it where it
        decides itself. This repair covers the positions it no longer reaches - just
        as `_grammar_word_edit` stands next to the lattice.

        Which words is up to the language (`grammar.always_capital`). In English
        "may", "march" and "august" are deliberately missing: they are ordinary words
        too, and a wrong capital would be worse there than a missing one.

        Unlike the pronoun, `unsafe_first` still applies: a weekday is an ordinary
        word, and at an uncertain start of the text it could continue another one.
        """
        dec = self.decoder
        if not bool(self._get("autocorrect")) or dec.grammar is None:
            return None
        always = getattr(dec.grammar, "always_capital", None) or frozenset()
        # Plus abbreviations, in their FULL form ("url" -> "URL", not "Url"). The
        # decoder knows them (`decoder._abbreviation_form_of`); this repair did not:
        # "das ist die url." stayed lowercase while "das ist die url und gut" was
        # right - the decoder no longer decides the word before the period (it could
        # open an address), and that is exactly this repair's position.
        abbreviation = getattr(dec, "_abbreviation_form", None)
        text = dec.text
        hits = target = None
        for m in _WORD_WITH_APOSTROPHE.finditer(text):
            if m.end() >= len(text):
                break          # being typed
            word = m.group()
            if not word[:1].islower():
                continue
            if word.lower() in always:
                hits, target = m, word[:1].upper() + word[1:]
            elif abbreviation is not None:
                form = abbreviation(word)
                if form is not None:
                    hits, target = m, form
        if hits is None:
            return None
        start, end = hits.start(), hits.end()
        if start < dec.o_fixed or (start == 0 and dec.unsafe_first):
            return None
        if _is_inside_address(text, start, end):
            return None
        return Edit(start, end, target, 1.0)

    def _grammar_word_edit(self) -> Optional[Edit]:
        """The edit only the following word decides (`grammar.word_edit`).

        At the end of a sentence it is fetched a second time once the space is in
        the lattice: until then the period may still start an address ("www."), and
        `_is_inside_address` leaves the word alone. With the space it is
        punctuation.
        """
        dec = self.decoder
        if not bool(self._get("autocorrect")) or dec.grammar is None:
            return None
        word_edit = getattr(dec.grammar, "word_edit", None)
        prefix = dec.context_prefix
        proposal = word_edit(prefix + dec.text, len(prefix) + dec.o_fixed) if word_edit else None
        barrier = dec.o_fixed
        if proposal is None and _DASS_BEHIND_BARRIER and dec.o_comma < dec.o_fixed:
            # "das" -> "dass" is a clause boundary like a comma and may reach back to the
            # comma barrier: in "ich denke das wir das problem lösen können", "Problem"
            # fixed "das" before "können" proved the subordinate clause.
            homophone = getattr(dec.grammar, "_homophone_edit", None)
            candidate = (homophone(prefix + dec.text, len(prefix) + dec.o_comma)
                        if homophone else None)
            if candidate is not None and "dass" in candidate[2].lower():
                proposal, barrier = candidate, dec.o_comma
        if proposal is None:
            return None
        start, end, replacement = proposal
        start -= len(prefix)
        end -= len(prefix)
        if not (barrier <= start < end <= len(dec.text)):
            return None
        if barrier < dec.o_fixed:
            if start == 0 and dec.unsafe_first:
                return None
            return Edit(start, end, replacement, 1.0, comma=replacement.startswith(","))
        if start == 0 and dec.unsafe_first:
            return None
        if _is_inside_address(dec.text, start, end):
            return None
        if start == 0 and dec.start_certain:
            replacement = replacement[:1].upper() + replacement[1:]
        return Edit(start, end, replacement, 1.0)

    def _slots(self, prefix: int, p: float) -> tuple[str, str]:
        """The two buckets a display is additionally counted in: length of the typed
        prefix (1, 2, 3, 4+) and confidence p in fifths (`w_p0` = p < 0.2 up to `w_p8`
        = p >= 0.8).

        Why two buckets and not their cross product: the numbers should mean
        something after a few days. Real use produces about 240 displays per language
        and week - enough for four or five buckets per question, not twenty cells.

        Why at all: the benchmark says 71.8 % first suggestion correct (de), real use
        38.2 %. Without knowing WHICH displays miss, every new display threshold is a
        guess. `eval/offer_stats.py` computes the curve from them.
        """
        k = min(max(prefix, 1), 4)
        s = min(int(max(p, 0.0) * 5.0), 4) * 2
        return f"w_k{k}", f"w_p{s}"

    def _score_card(self, word: str) -> None:
        """Score the card without prefix at the next word end.

        `_card_taken` is only set if the CARD was accepted with Tab. Whoever keeps
        typing after the card and then takes the word suggestion did not take the
        card - at most it was right.
        """
        card, self._card_offer = self._card_offer, None
        taken, self._card_taken = self._card_taken, False
        if card is None:
            return
        if not word:
            # The word end is there but the word is unreadable (`_LAST_WORD` does not
            # match). Then the card cannot be judged - it is dropped instead of counting as
            # a miss.
            return
        form, _p = card
        st = self.stats
        st["w_karte"] = st.get("w_karte", 0.0) + 1
        if taken:
            st["w_karte_taken"] = st.get("w_karte_taken", 0.0) + 1
        if taken or form.lower() == word.lower():
            st["w_karte_ok"] = st.get("w_karte_ok", 0.0) + 1

    def _score_offer(self, word: str) -> None:
        """What became of a suggestion the user did NOT accept - was it wrong, or right
        and merely ignored?

        No benchmark answers this because it only arises in real use: there were 800
        displays against 7 acceptances. If the rest were wrong, the display threshold
        must rise. If they were right, it is about interaction, and better accuracy
        would change nothing. The FIRST suggestion for a word is counted - exactly
        the moment one has to press Tab or keep typing (the same rule as benchmark
        h).

        The buckets (`_slots`) answer the next question: WHICH displays miss. Without
        them every new display threshold is a guess - `eval/offer_stats.py` computes
        the curve.

        Only numbers are stored, never words.
        """
        offer, accepted = self._word_offer, self._word_taken
        from_ai, self._word_offer_ai = self._word_offer_ai, False
        self._word_offer, self._word_taken = None, False
        if offer is not None and from_ai and word and is_word_form(word):
            # The model's own offers per confidence tenth - only counts, never words
            # (ai_threshold below learns its display bound from them).
            bucket = f"ai_p{min(9, int(max(0.0, offer[2]) * 10))}"
            self.stats[bucket] = self.stats.get(bucket, 0.0) + 1
            # Right only if THIS offer was the word: a later card that was taken says
            # nothing about the first one. Counting `accepted` here made a wrong 0.3
            # card look right whenever a later card was taken - the bound sank to 0.3,
            # where cards were right 36 % of the time (eval/autofill_e2e.py, 24 October).
            if (offer[0].split() or [""])[0].lower() == word.lower():
                self.stats[bucket + "_ok"] = self.stats.get(bucket + "_ok", 0.0) + 1
        # The card applies to this word and is scored BEFORE the length bound: it
        # offers whole words, short ones too.
        self._score_card(word)
        if len(word) <= 3 or not is_word_form(word):
            return
        st = self.stats
        st["w_words"] = st.get("w_words", 0.0) + 1
        if offer is None:
            return
        form, prefix, p = offer
        st["w_shown"] = st.get("w_shown", 0.0) + 1
        # the FIRST offer is scored (as for ai_p above): a later card taken is not its merit
        correct = (form.split() or [""])[0].lower() == word.lower()
        if accepted:
            st["w_taken"] = st.get("w_taken", 0.0) + 1
        elif correct:
            st["w_right"] = st.get("w_right", 0.0) + 1
            st["w_missed_keys"] = st.get("w_missed_keys", 0.0) + max(0, len(word) - prefix - 1)
        else:
            st["w_wrong"] = st.get("w_wrong", 0.0) + 1
        for slot in self._slots(prefix, p):
            st[slot] = st.get(slot, 0.0) + 1
            if correct:
                st[slot + "_ok"] = st.get(slot + "_ok", 0.0) + 1

    def suggested_language(self) -> Optional[str]:
        """The language the current text supports - if it is a DIFFERENT one.

        Whoever reads this decides when to switch (main.py). A switch rebuilds the
        models and must therefore not happen on the key path.
        """
        if not bool(self._get("auto_language")):
            return None
        return self.guess.other_language(self.language)

    def _note_last_word(self) -> None:
        """The word just finished belongs to the current text from now on.

        The reading on screen is taken, but only if it is a known word. Otherwise
        what the user really typed counts. The decoder may temporarily read "testen
        wir" as "testenwir"; such an invented compound must not become a word of this
        text and come back later as a suggestion. A self-typed unknown word - a name,
        a project word - should count, just as in Notepad++.
        """
        language_word = _LANGUAGE_WORD.search(self.decoder.text)
        if language_word is not None:
            self.guess.note(language_word.group(1))
        m = _LAST_WORD.search(self.decoder.text)
        if m is not None and self.lexicon.is_known(m.group(1)):
            self.recent.note(m.group(1))
            return
        raw = _LAST_WORD.search("".join(self.decoder.O))
        if raw is not None:
            self.recent.note(raw.group(1))

    def _abbreviations(self) -> frozenset:
        """Abbreviations of the current language - empty without a language module."""
        g = self.decoder.grammar
        return g.abbreviations if g is not None else frozenset()

    def _is_abbreviation(self, word: str) -> bool:
        """Is this word an abbreviation after which no sentence ends?

        Weekdays and months only count CAPITALISED ("So." is Sunday, "so." the end of
        a sentence) - for that the engine asks the language module for
        `abbreviations_capital`; without it, only the ordinary list applies.
        """
        low = word.lower()
        if low in self._abbreviations():
            return True
        if not word[:1].isupper():
            return False
        g = self.decoder.grammar
        return low in getattr(g, "abbreviations_capital", frozenset())

    def is_sentence_end(self, text: str) -> bool:
        """Does `text` really end a sentence - or only an abbreviation?

        "z.B. morgen" used to become "z.B. Morgen", "bzw. wir" "bzw. Wir" and "usw.
        das" "usw. Das": a period before a space always counted as a sentence end. The
        window path asks the same question when it reads the text before the caret
        (main.Presenter.start_info).
        """
        stripped = text.rstrip(" \t")
        if not stripped or stripped[-1] not in ".!?\n":
            return False
        if stripped[-1] == "\n" and self.language == "de":
            # Letter salutation: after "Hallo Frau Weber," the text continues in lowercase.
            return not stripped.rstrip(" \t\r\n").endswith(",")
        if stripped[-1] != ".":
            return True
        if _DATE_END.search(stripped) or (self.language == "de" and _ORDINAL_END.search(stripped)):
            return False
        m = _FINAL_WORD.search(stripped[:-1])
        if m is None:
            return True
        word = m.group()
        # A single letter is an initial ("z.B.", "J.R.R.").
        return not (len(word) == 1 or self._is_abbreviation(word))

    def _abbreviation_end(self) -> bool:
        """Does the period follow an abbreviation? Then no sentence starts."""
        if self.decoder.O[-1] != ".":
            return False
        return not self.is_sentence_end("".join(self.decoder.O[-40:]))

    # ------------------------------------------------------------ Local AI

    # Bounds for what the model may show. Autofill: share of the consistent
    # probability mass (playground default; research/curve.py: 0.5 -> ~75 % right
    # after one letter). Card without prefix: the same bound as mora's own card.
    AI_COMPLETE_MIN = 0.5
    # Next-word card from the model: 0.5 instead of 0.6 saves 0.4 points more on clean
    # text for one more wrong card per 100 words (eval/predict_sim.py, with word-by-word Tab).
    AI_CARD_MIN = 0.5
    # Tab takes the whole card, every word of a phrase at once (user, 24 October);
    # MORA_TAB_WORDS=1: word by word, as from 19 October.
    TAB_WORD_BY_WORD = os.environ.get("MORA_TAB_WORDS", "0") == "1"
    # Typo-tolerant autofill (mora/ai/suggest.py); MORA_TYPO_TOLERANT=0 = exact prefix only.
    AI_TYPO_TOLERANT = os.environ.get("MORA_TYPO_TOLERANT", "1") != "0"
    # Exact completion: the model spells the word being typed (mora/ai/complete.py);
    # MORA_EXACT=0 = the lexicon estimate (suggest.offer) as before.
    # Per language (eval/autofill_e2e.py, real time, 40 sentences): German 15.4 -> 17.7 %
    # keys saved and 40.6 -> 21.8 wrong cards per 100 words; English 34.7 -> 32.6 % saved
    # for 48.5 -> 39.6 wrong cards - its words are mostly one token, the old way is fast
    # and good there. MORA_EXACT=1/0 switches both.
    AI_EXACT_LANGS = ({"de", "en"} if os.environ.get("MORA_EXACT") == "1" else
                      set() if os.environ.get("MORA_EXACT") == "0" else {"de"})
    # Display bound per language (eval/exact_sim.py): German 0.45 = 37 % keys saved and
    # 24 wrong cards per 100 words (lexicon estimate: 26 % / 45); English 0.55 = better on
    # both counts than before (41 % / 22.5 against 40 % / 26.6), 0.45 had more wrong cards.
    AI_EXACT_MIN = {"de": 0.45, "en": 0.55}
    PHRASE_ASK_MIN = 0.7
    # The card before the first letter from the exact completion (whole words) where it
    # runs. MORA_CARD_EXACT=0: the first-piece estimate (Scorer.words) as before.
    AI_CARD_EXACT = os.environ.get("MORA_CARD_EXACT", "1") != "0"
    AI_CARD_MIN_LANG: dict = {}
    # A card this sure has the distribution after its word computed ahead (LocalAI.request_spec).
    AI_SPEC_MIN = 0.5
    # Display bounds from three typed letters on (exact / near answer); MORA_LATE_BOUNDS=0: off.
    AI_LATE_BOUNDS = os.environ.get("MORA_LATE_BOUNDS", "1") != "0"
    AI_EXACT_LATE = 0.02
    AI_NEAR_LATE = 0.3
    # German word corrections from the model too (eval/local_ai_bench.py --lang de).
    AI_CORRECT_DE = os.environ.get("MORA_AI_CORRECT_DE", "1") == "1"
    _AI_WORD = re.compile(r"([A-Za-zÄÖÜäöüß]+)$")
    _AI_NOT_BEFORE = "@/\\._-:'\u2019#$%&"

    def ai_attach(self, ai) -> None:
        """Connect the local model; it learns the user's own words. English only until
        26 October - from before the German model existed: German completion then
        dropped every own word outside dict_de (a lexicon veto) and never preferred
        the words someone really uses (eval/learning_curve.py)."""
        self.ai = ai
        if ai is None:
            return
        previous = self.personal.on_trie_change

        def changed():
            if previous is not None:
                previous()
            self._ai_sync_personal()

        self.personal.on_trie_change = changed
        self._ai_sync_personal()

    def _ai_sync_personal(self) -> None:
        if self.ai is None or not hasattr(self.ai, "update_personal"):
            return
        from mora.engine.personal import ADMIT_COUNT, DICTIONARY_COUNT
        p = self.personal
        words = {w: c for w, c in p.counts.items() if c >= ADMIT_COUNT}
        for w in p.dictionary:
            words[w] = max(words.get(w, 0.0), DICTIONARY_COUNT)
        self.ai.update_personal(words)

    def _ai_own(self, word: str) -> bool:
        from mora.engine.personal import ADMIT_COUNT
        p = self.personal
        return (word in p.dictionary or word.lower() in p.dictionary
                or p.counts.get(word, 0.0) >= ADMIT_COUNT or p.counts.get(word.lower(), 0.0) >= ADMIT_COUNT)

    # Self-tuning display bound: the lowest confidence tenth from which the model's
    # offers were right at least AI_TARGET of the time, with enough evidence. Until
    # then the measured default. Learned per user, from counts only.
    # A model correction is applied only while at most this many characters follow
    # the word (the separator plus two keys): beyond that it would reach back.
    AI_TRAIL_MAX = 3
    # 0.65 since the honest count (24 October, eval/autofill_e2e.py, 40 sentences, keys
    # saved / wrong cards per 100 words): English 33.3 / 39.8 (0.75: 31.7 / 29.0), with 5 %
    # typos 28.4 / 38.2 (0.75: 25.0 / 22.5, the bound climbed to 0.8), German 23.9 / 27.2.
    # The user would rather see more cards, some wrong, than too few.
    AI_TARGET = 0.65
    AI_EVIDENCE = 25

    def ai_threshold(self) -> float:
        st = self.stats
        best = None
        for k in range(9, 2, -1):           # never below 0.3
            shown = sum(st.get(f"ai_p{j}", 0.0) for j in range(k, 10))
            ok = sum(st.get(f"ai_p{j}_ok", 0.0) for j in range(k, 10))
            if shown < self.AI_EVIDENCE:
                continue
            if ok / shown >= self.AI_TARGET:
                best = k / 10
            else:
                break
        return best if best is not None else self.AI_COMPLETE_MIN

    def ai_threshold_exact(self) -> float:
        b = self.ai_threshold()
        return self.AI_EXACT_MIN.get(self.language, 0.5) if b == self.AI_COMPLETE_MIN else b

    def _ai_on(self) -> bool:
        # Each language has its own local model (English: mora-360m, German: mora-v2).
        return (self.ai is not None and self.ai.ready and getattr(self.ai, "lang", "en") == self.language
                and self._get("local_ai") is not False)

    def ai_screen(self) -> str:
        """Everything typed in this field since the last hard reset (as far as kept)."""
        return self._ai_prev + self.decoder.context_prefix + self.decoder.text

    def _ai_keep(self, text: str) -> None:
        keep = 2000
        if len(text) > keep:
            self._ai_cut += len(text) - keep
            text = text[-keep:]
        self._ai_prev = text

    def _ai_boundary(self, screen_before: str, ch: str) -> None:
        """A word was just finished by `ch`: ask the model about it (asynchronously)."""
        if self.language != "en" and not self.AI_CORRECT_DE:
            return      # German: corrections stay with mora's rules (compounds the lexicon lacks)
        m = self._AI_WORD.search(screen_before)
        if m is None:
            return
        typed, start = m.group(1), m.start(1)
        if len(typed) < 2 or (typed.isupper() and len(typed) > 1):
            return                      # single letters and acronyms
        prev = screen_before[start - 1:start]
        if prev and (prev.isalnum() or prev in self._AI_NOT_BEFORE):
            return                      # part of an address, a number or a contraction
        if ch in "@/\\-_'\u2019" or (ch == "." and self._is_abbreviation(typed)):
            return
        if (start == len(self._ai_prev) + len(self.decoder.context_prefix)
                and self.decoder.unsafe_first):
            return                      # may continue a word that was there before
        if self._ai_own(typed):
            return                      # the user's own word: learned from typing or added
        lex = getattr(self.ai, "lex", None)
        if not screen_before[:start].strip() and lex is not None and lex.known(typed):
            return                      # first word of the field: no context to judge by ("Er" -> "Der")
        if (self.language == "en" and typed[:1].isupper()
                and screen_before[:start].rstrip()[-1:] not in ("", ".", "!", "?", ":", '"')):
            return                      # a capital mid-sentence is the user's: a name or brand (Ikea, Aoife)
        # (German capitalises every noun: there the model sees them, in their spelling)
        self.ai.request_correct({"gen": self._ai_gen, "abs": self._ai_cut + start, "typed": typed,
                                 "ctx": screen_before[:start].rstrip(), "base": self._ai_cut,
                                 "cookie": self.ai_cookie})

    def _ai_sentence(self, start: int, sentence: str) -> None:
        """A sentence was finished: ask for the sentence check (asynchronously)."""
        if not self._ai_on() or self._get("sentence_check") is False or self.language != "en":
            return
        if not hasattr(self.ai, "request_sentence"):
            return
        lead = len(sentence) - len(sentence.lstrip())
        text = sentence.strip()
        if len(text.split()) < 3 or "@" in text or "://" in text:
            return
        self.ai.request_sentence({"gen": self._ai_gen, "abs": start + lead, "text": text,
                                  "cookie": self.ai_cookie})

    def ai_sentence_apply(self, job: dict, fixed: str, max_back: int = 80) -> list[tuple]:
        """Apply a checked sentence if it is still exactly on screen.

        Only the changed region is replaced; everything typed after it is typed
        again, so the hook calls this only in a typing pause.
        """
        if job.get("gen") != self._ai_gen:
            return []
        screen = self.ai_screen()
        text = job["text"]
        i = job["abs"] - self._ai_cut
        if i < 0 or screen[i:i + len(text)] != text:
            return []
        if not self._fix_case():
            fixed = keep_case(text, fixed)
            if fixed == text:
                return []
        a = 0
        while a < min(len(text), len(fixed)) and text[a] == fixed[a]:
            a += 1
        b = 0
        while b < min(len(text), len(fixed)) - a and text[-1 - b] == fixed[-1 - b]:
            b += 1
        region_start = i + a
        old_end = i + len(text) - b
        new_region = fixed[a:len(fixed) - b]
        back = len(screen) - region_start
        if back > max_back:
            return []
        o_start = len(self._ai_prev) + len(self.decoder.context_prefix)
        if region_start >= o_start:
            o_a = region_start - o_start
            action = self._apply(Edit(o_a, old_end - o_start, new_region, 1.0), self.decoder.text, virtual=0)
        elif old_end <= len(self._ai_prev):
            action = ("edit", back, new_region + screen[old_end:])
            self._ai_prev = self._ai_prev[:region_start] + new_region + self._ai_prev[old_end:]
        else:
            return []
        self.stats["edits_sentence"] = self.stats.get("edits_sentence", 0.0) + 1
        return [action]

    def ai_apply(self, job: dict, best: str) -> list[tuple]:
        """Apply a correction from the model if the word is still exactly there."""
        if job.get("gen") != self._ai_gen:
            return []
        dec = self.decoder
        screen = self.ai_screen()
        typed = job["typed"]
        i = job["abs"] - self._ai_cut
        end = i + len(typed)
        if screen[i:end] != typed:
            # mora corrected the word itself in the meantime. A different WORD may be
            # overruled; casing, apostrophes and contractions are rules and stay.
            own = self._ai_mora.get(job["abs"])
            if (own is None or own[0] != typed or not own[1].isalpha()
                    or own[1].lower() == typed.lower() or own[1].lower() == best.lower()):
                return []
            typed = own[1]
            end = i + len(typed)
            if screen[i:end] != typed:
                return []
            if typed[:1].isupper():
                best = best[:1].upper() + best[1:]
        if i < 0 or end >= len(screen) or is_word_char(screen[end]):
            return []
        if len(screen) - end > self.AI_TRAIL_MAX:
            # Typed on too far: replacing the word now means reaching back into the
            # line, and the caret visibly jumps (tester, 17 October). Too late is
            # dropped - the shortcut revision still catches it.
            self.stats["ai_late"] = self.stats.get("ai_late", 0.0) + 1
            return []
        if not self._fix_case():
            best = follow_case(typed, best)
            if best == typed:
                return []
        if any(a.lower() == typed.lower() and b.lower() == best.lower() for a, b in self._rejected):
            return []
        if self.personal.undo_count(typed, best) or self.personal.undo_count(typed.lower(), best.lower()):
            return []                   # undone once with Ctrl+Z: never again (persisted)
        o_start = len(self._ai_prev) + len(dec.context_prefix)
        if i >= o_start:
            o_a = i - o_start
            action = self._apply(Edit(o_a, o_a + len(typed), best, 1.0), dec.text, virtual=0)
        elif end <= len(self._ai_prev):
            # The word belongs to an earlier sentence: the decoder no longer holds it.
            action = ("edit", len(screen) - i, best + screen[end:])
            self._ai_prev = self._ai_prev[:i] + best + self._ai_prev[end:]
        else:
            return []
        self._ai_mora.pop(job["abs"], None)
        self.stats["edits_ai"] = self.stats.get("edits_ai", 0.0) + 1
        return [action]

    # The user's own phrase beats the model: at a word start from 0.5, while typing
    # from 0.4 if it starts with the typed letters (eval/predict_sim.py --memory).
    OWN_CARD = 0.5
    OWN_WORD = 0.4

    def _own_phrase(self, before: str, typed: str) -> Optional[Suggestion]:
        mem = getattr(self.ai, "phrases", None)
        if mem is None or not self._get("learn_phrases"):
            return None
        got = mem.predict(before)
        if got is None or not got[0][:1].isalpha():
            return None
        word, p = got[0], got[1]
        if typed:
            if p < self.OWN_WORD or len(word) <= len(typed) or not word.lower().startswith(typed.lower()):
                return None
            form = typed + word[len(typed):]
        else:
            if p < self.OWN_CARD:
                return None
            form = word
        form += mem.continuation(before, word)
        cur = self.decoder.current
        if cur is not None and cur.form == form and cur.typed == typed:
            return cur
        return Suggestion(form, typed, form[len(typed):], False, p)

    # MORA_AI_CALIBRATE=1: every model card is shown, whatever its confidence - for
    # eval/autofill_e2e.py --noaccept --log, whose log eval/autofill_replay.py replays.
    AI_CALIBRATE = os.environ.get("MORA_AI_CALIBRATE") == "1"

    def _ai_suggestion(self) -> Optional[Suggestion]:
        """The model's card, and where it came from (self._ai_last: (card, kind))."""
        self._ai_kind = None
        sug = self._ai_suggestion_body()
        self._ai_last = (sug, self._ai_kind) if sug is not None else None
        return sug

    def _ai_suggestion_body(self) -> Optional[Suggestion]:
        screen = self.ai_screen()
        m = self._AI_WORD.search(screen)
        if m is not None:
            typed = m.group(1)
            ctx = screen[:m.start(1)].rstrip()
            if m.start(1) and not screen[m.start(1) - 1].isspace() and screen[m.start(1) - 1] not in "\"(":
                return None             # inside an address, a number or a contraction
        elif screen.endswith(" ") and not self._last_key_was_edit:
            typed, ctx = "", screen.rstrip()
        else:
            return None
        if not ctx and not typed:
            return None
        own = self._own_phrase(screen[:len(screen) - len(typed)] if typed else screen, typed)
        if own is not None:
            self._ai_kind = "own"
            return own
        sc = self.ai.scorer(ctx)
        if sc is None:
            self.ai.request_dist(ctx)
            self._ai_pending = True
            return None
        exact_on = self.language in self.AI_EXACT_LANGS
        use_exact = bool(typed) and exact_on and hasattr(self.ai, "completion_near")
        if not typed and exact_on and hasattr(self.ai, "request_complete"):
            # right after the space: every likely next word spelled out once, so the
            # first letters are answered at once (completion_near filters it)
            self.ai.request_complete(ctx, "")
        # The endings of the likely words, from the context (Scorer.sub): asked in the
        # background; the card is refined in place when the answer is there. Not with the
        # exact completion: it spells the words itself, and these jobs only held up the
        # worker in front of it.
        if not exact_on and hasattr(self.ai, "request_sub") and hasattr(sc, "sub_wanted"):
            firsts = sc.sub_wanted(typed, 2) if typed else [
                t for t, _ in sorted(sc.tok.items(), key=lambda x: -x[1]) if len(t) >= 3][:3]
            firsts = [(t, typed if t == typed.lower() else getattr(sc, "spelled", {}).get(t, t))
                      for t in firsts if t not in sc.sub]
            if typed and hasattr(sc, "exact_wanted_prefix"):
                # the forms of the stem, scored exactly in the context ("ich geh" -> "gehe")
                firsts += ["=" + w for w in sc.exact_wanted_prefix(typed, 10)]
            if firsts:
                self.ai.request_sub(ctx, firsts)
        fixes = False
        exact = None
        if use_exact:
            # The model spells the word itself (mora/ai/complete.py): German 26 -> 37 %
            # keys saved and half the wrong cards against the lexicon estimate.
            mem = getattr(self.ai, "phrases", None)
            habit = (mem.candidates(screen[:len(screen) - len(typed)])
                     if mem is not None and self._get("learn_phrases") and hasattr(mem, "candidates") else None)
            exact, is_exact = (self.ai.completion_near(ctx, typed, habit=habit) if habit
                               else self.ai.completion_near(ctx, typed))
            if not is_exact:
                # computed in the background; meanwhile the answer for a shorter start,
                # cut to the words that still fit (completion_near)
                self.ai.request_complete(ctx, typed)
                self._ai_pending = True
            if exact is None:
                # nothing yet: the card on screen stays if it still fits the letters
                cur = self.decoder.current
                if (cur is not None and cur.typed and len(cur.form) > len(typed)
                        and cur.form.lower().startswith(typed.lower())):
                    form = typed + cur.form[len(typed):]
                    if cur.form[:1].isupper() and form[:1].islower():
                        form = form[:1].upper() + form[1:]      # a noun stays a noun
                    self._ai_kind = "kept"
                    if form == cur.form and cur.typed == typed:
                        return cur
                    return Suggestion(form, typed, form[len(typed):], form[:len(typed)] != typed, cur.p)
                return None
            exact = [(w, p) for w, p in exact if self.ai.lex is None or self.ai.lex.known(w)]
        if exact:
            word, p = exact[0]
            self._ai_kind = "exact" if is_exact else "near"
            bound = self.ai_threshold_exact()
            if (self.AI_LATE_BOUNDS and len(typed) >= 3
                    and bound == self.AI_EXACT_MIN.get(self.language, 0.5)):
                # From three letters on the spelled-out top word is right far more often
                # than its p says (typed word and pruned mass count against it): exact
                # p < 0.1 was right 94 % of the time (eval/autofill_replay.py, German,
                # real time). German 27.1 -> 33.2 % keys saved in the replay, wrong
                # cards 15.2 -> 19.7 per 100 words.
                bound = self.AI_EXACT_LATE if is_exact else self.AI_NEAR_LATE
            if p < bound and not self.AI_CALIBRATE:
                return None
        elif typed and self.AI_TYPO_TOLERANT and getattr(self.ai, "channel", None) is not None:
            # Typo-tolerant: "recie" still offers "receive" (mora/ai/suggest.py).
            from mora.ai import suggest
            # Its confidence is spread over more candidates than the exact completion's,
            # so its own bound applies until real use has tuned one (ai_threshold).
            bound = self.ai_threshold()
            got = suggest.offer(sc, typed, self.ai.channel, self.ai.lex,
                                bound=0.0 if self.AI_CALIBRATE else
                                None if bound == self.AI_COMPLETE_MIN else bound)
            # after an exact answer without any word, only a typo repair is left to offer
            if got is None or (exact is not None and not got[2]):
                return None
            word, p, fixes = got
            self._ai_kind = "fix" if fixes else "typo"
        elif typed:
            options = sc.complete(typed, n=1)
            if not options or (options[0][1] < self.ai_threshold() and not self.AI_CALIBRATE):
                return None
            word, p = options[0]
            self._ai_kind = "lex"
        else:
            spelled = None
            if exact_on and self.AI_CARD_EXACT and hasattr(self.ai, "completion_near"):
                # the word start spelled out by the model (whole words, their end included):
                # a first piece alone ("Wer") is no word yet
                got, _ = self.ai.completion_near(ctx, "")
                spelled = [(w, q) for w, q in (got or []) if self.ai.lex is None or self.ai.lex.known(w)]
            if spelled:
                word, p = spelled[0]
                self._ai_kind = "card_exact"
            else:
                options = sc.words()
                if not options:
                    return None
                word, p = options[0][0], math.exp(options[0][1])
                self._ai_kind = "card"
            if p < self.AI_CARD_MIN_LANG.get(self.language, self.AI_CARD_MIN) and not self.AI_CALIBRATE:
                return None
        # The usual spelling: German nouns are capitalised ("ter" -> "Termin").
        usual = getattr(getattr(self.ai, "lex", None), "case", {}).get(word, word)
        if fixes:
            form = usual[:1].upper() + usual[1:] if typed[:1].isupper() else usual
        else:
            form = typed + usual[len(typed):] if typed else usual
            if usual[:1].isupper() and form[:1].islower():
                form = form[:1].upper() + form[1:]
            if len(form) <= len(typed):
                return None
        if not typed and (not ctx or ctx[-1] in ".!?\n:"):
            form = form[:1].upper() + form[1:]          # a sentence start
        # A whole phrase when the model is sure of the next words too ("forward to
        # hearing from you"). Computed in the background; shown once it is there.
        if hasattr(self.ai, "phrase_for"):
            after = (ctx + " " + form) if ctx else form
            more = self.ai.phrase_for(after)
            # with the exact completion, a phrase is asked only for a sure card: each one
            # holds the worker ~200 ms (8 tokens one by one) while letters wait
            if more is None and (not use_exact or p >= self.PHRASE_ASK_MIN):
                self.ai.request_phrase(after)
            elif more:
                form += more
            if p >= self.AI_SPEC_MIN and hasattr(self.ai, "request_spec"):
                # the next word's distribution while this one is still typed (idle time only)
                self.ai.request_spec(after, complete=exact_on)
        cur = self.decoder.current
        if cur is not None and cur.form == form and cur.typed == typed:
            return cur            # unchanged: same object, nothing to redraw, Tab stays valid
        return Suggestion(form, typed, form[len(typed):], form[:len(typed)] != typed, p)

    # ------------------------------------------------- the card's spelling

    # The model's casing counts from this margin on (log: e^0.5 = 1.6 times likelier).
    # mora-de2 on 45 German contexts (2026-10-22): every split above 1.0 was right
    # ("wir gehen heute essen", "wir treffen uns morgen", "ich habe Fragen"); between
    # 0.5 and 1.0 two of three ("z.B. morgen" -0.85 and "zuhause" -0.9 right, "bis
    # Morgen" +0.74 wrong - which the lexicon's "Morgen" says as well). Below 0.5 the
    # model hesitates and the lexicon decides ("die Info" +0.4, "er hat recht" -0.1).
    CARD_MODEL_CASE = 0.5

    def card_spelling(self, before: str, typed: str, word: str,
                      model_case: Optional[float] = None) -> str:
        """The final spelling of a suggested word - the one the autocorrection would
        not touch afterwards.

        The card used to take the lexicon's most frequent casing ("Essen" after "wir
        gehen heute", "laufen" after "beim") and the typed letters as they were
        ("vielen" at the start of a message). After Tab the word is fixed
        (`accept` -> `o_fixed`), so nothing repaired it any more. The same rules as
        the correction, in its order:

        1. a spelling, not a choice: names with an inner capital, abbreviations,
           weekdays and months, the English "I" (`decoder._mandatory_form`);
        2. a sentence start (`is_sentence_end`, the certain start of a field);
        3. a capital the user typed is their will ("Ess" -> "Essen" mid-sentence);
        4. German: grammar where it is clear (`grammar.factor`, the factor four of
           `decoder._case_by_grammar`) - a verb form after a modal stays lowercase,
           a noun after an unambiguous article word is capitalised. An infinitive
           only becomes a noun after an article word that cannot be anything else
           ("beim Laufen", not "das machen": the correction waits for the next word
           there, the card cannot);
        5. German: the model's own casing in this context (`model_case`, from the
           exact completion), when it is clear;
        6. otherwise the word as it came (lexicon frequency, the lattice's choice).

        Only the first letter changes; the letters inside the word are the lexicon's
        or the user's.
        """
        if not word or not word[:1].isalpha():
            return word
        dec = self.decoder
        low = word[:1].lower() + word[1:]
        up = word[:1].upper() + word[1:]
        # 1. spelling
        if self._english_in_play() and word.lower() in self._PRONOUN_I:
            return "I" + word[1:]
        mandatory = dec._mandatory_form(low) if dec.grammar is not None else None
        if mandatory is not None and mandatory.lower() == word.lower():
            return mandatory
        # 2. sentence start
        if (before.strip() and self.is_sentence_end(before)) or (not before.strip() and dec.start_certain):
            return up
        # 3. the user's capital
        if typed[:1].isupper():
            return up
        if self.language != "de" or dec.grammar is None or not word.isalpha():
            return word
        # 4. grammar
        g = dec.grammar
        context = before if before.endswith(" ") else before + " "
        both = {f for f, _ in self.lexicon.forms_of(word.lower())}
        if low in both and up in both:
            f_low, f_up = g.factor(context, low), g.factor(context, up)
            if f_low >= 4.0 * f_up and low.lower() in g.forms:
                return low
            if f_up >= 4.0 * f_low and g.may_capitalise(context, low):
                after_article = getattr(g, "_after_article", None)
                if low.lower() not in g.lemmas or (after_article is not None and after_article(context)):
                    return up
        # 5. the model
        if model_case is not None:
            if model_case >= self.CARD_MODEL_CASE:
                return up
            if model_case <= -self.CARD_MODEL_CASE and low in both:
                return low
        return word

    def _spelled(self, sug, previous):
        """`sug` with the first word in its final spelling (`card_spelling`); the
        card already on screen if that is the same."""
        if sug is None:
            return None
        m = _WORD.match(sug.form)
        if m is None:
            return sug
        word = m.group()
        typed = sug.typed
        if not self._fix_case():
            # The writer's casing: the typed prefix stays as typed, the word follows it
            # ("mon" -> "montag", not "Montag"); a card without prefix stays as it is.
            if not typed:
                return sug
            form = follow_case(typed, word)
            form = typed + form[len(typed):] if form[:len(typed)].lower() == typed.lower() else form
            form += sug.form[len(word):]
            if form == sug.form:
                return sug
            if previous is not None and previous.form == form and previous.typed == typed:
                return previous
            return Suggestion(form, typed, form[len(typed):], form[:len(typed)] != typed, sug.p)
        screen = self.ai_screen()
        before = screen[:len(screen) - len(typed)] if typed else screen
        model_case = None
        case_of = getattr(self.ai, "case_of", None) if self.ai is not None else None
        # Without any text before it the model reads a field start into it ("Vielen"
        # after "Hallo Anna," + Enter): there the certain start decides, not the model.
        if case_of is not None and self.language == "de" and before.strip():
            model_case = case_of(before.rstrip(), word)
        final = self.card_spelling(before, typed, word, model_case)
        if final == word:
            return sug
        form = final + sug.form[len(word):]
        if previous is not None and previous.form == form and previous.typed == typed:
            return previous
        return Suggestion(form, typed, form[len(typed):], form[:len(typed)] != typed, sug.p)

    def suggestion_actions(self, ch: str) -> list[tuple]:
        """Compute optional UI work after the physical key has been delivered."""
        dec = self.decoder
        actions = []
        previous = dec.current
        ai_on = bool(self._get("autofill")) and self._ai_on() and (is_word_char(ch) or ch == " ")
        self._ai_pending = False
        # Every card in its final spelling, whatever its source (`card_spelling`).
        ai_sug = self._spelled(self._ai_suggestion(), previous) if ai_on else None
        if ai_on and ai_sug is None and self._ai_pending:
            # The model's answer for this context is a few ms away: show nothing yet
            # instead of mora's own guess, which then flipped to the model's (flicker).
            # Without a confident model offer, mora's own suggestion still comes.
            dec.current = None
            actions.append(("suggest", None))
        elif ai_sug is not None:
            dec.current = ai_sug
            self.stats["offers"] += 1
            if ai_sug.typed:
                if self._word_offer is None:
                    self._word_offer = (ai_sug.form, len(ai_sug.typed), ai_sug.p)
                    self._word_offer_ai = True
            else:
                self._card_offer = (ai_sug.form, ai_sug.p)
            actions.append(("suggest", ai_sug))
        elif bool(self._get("autofill")) and (is_word_char(ch)):
            # A fixed phrase beats the decoder; a merely likely continuation yields to it.
            # Otherwise a key like "guten" would displace the better word suggestion.
            sug = self._phrase_suggestion()
            if sug is None or sug.p < FIXED_PHRASE:
                from_lattice = dec.suggest(int(self._get("min_prefix") or DEFAULTS["min_prefix"]))
                if from_lattice is not None:
                    sug = from_lattice
                elif sug is not None:
                    dec.current = sug
            sug = self._spelled(sug, previous)
            dec.current = sug
            if sug is not None:
                self.stats["offers"] += 1
                if self._word_offer is None and sug.typed:
                    self._word_offer = (sug.form, len(sug.typed), sug.p)
            actions.append(("suggest", sug))
        elif bool(self._get("autofill")) and ch == " ":
            sug = self._phrase_suggestion()
            if sug is not None and sug.p < CARD_WITHOUT_PREFIX:
                sug = None
            if sug is None and not self._last_key_was_edit:
                sug = dec.suggest_next()
            # ONE bound for everything that appears without a typed prefix - from the
            # phrase list or from the n-grams alike. Otherwise a line could skip the
            # computation with 0.98, which `phrases_*.tsv` implied wherever the third
            # column was missing. That produced the "next word" card "meantime" after "in
            # the" (0.2 % in the corpus), "way" after "by the" (0.8 %) and "honest" after
            # "to be" (0.8 %): a larger block popping up mid-typing that was usually wrong
            # (35 % hits).
            #
            # The card without prefix is the most expensive display there is: it appears
            # unannounced and carries a whole word. So it must be not only worthwhile but
            # probably RIGHT - which means the same bound for both sources.
            if sug is not None and sug.typed == "" and not sug.replaces:
                if sug.p < CARD_WITHOUT_PREFIX:
                    sug = None
            sug = self._spelled(sug, previous)
            dec.current = sug
            if sug is not None:
                self.stats["offers"] += 1
                # This card claims the next word. It is scored at the next word end
                # (_score_offer); before that it was part of no observation at all, although
                # it is the most expensive display there is.
                if sug.typed == "":
                    self._card_offer = (sug.form, sug.p)
            actions.append(("suggest", sug))
        else:
            dec.current = None
            actions.append(("suggest", None))
        return actions

    def _phrase_suggestion(self) -> Optional[Suggestion]:
        dec = self.decoder
        text = dec.context_prefix + dec.text
        if text and is_word_char(text[-1]):
            partial = re.search(r"[^\W\d_]+(?:['’][^\W\d_]+)*$", text)
            if partial is None:
                return None
            typed = partial.group()
            before = text[:partial.start()]
        else:
            typed, before = "", text
        found = continuation(self.language, before, typed)
        if found is None:
            return None
        form, sure = found
        if not form.lower().startswith(typed.lower()) or len(form) <= len(typed):
            return None
        if dec.grammar and dec.grammar.factor(before, form) < 0.01:
            return None
        # An uncertain key must pay off: expected saving (confidence times saved
        # keystrokes) against the same threshold as any other suggestion. "guten
        # Morgen" and "viel Erfolg" stay possible without pushing in on every "guten".
        if sure < FIXED_PHRASE:
            if sure * (len(form) - len(typed) - 1) < self._show_cost():
                return None
        suggestion = Suggestion(form, typed, form[len(typed):],
                                bool(typed and form[:len(typed)] != typed), sure)
        dec.current = suggestion
        return suggestion

    # ------------------------------------------------- uncertain words

    def uncertain_words(self, limit: int = 40) -> list["UnsureWord"]:
        """Words in the shadow buffer the system is not sure about.

        For the underline in the UI. Each word comes with its reason and - if there
        is one - a correction suggestion. Only words with `correction is None` are
        underlined: if there is a correction, the correction does its job.

        Three things this list deliberately does NOT contain:

        * the word at the end of the text. It is being typed, and "unknown" there is
          only a statement about typing speed.
        * words the spell checker has not answered yet. It answers asynchronously
          (`spelling_win.py`); the first question always returns `None`. Better to
          claim nothing than too early.
        * everything the lexicon knows - including words the user added and what the
          personal model learned.

        Positions are indices into `decoder.text`. `from_end` is the same position
        counted from the end of the text and the more robust anchor: the caret is at
        the end, and what lies before it no longer moves.
        """
        dec = self.decoder
        text = dec.text
        output_value: list[UnsureWord] = []
        for m in _WORD.finditer(text):
            word = m.group()
            if m.end() >= len(text):
                continue
            if len(word) < 2 or not word[:1].isalpha():
                continue
            if word.lower() in self._ignored:
                continue
            if self.lexicon.is_known(word):
                continue
            reason, correction = "unbekannt", None
            if self.spelling is not None:
                result = self.spelling.lookup(word)
                if result is None:
                    continue
                if result.correct:
                    continue
                reason = "rechtschreibung"
                correction = result.replacement or (
                    result.suggestions[0] if result.suggestions else None)
                if correction is not None and not self._allow_edit(word, correction, m.start()):
                    # The engine would not apply this suggestion anyway - so it is no reason to
                    # skip the mark either.
                    correction = None
            output_value.append(UnsureWord(word, m.start(), m.end(), len(text) - m.end(),
                                  reason, correction))
            if len(output_value) >= limit:
                break
        return output_value

    def add_to_dictionary(self, word: str) -> bool:
        """Add permanently. Afterwards neither underlined nor corrected."""
        if not word or not self.personal.add_word(word):
            return False
        self._ignored.discard(word.lower())
        self.lm.invalidate()
        self.personal.save(self.channel.to_json(), self.recent.export_prefix())
        return True

    def remove_from_dictionary(self, word: str) -> bool:
        """Remove an added word (managed in the tools window)."""
        if not self.personal.remove_word(word):
            return False
        self.lm.invalidate()
        return True

    def dictionary_words(self) -> list[str]:
        return self.personal.own_words()

    def ignore_word(self, word: str) -> None:
        """Ignore for this session only. Nothing is written."""
        if word:
            self._ignored.add(word.lower())

    def _allow_edit(self, typed: str, target: str, offset: int, ranked: bool = False) -> bool:
        dec = self.decoder
        before = dec.text[:offset]
        # Initials and one-letter abbreviations stay: "z. B. hier" used to become "z.
        # Ab. Hier", "o.ä." a "so.ä." and "H. Meier" an "Oh. Meier". The whole region
        # including the character after it is checked - otherwise the engine dodges to
        # the next larger piece ("o" forbidden, "ist o." allowed).
        after = dec.text[offset + len(typed):offset + len(typed) + 1]
        if _INITIAL.findall(typed + after) != _INITIAL.findall(target + after):
            return False
        # Only LOSING a capital is forbidden, not gaining one. With "!=" instead of "<"
        # this line blocked the most frequent German correction of all - "das ist ein
        # haus." -> "Haus." has zero capitals before and one after (correction de
        # 91.2 -> 85.8 % with the wrong operator). "Hnd." -> "Hand." stays allowed too;
        # both sides have one.
        if len(_ABBREVIATION.findall(target + after)) < len(_ABBREVIATION.findall(typed + after)):
            return False
        grammar = dec.grammar
        allows_edit = getattr(grammar, "allows_edit", None)
        if allows_edit and not allows_edit(typed, target):
            return False
        if self._english_progressive_capital(typed, target, before):
            return False
        if not typed.isalpha():
            old_words = list(re.finditer(r"[^\W\d_]+", typed))
            new_words = re.findall(r"[^\W\d_]+", target)
            if _SPLIT_BLOCK and len(_WORD.findall(target)) > len(_WORD.findall(typed)):
                # A known word is being split. With punctuation in the region the edit bypassed
                # the single-word check: "Kannst du das Fenster zumachen," became "zu machen,"
                # after a while of typing - "zu" was in the current text. Only an unknown word
                # may be split ("vorallem" -> "vor allem").
                new_value = {w.lower() for w in new_words}
                for old in old_words:
                    w = old.group()
                    if w.lower() not in new_value and (self.lexicon.is_known(w)
                                                 or self.lexicon.is_known(w.lower())):
                        return False
        if self.spelling is not None and not typed.isalpha():
            if len(old_words) == len(new_words):
                for old, new in zip(old_words, new_words):
                    if old.group() != new and not self._allow_edit(old.group(), new, offset + old.start()):
                        return False
        if grammar:
            # Capitalising mid-sentence is blocked where the language recognises the word
            # as something else. Without this question frequency alone decided, and "Dem
            # stimme ich zu" became "Dem Stimme ich zu" - "Stimme" is more frequent as a
            # noun than as the verb form. Checked per word: the region can span several
            # ("mal in" -> "Mal in").
            forbidden = getattr(grammar, "forbids_capital", None)
            if forbidden is not None and target.lower() == typed.lower():
                alt = list(_WORD.finditer(typed))
                new_value = list(_WORD.finditer(target))
                if len(alt) == len(new_value):
                    rest = dec.text[offset + len(typed):]
                    back_ = _following_character(rest)
                    for i, (a, b) in enumerate(zip(alt, new_value)):
                        # What comes AFTER it decides too: "wie du diese lösen KANNST" is no noun, and
                        # while nothing stands there yet, the word class is open.
                        after = alt[i + 1].group() if i + 1 < len(alt) else back_
                        if (a.group()[:1].islower() and b.group()[:1].isupper()
                                and offset + a.start() > 0
                                and forbidden(dec.context_prefix + before + typed[:a.start()],
                                             a.group(), after)):
                            return False
            if typed.isalpha() and target.lower() != typed.lower():
                if grammar.protects(dec.context_prefix + before, typed) or grammar.factor(dec.context_prefix + before, target) < 0.01:
                    return False
            if target.count(",") > typed.count(","):
                proposed = before + target + dec.text[offset + len(typed):]
                for i, ch in enumerate(target):
                    if ch == "," and not grammar.comma_allowed(proposed, offset + i):
                        return False
        if self.spelling is None or not typed.isalpha():
            return True
        if (typed.lower() != target.lower()
                and mixed_language.is_loanword(typed, self.lexicon.is_known(typed)
                                              or self.lexicon.is_known(typed.lower()),
                                              self._loanwords())):
            # A loanword from the other project language. The de-DE checker does not know
            # "translate" and suggested "tran Slate"; the en-US checker split "OpenAI". The
            # protection applies to the WORD; its casing may still change ("commit" ->
            # "Commit" is German spelling, not a correction). See mixed_language.py.
            return False
        if (typed.lower() != target.lower()
                and self._own_word_holds(typed, target, before)):
            # The own corpus lists the word, and the spell checker's suggestion does not
            # beat it clearly enough. See `_own_word_holds`.
            return False
        if (typed.lower() != target.lower() and target.isalpha()
                and self.lexicon.is_known(typed) and not self.lexicon.is_known(target)):
            # The spell checker may fix the CASING of a known word. It may not swap it for
            # something the own word list does not list at all.
            #
            # With the de-DE checker, "screenshot" (dict_de: Screenshot, 2,000) became
            # **"screenst"**. That is no German word and in no list of the project; the
            # checker returns something for every unknown word, and without this bound it
            # would be taken.
            #
            # The other direction stays open: `clean_dict.py` deliberately trims the word
            # list against the Windows checker because the corpus contains typos ("nwo",
            # "ot", "fo"). So the rule is not "known means untouchable", only: the swap
            # must lead to a word the list knows. Multi-word targets ("vorallem" -> "vor
            # allem") are exempt, `target.isalpha()`.
            return False
        if typed.lower() in self.lexicon.reviewed and typed.lower() != target.lower():
            # Editorially reviewed word (vocabulary_<lang>.tsv). The Windows spell checker
            # does not know technical words like "Build" or "Merge" and suggests something
            # for each of them; that produced "Der Bild ist durchgelaufen" and "Der Menge
            # hat Konflikte". The casing may still change, the word may not.
            return False
        if typed.lower() == target.lower() and target != typed \
                and self._brand_form(typed) == target:
            # Only the casing of a brand name ("OpenAi" -> "OpenAI"). The evidence is the
            # word list; the spell checker does not know the name and therefore never
            # suggests it.
            return True
        result = self.spelling.lookup(typed)
        if result is None:
            return self.spelling.available is False
        if not result.correct and self._verified_unknown(typed, target):
            # The target is an editorially reviewed word the Windows checker does not know
            # (technical terms, technical_terms_de.txt). Its suggestion list can then never
            # contain it, and the bound below used to forbid both "das template" ->
            # "Template" and "tempalte" -> "Template". The grammar bounds above still
            # apply; here the decoder decides.
            return True
        if result.correct:
            if typed.lower() == target.lower():
                if offset == 0 and dec.start_certain and target[:1].isupper():
                    return True
                return bool(grammar and grammar.factor(before, target) > 4 * grammar.factor(before, typed))
            return False
        choices = {s.lower() for s in result.suggestions}
        if choices and target.lower() not in choices:
            return False
        # A statistically certain beam is not linguistic certainty. Windows
        # can expose competing roots that the narrow beam never contained.
        from mora.engine.spelling import _without_separator
        if _without_separator(target) == typed.lower():
            # Only a space or apostrophe inserted, no letter changed. Then there is no
            # competing word stem to be wrong about - the ambiguity check does not apply
            # ("dont" -> "don't", "vorallem" -> "vor allem").
            return True
        if len(choices) > 1 and result.replacement is None and not ranked:
            # `ranked`: the suggestions were already weighed against each other with the
            # channel and language model (`_ranked_replacement`). This distance heuristic
            # knows less than that comparison and must not overrule it.
            from mora.engine.spelling import ambiguous
            if ambiguous(typed, target, choices):
                prev = re.findall(r"[^\W\d_]+", before)
                if not prev:
                    # Without a preceding word the language model contributes nothing, and the
                    # computation below would be the channel model alone. That is not enough:
                    # "einbeldung" lies between "Einbildung" and "Einblendung", and only the
                    # sentence decides (test_regressions).
                    return False
                if not self.lm.has_bigram(prev[-1], target):
                    # No word pair in the language model does not mean the reading is open.
                    # Instead of giving up, the same computation as for the spell checker's
                    # suggestions: channel model plus language model, and the best must clearly
                    # beat the second best.
                    #
                    # "this works nwo." used to stay although the decoder itself had chosen "now".
                    # `ambiguous` considered "know" (two keystrokes) a serious competitor, and the
                    # pair "works now" is missing from the language model. Computed, "now" leads
                    # "no" by 3.3 nat and "know" by 5.3.
                    #
                    # The triple margin for three-letter words does not apply here: there the spell
                    # checker alone decides about a word the decoder considers correct. Here the
                    # decoder has already rejected the word itself and chosen `target` - the
                    # computation only confirms that the spell checker does not disagree.
                    if self._ranked_replacement(typed, result, before,
                                                short_penalty=False) != target:
                        return False
        return True

    # Below this length a typo is close to too many words; there the spell
    # checker's suggestion list keeps its veto.
    _VERIFIED_MIN_LENGTH = 5

    def _verified_unknown(self, typed: str, target: str) -> bool:
        """The target is reviewed (vocabulary_<lang>.tsv); the checker has already
        rejected the typed word. Whether Windows knows the target does not matter: it
        accepts "Template" but not "template" - and still suggests "tempelte", never
        "Template".
        """
        if not target.isalpha() or target.lower() not in self.lexicon.reviewed:
            return False
        return typed.lower() == target.lower() or len(typed) >= self._VERIFIED_MIN_LENGTH

    # Margin in nat the best suggestion must have over the second best. 1.6 is
    # almost a factor of 5 - enough that a coincidence of the two models does not
    # suffice, little enough that a clear typo (a swapped neighbouring key against
    # a distant substitution) gets through.
    _RANK_MARGIN = 1.6
    # A correction must be a plausible typo, not just the best of a bad list. The
    # provider suggests something for EVERY unknown word - "chattet" for "chatgpt",
    # two distant substitutions. Above this channel cost (about two slips onto
    # neighbouring keys) the typed word stays; a product name is more frequent than
    # a chain of errors.
    _ALIGN_FLOOR = -12.0
    # How clearly a spell checker suggestion must beat a word the own word list
    # contains (`_own_word_holds`).
    _OWN_WORD_MARGIN = 4.0
    # Below this the typed word does not compete. Three letters are one keystroke
    # away from any other three-letter word: there a word-list entry is no
    # evidence but coincidence ("sum" -> "zum", "udn" -> "und"). The same limit as
    # `mixed_language.MIN_LENGTH`.
    _OWN_WORD_MIN_LENGTH = 4

    def _own_word_holds(self, typed: str, target: str, before: str) -> bool:
        """Does the typed word hold against the spell checker's suggestion?

        "devs" used to become "des", "call" "all", "accounts" "Account", "mergen"
        "morgen". All four are in `dict_de.tsv` - the project knows them from its own
        corpus. The de-DE checker does not and still suggests something for each.

        `mixed_language.is_loanword` does not help here: it requires that the OWN
        language does not know the word (condition 2). For an established anglicism
        that is not the case - "Call", "Issue" and "Accounts" are in the German word
        list because they occur in German text. Condition 2 switched the protection
        off exactly where the word was best attested.

        Scored with the same two models as `_ranked_replacement`, except that the
        typed word itself competes too. Its channel value is that of "typed
        unchanged" and therefore high; the suggestion must outweigh it with its
        language model. A typo does that easily ("nciht" -> "nicht": 24.6 nat), the
        anglicism does not ("devs" -> "des": 2.9 nat).

        Two conditions keep the protection narrow:
        - The word list must contain the word. "nciht", "getiptp" and "hatbe" are in
          no list and therefore unaffected.
        - At least `_OWN_WORD_MIN_LENGTH` characters, see there.
        """
        if len(typed) < self._OWN_WORD_MIN_LENGTH or not typed.isalpha() or not target.isalpha():
            return False
        if _same_word_form(typed, target):
            # Umlaut and eszett in ASCII are a SPELLING of the same word, not a
            # replacement by another - just like upper against lower case. "muessen",
            # "koennen", "moechte", "schoen" and "weiss" are in dict_de.tsv (corpus texts
            # without umlauts), and without this exception the protection blocked the
            # umlaut correction (four correction cases, de 104 -> 100 of 113).
            return False
        own = self.lexicon.logp_form(typed)
        if own is None:
            own = self.lexicon.logp_form(typed.lower())
        if own is None:
            return False
        words = re.findall(r"[^\W\d_]+", before)
        prev = words[-1] if words else ""
        itself = self.channel.log_align(typed, typed) + self.lm.logp_lattice(prev, typed)
        foreign = self.channel.log_align(target, typed) + self.lm.logp_lattice(prev, target)
        return foreign - itself < self._OWN_WORD_MARGIN

    def _ranked_replacement(self, word: str, result, before: str,
                            short_penalty: bool = True) -> Optional[str]:
        """Choose one of several spell checker suggestions - or none.

        "More than one suggestion, hands off" left "getiptp" standing although the
        provider named "getippt" first and the three others ("getappt", "getippte",
        "getypt") are much less likely as typos of this word.

        The provider's order alone is no evidence - it does not know the sentence.
        So it is scored with the same two models the decoder uses for its own
        candidates:

            log P(typed | intended)    channel model, `Channel.log_align`
          + log P(intended | previous) language model, word pair

        A choice is made only if the best beats the second best by `_RANK_MARGIN`.
        If two readings stay close ("hatbe": habe, hatte, halbe - all one keystroke
        away), the word stays. The same principle as in the lattice: no clear
        majority, no edit.
        """
        if result is None or result.correct:
            return None
        raw_value = ([result.replacement] if result.replacement else []) + list(result.suggestions)
        options: list[str] = []
        seen: set[str] = set()
        for s in raw_value:
            if not s or s.lower() in seen:
                continue
            seen.add(s.lower())
            options.append(s)
        if len(options) < 2 or len(word) < 3:
            # A single suggestion is unambiguous - that is what unique_replacement is for.
            # Below three letters nothing decides.
            return None
        # Three letters are one keystroke away from any other three-letter word. There
        # the ordinary margin is not enough; three times as much is required. "sum"
        # used to stay because the word list has it (from English passages of the
        # news corpus), although the spell checker rejects it and "zum" leads by a wide
        # margin.
        if short_penalty and len(word) == 3 and not word.islower():
            # A capitalised short word mid-sentence is a name or an abbreviation ("Mrs",
            # "GmbH"). The spell checker rejects it and readily suggests something - "Mrs
            # Smith" became "Mars Smith".
            return None
        margin_value = self._RANK_MARGIN * (3.0 if short_penalty and len(word) == 3 else 1.0)
        from mora.engine.spelling import distance
        words = re.findall(r"[^\W\d_]+", before)
        prev = words[-1] if words else ""
        scored: list[tuple[float, str]] = []
        for s in options:
            if len(s) > 32 or not s.isalpha():
                continue
            if distance(word.lower(), s.lower()) > 2:
                continue
            # The provider also suggests forms our word list does not have ("Habte").
            # Without evidence in the corpus no automatic correction comes of it.
            if self.lexicon.logp_form(s) is None and self.lexicon.logp_form(s.lower()) is None:
                continue
            channel = self.channel.log_align(s, word)
            if channel < self._ALIGN_FLOOR:
                continue
            scored.append((channel + self.lm.logp_lattice(prev, s), s))
        if not scored:
            return None
        scored.sort(reverse=True)
        if len(scored) > 1 and scored[0][0] - scored[1][0] < margin_value:
            return None
        return scored[0][1]

    def _native_edit(self) -> Optional[Edit]:
        if self.spelling is None or self.spelling.available is False:
            return None
        dec = self.decoder
        matches = list(_WORD.finditer(dec.text))[-3:]
        for match in matches:
            if match.start() < dec.o_fixed or (match.start() == 0 and dec.unsafe_first):
                continue
            if _is_inside_address(dec.text, match.start(), match.end()):
                continue
            word = match.group()
            # An apostrophe after it means: the word is not finished. "doesn" is no word
            # but the start of "doesn't", and the spell checker readily suggests "does" for
            # it - which produced "does't".
            if dec.text[match.end():match.end() + 1] in "'’":
                continue
            result = self.spelling.lookup(word)
            if match.end() == len(dec.text) or result is None or result.correct:
                continue
            from mora.engine.spelling import separator_only, unique_replacement
            # A brand name beats every provider suggestion: en-US does not know "OpenAI",
            # "Youtube", "Paypal" and splits them ("Open AI", "You tube", "Pay pal"). The
            # word list knows them.
            brand = self._brand_form(word)
            if brand == word:
                continue
            target = brand or separator_only(word, result) or unique_replacement(word, result)
            weighted = False
            if not target and not self._merge_reading(dec.text, match.start(), match.end()):
                # Several suggestions: do not give up, score them.
                target = self._ranked_replacement(word, result, dec.text[:match.start()])
                weighted = target is not None
            # The English "I" carries its capital as spelling, not as the user's casing.
            # `separator_only` deliberately keeps the first letter of the typed word -
            # right for every other word, wrong for this one: "im tired" became "i'm
            # tired", and `_pronoun_edit` could no longer reach it because the edit had
            # moved the barrier `o_fixed` behind the word. Here, where the capital is lost,
            # it is cheap to keep.
            if target and target.lower() in self._PRONOUN_I and self._english_in_play():
                target = "I" + target[1:]
            if not target or target == word:
                continue
            if not self._allow_edit(word, target, match.start(), ranked=weighted):
                continue
            # Case-only Windows hints are ambiguous for nominalised verbs.
            if word.lower() == target.lower() and dec.grammar:
                if dec.grammar.protects(dec.text[:match.start()], word):
                    continue
                # Only the FINISHED next word decides the word class: in a verb-final
                # subordinate clause the modal verb comes after it ("wie du diese lösen
                # kannst"). The same condition as in the decoder (decoder._case_by_grammar).
                rest = dec.text[match.end():]
                following = _WORD.search(rest)
                if following is None or following.end() == len(rest):
                    if not rest.strip() or rest.strip()[0] not in ".,;:!?":
                        continue
            return Edit(match.start(), match.end(), target, 1.0)
        return None

    def _loanwords(self) -> frozenset:
        """The word list of the other project language, loaded on first use.

        Not at start-up: it is only needed when the spell checker wants to change a
        word the own list does not know. Building it takes 0.07 s and happens at most
        once per language and process (`mixed_language._vocabulary` caches it).
        """
        return mixed_language.loanwords(self.base_dir, self.language)

    def _brand_form(self, word: str) -> Optional[str]:
        """The casing of a brand name if the word list has the word that way: "openai"
        -> "OpenAI", "Youtube" -> "YouTube".

        Brand means: the most frequent casing changes from lower to upper inside the
        word. Only that separates it from corpus noise - which also contains "FIrst"
        and "FLoor" (Caps Lock). If the lowercase form is more frequent ("iphone"),
        there is no brand.
        """
        forms = self.lexicon.forms_of(word)
        if len(word) < 4 or not forms:
            return None
        form = max(forms, key=lambda f: f[1])[0]
        if any(a.islower() and b.isupper() for a, b in zip(form, form[1:])):
            return form
        return None

    def _merge_reading(self, text: str, start: int, end: int) -> bool:
        """Could this word piece form one word with its neighbour?

        An accidental space inside a word turns one word into two pieces. The spell
        checker only ever sees the single piece and readily suggests something for
        it: "gefae llt" became "Gefaess llt". That reading belongs to the decoder,
        which sees both pieces together - not to the provider.

        If only the space just typed follows the word, nothing can be decided yet.
        If the piece is the start of a known word, the engine therefore waits one
        key; the first letter of the next word answers the question. Waiting costs
        nothing here.
        """
        word = text[start:end]
        if text[end:end + 1] == " ":
            rest = _WORD.match(text, end + 1)
            together = word + (rest.group() if rest else "")
            if self.lexicon.lookup(together) >= 0 or self.lexicon.lookup(together.lower()) >= 0:
                return True
        if start and text[start - 1] == " ":
            before_ = _FINAL_WORD.search(text[:start - 1])
            if before_ is not None:
                together = before_.group() + word
                if (self.lexicon.logp_form(together) is not None
                        or self.lexicon.logp_form(together.lower()) is not None):
                    return True
        return False

    def _spacing_edit(self) -> Optional[Edit]:
        """Missing space after punctuation - after the fact.

        Only once the following word is finished can a forgotten space ("Hallo,wie")
        be told apart from a number (3,5), a time (14:30), an address
        (www.beispiel.de), a file name (bericht.txt) and an abbreviation (z.B.). So
        nothing changes immediately; the edit comes one key later and is a pure
        insertion.
        """
        dec = self.decoder
        text = dec.text
        end = len(text) - 1                       # the boundary just typed
        start = text.rfind(" ", 0, end) + 1
        raw_value = text[start:end]
        piece = raw_value.strip(".,;:!?")
        start += len(raw_value) - len(raw_value.lstrip(".,;:!?"))
        if len(piece) < 3:
            return None
        if any(c.isdigit() for c in piece) or any(c in r"@/\_-" for c in piece):
            return None
        hits = [i for i, c in enumerate(piece) if c in ".,;:!?"]
        if len(hits) != 1:
            return None
        i = hits[0]
        links, chars, right = piece[:i], piece[i], piece[i + 1:]
        if not links.isalpha() or not right.isalpha():
            return None
        if chars in ".:":
            if len(links) == 1 or self._is_abbreviation(links):
                return None
            if right.lower() in _ENDINGS:
                return None
        # Both parts must be words - otherwise it is an identifier.
        if not (self.lexicon.is_known(links) and self.lexicon.is_known(right)):
            return None
        position = start + i
        # The barrier applies to the insertion point, not the start of the word: if
        # the word before was just corrected ("spaeter;heute" -> "später"), `o_fixed`
        # lies behind it and the space never came. Only the character is inserted.
        if position < dec.o_fixed:
            return None
        return Edit(position, position + 1, chars + " ", 1.0)

    def _sentence_case_edit(self) -> Optional[Edit]:
        """Capital at the start of a sentence - after the fact.

        The engine capitalises the start of a sentence when the user TYPES a space
        after the period. If the assistant inserts the space itself
        (`_spacing_edit`), that path does not run - nor after a period inserted
        later. Hence once more here, as an edit of its own: that way the letters do
        not follow a punctuation mark in the same block (see hook.py).
        """
        dec = self.decoder
        text = dec.text
        if not any(c in text for c in ".!?"):
            return None
        for m in _SENTENCE_START.finditer(text):
            word = m.group(2)
            start = m.start(2)
            if start < dec.o_fixed or len(word) < 2 or not word[:1].islower():
                continue
            if m.group(1) == "." and not self.is_sentence_end(text[:m.end(1)]):
                continue          # an abbreviation, an initial or a date
            return Edit(start, start + len(word), word[:1].upper() + word[1:], 1.0)
        return None

    def _shortcut_edit(self) -> Optional[Edit]:
        dec = self.decoder
        O = dec.text
        end = len(O) - 1
        start = end
        while start > 0 and is_word_char(O[start - 1]):
            start -= 1
        word = O[start:end]
        if not word:
            return None
        target = self.shortcuts.expand(word)
        if target is None or target == word:
            return None
        return Edit(start, end, target, 1.0)

    def _fix_case(self) -> bool:
        # Missing from older settings files: on, as before the setting existed.
        return self._get("fix_case") is not False

    def _case_kept(self, edit: Optional[Edit], before: str) -> Optional[Edit]:
        """`edit` without its casing changes when the writer switched them off
        (setting `fix_case`, keep_case.py); None if nothing else is left."""
        if edit is None or self._fix_case():
            return edit
        old = before[edit.o_a:edit.o_b]
        text = keep_case(old, edit.text)
        if text == old:
            return None
        if text == edit.text:
            return edit
        return Edit(edit.o_a, edit.o_b, text, edit.p, comma=edit.comma)

    def _apply(self, edit: Edit, before: str, virtual: int = 1) -> tuple:
        dec = self.decoder
        old_tail = before[edit.o_a:]                   # text from o_a, without the key
        # Characters on screen: without the key - or without the imagined sentence end
        # of `finish_line` (two characters, ". ").
        n_before = len(dec.O) - virtual
        back = n_before - edit.o_a
        new_tail = edit.text + "".join(dec.O[edit.o_b:n_before])
        old_region = before[edit.o_a:edit.o_b]
        if self.ai is not None and not edit.comma:
            pos = self._ai_cut + len(self._ai_prev) + len(dec.context_prefix) + edit.o_a
            self._ai_mora[pos] = (old_region, edit.text)
            if len(self._ai_mora) > 32:
                self._ai_mora.pop(next(iter(self._ai_mora)))
        dec.apply_edit(edit)
        self._last_edit = (edit.o_a, old_tail, new_tail, old_region, edit.text)
        self.stats["edits"] += 1
        return ("edit", back, new_tail)

    def _undo_period_capital(self, ch: str, before: str) -> Optional[Edit]:
        """Undo our own capital at the period if it was a file name.

        At the period the word before is decided ("ich habe eine Frage.") - many
        sentences end there without a further character. But if a letter follows
        directly, the period belonged to a file extension or address
        ("bericht.txt"), and the capital does not belong there.
        """
        remember, self._period_capital = getattr(self, "_period_capital", None), None
        if remember is None or not is_word_char(ch):
            return None
        o_a, alt, new_value, text_after_ = remember
        if before != text_after_ or before[o_a:o_a + len(new_value)] != new_value:
            return None
        return Edit(o_a, o_a + len(new_value), alt, 1.0)

    def _capital_before_open_period(self, edit: Edit, before: str, ch: str) -> bool:
        """Only capitalising the word directly before a period just typed?

        The period may still open a file extension or an address: "ich habe
        bericht.txt" became "Bericht.txt" at the period. The word waits; if it is a
        sentence end, the space after it decides (sentence-end branch in `key`), and
        "den Bericht." is capitalised there.
        """
        if edit.comma:
            return False
        alt = before[edit.o_a:edit.o_b]
        if not alt or alt == edit.text or alt.lower() != edit.text.lower():
            return False
        # One key later ("bericht.t") the same capitalisation including the period
        # comes: then the word visibly sits in a file name. Not at the period itself:
        # for the address check "frage." is an unfinished identifier, and sentences
        # often end exactly there.
        if ch == "." or not is_word_char(ch):
            return False
        word = alt.rstrip(".")
        return _is_inside_address(before + ch, edit.o_a, edit.o_a + len(word))

    def _abbreviation_capital(self, edit: Edit, before: str, ch: str) -> bool:
        """Does this edit only capitalise an abbreviation with a period?

        The decoder keeps the word open for up to two words and offers the capital
        at the period, at the space and at the next letter - so every keystroke is
        checked.

        "wir brauchen mind. drei" -> "Mind.": since the grammatically decided casing
        works with a mass of 0.5 instead of theta (`decoder.CASING_MASS`), the
        lattice reads "mind" as a noun. At the period of a known abbreviation the
        casing belongs to the user - the counterpart of `_INITIAL` and the
        capitalised abbreviations ("Nr.", "So.") above.
        """
        alt = before[edit.o_a:edit.o_b]
        if alt == edit.text or alt.lower() != edit.text.lower():
            return False
        text = before + ch
        word = _ABBREVIATION_FRONT.match(text, edit.o_a)
        if word is None or word.group(1) == edit.text[word.start(1) - edit.o_a:
                                                     word.end(1) - edit.o_a]:
            return False
        return not self.is_sentence_end(text[:word.end()])

    def _discarded(self, edit: Edit, before: str) -> bool:
        """Has the user deleted exactly this edit before?

        Since Backspace only deletes one character, a rejection looks like this: the
        user deletes the corrected word by hand and retypes their own. Without this
        block the engine corrected it a second time at the next space - the same loop
        the old undo prevented with `o_fixed`. Only here, when they actually type
        the same thing again, does it count as an undo for the personal model.
        """
        if not self._rejected:
            return False
        pair = (before[edit.o_a:edit.o_b], edit.text)
        if pair not in self._rejected:
            return False
        self.personal.record_undo(*pair)
        self.stats["undos"] = self.personal.stats["undos"]
        dec = self.decoder
        dec.o_fixed = max(dec.o_fixed, min(edit.o_b, len(dec.O)))
        return True

    def _remember_rejection(self) -> None:
        """Backspace deletes one character of the last edit."""
        o_a, _old_tail, _new_tail, old_region, new_region = self._last_edit
        dec = self.decoder
        position = len(dec.O) - 1
        if not (o_a <= position < o_a + len(new_region)):
            return
        self._last_edit = None
        # What is deleted here was written by the engine, not by the user: no training
        # pair for their typing channel.
        self._pair_invalid = True
        if any(ch.isalpha() for ch in old_region):
            self._rejected[(old_region, new_region)] = None
            if len(self._rejected) > 64:
                del self._rejected[next(iter(self._rejected))]
        else:
            # An inserted comma has no old region that could be recognised - "" -> ","
            # would otherwise block every comma. As with undo: no comma at this position
            # any more.
            dec.o_comma = max(dec.o_comma, len(dec.O) - 1)

    def undo(self) -> list[tuple]:
        """Ctrl+Z right after an edit: undo it.

        Empty list if there is nothing to undo - then the key belongs to the
        application.
        """
        if self._last_edit is None or not getattr(self, "_last_key_was_edit", False):
            return []
        return self._undo()

    def backspace(self) -> list[tuple]:
        """Physical Backspace: deletes one character.

        With the setting `backspace_undo` it undoes an edit made right before it;
        otherwise `undo` (Ctrl+Z) does that.
        """
        dec = self.decoder
        self.stats["backspaces"] += 1
        if (self._get("backspace_undo") and self._last_edit is not None
                and getattr(self, "_last_key_was_edit", False)):
            return self._undo()
        if self._last_edit is not None and dec.O:
            self._remember_rejection()
        return self._delete_chars()

    def _undo(self) -> list[tuple]:
        """Undo the last edit and learn the typed form as intended."""
        dec = self.decoder
        o_a, old_tail, new_tail, old_region, new_region = self._last_edit
        self._last_edit = None
        self._last_key_was_edit = False
        key = dec.O[-1] if dec.O else ""
        # Bildschirm: prefix + new_tail + key  ->  prefix + old_tail + key
        back = len(dec.O) - o_a
        # reset the model and learn the old form as intended
        self.personal.record_undo(old_region, new_region)
        self.channel_undo(old_region, new_region)
        self.stats["undos"] = self.personal.stats["undos"]
        dec.O = dec.O[:o_a]
        dec.restore(o_a)
        dec.o_fixed = min(dec.o_fixed, o_a)
        dec.refeed(old_tail + key)
        dec.o_fixed = len(dec.O)          # none of it is touched again
        dec.o_comma = len(dec.O)          # no comma either - the user rejected it
        dec.current = None
        return [("edit", back, old_tail + key), ("suggest", None)]

    def _delete_chars(self) -> list[tuple]:
        dec = self.decoder
        self._last_key_was_edit = False
        if dec.O:
            if self._retyped:
                # new deletion after a retyping phase: close the old pair
                self._finish_pair()
            self._deleted.append(dec.O[-1])
        elif dec.context_prefix:
            # A backspace now touches read-only or compacted history. Its
            # exact editor semantics (selection/graphemes) are unknown.
            dec.context_prefix = ""
            dec.start_certain = False
            dec.unsafe_first = True
        dec.backspace()
        dec.current = None
        return [("suggest", None)]

    def _track_retype(self, ch: str) -> None:
        if not self._deleted:
            return
        if ch == " " or len(self._retyped) >= len(self._deleted) + 2:
            self._finish_pair()
            return
        self._retyped.append(ch)

    def _finish_pair(self) -> None:
        deleted = "".join(reversed(self._deleted))
        retyped = "".join(self._retyped)
        self._deleted = []
        self._retyped = []
        if getattr(self, "_pair_invalid", False):
            self._pair_invalid = False
            return
        if deleted and retyped and deleted != retyped:
            self.channel.learn_pair(deleted, retyped)

    def accept(self) -> list[tuple]:
        """Tab: accept the current suggestion."""
        dec = self.decoder
        sug = dec.current
        if sug is None:
            return []
        if (sug.typed and not dec.text.endswith(sug.typed)) or (not sug.typed and dec.text and not dec.text[-1].isspace()):
            dec.current = None
            return []
        add_space = bool(self._get("tab_space"))
        # A card with a phrase behind its word: Tab takes one word, the card then
        # shows the rest at once. Measured (eval/predict_sim.py): more keys saved than
        # one Tab for all, fewer wrong cards, and a right word is never lost to a
        # wrong phrase behind it.
        rest = ""
        cut = sug.form.find(" ", len(sug.typed))
        if self.TAB_WORD_BY_WORD and add_space and cut > 0 and sug.form[cut + 1:].strip():
            rest = sug.form[cut + 1:]
            sug = Suggestion(sug.form[:cut], sug.typed, sug.form[len(sug.typed):cut], sug.replaces, sug.p)
        typed = sug.typed
        o_start = len(dec.O) - len(typed)
        text = sug.form + (" " if add_space else "")
        # Keep every unchanged character, including for typo completions.
        # "programier" -> "programmieren" only replaces the differing tail.
        common = 0
        while common < min(len(typed), len(text)) and typed[common] == text[common]:
            common += 1
        back = len(typed) - common
        insert = text[common:]
        if back:
            keep = o_start + common
            dec.O = dec.O[:keep]
            dec.restore(keep)
        dec.refeed(sug.form[common:])
        if add_space:
            dec.feed(" ", decide=False)
        dec.o_fixed = max(dec.o_fixed, o_start + len(sug.form))
        dec.current = None
        for part in sug.form.split():          # a phrase counts word by word
            self.personal.observe(part, 1.0)
            self.recent.note(part)
        self.stats["accepts"] += 1
        # After accepting, no word end passes through key(); the scoring must happen
        # here.
        if sug.typed:
            self._word_taken = True
        else:
            # A card without a typed prefix - counts only as a card.
            self._card_offer = (sug.form, sug.p)
            self._card_taken = True
        self._score_offer(sug.form)
        self._last_edit = None
        self._last_key_was_edit = False
        if rest:
            dec.current = Suggestion(rest, "", rest, False, sug.p)
            return [("edit", back, insert), ("suggest", dec.current)]
        return [("edit", back, insert), ("suggest", None)]

    # ------------------------------------------------------------ Learning

    def _harvest(self) -> None:
        obs = self.decoder.take_observations()
        for form, weight in obs:
            self.personal.observe(form, weight)
        if obs:
            self._since_invalidate += len(obs)
            if self._since_invalidate >= 50:
                self.lm.personal_weight = self.personal.weight
                self.lm.invalidate()
                self._since_invalidate = 0

    def channel_undo(self, typed: str, replaced: str) -> None:
        """An undo also says: this supposed channel error was none.

        `channel.note_typed` counts every opportunity on every keystroke, so this one
        too - the characters of the undone region were typed by the user and are long
        in the denominator. Booking them again here would count them twice and push
        the rate down artificially.

        The hook stays because the undo does say something the denominator does not:
        the channel ASSUMED an error here that did not happen. That belongs in the
        numerator, and for that the undo would need to know which operation the
        decoder assumed. It does not (`typed`/`replaced` are two strings), so nothing
        is booked here.
        """
        return

    def learn_backspace_pair(self, deleted: str, retyped: str) -> None:
        """Reported by the input pipeline: the user deleted `deleted` and typed `retyped`."""
        self.channel.learn_pair(deleted, retyped)

    def _stats_key(self, ch: str = "") -> None:
        self.stats["keys"] += 1
        # The same keystroke is an opportunity for the channel model: a character
        # could have gone wrong here and did not. Without this report the channel only
        # counts opportunities inside corrections and considers the user a hundred
        # times more error-prone than they are (channel.learn_pair).
        self.channel.note_typed(1, 1 if ch == " " else 0)

    def flush(self) -> None:
        self._harvest()
        self.personal.save(self.channel.to_json(), self.recent.export_prefix())

    def diagnostic_snapshot(self) -> dict[str, float]:
        s = dict(self.stats)
        s["personal_words"] = len(self.personal.counts)
        s["personal_trie"] = len(self.lexicon.personal)
        s["windows_spelling"] = bool(self.spelling is not None and self.spelling.available)
        return s
