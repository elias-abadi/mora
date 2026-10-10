# -*- coding: utf-8 -*-
'Channel rates must count opportunities from all typing, not only from corrections. Every correction contains an error by definition, so using only its length inflates learned error rates. Existing profiles need migration, and opposite casing directions need independent evidence.'
from __future__ import annotations

import json
import unittest
from pathlib import Path

from mora.engine.channel import _PRIOR, Channel
from mora.engine.lexicon import Lexicon
from mora.engine.personal import PersonalModel


class Opportunities(unittest.TestCase):
    def test_learning_only_raises_the_counter(self):
        c = Channel()
        before = c.counter("transp")[1]
        c.learn_pair("teh", "the")           # One transposition.
        self.assertEqual(c.counter("transp")[1], before,
                         "a correction does not create another opportunity")
        self.assertGreater(c.counter("transp")[0], _PRIOR["transp"][0])

    def test_every_keystroke_is_an_opportunity(self):
        c = Channel()
        before = c.counter("del")[1]
        for _ in range(100):
            c.note_typed(1, 0)
        self.assertEqual(c.counter("del")[1], before + 100)

    def test_open_opportunities_cost_nothing_while_typing(self):
        'note_typed accumulates opportunities cheaply; compute rates when they are read.'
        c = Channel()
        before = list(c.counts["del"])
        c.note_typed(1, 0)
        self.assertEqual(c.counts["del"], before, "typing does not book correction evidence")
        self.assertEqual(c.counter("del")[1], before[1] + 1)

    def test_word_boundaries_count_separately(self):
        c = Channel()
        before = c.counter("space_omit")[1]
        c.note_typed(1, 1)
        self.assertEqual(c.counter("space_omit")[1], before + 1)

    def test_rate_stays_low_for_clean_typing(self):
        'One correction in a hundred clean keystrokes should give a rate near one percent.'
        c = Channel()
        for _ in range(1000):
            c.note_typed(1, 0)
        c.learn_pair("teh", "the")
        total = sum(c.rate(n) for n in ("sub", "ins", "del", "transp"))
        self.assertLess(total, 0.05, f"error rate {total:.3f} is too high")


class OneSidedRates(unittest.TestCase):
    'Casing evidence points in one direction; it must not inflate the reverse error rate.'

    def test_fresh_profile_sits_on_prior(self):
        c = Channel()
        for name in ("case_omit", "case_extra"):
            a, b = _PRIOR[name]
            self.assertAlmostEqual(c.rate(name), a / b, places=9)

    def test_case_extra_does_not_run_to_one(self):
        c = Channel()
        for _ in range(240):
            c.note_typed(500, 80)
            c.learn_pair("Hallo", "hallo")
        r = c.rate("case_extra")
        self.assertLess(r, 0.05, f"case_extra {r:.3f}: the bound did not apply")
        self.assertGreater(r, _PRIOR["case_extra"][0] / _PRIOR["case_extra"][1],
                           "learning still operates")

    def test_case_omit_does_not_run_to_one(self):
        c = Channel()
        for _ in range(5000):
            c.note_typed(500, 80)
            c.learn_pair("hallo", "Hallo")
        self.assertLess(c.rate("case_omit"), 0.95)

    def test_direction_is_kept(self):
        'Lowercase typing intended as capitals increases only that direction of the rate.'
        c = Channel()
        before = c.rate("case_omit")
        c.learn_pair("hallo", "Hallo")
        self.assertGreater(c.rate("case_omit"), before)

    def test_counted_rate_stays_readable(self):
        'Apply the rate limit when reading, without destroying stored counters.'
        c = Channel()
        for _ in range(240):
            c.learn_pair("Hallo", "hallo")
        a, b = c.counter("case_extra")
        self.assertAlmostEqual(a / b, 0.70676, places=4)

    def test_other_rates_stay_unclipped(self):
        c = Channel()
        for _ in range(50):
            c.learn_pair("Hsllo", "Hallo")
        a, b = c.counter("sub")
        self.assertAlmostEqual(c.rate("sub"), a / b, places=9)


class OldProfile(unittest.TestCase):
    'Migrate profiles written before the denominator fix.'

    def test_denominator_comes_from_keystrokes(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "personal_xx.json"
            path.write_text(json.dumps({
                "counts": {}, "undo": {}, "dictionary": [], "prefix": [],
                "words_seen": 4380,
                "stats": {"keys": 70708.0, "w_words": 2030.0},
                "channel": {"sub": [263.0, 992.0], "del": [349.0, 992.0],
                            "space_ins": [50.0, 949.0], "space_omit": [0.0, 470.0]},
            }), encoding="utf-8")
            pm = PersonalModel(Lexicon(), path)
            self.assertEqual(pm.channel_counts["del"][0], 349.0, "the counter remains")
            self.assertEqual(pm.channel_counts["del"][1], 70708.0, "Nenner aus stats['keys']")
            self.assertEqual(pm.channel_counts["space_omit"][1], 2030.0)
            rate = pm.channel_counts["del"][0] / pm.channel_counts["del"][1]
            self.assertLess(rate, 0.01, f"Auslassungsrate {rate:.3f} statt 0,352")

    def test_new_profile_is_not_touched(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "personal_xx.json"
            path.write_text(json.dumps({
                "stats": {"keys": 1000.0, "w_words": 100.0},
                "channel": {"del": [5.0, 9000.0]},
            }), encoding="utf-8")
            pm = PersonalModel(Lexicon(), path)
            self.assertEqual(pm.channel_counts["del"][1], 9000.0,
                             "a denominator exceeding the key count comes from the new path")

    def test_without_keystroke_count_nothing_changes(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "personal_xx.json"
            path.write_text(json.dumps({"channel": {"del": [349.0, 992.0]}}), encoding="utf-8")
            pm = PersonalModel(Lexicon(), path)
            self.assertEqual(pm.channel_counts["del"][1], 992.0)


if __name__ == "__main__":
    unittest.main()
