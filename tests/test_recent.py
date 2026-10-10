'Recent words in the current text influence completion but do not survive as persistent personal history. Probability denominators need a base so the first observed word is not certain.'
from __future__ import annotations

import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine
from mora.engine.recent import RecentWords

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


class TestRecentWords(unittest.TestCase):
    def test_seen_word_gets_probability(self):
        r = RecentWords()
        self.assertEqual(r.p_local("Bericht"), 0.0)
        r.note("Bericht")
        self.assertGreater(r.p_local("Bericht"), 0.0)

    def test_recency_decays(self):
        r = RecentWords(half_life=10.0)
        r.note("Bericht")
        nah = r.p_local("Bericht")
        for i in range(40):
            r.note(f"wort{i}")
        self.assertLess(r.p_local("Bericht"), nah / 2)

    def test_seen_several_times_weighs_more(self):
        r = RecentWords()
        r.note("Bericht")
        once = r.p_local("Bericht")
        r.note("Bericht")
        self.assertGreater(r.p_local("Bericht"), once)

    def test_first_word_is_not_certain(self):
        'Without a base in the denominator, the first observed word would have probability one.'
        r = RecentWords()
        r.note("Bericht")
        self.assertLess(r.p_local("Bericht"), 0.2)

    def test_prefix_memory(self):
        r = RecentWords()
        r.note("krank")
        self.assertEqual(r.pick("kra"), "krank")
        r.note("Krankenhaus")
        self.assertEqual(r.pick("kra"), "Krankenhaus")
        self.assertIsNone(r.pick("xyz"))

    def test_prefix_memory_can_be_disabled(self):
        r = RecentWords()
        r.note("krank")
        r.memory = False
        self.assertIsNone(r.pick("kra"))

    def test_word_list_from_text(self):
        r = RecentWords()
        r.note("Büromöbel")
        self.assertEqual(r.forms_with_prefix("büro"), ["Büromöbel"])
        # A word is not a completion of itself.
        self.assertEqual(r.forms_with_prefix("büromöbel"), [])

    def test_short_and_non_word_strings_are_not_remembered(self):
        r = RecentWords()
        r.note("a")
        r.note("42x")
        self.assertEqual(r.p_local("a"), 0.0)
        self.assertEqual(r.p_local("42x"), 0.0)

    def test_prefix_memory_survives_restart(self):
        r = RecentWords()
        for w in ("Rechnung", "Rechnung", "Wartungsvertrag"):
            r.note(w)
        backed_up = r.export_prefix()
        new_value = RecentWords()
        new_value.import_prefix(backed_up)
        self.assertEqual(new_value.pick("rech"), "Rechnung")
        self.assertEqual(new_value.pick("wart"), "Wartungsvertrag")

    def test_recency_itself_does_not_survive(self):
        'Current-text words belong to the document rather than persistent user history.'
        r = RecentWords()
        r.note("Rechnung")
        new_value = RecentWords()
        new_value.import_prefix(r.export_prefix())
        self.assertEqual(new_value.p_local("Rechnung"), 0.0)
        self.assertEqual(new_value.forms_with_prefix("rech"), [])

    def test_fresh_word_beats_memory(self):
        r = RecentWords()
        r.note("Rechnung")
        new_value = RecentWords()
        new_value.import_prefix(r.export_prefix())
        new_value.note("Rechtschreibung")
        self.assertEqual(new_value.pick("rech"), "Rechtschreibung")

    def test_damaged_entries_are_skipped(self):
        r = RecentWords()
        r.import_prefix([["ab"], None, ["cd", "Ding"], ["ef", ""], 42])
        self.assertEqual(r.pick("cd"), "Ding")
        self.assertIsNone(r.pick("ab"))

    def test_limit_bounds_memory(self):
        r = RecentWords()
        for i in range(9000):
            r.note(f"wort{i}")
        self.assertLessEqual(len(r._score), 4000)


class TestRecentInEngine(unittest.TestCase):
    'Complete an unknown word previously typed in the current text.'

    @classmethod
    def setUpClass(cls):
        cls.engine = Engine(BASE, get_setting=dict(DEFAULTS).get, load_personal=False)

    def setUp(self):
        self.engine.recent.reset()
        self.engine.reset(start_certain=True)

    def type(self, s: str) -> None:
        for ch in s:
            self.engine.key(ch)

    def test_own_word_is_suggested_after_first_use(self):
        # A word absent from the dictionary.
        word = "Bueromoebelmesse"
        self.engine.recent.note(word)
        self.engine.reset(start_certain=True)
        self.type("Die Buerom")
        sug = self.engine.decoder.current
        self.assertIsNotNone(sug, "No suggestion for a word from the same text")
        self.assertEqual(sug.form, word)

    def test_no_invented_word_without_recency(self):
        self.engine.reset(start_certain=True)
        self.type("Die Buerom")
        sug = self.engine.decoder.current
        self.assertTrue(sug is None or sug.form != "Bueromoebelmesse")


if __name__ == "__main__":
    unittest.main()
