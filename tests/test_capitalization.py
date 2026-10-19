'Capitalization regressions from 6 September 2026: an empty accessibility response does not establish a sentence start; corpus casing frequency must not hide nouns; abbreviations and initials must not create new sentences. Whole-sentence fixtures also live in eval/cases_de.tsv.'
from __future__ import annotations

import json
import unittest
from pathlib import Path

from mora.settings import DEFAULTS as SETTINGS_DEFAULTS
from mora.engine.core import Engine

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


def _engine(**kwargs) -> Engine:
    cfg = dict(SETTINGS_DEFAULTS)
    return Engine(BASE, language="de", get_setting=cfg.get, load_personal=False, **kwargs)


class _Ctx:
    """As much of text_win.TextContext as start_info touches."""

    def __init__(self, before, after="", sentence="", source="uia_text",
                 caret_pos=-1, selection=None):
        self.text_before = before
        self.text_after = after
        self.sentence = sentence
        self.source = source
        self.caret_pos = caret_pos
        self.selection = selection

    @property
    def is_verified(self) -> bool:
        return self.text_before is not None


class _Inspector:
    def __init__(self, ctx):
        self.ctx = ctx

    def get_context(self, max_chars=0):
        return self.ctx


def _start_info(ctx, engine=None):
    'Call start_info on a Presenter without windows, tray or overlay.'
    from mora.main import Presenter
    presenter = Presenter.__new__(Presenter)
    presenter.input_inspector = _Inspector(ctx)
    presenter.engine = engine
    return Presenter.start_info(presenter)


class TestSentenceStartOracle(unittest.TestCase):
    'An empty response proves a sentence start only when the application confirms the caret is actually at the beginning.'

    def test_empty_field_is_sentence_start(self):
        certain, clean, *_ = _start_info(_Ctx("", after="", sentence=""))
        self.assertTrue(certain)
        self.assertTrue(clean)

    def test_caret_at_start_of_full_field(self):
        certain, *_ = _start_info(
            _Ctx("", after="wie geht es dir", sentence="wie geht es dir"))
        self.assertTrue(certain)

    def test_empty_range_mid_sentence_does_not_count(self):
        # Reported case: the line contains half a sentence although the text provider returns an
        # empty prefix.
        certain, *_ = _start_info(
            _Ctx("", after="", sentence="Schau dir an "))
        self.assertFalse(certain)

    def test_win32_knows_caret_position(self):
        at_start = _Ctx("", after="Text", sentence="Text",
                         source="win32_edit", caret_pos=0)
        in_the_middle = _Ctx("", after="", sentence="Schau dir an ",
                           source="win32_edit", caret_pos=13)
        indented = _Ctx("   ", after="", sentence="   ",
                           source="win32_edit", caret_pos=3)
        self.assertTrue(_start_info(at_start)[0])
        self.assertFalse(_start_info(in_the_middle)[0])
        self.assertTrue(_start_info(indented)[0])

    def test_period_before_is_sentence_start(self):
        certain, *_ = _start_info(_Ctx("Er kam. ", sentence="Er kam. "))
        self.assertTrue(certain)

    def test_word_before_is_not(self):
        certain, *_ = _start_info(_Ctx("Schau dir an ", sentence="Schau dir an "))
        self.assertFalse(certain)

    def test_abbreviation_before_is_not_sentence_start(self):
        engine = _engine()
        for text in ("Birnen usw. ", "Birnen etc. ", "das ist z.B. ", "wir treffen H. "):
            with self.subTest(text=text):
                certain, *_ = _start_info(_Ctx(text, sentence=text), engine)
                self.assertFalse(certain, text)
        certain, *_ = _start_info(_Ctx("Wir gehen ins Kino. ",
                                         sentence="Wir gehen ins Kino. "), engine)
        self.assertTrue(certain)

    def test_no_text_no_judgement(self):
        self.assertIsNone(_start_info(_Ctx(None)))
        self.assertIsNone(_start_info(_Ctx("Hallo ", source="uia_value")))
        self.assertIsNone(_start_info(_Ctx("Hallo ", selection="Hallo")))


class _Tipper:
    'Type a sentence character by character while maintaining its visible document and language state.'

    def __init__(self, engine: Engine):
        self.engine = engine

    def __call__(self, typed: str, start_certain: bool = False,
                 context: str = "") -> str:
        self.engine.recent.reset()
        self.engine.reset(start_certain=start_certain, clean_start=True)
        self.engine.decoder.context_prefix = context
        doc = ""
        for ch in typed:
            for action in self.engine.key(ch):
                if action[0] == "edit":
                    back, text = action[1], action[2]
                    doc = doc[:-back] if back else doc
                    doc += text
            doc += ch
        return doc


class TestNoWrongCapitalization(unittest.TestCase):
    'Capitalize the first word only when the sentence start is certain.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _engine()

    def setUp(self):
        self.type_text = _Tipper(self.engine)

    def test_certain_start_capitalizes(self):
        self.assertTrue(self.type_text("wie geht es dir ", start_certain=True)
                        .startswith("Wie"))

    def test_uncertain_start_keeps_lowercase(self):
        self.assertTrue(self.type_text("wie geht es dir ", start_certain=False)
                        .startswith("wie"))

    def test_reported_sentence_stays_lowercase(self):
        # The reported mid-sentence case must never introduce "Wie".
        self.assertEqual(
            self.type_text("wie der aktuelle stand ist ", start_certain=False,
                       context="Schau dir an "),
            "wie der aktuelle Stand ist ")


class TestNounEvidence(unittest.TestCase):
    'Nouns retain noun evidence even when their lowercase verb form is more frequent. Closed word classes never become nouns merely because capitalized variants occur.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _engine()

    def test_evidence_instead_of_majority(self):
        lex = self.engine.lexicon
        for word in ("stand", "recht", "grund", "dank"):
            with self.subTest(word=word):
                self.assertIsNotNone(lex.noun_form_logp(word))
        for word in ("wissen", "laufen", "besten", "meisten"):
            with self.subTest(word=word):
                self.assertIsNone(lex.noun_form_logp(word))

    def test_noun_phrase_allows_capital(self):
        g = self.engine.decoder.grammar
        self.assertTrue(g.may_capitalise("der aktuelle ", "stand"))
        self.assertTrue(g.may_capitalise("ein guter ", "grund"))

    def test_closed_word_classes_stay_lowercase(self):
        g = self.engine.decoder.grammar
        for before, word in (("wir entscheiden das ", "je"),
                             ("das ", "hier"),
                             ("das ", "dort"),
                             ("das ", "nur")):
            with self.subTest(word=word):
                self.assertFalse(g.may_capitalise(before, word))

    def test_whole_sentences(self):
        type_text = _Tipper(self.engine)
        for typed, expected in (
                ("der aktuelle stand ist gut ", "der aktuelle Stand ist gut "),
                ("wir haben einen guten grund ", "wir haben einen guten Grund "),
                ("in diesem fall ist es anders ", "in diesem Fall ist es anders "),
                ("die meisten kommen morgen ", "die meisten kommen morgen "),
                ("das hier ist gut ", "das hier ist gut "),
                ("am besten machen wir es so ", "am besten machen wir es so ")):
            with self.subTest(typed=typed):
                self.assertEqual(type_text(typed), expected)


class TestAbbreviations(unittest.TestCase):
    'An abbreviation does not by itself start a new sentence.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _engine()

    def test_list_contains_reported_words(self):
        abbr_value = self.engine.decoder.grammar.abbreviations
        for word in ("usw", "etc", "usf", "mind", "bzw", "ggf", "vgl", "inkl"):
            with self.subTest(word=word):
                self.assertIn(word, abbr_value)

    def test_weekdays_count_only_capitalized(self):
        # "So." abbreviates Sunday; "so." ends a sentence.
        self.assertNotIn("so", self.engine.decoder.grammar.abbreviations)
        self.assertIn("so", self.engine.decoder.grammar.abbreviations_capital)
        self.assertTrue(self.engine._is_abbreviation("So"))
        self.assertFalse(self.engine._is_abbreviation("so"))
        self.assertTrue(self.engine.is_sentence_end("Ich denke das ist so."))
        self.assertFalse(self.engine.is_sentence_end("Wir treffen uns So."))

    def test_is_sentence_end(self):
        for text, expected in (("Wir gehen ins Kino.", True),
                               ("Er kommt nicht!", True),
                               ("Kommst du mit?", True),
                               ("Birnen usw.", False),
                               ("Birnen etc.", False),
                               ("das ist z.B.", False),
                               ("wir treffen H.", False),
                               ("wir sind fertig", False)):
            with self.subTest(text=text):
                self.assertIs(self.engine.is_sentence_end(text), expected)

    def test_whole_sentences(self):
        type_text = _Tipper(self.engine)
        for typed, expected in (
                ("wir haben Birnen usw. das ist alles ",
                 "wir haben Birnen usw. das ist alles "),
                ("wir haben Birnen etc. das ist alles ",
                 "wir haben Birnen etc. das ist alles "),
                ("wir gehen ins Kino. das ist gut ",
                 "wir gehen ins Kino. Das ist gut "),
                # The comma correctly comes from the subordinate-clause rule without "dass"
                # (OPINION_VERBS). This test checks capitalization after the period.
                ("Ich denke das ist so. das war es ",
                 "Ich denke, das ist so. Das war es "),
                ("Wir treffen uns So. das passt ",
                 "Wir treffen uns So. das passt ")):
            with self.subTest(typed=typed):
                self.assertEqual(type_text(typed), expected)


class TestInitials(unittest.TestCase):
    'A single initial followed by a period must not expand into a word.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _engine()

    def test_sentences_with_initials(self):
        type_text = _Tipper(self.engine)
        for typed in ("das gilt z. B. hier ",
                      "wir treffen H. Meier ",
                      "das ist o. ä. gemeint ",
                      "Punkt b. folgt gleich ",
                      "wir sind in D. angekommen ",
                      "das gilt u. a. hier "):
            with self.subTest(typed=typed):
                self.assertEqual(type_text(typed), typed)


if __name__ == "__main__":
    unittest.main()


def test_earlier_text_in_the_field_goes_to_the_model_as_context():
    info = _start_info(_Ctx("Hi Sam, thanks for the slides. I will ", sentence="I will "))
    assert info[2] == " I will " and info[3] == "Hi Sam, thanks for the slides."
