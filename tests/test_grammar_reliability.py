"""Reported grammar failures and bounded slow-provider behavior."""
import threading
import time
import unittest
from pathlib import Path

from mora.app_paths import data_dir

DATA_DIR = data_dir()
from mora.engine.core import DEFAULTS, Engine
from test_reported_sentences import _type_text
from mora.win.context_worker import ContextWorker


class GrammarReliability(unittest.TestCase):
    def test_english(self):
        engine = Engine(DATA_DIR, language="en",
                        get_setting=dict(DEFAULTS).get, load_personal=False)
        for typed, wanted in (
            ('"i am ready"', '"I am ready"'),
            ("i’m ready", "I’m ready"),
            ("i've finished", "I've finished"),
            ("i", "I"),
            ("If you are ready then we can go", "If you are ready, then we can go"),
            ("If the train stops we can leave", "If the train stops, we can leave"),
            ("I have a blue car and my sister has a red one",
             "I have a blue car, and my sister has a red one"),
            ("I will go if you are ready", "I will go if you are ready"),
            ("If you work and she studies", "If you work and she studies"),
            ("I work and play", "I work and play"),
            ("If you don't call me", "If you don't call me"),
            ("If you won't call me", "If you won't call me"),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(engine, typed), wanted)
        for text in ("user_i ", "https://x/i ", "i@example.com ", "`i` "):
            self.assertIsNone(engine.decoder.grammar.word_edit(text, 0))

    def test_german(self):
        engine = Engine(DATA_DIR, language="de",
                        get_setting=dict(DEFAULTS).get, load_personal=False)
        for typed, wanted in (
            ("ich bist hier", "ich bin hier"),
            ("du gehen heute", "du gehst heute"),
            ("ihr gehen heute", "ihr geht heute"),
            ("du war hier", "du warst hier"),
            ("du liest das", "du liest das"),
            ("weil du heute kommen.", "weil du heute kommst."),
            ("wir haben gearbeitet", "wir haben gearbeitet"),
            ("sie gehen heute", "sie gehen heute"),
            ("sie geht heute", "sie geht heute"),
            ("ihr Wagen steht hier", "ihr Wagen steht hier"),
            ("ich sehe sie gehen", "ich sehe sie gehen"),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(engine, typed), wanted)


class ContextBackpressure(unittest.TestCase):
    def test_explicit_action_forwards_target_and_can_wait_longer(self):
        class Inspector:
            def get_context(self, max_chars, hwnd=None):
                return max_chars, hwnd
        worker = ContextWorker(Inspector, budget=0.001)
        self.assertEqual(worker.get_context(max_chars=300, hwnd=123, timeout=.5),
                         (300, 123))

    def test_selection_action_enables_deep_uia_scan(self):
        class Inspector:
            def get_context(self, max_chars, hwnd=None, selection=False):
                return max_chars, hwnd, selection
        worker = ContextWorker(Inspector, budget=0.001)
        self.assertEqual(worker.get_context(max_chars=256, hwnd=123,
                                            timeout=.5, selection=True),
                         (256, 123, True))

    def test_busy_provider_does_not_get_repeated_waits(self):
        entered, release = threading.Event(), threading.Event()
        class Inspector:
            def get_context(self, max_chars):
                entered.set()
                release.wait(2)
                return "old context"
        worker = ContextWorker(Inspector, budget=0.02)
        try:
            self.assertIsNone(worker.get_context())
            self.assertTrue(entered.wait(1))
            started = time.perf_counter()
            for _ in range(100):
                self.assertIsNone(worker.get_context())
            self.assertLess(time.perf_counter() - started, 0.1)
            self.assertEqual(worker.timeouts, 1)
        finally:
            release.set()

    def test_failed_factory_is_nonblocking(self):
        def fail():
            raise RuntimeError("provider unavailable")
        worker = ContextWorker(fail)
        for _ in range(100):
            if worker._failed:
                break
            time.sleep(0.001)
        self.assertTrue(worker._failed)
        self.assertIsNone(worker.get_context())


if __name__ == "__main__":
    unittest.main()
