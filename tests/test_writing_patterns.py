"""Actual input-path regressions from the second September 8 report."""
import unittest
from pathlib import Path
from unittest.mock import patch

from mora.engine.core import DEFAULTS, Engine
from test_core import Screen
from test_reported_sentences import _type_text
from mora.engine.writing_patterns import continuation, enumeration_positions

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


class WritingPatterns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.de = Engine(BASE, language="de", get_setting=dict(DEFAULTS).get, load_personal=False)
        cls.en = Engine(BASE, language="en", get_setting=dict(DEFAULTS).get, load_personal=False)

    def test_endings_and_user_message(self):
        for typed, expected in (
            ("du arbeitst heute", "du arbeitest heute"),
            ("du machts das", "du machst das"),
            ("du laufst heute", "du läufst heute"),
            ("er arbeitest heute", "er arbeitet heute"),
            ("heute geht wir nach Hause", "heute gehen wir nach Hause"),
            ("gehst wir heute", "gehen wir heute"),
            ("weil du den Text schreiben.", "weil du den Text schreibst."),
            ("das ist sum Beispiel falsch", "das ist zum Beispiel falsch"),
            ("die Wörter werden falsch konjugiert", "die Wörter werden falsch konjugiert"),
            ("Im Deutschen Wird immer noch falsch konjugiert", "Im Deutschen wird immer noch falsch konjugiert"),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.de, typed), expected)

    def test_modal_and_ambiguous_guards(self):
        for text in ("weil du heute kommen kannst", "weil du den Text schreiben willst",
                     "weil ich sie gehen sehe", "ich sehe sie gehen", "ihr Wagen steht hier",
                     "sie gehen heute", "sie geht heute", "mit ihr gehen wir", "wir haben gearbeitet"):
            with self.subTest(text=text):
                self.assertEqual(_type_text(self.de, text), text)
        self.assertEqual(_type_text(self.en, "the sum is correct"), "the sum is correct")

    def test_phrase_completion_and_tab(self):
        for engine, prefix, next_word in (
            (self.de, "mit freundlichen ", "Grüßen"),
            (self.de, "auf jeden ", "Fall"),
            (self.de, "stellen wir zur ", "Verfügung"),
            (self.en, "looking forward ", "to"),
            (self.en, "please let me ", "know"),
            (self.en, "thank you ", "for"),
        ):
            with self.subTest(prefix=prefix):
                engine.reset(False, True)
                screen = Screen(engine).type(prefix)
                self.assertIsNotNone(screen.suggestion)
                self.assertEqual(screen.suggestion.form, next_word)
                self.assertEqual(screen.suggestion.typed, "")
                screen.tab()
                self.assertEqual(screen.text, prefix + next_word)
        self.de.reset(False, True)
        screen = Screen(self.de).type("mit freundlichen G")
        self.assertEqual(screen.suggestion.form, "Grüßen")
        screen.tab()
        self.assertEqual(screen.text, "mit freundlichen Grüßen")

    def test_phrase_guards_and_reset(self):
        # continuation returns a word and confidence. A one-word key is often ambiguous: "zum" is
        # followed by "Beispiel" only 29% of the time, alongside Thema, Einsatz and Teil.
        for text in ("das ist ", "https://x/zum ", "zum. ", "mit, freundlichen "):
            self.assertIsNone(continuation("de", text), text)
        word, confidence = continuation("de", "zum ")
        self.assertEqual(word, "Beispiel")
        self.assertLess(confidence, 0.5)
        # Below this confidence, no-prefix offers stay silent; a typed prefix can still justify
        # an offer.
        self.de.reset(False, True)
        self.assertIsNone(Screen(self.de).type("zum ").suggestion)
        self.de.reset(False, True)
        self.assertEqual(Screen(self.de).type("zum Bei").suggestion.form, "Beispiel")
        self.de.reset(False, True)
        screen = Screen(self.de).type("mit freundlichen ")
        screen.backspace()
        self.assertIsNone(screen.suggestion)
        self.de.reset(False, True)
        self.assertIsNone(self.de.decoder.current)

    def test_lists(self):
        for engine, typed, expected in (
            (self.de, "ich kaufe Brot Milch und Eier", "ich kaufe Brot, Milch und Eier"),
            (self.de, "rot grün blau", "rot, grün, blau"),
            (self.en, "we need bread milk and eggs", "we need bread, milk and eggs"),
            (self.en, "red green blue", "red, green, blue"),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(engine, typed), expected)
        for lang, text in (("de", "das ist ein großer roter Wagen "),
                           ("de", "Brot und Milch und Eier "),
                           ("en", "New York City "), ("en", "a large red car "),
                           ("en", "red and green "), ("de", "rot grün ")):
            self.assertEqual(enumeration_positions(lang, text), ())

    def test_existing_read_only_subject(self):
        self.de.reset(False, True)
        self.de.decoder.context_prefix = "du "
        self.assertEqual(Screen(self.de).type("arbeitst ").text, "arbeitest ")


class LiteralCorrections(unittest.TestCase):
    def test_multiple_commas_keep_original_text_and_caret(self):
        from mora.win.hook import _edit_inputs
        from test_win import key_event, FakeScreen
        screen = FakeScreen()
        screen.text = "red green blue"
        screen.inject(_edit_inputs(14, "red, green, blue", key_event(" "), before=screen.text))
        self.assertEqual(screen.text, "red, green, blue")
        self.assertEqual(screen.caret, len(screen.text))

    def test_case_correction_does_not_replay_unchanged_suffix(self):
        from mora.win.hook import _edit_inputs, _KEYEVENTF_UNICODE
        from test_win import key_event, FakeScreen
        for old, new in (("i", "I"), ("i can help", "I can help"), ("Wird", "wird")):
            with self.subTest(old=old):
                screen = FakeScreen()
                screen.text = old
                events = _edit_inputs(len(old), new, key_event(" "), before=old)
                self.assertTrue(any(e.ki.dwFlags == _KEYEVENTF_UNICODE for e in events))
                screen.inject(events)
                self.assertEqual(screen.text, new)


if __name__ == "__main__":
    unittest.main()
