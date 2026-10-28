"""Setting `fix_case` off: mora leaves the writer's capitalisation alone -
in autocorrection, autofill and the AI revision (keep_case.py)."""
from __future__ import annotations

import re
import unittest

from mora.engine.core import DEFAULTS
from mora.keep_case import follow_case, keep_case
from tests.test_core import BASE_DIR, Engine, Screen

_ENGINES: dict[tuple, Engine] = {}


def _screen(fix_case: bool, language: str = "de") -> Screen:
    key = (fix_case, language)
    if key not in _ENGINES:
        values = dict(DEFAULTS, min_prefix=2, fix_case=fix_case)
        _ENGINES[key] = Engine(BASE_DIR, language=language, get_setting=values.get, load_personal=False)
    e = _ENGINES[key]
    e.reset(start_certain=True)
    e._rejected.clear()
    e.guess.reset()
    return Screen(e)


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text)


class TestKeepCase(unittest.TestCase):
    def test_only_casing_changed_goes_back(self):
        self.assertEqual(keep_case("hallo welt. wie gehts", "Hallo Welt. Wie geht's"),
                         "hallo welt. wie geht's")

    def test_corrected_word_follows_typed_casing(self):
        self.assertEqual(keep_case("ich habe ein hasu", "Ich habe ein Haus"), "ich habe ein haus")
        self.assertEqual(follow_case("Hasu", "haus"), "Haus")
        self.assertEqual(follow_case("HASU", "Haus"), "HAUS")

    def test_inserted_words_keep_their_spelling(self):
        self.assertEqual(keep_case("ich hoffe das klappt", "Ich hoffe, dass es klappt"),
                         "ich hoffe, dass es klappt")

    def test_identical(self):
        self.assertEqual(keep_case("abc", "abc"), "abc")


class TestEngine(unittest.TestCase):
    SENTENCES = (
        ("de", "ich habe heute ein auto gekauft. das war teuer. "),
        ("de", "hast du morgen zeit "),
        ("en", "i think its fine. we can go on monday "),
    )

    def test_no_casing_changes_while_typing(self):
        for language, sentence in self.SENTENCES:
            with self.subTest(sentence=sentence):
                on = _screen(True, language).type(sentence).text
                off = _screen(False, language).type(sentence).text
                self.assertNotEqual(on, sentence, "the sentence must have something to fix")
                typed, got = _words(sentence), _words(off)
                # every word that is still there keeps exactly the typed casing
                for word in got:
                    lowered = [w for w in typed if w.lower() == word.lower()]
                    if lowered:
                        self.assertIn(word, lowered, off)
                self.assertFalse(any(c.isupper() for c in off), off)

    def test_typos_still_corrected(self):
        off = _screen(False).type("ich habe ein hasu gekauft ").text
        self.assertIn("haus", off)
        self.assertNotIn("Haus", off)

    def test_autofill_keeps_typed_prefix(self):
        s = _screen(False).type("wir sehen uns am mon")
        if s.suggestion is not None:
            self.assertTrue(s.suggestion.form.startswith("mon"), s.suggestion.form)
            self.assertFalse(any(c.isupper() for c in s.suggestion.form), s.suggestion.form)


class TestAiShortcut(unittest.TestCase):
    def test_revision_keeps_casing(self):
        from mora.ai_improver import AiImprover
        values = {"fix_case": False}
        ai = AiImprover(".", get_setting=values.get)
        ai._improve = lambda text: "Ich habe heute ein Auto gekauft, das war teuer."
        self.assertEqual(ai.improve("ich habe heute ein auto gekauft das war teuer"),
                         "ich habe heute ein auto gekauft, das war teuer.")
        values["fix_case"] = True
        self.assertEqual(ai.improve("ich habe heute ein auto gekauft das war teuer"),
                         "Ich habe heute ein Auto gekauft, das war teuer.")


if __name__ == "__main__":
    unittest.main()
