"""Targeted language-contract regressions: python -m unittest eval.faelle_sprachregeln."""
import unittest
from pathlib import Path

from mora.engine.english import EnglishContext
from mora.engine.german import GermanContext
from mora.engine.lexicon import Lexicon

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"


class LanguageRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.en = EnglishContext(Lexicon.from_tsv(DATA / "dict_en.tsv"))
        cls.de = GermanContext(Lexicon.from_tsv(DATA / "dict_de.tsv"))

    def test_english_persons(self):
        self.assertEqual(self.en.lemmas["be"], ("am", "are", "is", "are", "are", "are"))
        self.assertEqual(self.en.forms["run"][0], {0, 1, 3, 4, 5})
        self.assertEqual(self.en.forms["runs"][0], {2})
        self.assertEqual(self.en.alternatives("he ", "run"), ("runs",))
        self.assertIn("run", self.en.completions("we can ", "ru"))

    def test_no_noun_capitalization(self):
        for before in ("the ", "we can ", "he "):
            self.assertEqual(self.en.factor(before, "Report"), self.en.factor(before, "report"))

    def test_one_introductory_boundary(self):
        text = "When you arrive please call me "
        position = len("When you arrive")
        self.assertEqual(self.en.comma_edit(text, 0), position)
        self.assertTrue(self.en.comma_allowed(text, position))
        self.assertIsNone(self.en.comma_edit(text, position + 1))
        self.assertIsNone(self.en.comma_edit(text[:position] + "," + text[position:], 0))

    def test_english_comma_protection(self):
        for text in ("Call me when you get home ", "I think that we have time ",
                     "We need tea and milk ", "The person who called is away ",
                     "When you can call me ", "When you can really call me ",
                     "When you check the call log "):
            self.assertIsNone(self.en.comma_edit(text, 0), text)

    def test_depending(self):
        text = "es kommt darauf an, je nachdem wie viel Zeit bleibt "
        position = text.index(" wie")
        self.assertTrue(self.de.comma_allowed(text, position))
        self.assertEqual(self.de.comma_edit(text, 0), position)
        self.assertIsNone(self.de.comma_edit(text, position + 1))

    def test_nominal_nouns_and_adjectives(self):
        for before, word in (("hast du den ", "bericht"), ("hast du den neuen ", "bericht"),
                             ("hast du den wichtigen ", "termin")):
            self.assertTrue(self.de.may_capitalise(before, word))
            self.assertGreater(self.de.factor(before, word.capitalize()),
                               4 * self.de.factor(before, word))
        for before, word in (("den ", "neuen"), ("das ", "ist"), ("das ", "können"),
                             ("und ", "kleinschreibung"), ("der Mann, den ", "ich")):
            self.assertFalse(self.de.may_capitalise(before, word), (before, word))

    def test_noun_sentences(self):
        from mora.engine.core import DEFAULTS, Engine
        from eval.cases import load_cases, run_case
        engine = Engine(DATA, language="de", get_setting=DEFAULTS.get, load_personal=False)
        for typed, wanted, _ in load_cases(BASE / "eval/cases_nouns_de.tsv"):
            engine.recent.reset()
            with self.subTest(typed=typed):
                self.assertEqual(run_case(engine, typed, lambda _: None), wanted)


if __name__ == "__main__":
    unittest.main()
