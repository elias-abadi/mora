'English phrasal verbs: inflection must account for the particle and the grammatical subject (24 September 2026).'
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"
sys.path.insert(0, str(ROOT / "eval"))

from benchmark import Tipper  # noqa: E402


class Particle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = Tipper("en")

    def test_particle_is_kept(self):
        for sentence in ("You can borrow my bike if you bring it back tonight. ",
                     "please turn it off now "):
            self.assertEqual(self.t.type_text(sentence), sentence)

    def test_agreement_is_kept(self):
        self.assertEqual(self.t.type_text("she go home now "), "she goes home now ")
        self.assertEqual(self.t.type_text("it work well "), "it works well ")

    def test_comma_is_kept(self):
        self.assertEqual(self.t.type_text("If you come we can talk. "), "If you come, we can talk. ")


if __name__ == "__main__":
    unittest.main()
