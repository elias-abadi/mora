"""Auxiliary completion and protection regressions; no provider needed.

python -m unittest eval.faelle_english_verbs
"""
import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine
from eval.cases import run_case

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"


class EnglishVerbCompletions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = Engine(DATA, language="en", get_setting=DEFAULTS.get, load_personal=False)
        cls.grammar = cls.engine.decoder.grammar

    def setUp(self):
        self.engine.recent.reset()
        self.engine.reset(start_certain=False, clean_start=True)

    def test_visible_auxiliary_completions(self):
        for text, wanted in (
                ("she has writ", "written"), ("I've writ", "written"),
                ("she has already writ", "written"), ("he is runn", "running"),
                ("is she writi", "writing"), ("has she writ", "written"),
                ("the report is being writ", "written"),
                ("we can't wri", "write"), ("can she wri", "write"),
                ("does he wri", "write")):
            with self.subTest(text=text):
                self.setUp()
                for ch in text:
                    self.engine.key(ch)
                suggestion = self.engine.decoder.suggest(2)
                self.assertIsNotNone(suggestion)
                self.assertEqual(suggestion.form, wanted)

    def test_passive_and_progressive_both_available(self):
        for before in ("she is ", "she's ", "we have been ", "is she "):
            with self.subTest(before=before):
                self.assertIn("written", self.grammar.completions(before, "writ"))
                self.assertIn("writing", self.grammar.completions(before, "writ"))
        self.assertEqual(self.grammar.alternatives("she has ", "writing"), ("written",))
        self.assertEqual(self.grammar.alternatives("she is ", "write"), ("writing", "written"))
        # Participles must not be labelled as finite verbs in the shared API.
        self.assertNotIn("writing", self.grammar.forms)
        self.assertEqual(self.grammar.expectation("she has ")[0], None)

    def test_negative_and_inverted_auxiliaries(self):
        for before in ("we can't ", "we can’t ", "she doesn't ", "they won't ",
                       "can she ", "why did he ", "could you really "):
            with self.subTest(before=before):
                self.assertEqual(self.grammar.expectation(before)[0], "infinitive")
                self.assertIn("write", self.grammar.completions(before, "wri"))
                self.assertNotIn("writes", self.grammar.completions(before, "wri"))
        self.assertNotEqual(self.grammar.expectation("I spoke to you ")[0], "infinitive")

    def test_ambiguity_case_and_boundaries(self):
        for before in ("I'd ", "she'd ", "we'd ", "She has a ", "he is very ",
                       "she has written. ", "she has written, "):
            with self.subTest(before=before):
                self.assertEqual(self.grammar.completions(before, "writ"), ())
        for before, word in (("she has ", "work"), ("he is ", "ready"), ("I have a ", "car")):
            self.assertGreaterEqual(self.grammar.factor(before, word), 1.0)
        for form in ("report", "written", "writing"):
            self.assertFalse(self.grammar.may_capitalise("she has ", form))
            self.assertEqual(self.grammar.factor("she has ", form),
                             self.grammar.factor("she has ", form.capitalize()))

    def test_correct_sentences_survive(self):
        for text in ("She has work to finish", "He is ready for lunch",
                     "She has written the report",
                     "He is running late", "The report is being written",
                     "I'd like some tea", "She'd already left the office",
                     "We have been waiting for hours", "It has been sent twice",
                     "Can she write the report", "Why did he leave early"):
            with self.subTest(text=text):
                self.setUp()
                self.assertEqual(run_case(self.engine, text, lambda _: None), text)

    def test_one_letter_words_survive_segmentation_without_speller(self):
        # Regression: the decoder formerly returned "Hi have able car".
        text = "I have a blue car"
        self.assertEqual(run_case(self.engine, text, lambda _: None), text)


if __name__ == "__main__":
    unittest.main()
