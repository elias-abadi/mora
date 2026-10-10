# -*- coding: utf-8 -*-
'Load personal profiles defensively while preserving valid data and seeding newly introduced initial words only once.'
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mora.engine import personal
from mora.engine.lexicon import Lexicon
from mora.engine.personal import PersonalModel


def profile(content: str | None) -> PersonalModel:
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "personal_xx.json"
        if content is not None:
            path.write_text(content, encoding="utf-8")
        return PersonalModel(Lexicon(), path)


class UnusableProfile(unittest.TestCase):
    """Each of these cases either raised before or was already safe."""

    CASES = {
        "fehlt":            None,
        "leer":             "",
        "kein json":        "{das ist kein json",
        "liste statt dict": "[1, 2, 3]",
        "stats null":       '{"stats": {"keys": null}}',
        "stats text":       '{"stats": {"keys": "viele"}}',
        "stats keine dict": '{"stats": 5}',
        "undo null":        '{"undo": {"a\\tb": null}}',
        "kanal zu kurz":    '{"stats": {"keys": 1000}, "channel": {"sub": [1]}}',
        "kanal text":       '{"stats": {"keys": 1000}, "channel": {"sub": ["a", "b"]}}',
        "kanal kein paar":  '{"channel": {"sub": "x"}}',
        "counts text":      '{"counts": {"wort": "viel"}}',
        "words_seen text":  '{"words_seen": "viele"}',
        "nan und inf":      '{"counts": {"wort": NaN}, "stats": {"keys": Infinity}}',
    }

    def test_none_of_it_raises(self):
        for name, content in self.CASES.items():
            with self.subTest(case_value=name):
                p = profile(content)
                self.assertIsInstance(p.counts, dict)
                self.assertIsInstance(p.stats, dict)

    def test_nonsense_is_not_accepted(self):
        p = profile('{"stats": {"keys": null}, "counts": {"wort": "viel"}}')
        self.assertEqual(p.stats["keys"], 0)
        self.assertEqual(p.counts, {})

    def test_nan_and_infinity_stay_out_of_counters(self):
        p = profile('{"counts": {"wort": NaN}, "stats": {"keys": Infinity}}')
        self.assertEqual(p.counts, {})
        self.assertEqual(p.stats["keys"], 0)

    def test_good_profile_loads_completely(self):
        'Defensive validation must preserve all correctly stored data.'
        p = profile(json.dumps({
            "counts": {"Mora": 3.5},
            "stats": {"keys": 1000.0, "w_words": 90.0},
            "channel": {"sub": [5.0, 400.0]},
            "undo": {"moral\tMora": 2.0},
            "dictionary": ["Mora"],
            "words_seen": 42,
        }))
        self.assertEqual(p.counts["Mora"], 3.5)
        self.assertEqual(p.stats["keys"], 1000.0)
        self.assertEqual(p.undo["moral\tMora"], 2.0)
        # The initial vocabulary adds "mora"; existing profile values must survive unchanged.
        self.assertIn("Mora", p.dictionary)
        self.assertEqual(p.words_seen, 42)
        # Loading repairs the channel denominator (test_channel_denominators.py).
        self.assertEqual(p.channel_counts["sub"], [5.0, 1000.0])


class EngineStartsAnyway(unittest.TestCase):
    def test_engine_builds_with_broken_profile(self):
        from mora.engine.core import DEFAULTS, Engine
        base = Path(__file__).resolve().parents[1] / "mora" / "data"
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "personal_en.json"
            path.write_text('{"stats": {"keys": null}, "counts": {}}', encoding="utf-8")
            values = dict(DEFAULTS)
            values["language"] = "en"
            engine_value = Engine(base, language="en", get_setting=values.get,
                           personal_path=path)
            self.assertEqual(engine_value.text, "")


if __name__ == "__main__":
    unittest.main()


class InitialWords(unittest.TestCase):
    'Initial dictionary entries must be seeded without overriding ordinary corpus words.'

    def test_fresh_profile_knows_the_name(self):
        p = profile(None)
        for form in personal.INITIAL_WORDS:
            self.assertIn(form, p.dictionary)

    def test_undo_survives_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "personal_xx.json"
            first_ = PersonalModel(Lexicon(), path)
            self.assertIn("Mora", first_.dictionary)
            first_.remove_word("Mora")
            first_.save()

            again = PersonalModel(Lexicon(), path)
            self.assertNotIn("Mora", again.dictionary)
            self.assertIn("Mora", again.seeded)

    def test_word_added_later_is_seeded(self):
        'Track words already seeded so extending the initial list admits only newly introduced entries.'
        p = profile(json.dumps({"dictionary": [], "seeded": ["mora"]}))
        self.assertIn("Mora", p.dictionary)     # Not previously seeded.
        self.assertNotIn("mora", p.dictionary)  # Already seeded; do not add it again.

    def test_name_does_not_displace_moral(self):
        'Seeding adds a name without removing competing ordinary words.'
        p = profile(None)
        self.assertEqual(p.remove_word("moral"), False)
