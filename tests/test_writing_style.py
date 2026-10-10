'Formal and informal English writing styles convert contractions in context; neutral mode preserves user wording. German is unaffected.'
import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


def _engine(style: str) -> Engine:
    values = dict(DEFAULTS, language="en", style=style)
    return Engine(BASE, language="en", get_setting=values.get, load_personal=False)


def _type_text(engine: Engine, text: str) -> str:
    engine.recent.reset()
    engine.reset(start_certain=False, clean_start=True)
    doc = ""
    for ch in text + " ":
        for action in engine.key(ch):
            if action[0] == "edit":
                back, replacement = action[1], action[2]
                doc = doc[:-back] if back else doc
                doc += replacement
        doc += ch
    return doc.strip()


class TestInformal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = _engine("informal")

    def test_contracts(self):
        for typed, wanted in (
                ("I am ready for the call", "I'm ready for the call"),
                ("we will send it tomorrow", "we'll send it tomorrow"),
                ("they are coming later today", "they're coming later today"),
                ("he is late again", "he's late again"),
                ("I do not know that", "I don't know that"),
                ("we cannot do that now", "we can't do that now"),
                ("I have seen the report", "I've seen the report")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)

    def test_negation_binds_stronger(self):
        # Contract "it will not" to "it won't" rather than "it'll not".
        self.assertEqual(_type_text(self.engine, "it will not work at all"),
                         "it won't work at all")
        self.assertEqual(_type_text(self.engine, "she is not here yet today"),
                         "she isn't here yet today")

    def test_ambiguous_is_kept(self):
        for sentence in ("I have a red car", "we have two options here",
                     "I had a good day"):
            with self.subTest(sentence=sentence):
                self.assertEqual(_type_text(self.engine, sentence), sentence)


class TestFormal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = _engine("formal")

    def test_expands(self):
        for typed, wanted in (
                ("I'm ready for the call", "I am ready for the call"),
                ("we'll send it tomorrow", "we will send it tomorrow"),
                ("I don't know that", "I do not know that"),
                ("they're coming later today", "they are coming later today"),
                ("it won't work at all", "it will not work at all"),
                ("I've seen the report", "I have seen the report"),
                ("I can't do that now", "I cannot do that now")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)

    def test_ambiguous_contractions_are_kept(self):
        # "he's" = he is ODER he has; "I'd" = I had ODER I would.
        for sentence in ("he's late again", "I'd rather not go", "that's the plan"):
            with self.subTest(sentence=sentence):
                self.assertEqual(_type_text(self.engine, sentence), sentence)


class TestNeutral(unittest.TestCase):
    'Neutral style preserves the wording the user typed.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _engine("neutral")

    def test_both_directions_are_kept(self):
        for sentence in ("I am ready for the call", "I'm ready for the call",
                     "we will send it tomorrow", "we'll send it tomorrow",
                     "I do not know that", "I don't know that"):
            with self.subTest(sentence=sentence):
                self.assertEqual(_type_text(self.engine, sentence), sentence)

    def test_unknown_value_counts_as_neutral(self):
        engine = _engine("schwaebisch")
        self.assertEqual(engine.decoder.grammar.style, "neutral")
        self.assertEqual(_type_text(engine, "I am ready for the call"),
                         "I am ready for the call")


class TestGermanUntouched(unittest.TestCase):
    'German has no equivalent contraction rule; the style setting leaves it unchanged.'

    def test_german_stays_as_typed(self):
        # Every language module receives the setting; German has no contraction rule and leaves
        # it alone.
        values = dict(DEFAULTS, language="de", style="informal")
        engine = Engine(BASE, language="de", get_setting=values.get, load_personal=False)
        self.assertIsNone(getattr(engine.decoder.grammar, "_style_edit", None))
        for sentence in ("ich habe das gesehen", "wir werden das machen",
                     "ich bin gleich da"):
            with self.subTest(sentence=sentence):
                self.assertEqual(_type_text(engine, sentence), sentence)


if __name__ == "__main__":
    unittest.main()
