'Engine interface for underlining completed unknown words and reviewing them without persisting a decision accidentally.'
from __future__ import annotations

import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"
SENTENCE = "Das Blubberfax ist ein Schrumpfding und Anna kommt "


def engine_value(language="de"):
    values = dict(DEFAULTS, language=language, autofill=True, autocorrect=True)
    return Engine(BASE, language=language, get_setting=values.get, load_personal=False)


def type_text(e, text):
    e.recent.reset()
    e.reset(start_certain=False)
    buf = []
    for ch in text:
        for act in e.key(ch):
            if act[0] == "edit":
                _, back, t = act
                if back:
                    del buf[len(buf) - back:]
                buf.extend(t)
        buf.append(ch)
    return "".join(buf)


def fresh(text=SENTENCE, language="de"):
    e = engine_value(language)
    type_text(e, text)
    return e


class TestUncertainWords(unittest.TestCase):
    def test_unknown_words_are_reported(self):
        words = fresh().uncertain_words()
        self.assertEqual([w.text for w in words], ["Blubberfax", "Schrumpfding"])
        for w in words:
            self.assertEqual(w.reason, "unbekannt")
            # Without spell-check suggestions, the UI underlines the unknown word.
            self.assertIsNone(w.correction)

    def test_known_words_are_excluded(self):
        words = {w.text for w in fresh().uncertain_words()}
        for known in ("Das", "ist", "ein", "und", "kommt"):
            self.assertNotIn(known, words)

    def test_word_at_text_end_is_excluded(self):
        # The current word is still being typed; calling it unknown would measure typing speed.
        e = fresh("Das Blubberfax ist ein Schrumpfdin")
        self.assertEqual([w.text for w in e.uncertain_words()], ["Blubberfax"])

    def test_positions_are_correct(self):
        e = fresh()
        text = e.decoder.text
        for w in e.uncertain_words():
            with self.subTest(word=w.text):
                self.assertEqual(text[w.start:w.end], w.text)
                # The from-end offset anchors the same location while typing continues.
                self.assertEqual(len(text) - w.from_end, w.end)

    def test_ignore_applies_only_to_this_session(self):
        e = fresh()
        e.ignore_word("Schrumpfding")
        self.assertEqual([w.text for w in e.uncertain_words()], ["Blubberfax"])
        # With nothing persisted, a fresh engine cannot know the decision.
        self.assertNotIn("Schrumpfding", engine_value().dictionary_words())

    def test_add_and_remove(self):
        e = fresh()
        self.assertTrue(e.add_to_dictionary("Blubberfax"))
        self.assertFalse(e.add_to_dictionary("Blubberfax"))     # Already present.
        # The product name belongs to the initial vocabulary; this test concerns explicitly added
        # words.
        own_ = [w for w in e.dictionary_words() if w.lower() != "mora"]
        self.assertEqual(own_, ["Blubberfax"])
        self.assertEqual([w.text for w in e.uncertain_words()], ["Schrumpfding"])
        self.assertTrue(e.lexicon.is_known("Blubberfax"))
        self.assertTrue(e.remove_from_dictionary("Blubberfax"))
        self.assertNotIn("Blubberfax", e.dictionary_words())

    def test_added_word_is_no_longer_corrected(self):
        e = engine_value()
        e.add_to_dictionary("Blubberfax")
        self.assertEqual(type_text(e, "Das Blubberfax ist "), "Das Blubberfax ist ")

    def test_english_alike(self):
        e = fresh("The blubberfax is a shrumpthing and Anna comes ", "en")
        self.assertEqual([w.text for w in e.uncertain_words()],
                         ["blubberfax", "shrumpthing"])


if __name__ == "__main__":
    unittest.main()
