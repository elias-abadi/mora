'English contraction regressions from 17 September 2026. Evidence for detecting the language and repairing the contraction must use the same table, including the first word and the interval before automatic language switching.'
from __future__ import annotations

import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine
from mora.engine.language_guess import APOSTROPHE_REPAIRS, NEVER_WORD_END, evidence

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


def _engine(language: str, **overrides) -> Engine:
    values = dict(DEFAULTS)
    values["language"] = language
    values["auto_language"] = True
    values.update(overrides)
    return Engine(BASE, language=language, get_setting=values.get, load_personal=False)


class _Tipper:
    'Type a sentence character by character while maintaining its visible document and language state.'

    def __init__(self, engines: dict, start: str = "de"):
        self.engines = engines
        self.start = start

    def __call__(self, typed: str) -> str:
        e = self.engines[self.start]
        for m in self.engines.values():
            m.recent.reset()
            m.guess.reset()
            m.reset(start_certain=True, clean_start=True)
        doc = ""
        for ch in typed:
            for action in e.key(ch):
                if action[0] == "edit":
                    back, text = action[1], action[2]
                    doc = doc[:-back] if back else doc
                    doc += text
            doc += ch
            target = e.suggested_language()
            if target and target in self.engines:
                new_value = self.engines[target]
                new_value.refresh_settings()
                new_value.inherit_context(e)
                e = new_value
        return doc


class TestTable(unittest.TestCase):
    'Language evidence and contraction repair must consult the same table.'

    def test_each_contraction_is_also_evidence(self):
        for word in APOSTROPHE_REPAIRS:
            with self.subTest(word=word):
                self.assertEqual(evidence(word), "en")

    def test_target_has_an_apostrophe(self):
        for word, target in APOSTROPHE_REPAIRS.items():
            with self.subTest(word=word):
                self.assertIn("'", target)
                self.assertEqual(target.lower().replace("'", ""), word)

    def test_ordinary_words_are_excluded(self):
        # These forms are words in at least one supported language. The sentence, rather than a
        # lookup table, decides their reading.
        for word in ("im", "id", "wed", "lets", "well",
                     "were", "shed", "shell", "hell", "ill", "its"):
            with self.subTest(word=word):
                self.assertNotIn(word, APOSTROPHE_REPAIRS)

    def test_shes_allowed_hes_ambiguous(self):
        # Neither form is in either dictionary. Windows suggests "she's" first for "shes", but
        # "has", "his" and "hers" for "hes"; the competing readings differ.
        self.assertEqual(APOSTROPHE_REPAIRS.get("shes"), "she's")
        self.assertNotIn("hes", APOSTROPHE_REPAIRS)


class TestAtUnknownStart(unittest.TestCase):
    'Cover the first word of a message, whose sentence-start position is often unknown in browsers.'

    @classmethod
    def setUpClass(cls):
        cls.engines = {"de": _engine("de"), "en": _engine("en")}

    def _type_text(self, typed: str, attested: bool) -> str:
        e = self.engines["de"]
        for m in self.engines.values():
            m.recent.reset()
            m.guess.reset()
            m.reset(start_certain=False, clean_start=attested)
        doc = ""
        for ch in typed:
            for action in e.key(ch):
                if action[0] == "edit":
                    back, text = action[1], action[2]
                    doc = doc[:-back] if back else doc
                    doc += text
            doc += ch
            target = e.suggested_language()
            if target and target in self.engines:
                new_value = self.engines[target]
                new_value.refresh_settings()
                new_value.inherit_context(e)
                e = new_value
        return doc

    def test_no_word_ends_with_it(self):
        # Measured against both dictionaries: "dont" qualifies despite "hybodont", whose rate is
        # only 82 versus 110,908.
        for word in ("dont", "doesnt", "isnt", "thats", "youre", "wont", "didnt"):
            with self.subTest(word=word):
                self.assertIn(word, NEVER_WORD_END)
        # Keep the suffix guard for ordinary words: significant, wishes, parent, finished and
        # give.
        for word in ("cant", "shes", "arent", "hed", "ive"):
            with self.subTest(word=word):
                self.assertNotIn(word, NEVER_WORD_END)

    def test_first_word_without_known_caret(self):
        for typed, expected in (("dont know what to do ", "don't know what to do "),
                                ("doesnt work for me ", "doesn't work for me "),
                                ("thats not right ", "that's not right ")):
            with self.subTest(typed=typed):
                self.assertEqual(self._type_text(typed, attested=False), expected)

    def test_with_known_start_it_applies_to_all(self):
        for typed, expected in (("cant come today sorry ", "can't come today sorry "),
                                ("shes here already ", "she's here already ")):
            with self.subTest(typed=typed):
                self.assertEqual(self._type_text(typed, attested=True), expected)


class TestBeforeSwitch(unittest.TestCase):
    'Repair English contractions while German remains selected, before automatic language switching finishes.'

    @classmethod
    def setUpClass(cls):
        cls.engines = {"de": _engine("de"), "en": _engine("en")}
        cls.type_text = _Tipper(cls.engines, "de")

    def test_reported_sentences(self):
        for typed, expected in (
                ("i dont know what to do ", "I don't know what to do "),
                ("i cant come today ", "I can't come today "),
                ("you cant be serious right now ", "you can't be serious right now "),
                ("he doesnt want to come along ", "he doesn't want to come along "),
                ("we wont be there tomorrow ", "we won't be there tomorrow "),
                ("shes going to call you ", "she's going to call you "),
                ("i think shes here ", "I think she's here ")):
            with self.subTest(typed=typed):
                self.assertEqual(self.type_text(typed), expected)

    def test_german_is_untouched(self):
        typed = "das ist ein deutscher satz und bleibt deutsch "
        self.assertEqual(self.type_text(typed),
                         "Das ist ein deutscher Satz und bleibt deutsch ")

    def test_repair_is_silent_for_english(self):
        # In English the whole sentence decides; otherwise the noun in "such cant is unbearable"
        # would be lost.
        en = self.engines["en"]
        en.reset(start_certain=True, clean_start=True)
        en.decoder.refeed("such cant is ")
        self.assertIsNone(en._contraction_edit())

    def test_repair_is_silent_without_evidence(self):
        de = self.engines["de"]
        de.guess.reset()
        de.reset(start_certain=True, clean_start=True)
        de.decoder.refeed("dont ")
        self.assertIsNone(de._contraction_edit())


class TestWritingStyle(unittest.TestCase):
    'Informal style can contract a phrase even when its first word is already fixed.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _engine("en", style="informal")

    def _type_text(self, typed: str) -> str:
        self.engine.recent.reset()
        self.engine.reset(start_certain=False, clean_start=True)
        doc = ""
        for ch in typed:
            for action in self.engine.key(ch):
                if action[0] == "edit":
                    back, text = action[1], action[2]
                    doc = doc[:-back] if back else doc
                    doc += text
            doc += ch
        return doc

    def test_the_pronoun_follows(self):
        # Lowercase input first triggers "i" to "I", reproducing the failing path.
        for typed, expected in (("i am going home now ", "I'm going home now "),
                                ("i will do it later ", "I'll do it later "),
                                ("i have seen that before ", "I've seen that before ")):
            with self.subTest(typed=typed):
                self.assertEqual(self._type_text(typed), expected)

    def test_typed_capitalized_as_before(self):
        self.assertEqual(self._type_text("I am going home now "), "I'm going home now ")

    def test_the_rest_unchanged(self):
        for typed, expected in (("we will send it tomorrow ", "we'll send it tomorrow "),
                                ("they are coming over later ", "they're coming over later "),
                                ("she is going to call ", "she's going to call "),
                                ("do not worry about it ", "don't worry about it ")):
            with self.subTest(typed=typed):
                self.assertEqual(self._type_text(typed), expected)

    def test_full_verb_stays_spelled_out(self):
        # "I have a car" is not a perfect tense; do not contract to "I've".
        self.assertEqual(self._type_text("i have a car here "), "I have a car here ")

    def test_trim_only_with_same_start(self):
        from mora.engine.english import EnglishContext
        clip = EnglishContext._behind_barrier
        # The fixed "I" is unchanged by the replacement "I am" to "I'm".
        self.assertEqual(clip("I am here", 1, 0, 4, "I'm"), (1, 4, "'m"))
        # With no preceding edit, behavior stays the same.
        self.assertEqual(clip("I am here", 0, 0, 4, "I'm"), (0, 4, "I'm"))
        # Reject if the barrier extends beyond the shared prefix.
        self.assertIsNone(clip("I am here", 2, 0, 4, "I'm"))


if __name__ == "__main__":
    unittest.main()
