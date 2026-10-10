'Words capitalized only at sentence starts do not supply noun evidence in the middle of a sentence. Quantifiers alone do not establish a noun phrase. Test both the data selection rule and its effect on complete sentences.'
from __future__ import annotations

import json
import unittest
from pathlib import Path

from mora.settings import DEFAULTS as SETTINGS_DEFAULTS
from mora.engine.core import Engine
from mora.engine.lexicon import Lexicon, _read_sentence_start

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


def _engine(language: str = "de") -> Engine:
    cfg = dict(SETTINGS_DEFAULTS)
    return Engine(BASE, language=language, get_setting=cfg.get, load_personal=False)


def _type_text(engine: Engine, typed: str, start_certain: bool = False) -> str:
    engine.recent.reset()
    engine.reset(start_certain=start_certain, clean_start=True)
    doc = ""
    for ch in typed:
        for action in engine.key(ch):
            if action[0] == "edit":
                back, text = action[1], action[2]
                doc = doc[:-back] if back else doc
                doc += text
        doc += ch
    return doc


class TestList(unittest.TestCase):
    'Validate both required entries and exclusions in the sentence-start word list.'

    def test_german_knows_conjunctive_adverbs(self):
        amount = _read_sentence_start(BASE / "sentence_start_de.tsv")
        self.assertTrue(amount, "sentence_start_de.tsv is missing or empty")
        for word in ("ansonsten", "allerdings", "trotzdem", "dennoch", "zudem",
                     "beispielsweise", "stattdessen", "andernfalls", "somit"):
            with self.subTest(word=word):
                self.assertIn(word, amount)

    def test_english_has_the_same_list(self):
        amount = _read_sentence_start(BASE / "sentence_start_en.tsv")
        self.assertTrue(amount, "sentence_start_en.tsv is missing or empty")
        for word in ("however", "otherwise", "meanwhile", "instead",
                     "therefore", "nevertheless", "additionally"):
            with self.subTest(word=word):
                self.assertIn(word, amount)

    def test_nouns_are_not_in_it(self):
        # These words are capitalized inside corpus sentences too. build_sentence_start.py
        # distinguishes them; including them would do more harm than good.
        de = _read_sentence_start(BASE / "sentence_start_de.tsv")
        for word in ("haus", "stand", "grund", "recht", "dank", "frage",
                     "antwort", "morgen", "montag", "beispiel", "fall"):
            with self.subTest(word=word):
                self.assertNotIn(word, de)
        en = _read_sentence_start(BASE / "sentence_start_en.tsv")
        for word in ("monday", "january", "house", "question", "google"):
            with self.subTest(word=word):
                self.assertNotIn(word, en)

    def test_missing_file_is_not_an_error(self):
        # The list improves quality but is not required for operation.
        self.assertEqual(_read_sentence_start(BASE / "gibt_es_nicht.tsv"), frozenset())


class TestLexicon(unittest.TestCase):
    'Sentence-start-only capitals do not establish noun evidence.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _engine()

    def test_no_evidence_from_sentence_start(self):
        lex = self.engine.lexicon
        self.assertIn("ansonsten", lex.sentence_start_only)
        for word in ("ansonsten", "allerdings", "trotzdem"):
            with self.subTest(word=word):
                self.assertIsNone(lex.noun_logp(word))
                self.assertIsNone(lex.noun_form_logp(word))

    def test_ambiguous_nouns_are_kept(self):
        # Preserve the gain established on 6 September.
        lex = self.engine.lexicon
        for word in ("stand", "recht", "grund", "dank"):
            with self.subTest(word=word):
                self.assertIsNotNone(lex.noun_form_logp(word))

    def test_snapshot_carries_the_set(self):
        # Include the list in the snapshot so subsequent starts do not silently revert to old
        # behavior.
        lex = self.engine.lexicon
        back = Lexicon.from_state(lex.dump_state())
        self.assertEqual(back.sentence_start_only, lex.sentence_start_only)
        self.assertIsNone(back.noun_logp("ansonsten"))


class TestWordClass(unittest.TestCase):
    'An adverb stays an adverb even inside an apparent noun phrase.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _engine()

    def test_noun_phrase_does_not_allow_it(self):
        g = self.engine.decoder.grammar
        for before, word in (("ich mache das ", "ansonsten"),
                             ("das ", "allerdings"),
                             ("ein ", "trotzdem")):
            with self.subTest(word=word):
                self.assertFalse(g.may_capitalise(before, word))

    def test_real_nouns_still_work(self):
        g = self.engine.decoder.grammar
        self.assertTrue(g.may_capitalise("der aktuelle ", "stand"))
        self.assertTrue(g.may_capitalise("ein guter ", "grund"))


class TestWholeSentences(unittest.TestCase):
    'Reproduce the reported sentence and its protection counterexample.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _engine()

    def test_stays_lowercase_mid_sentence(self):
        for typed in ("ich mache das ansonsten selbst ",
                      "wir sollten das allerdings noch einmal machen ",
                      "er hat das trotzdem gemacht ",
                      "das ist beispielsweise ein Problem "):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), typed)

    def test_stays_capitalized_at_sentence_start(self):
        # The list blocks word-class evidence, not orthography. Sentence starts still capitalize.
        for typed, expected in (("ansonsten ist das gut ", "Ansonsten ist das gut "),
                                ("trotzdem gehen wir hin ", "Trotzdem gehen wir hin "),
                                ("allerdings war das falsch ", "Allerdings war das falsch ")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed, start_certain=True), expected)

    def test_nouns_are_still_capitalized(self):
        for typed, expected in (("der aktuelle stand ist gut ", "der aktuelle Stand ist gut "),
                                ("wir haben einen guten grund ", "wir haben einen guten Grund "),
                                ("in diesem fall ist es anders ", "in diesem Fall ist es anders ")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), expected)


class TestQuantifier(unittest.TestCase):
    'Zweite Ursache: "einige kommen" ist keine Nomenphrase.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _engine()

    def test_word_class_after_quantifier(self):
        g = self.engine.decoder.grammar
        for before, word in (("einige ", "kommen"), ("wenige ", "sagen"),
                             ("viele ", "arbeiten"), ("mehrere ", "gehen")):
            with self.subTest(before=before):
                self.assertFalse(g.may_capitalise(before, word))

    def test_noun_phrase_with_article_is_kept(self):
        # The article carries the phrase in "die vielen Fragen".
        g = self.engine.decoder.grammar
        self.assertFalse(g._quantifier_only("die vielen "))
        self.assertFalse(g._quantifier_only("ein paar "))
        self.assertTrue(g._quantifier_only("einige "))
        self.assertTrue(g._quantifier_only("viele "))

    def test_whole_sentences(self):
        for typed in ("einige kommen später ",
                      "wenige sagen etwas dazu ",
                      "viele arbeiten daran ",
                      "alle warten auf dich "):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), typed)

    def test_nominalized_infinitive_is_kept(self):
        # The block applies to the quantifier rather than the article.
        for typed, expected in (("zum essen gehen wir raus ", "zum Essen gehen wir raus "),
                                ("ohne nachdenken ging das nicht ",
                                 "ohne Nachdenken ging das nicht ")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), expected)


class TestEnglish(unittest.TestCase):
    'Apply the same sentence-start evidence policy to English.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _engine("en")

    def test_list_is_loaded(self):
        self.assertIn("however", self.engine.lexicon.sentence_start_only)
        self.assertIsNone(self.engine.lexicon.noun_logp("however"))

    def test_stays_lowercase_mid_sentence(self):
        for typed in ("i will do it otherwise and then we see ",
                      "we can however do it later ",
                      "it is therefore not a good idea "):
            with self.subTest(typed=typed):
                got = _type_text(self.engine, typed)
                for word in ("otherwise", "however", "therefore"):
                    self.assertNotIn(word.capitalize(), got.split())


class TestSelectionRule(unittest.TestCase):
    'Test the builder selection rule against explicit counts rather than a corpus download.'

    def test_separates_adverb_from_noun(self):
        from tools.data import build_sentence_start as b
        middle = {"ansonsten": 3, "stand": 1356, "selten": 0, "pölten": 3}
        start = {"ansonsten": 321, "stand": 44, "selten": 5, "pölten": 346}
        lower_value = {"ansonsten": 270, "stand": 2761, "selten": 900, "pölten": 0}
        chosen = {w for w, *_ in b.select(middle, start, lower_value)}
        self.assertIn("ansonsten", chosen)      # Evidence only at sentence starts.
        self.assertNotIn("stand", chosen)       # Also capitalized inside sentences.
        self.assertNotIn("selten", chosen)      # Insufficient total evidence.
        self.assertNotIn("pölten", chosen)      # No lowercase use at all.


if __name__ == "__main__":
    unittest.main()
