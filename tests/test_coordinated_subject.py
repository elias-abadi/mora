'A coordinated subject takes plural agreement. Nearby nouns must not turn the verb into a singular form (24 September 2026).'
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"
sys.path.insert(0, str(ROOT / "eval"))

from benchmark import Tipper  # noqa: E402


class CoordinatedSubject(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = Tipper("de")

    def test_series_stays_plural(self):
        for sentence in ("du und ich gehen morgen ",
                     "ich und du sind ein ",
                     "meine frau und ich haben das ",
                     "du, er und ich gehen morgen ",
                     "du oder ich machen das ",
                     "weder du noch ich wissen das ",
                     "sowohl du als auch ich haben recht "):
            result = self.t.type_text(sentence)
            self.assertEqual(result.lower(), sentence, sentence)

    def test_two_clauses_still_corrected(self):
        self.assertIn("ich gehe", self.t.type_text("ich komme und ich gehst heute "))


if __name__ == "__main__":
    unittest.main()
