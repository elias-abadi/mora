'Query spelling while a word is being typed so punctuation can finalize it immediately. Speculative queries must not displace real requests. Infinitives need determiner evidence before being treated as nouns (21 September 2026).'
from __future__ import annotations

import time
import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


def _type_text(engine: Engine, text: str, pause: float = 0.0) -> str:
    engine.recent.reset()
    engine.reset(start_certain=False, clean_start=True)
    doc = ""
    for ch in text:
        for act in engine.key(ch):
            if act[0] == "edit":
                _, back, new_value = act
                doc = doc[:-back] if back else doc
                doc += new_value
        doc += ch
        if pause:
            time.sleep(pause)
    return doc


class EarlyQuery(unittest.TestCase):
    'A synthetic checker isolates speculative-query behavior from Windows timing.'

    def test_early_queries_do_not_displace_real_ones(self):
        'Speculative prefixes must not fill the request queue and displace completed-word checks.'
        from mora.win.spelling_win import SpellingWorker

        class Slow:
            def __init__(self, _language):
                pass

            def check(self, word):
                time.sleep(0.2)          # keeps the worker busy
                return None

            def close(self):
                pass

        worker = SpellingWorker("de", factory=Slow)
        worker.ready.wait(2)
        try:
            for i in range(200):
                worker.prefetch("wort" + "x" * (i % 50))
            self.assertLessEqual(worker.requests.qsize(),
                                 worker.EARLY_MAX_PENDING,
                                 "prefetch requests require a nearly empty queue")
            worker.lookup("echteswort")
            self.assertIn("echteswort", worker.pending,
                          "an explicit query must be delivered")
        finally:
            worker.close()

    def test_early_answers_do_not_fill_main_cache(self):
        from mora.win.spelling_win import SpellingWorker

        class Schnell:
            def __init__(self, _language):
                pass

            def check(self, word):
                return ("antwort", word)

            def close(self):
                pass

        worker = SpellingWorker("de", factory=Schnell)
        worker.ready.wait(2)
        try:
            worker.prefetch("haus")
            for _ in range(100):
                if "haus" in worker.early:
                    break
                time.sleep(0.01)
            self.assertIn("haus", worker.early)
            self.assertNotIn("haus", worker.cache, "only an explicit query retrieves the answer")
            # The real question needs an immediate answer.
            self.assertEqual(worker.lookup("haus"), ("antwort", "haus"))
            self.assertIn("haus", worker.cache)
            self.assertNotIn("haus", worker.early)
        finally:
            worker.close()


class ImTempo(unittest.TestCase):
    """As in real typing: cold spell check, 80 ms per keystroke."""

    @classmethod
    def setUpClass(cls):
        try:
            from mora.win.spelling_win import SpellingWorker
        except Exception as exc:          # noqa: BLE001
            raise unittest.SkipTest(f"keine Windows-Rechtschreibpruefung: {exc}")
        cls.SpellingWorker = SpellingWorker

    def _cold(self, text):
        checking = self.SpellingWorker("de")
        checking.ready.wait(5)
        if not checking.available:
            checking.close()
            self.skipTest("keine Windows-Rechtschreibpruefung")
        try:
            values = dict(DEFAULTS, language="de", auto_language=False)
            engine = Engine(BASE, language="de", get_setting=values.get,
                            load_personal=False, spelling=checking)
            return _type_text(engine, text, pause=0.08)
        finally:
            checking.close()

    def test_word_before_punctuation_is_corrected(self):
        for text, should in (("das ist ein zelt! ", "das ist ein Zelt! "),
                           ("wir sehen die burg? ", "wir sehen die Burg? "),
                           ("das ist ein zelt. ", "das ist ein Zelt. "),
                           ("das stimmt nciht! ", "das stimmt nicht! ")):
            with self.subTest(text=text):
                self.assertEqual(self._cold(text), should)

    def test_the_reported_sentence(self):
        actual_value = self._cold("weiter machen, wieso wurde machen hier grossgeschrieben "
                         "vor einem komma? ")
        self.assertTrue(actual_value.startswith("weiter machen,"), actual_value)
        self.assertTrue(actual_value.rstrip().endswith("einem Komma?"), actual_value)


class InfinitiveNeedsDeterminer(unittest.TestCase):
    'Test the grammar rule without a spell checker or timing dependency.'

    @classmethod
    def setUpClass(cls):
        values = dict(DEFAULTS, language="de", auto_language=False)
        cls.engine = Engine(BASE, language="de", get_setting=values.get,
                            load_personal=False)
        cls.g = cls.engine.decoder.grammar

    def test_infinitive_without_determiner_stays_lowercase(self):
        for before_ in ("weiter ", "", "wir wollen weiter "):
            with self.subTest(before_=before_):
                self.assertTrue(self.g.forbids_capital(before_, "machen", ","))

    def test_with_determiner_it_may_be_capitalized(self):
        for before_ in ("das ", "beim ", "ohne langes ", "mit lautem ", "zum "):
            with self.subTest(before_=before_):
                self.assertTrue(self.g._accompanied_infinitive(before_), before_)

    def test_next_word_still_decides(self):
        'Punctuation closes a pending infinitive; a following word must still be allowed to resolve its grammatical role.'
        self.assertFalse(self.g._accompanied_infinitive("weiter "))
        # With no following punctuation, the new sentence-ending rule has no say.
        self.assertEqual(self.g.forbids_capital("weiter ", "machen", "wir"),
                         self.g._infinitive_open("weiter ")
                         or self.g.governs_infinitive("wir"))

    def test_in_sentence(self):
        for text, should in (("weiter machen, das geht ", "weiter machen, das geht "),
                           ("das machen, das faellt schwer ", "das Machen, das fällt schwer "),
                           ("beim machen, da passiert es ", "beim Machen, da passiert es "),
                           ("ich will schlafen. ", "ich will schlafen. ")):
            with self.subTest(text=text):
                self.assertEqual(_type_text(self.engine, text), should)


if __name__ == "__main__":
    unittest.main()
