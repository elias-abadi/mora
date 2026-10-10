'The minimum confidence for displayed suggestions must not change automatic corrections.'
import unittest

from eval import harness
from eval.offer_floor_check import cases, run_one
from eval.system_intent import IntentSystem


class TestOfferFloorCorrections(unittest.TestCase):
    def test_corrections_unchanged_for_irregular_words(self):
        for language in ("de", "en"):
            harness.LANGUAGE = language
            old = IntentSystem(language=language, offer_floor=0.0)
            new = IntentSystem(language=language, offer_floor=0.4)
            items = [case for case in cases(language, 0, 0, 0)
                     if case["group"].startswith("unregelmaessig_")]
            self.assertGreaterEqual(len(items), 50)
            for case in items:
                with self.subTest(language=language, word=case["typed"]):
                    self.assertEqual(run_one(old, case), run_one(new, case))


if __name__ == "__main__":
    unittest.main()
