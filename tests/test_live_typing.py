# -*- coding: utf-8 -*-
'Regressions from 14 September 2026 through the actual input path: sentence starts, Enter, language switching, addresses and next-word cards.'
from __future__ import annotations

import sys
import unittest
from pathlib import Path

if sys.platform != "win32":
    print("Diese Tests brauchen Windows.")
    raise SystemExit(0)

from mora.engine.core import DEFAULTS, Engine                              # noqa: E402
from mora.win.hook import TypingAssistant                               # noqa: E402
from mora.win.llhook import VK_RETURN                                   # noqa: E402
from test_e2e import RealWin32EditWindow, key_event, special    # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BASE_DIR = ROOT / "mora" / "data"


class LiveFall(unittest.TestCase):
    'Shared fixture with one native window and two language engines; no typing hook is installed.'

    @classmethod
    def setUpClass(cls):
        cls.win = RealWin32EditWindow()
        cls.en = Engine(BASE_DIR, language="en", get_setting=DEFAULTS.get,
                        load_personal=False)
        cls.de = Engine(BASE_DIR, language="de", get_setting=DEFAULTS.get,
                        load_personal=False)

    @classmethod
    def tearDownClass(cls):
        cls.win.destroy()

    def start(self, engine, clean: bool = True, certain: bool = False):
        """Empty field, fresh context, a new assistant in front."""
        self.win.clear()
        engine.recent.reset()
        engine.guess.reset()
        engine.reset(start_certain=certain, clean_start=clean)
        values = dict(DEFAULTS)
        values["enabled"] = True
        self.a = TypingAssistant(engine, values.get, inject=self.win.inject)
        return self.a

    def feed(self, text: str) -> None:
        for ch in text:
            ev = key_event(ch)
            self.win._shift = ev.shift
            self.a._handle_key(ev)
            self.a._handle_key(key_event(ch, down=False))
        self.win.pump()

    def enter(self) -> None:
        self.a._handle_key(special(VK_RETURN))
        self.win.pump()

    def text(self) -> str:
        return self.win.get_text()


class EnglishPronounLive(LiveFall):
    def test_pronoun_reaches_the_application(self):
        for input_text, expected in (("i think so. ", "I think so. "),
                                  ("he said i was right. ", "he said I was right. "),
                                  ("i'm on my way ", "I'm on my way ")):
            with self.subTest(input_text=input_text):
                self.start(self.en)
                self.feed(input_text)
                self.assertEqual(self.text(), expected)
                self.assertEqual(self.a.aborted_edits, 0)

    def test_pronoun_even_if_application_is_silent(self):
        'English I can be recognized even when the application does not reveal preceding text.'
        self.start(self.en, clean=False)
        self.assertTrue(self.en.decoder.unsafe_first)
        self.feed("i think so. ")
        self.assertEqual(self.text(), "I think so. ")

    def test_pronoun_even_with_german_selected(self):
        'Repair an unambiguous English pronoun before language switching completes.'
        self.start(self.de)
        self.feed("hello there. i think we should meet. ")
        self.assertIn("I think", self.text())

    def test_capital_i_is_not_lowered_again(self):
        'A repair must not undo a capital the user already typed.'
        self.start(self.en)
        self.feed("I think so. ")
        self.assertEqual(self.text(), "I think so. ")


class EnterEndsTheWordLive(LiveFall):
    'Check text before the physical line break, which is delivered through the ordinary key path.'

    def test_pending_edit_arrives_before_line_break(self):
        for engine, input_text, expected in ((self.en, "i", "I"),
                                          (self.en, "i think i", "I think I"),
                                          (self.de, "auf englisch", "auf Englisch")):
            with self.subTest(input_text=input_text):
                self.start(engine)
                self.feed(input_text)
                self.enter()
                self.assertEqual(self.text(), expected)
                self.assertEqual(self.a.aborted_edits, 0)

    def test_without_pending_edit_nothing_changes(self):
        for engine, input_text in ((self.en, "the cat"), (self.de, "das Haus"), (self.de, "")):
            with self.subTest(input_text=input_text):
                self.start(engine)
                self.feed(input_text)
                self.enter()
                self.assertEqual(self.text(), input_text)

    def test_new_line_is_corrected_again(self):
        'A new sentence after Enter receives the same pronoun correction.'
        self.start(self.en)
        self.feed("Hello.")
        self.enter()
        self.feed("i think so. ")
        self.assertEqual(self.text(), "Hello.I think so. ")

    def test_several_lines_in_a_row(self):
        self.start(self.en)
        for line in ("i am here", "i will go", "the cat sat"):
            self.feed(line)
            self.enter()
        # Enter establishes a certain sentence start, so "the" becomes capitalized.
        self.assertEqual(self.text(), "I am hereI will goThe cat sat")


class MarkennameLive(LiveFall):
    def test_brand_mid_sentence(self):
        for engine, input_text, expected in (
                (self.de, "ich nutze chatgpt dafür ", "ich nutze ChatGPT dafür "),
                (self.de, "mit youtube und paypal ", "mit YouTube und PayPal "),
                (self.en, "i use chatgpt and openai ", "I use ChatGPT and OpenAI ")):
            with self.subTest(input_text=input_text):
                self.start(engine)
                self.feed(input_text)
                self.assertEqual(self.text(), expected)

    def test_an_address_stays_an_address(self):
        'A name correction must not rewrite part of an address or identifier.'
        for input_text, expected in (
                ("schau auf youtube.com nach ", "schau auf youtube.com nach "),
                # The sentence rule capitalizes "Datei" without modifying the identifier.
                ("die datei heisst paypal.pdf ", "die Datei heisst paypal.pdf "),
                ("lade es von youtube.com/watch herunter ",
                 "lade es von youtube.com/watch herunter "),
                ("schreib an info-paypal.de ", "schreib an info-paypal.de ")):
            with self.subTest(input_text=input_text):
                self.start(self.de)
                self.feed(input_text)
                self.assertEqual(self.text(), expected)

    def test_sentence_start_stays_capitalized(self):
        'Address protection must not disable ordinary sentence-start capitalization.'
        for input_text, expected in (("das ist ein haus. ", "das ist ein Haus. "),
                                  ("ich habe eine frage. ", "ich habe eine Frage. ")):
            with self.subTest(input_text=input_text):
                self.start(self.de)
                self.feed(input_text)
                self.assertEqual(self.text(), expected)


class NoBlockLive(LiveFall):
    'Next-word cards without typed prefixes after frequent word pairs.'

    def card(self, engine, text: str):
        self.start(engine)
        self.feed(text)
        sug = engine.decoder.current
        if sug is None or sug.typed != "" or sug.replaces:
            return None
        return sug.form

    def test_reported_blocks_stay_gone(self):
        for engine, text in ((self.en, "I've put the receipt in the "),
                             (self.en, "the letter is in the blue envelope by the "),
                             (self.en, "she asked me to be "),
                             (self.de, "das ist in der "),
                             (self.de, "wir treffen uns unter anderem ")):
            with self.subTest(text=text):
                self.assertIsNone(self.card(engine, text))

    def test_a_real_phrase_still_appears(self):
        self.assertEqual(self.card(self.en, "please let me "), "know")
        self.assertEqual(self.card(self.de, "mit freundlichen "), "Grüßen")


if __name__ == "__main__":
    unittest.main(verbosity=2)
