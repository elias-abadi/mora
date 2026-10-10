'After German "die", an infinitive is usually a finite verb with a demonstrative subject. Nominalized infinitives take "das"; attested plural nouns remain possible and the following word resolves them. A finite verb following a sentence-initial ambiguous noun supplies positive noun evidence.'
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"
sys.path.insert(0, str(ROOT / "eval"))

from benchmark import Tipper  # noqa: E402


class CapitalizationAfterDie(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = Tipper("de")

    def test_stays_lowercase(self):
        for sentence in ("aber die sehen es anders ", "die wissen das schon ",
                     "die kommen gleich ", "die machen das schon ",
                     "ich finde die sehen gut aus ", "die fragen immer nach ",
                     "die arbeiten zusammen ", "die denken anders "):
            self.assertEqual(self.t.type_text(sentence), sentence)

    def test_capitalization(self):
        for typed, should in (("das essen war gut ", "das Essen war gut "),
                              ("die fragen sind schwer ", "die Fragen sind schwer "),
                              ("das neue auto ist toll ", "das neue Auto ist toll ")):
            self.assertEqual(self.t.type_text(typed), should)


if __name__ == "__main__":
    unittest.main()
