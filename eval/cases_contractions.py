"""English contextual edits through the production core integration.

python -m unittest eval.faelle_contractions
"""
import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine
from eval.cases import run_case

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"


class ContextualContractions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = Engine(DATA, language="en", get_setting=DEFAULTS.get, load_personal=False)
        cls.grammar = cls.engine.decoder.grammar

    def test_repairs_in_document(self):
        for typed, wanted in (
            ("Lets go home", "Let's go home"),
            ("Lets start tomorrow", "Let's start tomorrow"),
            ("I dont know", "I don't know"),
            ("I cant come", "I can't come"),
            ("He wont leave", "He won't leave"),
            ("I think its ready now", "I think it's ready now"),
            ("The app keeps it's settings", "The app keeps its settings"),
            ("When you're ready please call me", "When you're ready, please call me"),
            ("I tried but I'm tired", "I tried, but I'm tired"),
            ("If you come I'll wait", "If you come, I'll wait"),
            ("Although I'm tired I can help", "Although I'm tired, I can help"),
        ):
            self.engine.recent.reset()
            with self.subTest(typed=typed):
                self.assertEqual(run_case(self.engine, typed, lambda _: None), wanted)

    def test_legitimate_words_and_finished_contractions(self):
        for text in ("She lets me go ", "Its owner called ", "I left it in its box ",
                     "the cant of the roof ", "as is his wont ", "Well done ",
                     "We were ready ", "The shed is open ", "The shell is empty ",
                     "I don't know ", "Let's go home ", "It's ready "):
            with self.subTest(text=text):
                self.assertIsNone(self.grammar.word_edit(text, 0))

    def test_unfinished_and_fixed_words(self):
        for text in ("dont", "Lets ", "Lets g", "I think its ", "im "):
            self.assertIsNone(self.grammar.word_edit(text, 0), text)
        self.assertIsNone(self.grammar.word_edit("I dont know ", 6))

    def test_modals_need_no_following_word(self):
        'Unambiguous English modal contractions need no following word to be recognized.'
        for text, wanted in (("I cant ", (2, 6, "can't")),
                             ("He wont ", (3, 7, "won't"))):
            self.assertEqual(self.grammar.word_edit(text, 0), wanted, text)

    def test_addresses_quotes_and_identifiers(self):
        for text in ("mail dont@example.com ", "open dont.txt ", "visit https://dont.example ",
                     "use dont_flag ", "type `dont` ", "say 'dont' ", 'say "dont" '):
            self.assertIsNone(self.grammar.word_edit(text, 0), text)


if __name__ == "__main__":
    unittest.main()
