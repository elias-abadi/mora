# -*- coding: utf-8 -*-
'Protect English words in German sentences and German words in English sentences. Protection preserves word identity while allowing grammatical casing and ASCII transliteration corrections. Genuine typos must still be corrected.'
from __future__ import annotations

import unittest
from unittest.mock import patch
from pathlib import Path

from mora.engine import mixed_language
from mora.engine.core import DEFAULTS, Engine

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"

# The five reported words plus similar English loanwords used in offices and software.
LOANWORDS = """translate translated translating download deployment pipeline
workflow dashboard screenshot placeholder onboarding wireframe mockup
freelancer stakeholder milestone roadmap backend frontend framework
clipboard bugfix hotfix rollback rollout handover spreadsheet
troubleshooting brainstorming outsourcing livestream podcast browser
commit merge branch feature deadline standup workaround""".split()

GERMAN_WORDS = ["Bescheinigung", "Anmeldung", "Feierabend", "Rechnung",
                    "Krankenkasse", "Vorstellungsgespräch"]


def _type_text(engine: Engine, text: str) -> str:
    # Windows spell checking is asynchronous and initially returns None. Warm it before
    # asserting: synthetic typing outruns the provider and made frontend capitalization fail
    # intermittently. This matches eval/cases.py.
    checking = getattr(engine, "spelling", None)
    if checking is not None:
        import time
        for word in text.replace(",", " ").replace(".", " ").split():
            for _ in range(100):
                if checking.lookup(word) is not None:
                    break
                time.sleep(0.01)
    buffer: list[str] = []
    engine.recent.reset()
    engine.reset(start_certain=False)
    for ch in text:
        for act in engine.key(ch):
            if act[0] == "edit":
                _, back, new_value = act
                if back:
                    del buffer[len(buffer) - back:]
                buffer.extend(new_value)
        buffer.append(ch)
    return "".join(buffer)


class LoanwordProtection(unittest.TestCase):
    'Test the protection policy independently of the engine and native checker.'

    def test_other_language_is_found(self):
        foreign = mixed_language.loanwords(BASE, "de")
        self.assertIn("translate", foreign)
        self.assertIn("screenshot", foreign)
        self.assertGreater(len(foreign), 50_000)

    def test_own_knowledge_wins(self):
        # Condition 2: stay silent if the active language already knows the word.
        foreign = mixed_language.loanwords(BASE, "en")
        self.assertFalse(mixed_language.is_loanword("wich", True, foreign))
        self.assertTrue(mixed_language.is_loanword("Bescheinigung", False, foreign))

    def test_short_words_are_excluded(self):
        # Condition 3: forms such as "war", "den" and "das" occur independently in both lists.
        foreign = mixed_language.loanwords(BASE, "en")
        for word in ("war", "den", "das", "ist"):
            self.assertFalse(mixed_language.is_loanword(word, False, foreign), word)

    def test_there_is_no_third_language(self):
        self.assertEqual(mixed_language.loanwords(BASE, "fr"), frozenset())


class WithSpellcheck(unittest.TestCase):
    'Reproduce reported mixed-language cases through the running engine.'

    @classmethod
    def setUpClass(cls):
        from mora.win.spelling_win import SpellingWorker
        import time
        cls.checking = SpellingWorker("de")
        for _ in range(40):
            if cls.checking.available is not None:
                break
            time.sleep(0.05)
        if not cls.checking.available:
            cls.checking.close()
            raise unittest.SkipTest("keine Windows-Rechtschreibpruefung")
        values = dict(DEFAULTS, language="de", auto_language=False)
        cls.engine = Engine(BASE, language="de", get_setting=values.get,
                            load_personal=False, spelling=cls.checking)
        # Warm each sample once before measurement. Otherwise the test measures a cold
        # asynchronous cache rather than the behavior seen during ordinary typing (as in
        # Tipper.warm_up).
        cls.sentences = ([f"ich sage {w} " for w in LOANWORDS]
                      + ["ich muss das noch translate ", "die deadline ist morgen ",
                         "der browser ist offen ",
                         "ich habe mich gefreuht ", "das ist wichtigt "])
        for round_ in range(3):
            for sentence in cls.sentences:
                _type_text(cls.engine, sentence)
            time.sleep(0.5)

    @classmethod
    def tearDownClass(cls):
        checking = getattr(cls, "checking", None)
        if checking is not None:
            checking.close()

    def test_anglicisms_are_kept(self):
        'Preserve the identity of an established loanword.'
        for word in LOANWORDS:
            sentence = f"ich sage {word} "
            with self.subTest(word=word):
                self.assertEqual(_type_text(self.engine, sentence).lower(), sentence.lower())

    def test_the_reported_sentence(self):
        sentence = "ich muss das noch translate "
        self.assertEqual(_type_text(self.engine, sentence), sentence)

    def test_capitalization_stays_allowed(self):
        'Loanword protection preserves the word, while grammar still determines casing.'
        for sentence, expected in (("die deadline ist morgen ", "die Deadline ist morgen "),
                               ("der browser ist offen ", "der Browser ist offen ")):
            with self.subTest(sentence=sentence):
                self.assertEqual(_type_text(self.engine, sentence), expected)

    def test_real_typos_are_still_corrected(self):
        # Negative control: protecting valid words must not prevent real corrections.
        for wrong, correct in (("ich habe mich gefreuht ", "ich habe mich gefreut "),
                                ("das ist wichtigt ", "das ist wichtig ")):
            with self.subTest(wrong=wrong):
                self.assertEqual(_type_text(self.engine, wrong), correct)


class OwnWordHolds(unittest.TestCase):
    'Established loanwords occur in the German corpus, so foreign-language-only protection does not apply. The own-word score must compete with native spell-checker alternatives.'

    # Word, sentence, expected output. Each word is in the German dictionary; reviewed technical
    # vocabulary permits correct noun capitalization without changing the word itself.
    STAY = [("devs", "die devs haben das gebaut", "die Devs haben das gebaut"),
               ("mergen", "wir müssen das mergen", "wir müssen das mergen"),
               ("call", "der call war lang", "der Call war lang"),
               ("issue", "das issue ist offen", "das Issue ist offen"),
               ("accounts", "die accounts sind weg", "die Accounts sind weg"),
               ("hotfix", "der hotfix kommt", "der Hotfix kommt")]
    # Negative control: genuine typos must still be corrected.
    SOFTEN = [("ich komme sum Termin", "ich komme zum Termin"),
               ("das ist nciht gut", "das ist nicht gut"),
               ("ich habe das getiptp", "ich habe das getippt"),
               ("ich hatbe keine Zeit", "ich habe keine Zeit"),
               ("das udn das", "das und das")]

    @classmethod
    def setUpClass(cls):
        from mora.win.spelling_win import SpellingWorker
        import time
        cls.checking = SpellingWorker("de")
        for _ in range(40):
            if cls.checking.available is not None:
                break
            time.sleep(0.05)
        if not cls.checking.available:
            cls.checking.close()
            raise unittest.SkipTest("keine Windows-Rechtschreibpruefung")
        values = dict(DEFAULTS, language="de", auto_language=False)
        cls.engine = Engine(BASE, language="de", get_setting=values.get,
                            load_personal=False, spelling=cls.checking)
        cls.sentences = ([s + " " for _, s, _expected in cls.STAY] + [a + " " for a, _ in cls.SOFTEN]
                      + ["ich habe das frontend gesehen ",
                         "das bugt leider immer wieder ", "das bugt leider ",
                         "wir muessen das klaeren ", "wir koennen das machen "])
        for _ in range(3):
            for sentence in cls.sentences:
                _type_text(cls.engine, sentence)

    @classmethod
    def tearDownClass(cls):
        checking = getattr(cls, "checking", None)
        if checking is not None:
            checking.close()

    def test_word_list_contains_these_words(self):
        'The policy requires actual lexical evidence for the typed word.'
        for word, _, _expected in self.STAY:
            with self.subTest(word=word):
                self.assertIsNotNone(self.engine.lexicon.logp_form(word)
                                     or self.engine.lexicon.logp_form(word.lower()),
                                     f"{word} muesste in dict_de.tsv stehen")

    def test_anglicisms_are_kept(self):
        for word, sentence, should in self.STAY:
            with self.subTest(word=word):
                self.assertEqual(_type_text(self.engine, sentence + " "), should + " ")

    def test_typos_still_give_way(self):
        for wrong, correct in self.SOFTEN:
            with self.subTest(wrong=wrong):
                self.assertEqual(_type_text(self.engine, wrong + " "), correct + " ")

    def test_short_words_do_not_compete(self):
        'Three-letter words are too close to too many alternatives to provide strong protection.'
        self.assertFalse(self.engine._own_word_holds("sum", "zum", "ich komme "))
        self.assertFalse(self.engine._own_word_holds("udn", "und", "das "))

    def test_unknown_words_do_not_compete(self):
        'Words absent from every list do not qualify for own-word protection.'
        for word, target in (("nciht", "nicht"), ("getiptp", "getippt"), ("hatbe", "habe")):
            with self.subTest(word=word):
                self.assertFalse(self.engine._own_word_holds(word, target, "ich "))

    def _forget(self, word: str) -> None:
        'Remove a word from all personal state. Warming the shared fixture learns words, so reset them to make these tests independent of execution order.'
        own = self.engine.personal
        own.dictionary.discard(word)
        own.counts.pop(word, None)
        own.undo = {k: v for k, v in own.undo.items() if not k.startswith(word + "	")}
        self.engine.lexicon.personal.remove(word)

    def test_an_added_word_is_protected(self):
        'Explicitly adding an unknown word must protect it from native autocorrection. Use a synthetic unknown form so later vocabulary additions cannot invalidate the regression.'
        from mora.win.spelling_win import SpellingResult
        original_lookup = self.checking.lookup
        def lookup(word):
            if word.lower() == "blugt":
                return SpellingResult(False, ("beugt",))
            return original_lookup(word)
        native = patch.object(self.checking, "lookup", side_effect=lookup)
        native.start()
        self.addCleanup(native.stop)
        sentence = "das blugt leider immer wieder "
        self._forget("blugt")
        # Before the word is added, this is an ordinary correction.
        self.assertEqual(_type_text(self.engine, sentence), "das beugt leider immer wieder ")
        self._forget("blugt")
        self.engine.personal.add_word("blugt")
        try:
            self.assertIsNotNone(self.engine.lexicon.logp_form("blugt"))
            self.assertEqual(_type_text(self.engine, sentence), sentence)
        finally:
            self._forget("blugt")

    def test_undos_teach_the_word(self):
        'Manual undos accumulate evidence; once the admission count is reached, the personal trie must influence the native correction path.'
        from mora.win.spelling_win import SpellingResult
        original_lookup = self.checking.lookup
        def lookup(word):
            if word.lower() == "blugt":
                return SpellingResult(False, ("beugt",))
            return original_lookup(word)
        native = patch.object(self.checking, "lookup", side_effect=lookup)
        native.start()
        self.addCleanup(native.stop)
        sentence = "das blugt leider "
        own = self.engine.personal
        self._forget("blugt")
        try:
            for round_ in range(3):
                self.engine.recent.reset()
                self.engine.reset(start_certain=False)
                buffer: list[str] = []
                for ch in sentence:
                    edit_applied = False
                    for act in self.engine.key(ch):
                        if act[0] == "edit":
                            _, back, new_value = act
                            if back:
                                del buffer[len(buffer) - back:]
                            buffer.extend(new_value)
                            edit_applied = True
                    buffer.append(ch)
                    if edit_applied:            # The user undoes the edit.
                        for act in self.engine.undo():
                            if act[0] == "edit":
                                _, back, new_value = act
                                if back:
                                    del buffer[len(buffer) - back:]
                                buffer.extend(new_value)
                self.assertEqual("".join(buffer), sentence, f"Runde {round_ + 1}")
            self.assertGreaterEqual(own.undo_count("blugt", "beugt"), 1.0,
                                    "at least one undo must be counted")
            self.assertIsNotNone(self.engine.lexicon.logp_form("blugt"),
                                 "after the undos the word belongs to the user")
            # Now test without further user intervention.
            self.assertEqual(_type_text(self.engine, sentence), sentence)
        finally:
            self._forget("blugt")

    def test_umlauts_stay_correctable(self):
        'ASCII-to-umlaut transliteration is a spelling correction rather than replacement by a different word.'
        for word in ("muessen", "koennen", "moechte", "schoen", "weiss"):
            with self.subTest(word=word):
                self.assertTrue(self.engine.lexicon.logp_form(word) is not None
                                or self.engine.lexicon.logp_form(word.lower()) is not None,
                                f"{word} steht in dict_de.tsv - sonst prueft dieser Test nichts")
        for wrong, correct in (("wir muessen das klaeren ", "wir müssen das klären "),
                                ("wir koennen das machen ", "wir können das machen ")):
            with self.subTest(wrong=wrong):
                self.assertEqual(_type_text(self.engine, wrong), correct)

    def test_umlaut_rule_works_both_ways(self):
        from mora.engine.core import _same_word_form
        self.assertTrue(_same_word_form("muessen", "müssen"))
        self.assertTrue(_same_word_form("müssen", "muessen"))
        self.assertTrue(_same_word_form("weiss", "weiß"))
        # The spell checker must not override personal-word protection.
        self.assertFalse(_same_word_form("devs", "des"))
        self.assertFalse(_same_word_form("call", "Fall"))

    def test_casing_stays_free(self):
        'Protect word identity while allowing German noun capitalization.'
        self.assertEqual(_type_text(self.engine, "ich habe das frontend gesehen "),
                         "ich habe das Frontend gesehen ")


class EnglishEngine(unittest.TestCase):
    """German words in an English sentence - same rule, other direction."""

    @classmethod
    def setUpClass(cls):
        values = dict(DEFAULTS, language="en", auto_language=False)
        cls.engine = Engine(BASE, language="en", get_setting=values.get,
                            load_personal=False)

    def test_german_words_are_kept(self):
        for word in GERMAN_WORDS:
            sentence = f"I need the {word} by Friday "
            with self.subTest(word=word):
                self.assertEqual(_type_text(self.engine, sentence), sentence)


if __name__ == "__main__":
    unittest.main()
