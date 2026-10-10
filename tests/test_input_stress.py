"""Deterministic keyboard scheduling and fault injection; no real input.

128 seeds x 200 actions = 25,600 down events plus their key releases.
The reference editor knows nothing about the assistant or decoder.
"""
import random
import unittest
from unittest.mock import patch

from mora.win.hook import TypingAssistant
from mora.win.llhook import VK_BACK, VK_LEFT, VK_RIGHT, VK_TAB, VK_SHIFT, MouseEvent
from test_win import FakeScreen, engine, key_event, special


class TestInputStress(unittest.TestCase):
    def test_visible_completion_remains_until_last_letter(self):
        from test_win import TestProtocol
        fixture = TestProtocol()
        fixture.setUp()
        fixture.feed("erfolgreic")
        self.assertIsNotNone(fixture.a._visible_offer)
        fixture.a._handle_key(special(VK_TAB))
        fixture.feed("e Arbeit")
        self.assertEqual(fixture.screen.text, "erfolgreiche Arbeit")

    def test_existing_sentence_context_is_read_only(self):
        a = TypingAssistant(engine(), lambda key: key == "enabled", inject=lambda _: True)
        a.start_info = lambda: (False, True, "wir möchten nach der Besprechung ")
        a._reset(None, None)
        self.assertEqual(a.engine.text, "")
        self.assertEqual(a.engine.decoder.grammar.expectation(a.engine.decoder.context_prefix)[0], "infinitive")

    def test_stale_context_read_is_discarded(self):
        a = TypingAssistant(engine(), lambda key: key == "enabled", inject=lambda _: True)
        def oracle():
            a._input_epoch += 1
            return False, True, "wir möchten "
        a.start_info = oracle
        a._reset(None, None)
        self.assertEqual(a.engine.decoder.context_prefix, "")

    def test_25600_actions_with_random_worker_delays(self):
        e = engine()
        config = {"enabled": True, "autocorrect": False, "autofill": False, "commas": False}
        with patch.object(e, "_get", side_effect=config.get), patch("mora.win.hook.foreground_target", return_value=1):
            for seed in range(128):
                rng = random.Random(seed)
                e.reset()
                screen = FakeScreen()
                assistant = TypingAssistant(e, config.get, inject=screen.inject)
                reference, caret = "", 0
                for _ in range(200):
                    action = rng.randrange(12)
                    if action < 8:
                        ch = rng.choice("abcdef ghijklm nopqrst uvwxyz")
                        event = key_event(ch)
                        release = key_event(ch, down=False)
                        reference = reference[:caret] + ch + reference[caret:]
                        caret += 1
                    else:
                        vk = (VK_BACK, VK_LEFT, VK_RIGHT, VK_TAB)[action - 8]
                        event, release = special(vk), special(vk, down=False)
                        if vk == VK_BACK and caret:
                            reference = reference[:caret - 1] + reference[caret:]
                            caret -= 1
                        elif vk == VK_LEFT:
                            caret = max(0, caret - 1)
                        elif vk == VK_RIGHT:
                            caret = min(len(reference), caret + 1)
                        elif vk == VK_TAB:
                            reference = reference[:caret] + "\t" + reference[caret:]
                            caret += 1
                    assistant.on_hook_key(event)
                    assistant.on_hook_key(release)
                    # Long bursts, individual processing and intermediate
                    # batches all occur with reproducible seeds.
                    budget = rng.choice((0, 0, 0, 1, 2, 6, 12))
                    for _ in range(min(budget, assistant.queue.qsize())):
                        assistant._run_once()
                while not assistant.queue.empty():
                    assistant._run_once()
                with self.subTest(seed=seed):
                    self.assertEqual(screen.text, reference)
                    self.assertEqual(screen.caret, caret)
                    self.assertFalse(e.text and not screen.text[:caret].endswith(e.text))

    def test_exception_after_delivery_never_replays_character(self):
        from test_win import TestProtocol
        fixture = TestProtocol()
        fixture.setUp()
        a = fixture.a
        a.on_hook_key(key_event("a"))
        a.queue.put(None)
        with patch.object(a.engine, "suggestion_actions", side_effect=RuntimeError("injected search fault")):
            with self.assertLogs("mora.win.hook", level="ERROR"):
                a._run()
        self.assertEqual(fixture.screen.text, "a")
        self.assertIsNone(a._visible_offer)

    def test_256_typing_sessions_with_corrections_and_tabs(self):
        from mora.engine.core import DEFAULTS
        e = engine()
        config = dict(DEFAULTS, enabled=True)
        phrases = ("ich glaube dass wir heute arbeiten ", "das ist nciht richtig ",
                   "wir gehen heute nach Hause ", "ich möchte die neue Anwendung testen ")
        with patch.object(e, "_get", side_effect=config.get), patch("mora.win.hook.foreground_target", return_value=1):
            for seed in range(256):
                e.reset()
                screen = FakeScreen()
                a = TypingAssistant(e, config.get, inject=screen.inject)
                a.require_display_ack = True  # delayed UI never painted an offer
                a.line_end = lambda: None
                rng = random.Random(seed)
                text = phrases[seed % len(phrases)]
                for ch in text:
                    event = key_event(ch)
                    if event.shift:
                        a.on_hook_key(special(VK_SHIFT))
                    a.on_hook_key(event)
                    a.on_hook_key(key_event(ch, down=False))
                    if event.shift:
                        a.on_hook_key(special(VK_SHIFT, down=False))
                    for _ in range(min(a.queue.qsize(), rng.choice((0, 0, 2, 8)))):
                        a._run_once()
                a.on_hook_key(special(VK_TAB))
                while not a.queue.empty():
                    a._run_once()
                with self.subTest(seed=seed):
                    self.assertEqual(screen.text.replace(",", "").replace("nciht", "nicht"),
                                     text.replace("nciht", "nicht") + "\t")
                    self.assertEqual(screen.caret, len(screen.text))

    def test_click_during_tab_computation_cancels_edit(self):
        from test_win import TestProtocol
        fixture = TestProtocol()
        fixture.setUp()
        fixture.feed("wahrsch")
        a = fixture.a
        original = a.engine.accept
        def accept():
            result = original()
            a.on_hook_mouse(MouseEvent(0))
            fixture.screen.caret = 0
            return result
        with patch.object(a.engine, "accept", side_effect=accept):
            a._handle_key(special(VK_TAB))
        self.assertEqual(fixture.screen.text, "wahrsch")
        self.assertEqual(fixture.screen.caret, 0)
        self.assertEqual(a.aborted_edits, 1)

    def test_unknown_line_end_never_moves_cursor_for_comma(self):
        from test_win import TestProtocol
        fixture = TestProtocol()
        fixture.setUp()
        fixture.a.line_end = lambda: None
        fixture.feed("ich glaube dass ")
        # Without text confirmation, retype the comma instead of moving with arrows. The caret
        # must still finish at the end (WhatsApp regression, 21 September 2026).
        self.assertEqual(fixture.screen.text, "ich glaube, dass ")
        self.assertEqual(fixture.screen.caret, len(fixture.screen.text))
        self.assertFalse(any(e.ki.wVk in {VK_LEFT, VK_RIGHT}
                             for block in fixture.screen.blocks for e in block))

    def test_1000_cursor_invalidations_during_preparation(self):
        config = {"enabled": True}
        a = TypingAssistant(engine(), config.get, inject=lambda _: True)
        with patch("mora.win.hook.foreground_target", return_value=1):
            for seed in range(1000):
                event = key_event(" ")
                a._capture_input(event)
                def oracle():
                    a.on_hook_mouse(MouseEvent(seed))
                    return True
                a.line_end = oracle
                a._prepare_edit(4, ", dass", event, "dass")
                self.assertFalse(a._edit_still_valid(event), seed)
                a.queue.get_nowait()
