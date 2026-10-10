'Additional corpus sources must extend the language model without replacing its established statistics (12 September 2026).'
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"

# context \t N \t T \t form \t count ...
MESSAGES2 = "zu\t1000\t50\tsehen\t600\tbeheben\t100\n"
EVERYDAY_PAIRS = "zu\t200\t20\tbeheben\t100\tessen\t60\n"
MESSAGES3 = "<s> zu\t100\t10\tsehen\t60\n"


def write_(folder: Path, **files: str) -> None:
    for name, content in files.items():
        (folder / name.replace("__", ".")).write_text(content, encoding="utf-8")


@unittest.skipUnless((BASE / "ngram2_de.tsv").exists(),
                     "ngram-Tabellen fehlen (python build_ngrams.py --lang de)")
class TestCorpusSources(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        values = dict(DEFAULTS, language="de")
        cls.lm = Engine(BASE, language="de", get_setting=values.get, load_personal=False).lm

    def load(self, **files: str):
        'Load the requested data from a disposable folder into the test engine.'
        folder = Path(tempfile.mkdtemp())
        write_(folder, **files)
        self.lm._ng = {2: [], 3: []}
        self.lm._ng_parsed.clear()
        self.lm._ng_tail.clear()
        self.lm._load_ngram_sources(folder / "bigrams_de.tsv")
        return self.lm

    def tearDown(self):
        # Restore real model state so other tests remain independent.
        self.lm._ng = {2: [], 3: []}
        self.lm._ng_parsed.clear()
        self.lm._ng_tail.clear()
        self.lm._load_ngram_sources(BASE / "bigrams_de.tsv")
        self.lm.invalidate()

    def test_without_description_exactly_one_source(self):
        lm = self.load(ngram2_de__tsv=MESSAGES2, ngram3_de__tsv=MESSAGES3)
        self.assertEqual(len(lm._ng[2]), 1)
        self.assertEqual(len(lm._ng[3]), 1)
        # Keep the original integer counts without mixing or floating-point normalization,
        # preserving a reproducible baseline.
        self.assertEqual(lm._ngram(2, "zu"), (1000, 50, {"sehen": 600, "beheben": 100}))

    def test_single_source_parses_in_table_not_duplicate_cache(self):
        lm = self.load(ngram2_de__tsv=MESSAGES2)
        table = lm._ng[2][0][2]
        self.assertIsInstance(table["zu"], str)
        expected = lm._ngram(2, "zu")
        self.assertIs(table["zu"], expected)
        self.assertEqual(lm._ng_parsed, {})

        # A snapshot made after querying remains loadable even when the table mixes raw rows and
        # parsed tuples.
        state = lm.dump_tables()
        lm._load_tables(state)
        self.assertEqual(lm._ngram(2, "zu"), expected)

    def test_two_sources_are_mixed_by_weight(self):
        lm = self.load(
            ngram2_de__tsv=MESSAGES2,
            ngram2_de_chat__tsv=EVERYDAY_PAIRS,
            ngrams_de__json=json.dumps({"sources": [
                {"name": "news", "weight": 1.0, "file": "ngram{n}_de.tsv"},
                {"name": "chat", "weight": 1.0},
            ]}),
        )
        self.assertEqual(len(lm._ng[2]), 2)
        n, t, followers = lm._ngram(2, "zu")
        # Normalize each source by its own total. "beheben" has probabilities 0.1 in news and 0.5
        # in informal text, yielding 0.3 at equal weight.
        self.assertAlmostEqual(followers["beheben"] / n, 0.3, places=6)
        self.assertAlmostEqual(followers["sehen"] / n, 0.3, places=6)     # 0.6 and 0.0.
        self.assertAlmostEqual(followers["essen"] / n, 0.15, places=6)    # 0.0 and 0.3.
        self.assertAlmostEqual(t, 35.0, places=6)                      # 0,5*50 + 0,5*20

    def test_weight_shifts_the_result(self):
        lm = self.load(
            ngram2_de__tsv=MESSAGES2,
            ngram2_de_chat__tsv=EVERYDAY_PAIRS,
            ngrams_de__json=json.dumps({"sources": [
                {"name": "news", "weight": 3.0, "file": "ngram{n}_de.tsv"},
                {"name": "chat", "weight": 1.0},
            ]}),
        )
        n, _t, followers = lm._ngram(2, "zu")
        # 0,75 * 0,1 + 0,25 * 0,5
        self.assertAlmostEqual(followers["beheben"] / n, 0.2, places=6)

    def test_missing_file_and_zero_weight_are_excluded(self):
        lm = self.load(
            ngram2_de__tsv=MESSAGES2,
            ngrams_de__json=json.dumps({"sources": [
                {"name": "news", "weight": 1.0, "file": "ngram{n}_de.tsv"},
                {"name": "chat", "weight": 1.0},          # The file does not exist.
                {"name": "still", "weight": 0.0},
            ]}),
        )
        self.assertEqual([q[1] for q in lm._ng[2]], ["news"])
        self.assertEqual(lm._ngram(2, "zu"), (1000, 50, {"sehen": 600, "beheben": 100}))

    def test_broken_description_falls_back_to_single_source(self):
        lm = self.load(ngram2_de__tsv=MESSAGES2, ngrams_de__json="{kein json")
        self.assertEqual(len(lm._ng[2]), 1)
        self.assertEqual(lm._ngram(2, "zu"), (1000, 50, {"sehen": 600, "beheben": 100}))

    def test_the_shipped_data_is_one_source(self):
        # The shipped data has no ngrams_<lang>.json: exactly one source with
        # weight 1, so _ngram returns its integer counts without mixing.
        for language in ("de", "en"):
            with self.subTest(language=language):
                self.assertFalse((BASE / f"ngrams_{language}.json").exists())
                self.assertTrue((BASE / f"ngram2_{language}.tsv").exists())
                self.assertTrue((BASE / f"ngram3_{language}.tsv").exists())
        self.assertEqual([q[1] for q in self.lm._ng[2]], ["ngram2_de"])
        self.assertEqual([q[1] for q in self.lm._ng[3]], ["ngram3_de"])
        self.assertTrue(self.lm.has_ngrams)
        # Integer counts, no mixing: the fast path in _ngram.
        n, t, followers = self.lm._ngram(2, "zu")
        self.assertIsInstance(n, int)
        self.assertIsInstance(followers["beheben"], int)


if __name__ == "__main__":
    unittest.main()
