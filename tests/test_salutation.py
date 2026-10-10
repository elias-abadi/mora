'After a German salutation ending with a comma and Enter, continue in lowercase. The engine decides from the completed line; a blank line preserves that decision (25 September 2026).'
from __future__ import annotations

import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


def _engine(language):
    values = dict(DEFAULTS, language=language)
    return Engine(BASE, language=language, get_setting=values.get, load_personal=False)


def _type_text(engine: Engine, text: str) -> str:
    engine.recent.reset()
    engine.reset(start_certain=True, clean_start=True)
    doc = ""
    for ch in text:
        # Match the hook: Enter calls finish_line, then resets from the application's prefix
        # (start_info and is_sentence_end).
        for action in (engine.finish_line() if ch == "\n" else engine.key(ch)):
            if action[0] == "edit":
                back, replacement = action[1], action[2]
                doc = doc[:-back] if back else doc
                doc += replacement
        doc += ch
        if ch == "\n":
            engine.reset(start_certain=engine.is_sentence_end(doc), clean_start=True)
    return doc


class German(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = _engine("de")

    def test_lowercase_after_salutation(self):
        text = _type_text(self.engine, "Hallo Frau Weber,\n\nich wollte fragen ")
        self.assertIn("\nich wollte", text)

    def test_capital_after_a_sentence(self):
        text = _type_text(self.engine, "Das war alles.\n\nich melde mich ")
        self.assertIn("\nIch melde", text)

    def test_window_path(self):
        self.assertFalse(self.engine.is_sentence_end("Hallo Frau Weber,\n\n"))
        self.assertFalse(self.engine.is_sentence_end("Liebe Anna,\n"))
        self.assertTrue(self.engine.is_sentence_end("Das war alles.\n\n"))
        self.assertTrue(self.engine.is_sentence_end("Viele Grüße\n"))


class HookAfterEnter(unittest.TestCase):
    'The live reset path must ask the engine whether the completed line starts a new sentence.'

    def test_salutation_blank_line_and_sentence(self):
        from unittest.mock import Mock
        from mora.win.hook import TypingAssistant
        engine = _engine("de")
        app = TypingAssistant(engine, lambda _k: False, listener=Mock())
        engine.reset(start_certain=True, clean_start=True)
        for ch in "Hallo Frau Weber,":
            engine.key(ch)
        self.assertFalse(app._sentence_start_after_enter())
        engine.reset(start_certain=False, clean_start=True)      # Leerzeile
        self.assertFalse(app._sentence_start_after_enter())
        for ch in "Das war alles.":
            engine.key(ch)
        self.assertTrue(app._sentence_start_after_enter())


class English(unittest.TestCase):
    def test_capital_after_salutation(self):
        engine = _engine("en")
        self.assertTrue(engine.is_sentence_end("Hi John,\n\n"))


if __name__ == "__main__":
    unittest.main()
