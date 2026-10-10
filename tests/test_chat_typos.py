"""Reported chat typos, using the German engine without personal training."""
import unittest
from pathlib import Path
from mora.app_paths import data_dir

DATA_DIR = data_dir()
from mora.engine.core import Engine, DEFAULTS
from eval.cases import run_case


class ChatTypos(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = Engine(DATA_DIR,
                            get_setting=DEFAULTS.get, load_personal=False)

    def test_reported_typos(self):
        for typed, wanted in (
            ("Stichpuntke", "Stichpunkte"), ("scnell", "schnell"),
            ("Befhele", "Befehle"),
            ("die scnellbausteine anzeigen", "die Schnellbausteine anzeigen"),
            ("die Schnellbausteine anzeigen", "die Schnellbausteine anzeigen"),
            ("auch im Chat", "auch im Chat"),
        ):
            with self.subTest(typed=typed):
                self.engine.recent.reset()
                self.assertEqual(run_case(self.engine, typed, lambda _: None), wanted)
