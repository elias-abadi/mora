'Noun capitalization in the middle of a field must not depend on an article immediately before it. Cases reported on 21 September 2026.'
from __future__ import annotations

import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


class Midfield(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        values = dict(DEFAULTS, language="de")
        cls.g = Engine(BASE, language="de", get_setting=values.get,
                       load_personal=False).decoder.grammar

    def test_expectation(self):
        for before in ("hast du ", "du hast ", "hast du heute ", "morgen hast du ", "ich habe "):
            self.assertEqual(self.g.expectation(before)[0], "mittelfeld", before)
        self.assertEqual(self.g.expectation("kannst du ")[0], "infinitive")
        self.assertEqual(self.g.expectation("weil du ")[0], "finite")

    def test_noun_capitalized(self):
        for before, word in (("hast du ", "zeit"), ("du hast ", "zeit"), ("hast du heute ", "zeit"),
                             ("ich habe ", "hunger"), ("hast du ", "lust")):
            self.assertTrue(self.g.may_capitalise(before, word), (before, word))
            upper_value = word[:1].upper() + word[1:]
            self.assertGreater(self.g.factor(before, upper_value), 4.0 * self.g.factor(before, word))

    def test_subordinate_clause(self):
        # In verb-final subordinate clauses, the midfield precedes the finite verb.
        for before, word in (("wenn du ", "zeit"), ("weil ich ", "hunger"), ("ob er ", "lust"),
                             ("ich weiß, dass du ", "zeit")):
            self.assertTrue(self.g.may_capitalise(before, word), (before, word))
            upper_value = word[:1].upper() + word[1:]
            self.assertGreater(self.g.factor(before, upper_value), 4.0 * self.g.factor(before, word))
        for before, word in (("weil es mir ", "leid"), ("wenn er ", "weg"), ("wenn du ", "kommen"),
                             ("weil du ", "gegessen"), ("weil du ", "müde")):
            self.assertFalse(self.g.may_capitalise(before, word), (before, word))
        # The finite-verb interpretation remains preferred.
        self.assertGreater(self.g.factor("wenn du ", "hast"), self.g.factor("wenn du ", "Hast"))

    def test_stays_lowercase(self):
        for before, word in (("hast du ", "gegessen"), ("kannst du ", "kommen"),
                             ("es tut mir ", "leid"), ("er ist ", "weg"), ("er ist ", "schuld"),
                             ("wir nehmen ", "teil"), ("das findet ", "statt"), ("sie ist ", "reich"),
                             ("hast du ", "heute"), ("bist du ", "müde"), ("du hast ", "recht")):
            self.assertFalse(self.g.may_capitalise(before, word), (before, word))


if __name__ == "__main__":
    unittest.main()
