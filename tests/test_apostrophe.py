'Apostrophes inside words must remain part of the word. Otherwise the decoder splits contractions such as "don\'t" and the lexicon rejects them as non-alphabetic. These tests use a small independent word list so results do not depend on rebuilding the shipped English data.'
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from mora.app_paths import data_dir

DATA_DIR = data_dir()
from mora.engine.core import DEFAULTS, Engine
from mora.engine.lexicon import Lexicon, is_word_form

WORD_LIST = """the\t50000000
and\t30000000
you\t20000000
that\t15000000
i\t40000000
not\t3000000
know\t2000000
right\t1500000
do\t5000000
don't\t9000000
it's\t8000000
you're\t4000000
isn't\t3000000
that's\t6000000
house\t100000
"""


class TestWordForm(unittest.TestCase):
    def test_apostrophe_between_letters_belongs_to_word(self):
        for w in ("don't", "it's", "l'amour", "you’re"):
            self.assertTrue(is_word_form(w), w)

    def test_at_the_edge_it_is_a_quote(self):
        for w in ("'tis", "dogs'", "'", "a''b"):
            self.assertFalse(is_word_form(w), w)

    def test_digits_and_foreign_single_letters_are_excluded(self):
        # Single-letter words are allowed per language: English "a" and "I" must exist in
        # dict_en.tsv. ONE_LETTER_BY_LANGUAGE excludes all other isolated letters and non-word
        # forms.
        for w in ("x1", "", "b", "z", "1"):
            self.assertFalse(is_word_form(w), w)
        for w in ("a", "I"):
            self.assertTrue(is_word_form(w), w)


class TestLexicon(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "dict_xx.tsv").write_text(WORD_LIST, encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_word_list_contains_contractions(self):
        lex = Lexicon.from_tsv(self.dir / "dict_xx.tsv", min_rate=100)
        for w in ("don't", "it's", "you're", "that's"):
            self.assertTrue(lex.is_known(w), w)

    def test_trie_walks_through_apostrophe(self):
        lex = Lexicon.from_tsv(self.dir / "dict_xx.tsv", min_rate=100)
        node = lex.lookup("you'")
        self.assertGreaterEqual(node, 0)
        self.assertIn("you're", [f for _, f in lex.node_best(node)])


class TestKern(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())
        (cls.dir / "dict_xx.tsv").write_text(WORD_LIST, encoding="utf-8")
        cls.engine = Engine(cls.dir, language="xx",
                            get_setting=dict(DEFAULTS).get, load_personal=False)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def type_text(self, text: str) -> str:
        self.engine.recent.reset()
        self.engine.reset(start_certain=False, clean_start=True)
        doc = ""
        for ch in text:
            for action in self.engine.key(ch):
                if action[0] == "edit":
                    back, new_value = action[1], action[2]
                    doc = doc[:-back] if back else doc
                    doc += new_value
            doc += ch
        return doc.strip()

    def test_the_word_stays_intact(self):
        """This used to become "don" + "'" + "t"."""
        self.assertEqual(self.type_text("i don't know "), "i don't know")

    def test_missing_apostrophe_is_added(self):
        'A missing apostrophe is a channel deletion; this needs no Windows spell checker.'
        self.assertEqual(self.type_text("i dont know "), "i don't know")
        self.assertEqual(self.type_text("youre right "), "you're right")

    def test_completion_across_apostrophe(self):
        self.engine.recent.reset()
        self.engine.reset(start_certain=False, clean_start=True)
        for ch in "you'":
            self.engine.key(ch)
        suggestion = self.engine.decoder.current
        self.assertIsNotNone(suggestion)
        self.assertEqual(suggestion.form, "you're")

    def test_word_end_is_after_apostrophe(self):
        'Neither counters nor the text model may treat the first part of a contraction as a completed word.'
        from mora.engine.core import is_word_char
        self.assertTrue(is_word_char("'"))
        self.assertTrue(is_word_char("’"))
        self.engine.recent.reset()
        self.engine.reset(start_certain=False, clean_start=True)
        for ch in "i don't ":
            self.engine.key(ch)
        self.assertGreater(self.engine.recent.weight("don't"), 0.0)
        self.assertEqual(self.engine.recent.weight("don"), 0.0)


if __name__ == "__main__":
    unittest.main()


class TestAmbiguousShorthands(unittest.TestCase):
    'cant, wont and ill are also real English words. Positive modal or pronoun context permits contractions without corrupting ordinary senses. Keep ambiguous positions open until the following verb resolves them.'

    @classmethod
    def setUpClass(cls):
        cls.values = dict(DEFAULTS, language="en", auto_language=False)
        cls.engine = Engine(DATA_DIR, language="en",
                            get_setting=cls.values.get, load_personal=False)

    def _type_text(self, text):
        buffer = []
        self.engine.recent.reset()
        self.engine.reset(start_certain=False)
        for ch in text:
            for act in self.engine.key(ch):
                if act[0] == "edit":
                    _, back, new_value = act
                    if back:
                        del buffer[len(buffer) - back:]
                    buffer.extend(new_value)
            buffer.append(ch)
        return "".join(buffer)

    def test_is_contracted(self):
        for input_value, should in (
                ("that cant be right ", "that can't be right "),
                ("this cant work ", "this can't work "),
                ("that wont work ", "that won't work "),
                ("this wont take long ", "this won't take long "),
                ("it cant hurt to ask ", "it can't hurt to ask "),
                ("cant make it today ", "can't make it today "),
                ("wont be there before six ", "won't be there before six "),
                ("i cant really go ", "I can't really go "),
                ("sorry cant help ", "sorry can't help "),
                ("Ill call you ", "I'll call you "),
                ("Ill be there at five ", "I'll be there at five "),
                ("ill send it later ", "I'll send it later "),
                ("Ill never forget that ", "I'll never forget that "),
                ("and Ill let you know ", "and I'll let you know "),
        ):
            with self.subTest(input_value=input_value):
                self.assertEqual(self._type_text(input_value), should)

    def test_kept_where_it_is_a_word(self):
        for text in (
                "he is ill today ",
                "I feel ill ",
                "the ill effects of it ",
                "she looked ill yesterday ",
                "ill fortune followed him ",
                "the cant of politicians ",
                "his wont was to sleep late ",
                "such cant is unbearable ",
                "that cant sounds hollow ",
        ):
            with self.subTest(text=text):
                self.assertEqual(self._type_text(text), text)
