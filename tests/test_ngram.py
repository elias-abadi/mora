'Sentence-model n-gram tables and their influence on decoding.'
from __future__ import annotations

import math
import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


@unittest.skipUnless((BASE / "ngram2_de.tsv").exists() and (BASE / "ngram3_de.tsv").exists(),
                     "ngram-Tabellen fehlen (python build_ngrams.py --lang de)")
class TestSentenceModel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        values = dict(DEFAULTS, language="de")
        cls.lm = Engine(BASE, language="de", get_setting=values.get, load_personal=False).lm

    def test_loaded(self):
        self.assertTrue(self.lm.has_ngrams)

    def test_trigram_sees_the_context(self):
        # "einen großen" requires accusative singular: Schritt rather than Schritte.
        lm = self.lm
        self.assertGreater(lm.logp_next("großen", "Schritt", "einen"),
                           lm.logp_next("großen", "Schritte", "einen"))
        # The second context word changes the probability.
        self.assertNotAlmostEqual(lm.logp_next("jeden", "Fall", "auf"),
                                  lm.logp_next("jeden", "Fall"))
        self.assertGreater(lm.logp_next("jeden", "Fall", "auf"), lm.logp_next("jeden", "Fall"))

    def test_next_word(self):
        followers = self.lm.next_words("jeden", "auf", 5)
        self.assertEqual(max(followers, key=followers.get), "Fall")
        self.assertNotIn(",", followers)

    def test_next_words_are_cached_small_and_clearable(self):
        first = self.lm.next_words("jeden", "auf", 5)
        second = self.lm.next_words("jeden", "auf", 5)
        self.assertIs(second, first)
        self.assertLessEqual(len(self.lm._next_cache), 256)
        self.lm.invalidate()
        self.assertEqual(self.lm._next_cache, {})
        self.assertEqual(self.lm.next_words("jeden", "auf", 5), first)

    def test_backoff_weight(self):
        lam = self.lm.backoff_weight("großen", "einen")
        self.assertTrue(0.0 < lam < 1.0)
        self.assertEqual(self.lm.backoff_weight("<s>"), 1.0)
        # An unseen word retains exactly this backoff share.
        without = self.lm._compute("großen", "Xylophonkonzert")
        with_value = self.lm.logp_next("großen", "Xylophonkonzert", "einen")
        self.assertAlmostEqual(with_value - without, math.log(lam), places=6)

    def test_comma_from_the_corpus(self):
        # Commas are table symbols too, so their contexts need the same backoff as words.
        # Otherwise an inserted comma would bypass the unseen-pair penalty.
        alt = self.lm._compute("glaube", ",")
        self.assertGreater(self.lm.logp_next("glaube", ",", "ich"), alt)
        # "ich glaube" requires a comma here; "ich sehe" does not.
        self.assertGreater(self.lm.logp_next("glaube", ",", "ich"),
                           self.lm.logp_next("sehe", ",", "ich"))
        # Context also counts after a comma.
        self.assertGreater(self.lm.logp_next(",", "dass", "glaube"),
                           self.lm._compute(",", "dass"))
        # Two commas in a row stay impossible.
        self.assertEqual(self.lm.logp_next(",", ",", "glaube"), self.lm._compute(",", ","))

    def test_backoff_weight_after_comma(self):
        # Suggestion normalization must include the factor after commas; otherwise every
        # suggestion falls below the display threshold.
        lam = self.lm.backoff_weight(",", "glaube")
        self.assertTrue(0.0 < lam < 1.0)
        without = self.lm._compute(",", "Xylophonkonzert")
        with_value = self.lm.logp_next(",", "Xylophonkonzert", "glaube")
        self.assertAlmostEqual(with_value - without, math.log(lam), places=6)


if __name__ == "__main__":
    unittest.main()


def test_unreadable_optional_comma_table_keeps_defaults(tmp_path):
    from mora.engine.lm import LanguageModel
    model = LanguageModel.__new__(LanguageModel)
    model.comma_base = 0.1
    (tmp_path / 'commas_test.json').write_text('{invalid JSON', encoding='utf-8')
    model._load_commas(tmp_path / 'bigrams_test.tsv')
    assert model.comma_base == 0.1
