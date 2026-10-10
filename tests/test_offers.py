'Count completion displays and outcomes during real use, including cards without a prefix. Calibration buckets must account for exactly one display each and must not omit short words.'
from __future__ import annotations

import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


class TestOfferOutcome(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = Engine(BASE, get_setting=dict(DEFAULTS).get, load_personal=False)

    def setUp(self):
        for k in ("w_words", "w_shown", "w_taken", "w_right", "w_wrong", "w_missed_keys"):
            self.engine.stats[k] = 0.0
        self.engine.recent.reset()
        self.engine.reset(start_certain=True)

    def type(self, s: str) -> None:
        for ch in s:
            self.engine.key(ch)

    def test_short_words_do_not_count(self):
        self.type("der die das ")
        self.assertEqual(self.engine.stats["w_words"], 0)

    def test_word_without_suggestion_counts_only_as_word(self):
        self.type("Hallo ")
        self.assertEqual(self.engine.stats["w_words"], 1)
        self.assertEqual(self.engine.stats["w_shown"] - self.engine.stats["w_taken"]
                         - self.engine.stats["w_right"] - self.engine.stats["w_wrong"], 0)

    def test_each_number_stays_in_its_lane(self):
        """shown = accepted + correctly ignored + wrongly ignored."""
        self.type("Vielen Dank fuer deine schnelle Antwort und viele Gruesse zurueck ")
        st = self.engine.stats
        self.assertGreater(st["w_words"], 5)
        self.assertLessEqual(st["w_shown"], st["w_words"])
        self.assertEqual(st["w_shown"], st["w_taken"] + st["w_right"] + st["w_wrong"])

    def test_accept_counts_as_accept(self):
        self.engine.reset(start_certain=True)
        for ch in "Vielen Dank fuer deine schnelle Antw":
            self.engine.key(ch)
        if self.engine.decoder.current is not None:
            before = self.engine.stats["w_taken"]
            # Preceding words were counted already. Measure only the effect of accepting the
            # suggestion, which must not count as a correct-but-ignored offer.
            correct = self.engine.stats["w_right"]
            self.engine.accept()
            self.assertEqual(self.engine.stats["w_taken"], before + 1)
            self.assertEqual(self.engine.stats["w_right"], correct)

    def test_saved_keystrokes_only_for_correct(self):
        st = self.engine.stats
        self.type("Ich schicke dir die Unterlagen bis Freitag ")
        if st["w_right"] == 0:
            self.assertEqual(st["w_missed_keys"], 0)
        else:
            self.assertGreater(st["w_missed_keys"], 0)

    def test_counters_survive_reset_without_double_count(self):
        self.type("Antwort ")
        one = self.engine.stats["w_words"]
        self.engine.reset(start_certain=True)
        self.type("Antwort ")
        self.assertEqual(self.engine.stats["w_words"], one + 1)


class TestBuckets(unittest.TestCase):
    'Confidence and word-length buckets calibrate the display threshold from observed outcomes.'

    @classmethod
    def setUpClass(cls):
        cls.engine = Engine(BASE, get_setting=dict(DEFAULTS).get, load_personal=False)

    def setUp(self):
        for k in list(self.engine.stats):
            if k.startswith("w_"):
                self.engine.stats[k] = 0.0
        self.engine.recent.reset()
        self.engine.reset(start_certain=True)

    def type(self, s: str) -> None:
        for ch in s:
            self.engine.key(ch)

    def test_bucket_limits(self):
        f = self.engine._slots
        self.assertEqual(f(1, 0.0), ("w_k1", "w_p0"))
        self.assertEqual(f(2, 0.19), ("w_k2", "w_p0"))
        self.assertEqual(f(3, 0.20), ("w_k3", "w_p2"))
        self.assertEqual(f(4, 0.59), ("w_k4", "w_p4"))
        self.assertEqual(f(9, 0.60), ("w_k4", "w_p6"))   # Four or more share one histogram bucket.
        self.assertEqual(f(5, 0.80), ("w_k4", "w_p8"))
        self.assertEqual(f(1, 1.00), ("w_k1", "w_p8"))

    def test_each_bucket_counts_exactly_one_display(self):
        'The bucket sum for a question equals w_shown exactly.'
        self.type("Vielen Dank fuer deine schnelle Antwort und viele Gruesse ")
        st = self.engine.stats
        self.assertGreater(st["w_shown"], 0)
        prefix = sum(st.get(f"w_k{i}", 0.0) for i in (1, 2, 3, 4))
        sure = sum(st.get(f"w_p{i}", 0.0) for i in (0, 2, 4, 6, 8))
        self.assertEqual(prefix, st["w_shown"])
        self.assertEqual(sure, st["w_shown"])

    def test_correct_means_the_same_in_every_bucket(self):
        self.type("Ich schicke dir die Unterlagen bis Freitag und melde mich ")
        st = self.engine.stats
        correct = st["w_right"] + st["w_taken"]
        self.assertEqual(sum(st.get(f"w_k{i}_ok", 0.0) for i in (1, 2, 3, 4)), correct)
        self.assertEqual(sum(st.get(f"w_p{i}_ok", 0.0) for i in (0, 2, 4, 6, 8)), correct)

    def test_card_without_prefix_is_counted(self):
        'Cards without prefixes previously had no observation because the counter recognized only typed-prefix offers.'
        e = self.engine
        e.reset(start_certain=True)
        e._card_offer = ("Verfuegung", 0.9)
        e._score_offer("Verfuegung")
        self.assertEqual(e.stats["w_karte"], 1)
        self.assertEqual(e.stats["w_karte_ok"], 1)
        self.assertEqual(e.stats.get("w_karte_taken", 0.0), 0)
        e._card_offer = ("Verfuegung", 0.9)
        e._score_offer("Antwort")
        self.assertEqual(e.stats["w_karte"], 2)
        self.assertEqual(e.stats["w_karte_ok"], 1)

    def test_short_words_count_for_the_card(self):
        'Whole-word cards also offer short words, which must be counted.'
        e = self.engine
        e._card_offer = ("und", 0.8)
        e._score_offer("und")
        self.assertEqual(e.stats["w_karte"], 1)
        self.assertEqual(e.stats["w_words"], 0)       # Too short for word-offer tracking.

    def test_typing_on_after_card_means_not_taken(self):
        e = self.engine
        e._card_offer = ("Verfuegung", 0.9)
        e._word_offer = ("Verfuegung", 4, 0.9)
        e._word_taken = True                      # The word suggestion was accepted.
        e._score_offer("Verfuegung")
        self.assertEqual(e.stats["w_taken"], 1)
        self.assertEqual(e.stats.get("w_karte_taken", 0.0), 0)
        self.assertEqual(e.stats["w_karte_ok"], 1)


if __name__ == "__main__":
    unittest.main()
