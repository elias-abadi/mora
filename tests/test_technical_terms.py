# -*- coding: utf-8 -*-
'Technical terms and their German inflections, collected on 21 September 2026.'
from __future__ import annotations

import time
import unittest
from pathlib import Path

from tools.data import extend_technical_terms
from mora.engine.core import DEFAULTS, Engine
from mora.engine.lexicon import Lexicon

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


def _type_text(engine: Engine, text: str) -> str:
    buffer: list[str] = []
    engine.recent.reset()
    engine.reset(start_certain=False, clean_start=True)
    for ch in text:
        for act in engine.key(ch):
            if act[0] == "edit":
                _, back, new_value = act
                if back:
                    del buffer[len(buffer) - back:]
                buffer.extend(new_value)
        buffer.append(ch)
    return "".join(buffer)


class Expansion(unittest.TestCase):
    def test_weak_verb(self):
        forms = extend_technical_terms.expand("V debugg\n")
        for f in ("debuggen", "debuggt", "gedebuggt", "gedebuggte", "debuggte"):
            self.assertIn(f, forms)

    def test_linking_e_and_own_participle(self):
        forms = extend_technical_terms.expand("V updat upgedatet\n")
        self.assertIn("updatet", forms)
        self.assertIn("upgedatet", forms)
        self.assertNotIn("geupdatt", forms)

    def test_verb_form_does_not_replace_noun(self):
        # Lowercase "ich update" alongside "das Update" would reduce the noun's capitalization
        # probability (noun_form_logp).
        forms = extend_technical_terms.expand("N Update -s\nV updat upgedatet\n")
        self.assertIn("Update", forms)
        self.assertNotIn("update", forms)

    def test_nouns_with_endings(self):
        forms = extend_technical_terms.expand("N Entwickler -n -in -innen\n")
        self.assertEqual(forms, ["Entwickler", "Entwicklern", "Entwicklerin", "Entwicklerinnen"])


class InVocabulary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lex = Lexicon.from_tsv(BASE / "dict_de.tsv", bigram_path=BASE / "bigrams_de.tsv")

    def test_missing_terms_are_present(self):
        for word in ("Template", "Checkbox", "Landingpage", "Reminder", "Incident",
                     "Downtime", "Funnel", "Founder", "Finetuning", "Jira",
                     "Entwicklerin", "gedebuggt", "upgedatet"):
            with self.subTest(word=word):
                self.assertTrue(self.lex.is_known(word))
                self.assertIn(word.lower(), self.lex.reviewed)

    def test_nouns_stay_nouns(self):
        for word in ("template", "update", "upload", "download", "post"):
            with self.subTest(word=word):
                self.assertIsNotNone(self.lex.noun_form_logp(word))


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
            ("das template ist fertig ", "das Template ist fertig "),
            ("das tempalte ist fertig ", "das Template ist fertig "),
            ("die checkbox im popup reagiert nicht ", "die Checkbox im Popup reagiert nicht "),
            ("ich hab das in jira angelegt ", "ich hab das in Jira angelegt "),
            ("das finetuning dauert lange ", "das Finetuning dauert lange "),
            ("ich habe das upgedatet und getestet ", "ich habe das upgedatet und getestet "),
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
