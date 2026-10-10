# -*- coding: utf-8 -*-
'Colloquial computer and gaming vocabulary must retain its spelling and grammatical role. Cases collected on 29 September 2026.'
from __future__ import annotations

import time
import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine
from mora.engine.lexicon import Lexicon
from test_technical_terms import _type_text

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


class InVocabulary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lex = Lexicon.from_tsv(BASE / "dict_de.tsv", bigram_path=BASE / "bigrams_de.tsv")

    def test_colloquial_forms_are_present(self):
        for word in ("bugt", "buggt", "gebuggt", "verbuggt", "laggt", "gelaggt",
                     "freezt", "glitcht", "geglitcht", "gerestartet", "gescammt",
                     "iwie", "vllt", "Tastenkombi", "Hotkey", "Entf", "PC"):
            with self.subTest(word=word):
                self.assertTrue(self.lex.is_known(word))
                self.assertIn(word.lower(), self.lex.reviewed)

    def test_pc_capitalized(self):
        for file in ("dict_de.tsv", "dict_en.tsv", "bigrams_de.tsv", "bigrams_en.tsv"):
            with self.subTest(file=file):
                text = (BASE / file).read_text(encoding="utf-8-sig")
                self.assertNotIn("\tPc\t", text)
                self.assertFalse(any(z.startswith("Pc\t") for z in text.splitlines()))


class WithSpellcheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mora.win.spelling_win import SpellingWorker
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
        cls.cases = [
            ("und mein ganzer pc bugt. ", "und mein ganzer PC bugt. "),
            ("das bugt ", "das bugt "),
            ("das spiel buggt total ", "das Spiel buggt total "),
            ("es laggen alle ", "es laggen alle "),
            ("das bild freezt ", "das Bild freezt "),
            ("die textur glitcht ", "die Textur glitcht "),
            ("ich hab ihn gerestartet ", "ich hab ihn gerestartet "),
            ("er wurde gescammt ", "er wurde gescammt "),
            ("das geht iwie nicht ", "das geht iwie nicht "),
            ("vllt morgen ", "vllt morgen "),
        ]
        for _ in range(3):
            for sentence, _expected in cls.cases:
                _type_text(cls.engine, sentence)
            time.sleep(0.5)

    @classmethod
    def tearDownClass(cls):
        checking = getattr(cls, "checking", None)
        if checking is not None:
            checking.close()

    def test_cases(self):
        for sentence, should in self.cases:
            with self.subTest(sentence=sentence):
                self.assertEqual(_type_text(self.engine, sentence), should)


if __name__ == "__main__":
    unittest.main()
