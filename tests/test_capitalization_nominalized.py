'A following finite verb identifies an ambiguous noun, while German contractions of preposition and article nominalize infinitives. A later auxiliary must not override that determiner evidence (24 September 2026).'
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"
sys.path.insert(0, str(ROOT / "eval"))

from benchmark import Tipper  # noqa: E402


class Capitalization(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = Tipper("de")

    def test_capitalization(self):
        for typed, should in (("die frage ist berechtigt ", "die Frage ist berechtigt "),
                              ("beim laufen habe ich mir wehgetan ", "beim Laufen habe ich mir wehgetan "),
                              ("zum essen gehen wir ", "zum Essen gehen wir ")):
            self.assertEqual(self.t.type_text(typed), should)

    def test_stays_lowercase(self):
        for sentence in ("die frage ich mal ", "die sage ich dir "):
            self.assertEqual(self.t.type_text(sentence), sentence)


if __name__ == "__main__":
    unittest.main()
