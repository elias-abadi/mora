'Application input queues can lag behind the shadow buffer without contradicting it. An earlier document suffix that matches a prefix of the shadow is evidence of lag, not a reason to reject every edit. Regressions from 9 September 2026.'
from __future__ import annotations

import unittest

from mora.main import MIN_OVERLAP, _backlog


class TestBacklog(unittest.TestCase):
    def test_tie(self):
        self.assertEqual(_backlog("abc ich glaube dass ", "ich glaube dass "), 0)

    def test_application_lags_behind(self):
        self.assertEqual(_backlog("abc ich glaube dass", "ich glaube dass "), 1)
        self.assertEqual(_backlog("abc ich glaube da", "ich glaube dass "), 3)

    def test_measured_cases(self):
        # Actual mora.log excerpts: the target application reported a backlog of seven and eight
        # characters.
        self.assertEqual(
            _backlog("Let's see if this one works no",
                        "ee if this one works now so I "), 7)
        self.assertEqual(
            _backlog("nothing changed in this case.\n\nLet's see if this one works n",
                        "ee if this one works now so I "), 8)

    def test_foreign_text_is_a_conflict(self):
        self.assertIsNone(_backlog("ganz anderer Text hier", "ich glaube dass "))

    def test_too_short_overlap_does_not_count(self):
        # One matching character can be coincidence and supplies no evidence.
        self.assertLess(1, MIN_OVERLAP)
        self.assertIsNone(_backlog("voellig anderes i", "ich glaube dass "))

    def test_casing_does_not_count(self):
        # While an edit is pending, the document already has "I" and the shadow still has "i".
        self.assertEqual(
            _backlog("works now so I think that we", "i think that we sti"), 4)

    def test_empty_inputs(self):
        self.assertIsNone(_backlog("", "ich glaube "))
        self.assertIsNone(_backlog("ich glaube ", ""))

    def test_carriage_return_is_harmless(self):
        self.assertEqual(_backlog("abc\r\nich glaube dass", "ich glaube dass "), 1)


if __name__ == "__main__":
    unittest.main()
