"""Integration with the installed Windows language provider; fixed test text only."""
import json
import time
import unittest
from pathlib import Path

from mora.app_paths import data_dir

DATA_DIR = data_dir()
from mora.engine.core import DEFAULTS, Engine
from mora.win.spelling_win import SpellingWorker, WindowsSpeller
from test_core import Screen


class TestNativeSpelling(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker = SpellingWorker("de")
        cls.worker.ready.wait(3)
        if not cls.worker.available:
            raise unittest.SkipTest("Windows language provider unavailable (or sandbox access denied)")
        cls.engine = Engine(DATA_DIR, load_personal=False, spelling=cls.worker)
        cls.timings = []

    @classmethod
    def tearDownClass(cls):
        cls.worker.close()
        ms = sorted(cls.timings)
        if ms:
            print(json.dumps({"native_keys": len(ms), "core_p50_ms": round(ms[len(ms)//2], 3),
                              "core_p99_ms": round(ms[int(len(ms)*.99)], 3)}, ensure_ascii=False))

    def type_paced(self, text):
        self.engine.reset()
        s = Screen(self.engine)
        for ch in text:
            t = time.perf_counter()
            s.type(ch)
            self.timings.append((time.perf_counter() - t) * 1000)
            # 12 ms is faster than ordinary human typing; lets the independent
            # provider complete without waiting on it in the input worker.
            time.sleep(.012)
        return s.text

    def test_provider_recognises_inflections_and_compounds(self):
        s = WindowsSpeller("de-DE")
        try:
            for word in ["kritisierst", "programmierst", "Grafikkarte", "Worttrennung"]:
                self.assertTrue(s.check(word).correct, word)
            self.assertEqual(s.check("nciht").replacement, "nicht")
        finally:
            s.close()

    def test_native_typing_session(self):
        for original, expected in [
            ("das ist nciht richtig und gut ", "das ist nicht richtig und gut "),
            ("du kritisierst meine Arbeit und das ist okay ", "du kritisierst meine Arbeit und das ist okay "),
            ("die Grafikkarte funktioniert wirklich gut ", "die Grafikkarte funktioniert wirklich gut "),
            ("testenwir das bitte heute ", "testen wir das bitte heute "),
            ("das gefä llt mir wirklich gut ", "das gefällt mir wirklich gut "),
            ("die worttrennung funktioniert jetzt gut ", "die Worttrennung funktioniert jetzt gut "),
            ("ich wollte dich fragen und dann gehen ", "ich wollte dich fragen und dann gehen "),
            ("ich glaube dass es jetzt funktioniert ", "ich glaube, dass es jetzt funktioniert "),
            ("Wenn du willst kann ich helfen ", "Wenn du willst, kann ich helfen "),
            ("ich bin besser als du und schneller ", "ich bin besser als du und schneller "),
            ("So testen wir das Ganze mal in der Praxis ", "So testen wir das Ganze mal in der Praxis "),
        ]:
            with self.subTest(original=original):
                self.assertEqual(self.type_paced(original), expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
