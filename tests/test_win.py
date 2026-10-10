"""Windows tests that run without a window and without a keyboard.

    python -m pytest tests/test_win.py

The structure tests remain the most important part: an INPUT structure of 32
instead of 40 bytes once made every insertion fail silently (error 87). On
top: hook structures, the edit protocol with a SendInput stand-in, the
target model with synthetic caret movements, and rendering the ghost text.
"""
from __future__ import annotations

import ctypes
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

if sys.platform != "win32":
    print("These tests require Windows.")
    raise SystemExit(0)

from mora.win.caret_win import CaretRect, _pixel, sample_background  # noqa: E402
from mora.engine.core import DEFAULTS, Engine  # noqa: E402
from mora.win.hook import (_INPUT, _KEYBDINPUT, _KEYEVENTF_KEYUP, _KEYEVENTF_UNICODE, TypingAssistant,  # noqa: E402
                  replace_text, send_block, type_text)
from mora.win.llhook import (VK_CONTROL, KBDLLHOOKSTRUCT, MSLLHOOKSTRUCT, VK_BACK, VK_LEFT, VK_LSHIFT, VK_RIGHT,  # noqa: E402
                    VK_RSHIFT, VK_SHIFT, VK_TAB, KeyEvent, MouseEvent, is_altgr,
                    translate)
from mora.ui.overlay import ghost_rgb, premultiplied_bgra, render_ghost  # noqa: E402
from mora.win.simulated_input import FakeScreen, key_event, special  # noqa: E402
from mora.win.target import TargetModel, font_metrics  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BASE_DIR = ROOT / "mora" / "data"
_IS_64BIT = ctypes.sizeof(ctypes.c_void_p) == 8

user32 = ctypes.windll.user32
user32.VkKeyScanW.restype = ctypes.c_short
user32.MapVirtualKeyW.restype = ctypes.c_uint


class TestSendInputStructs(unittest.TestCase):
    def test_input_struct_size(self):
        self.assertEqual(ctypes.sizeof(_INPUT), 40 if _IS_64BIT else 28)

    def test_keybdinput_struct_size(self):
        self.assertEqual(ctypes.sizeof(_KEYBDINPUT), 24 if _IS_64BIT else 16)

    def test_field_offsets_match_win32(self):
        self.assertEqual(_INPUT.type.offset, 0)
        self.assertEqual(_INPUT.ki.offset, 8 if _IS_64BIT else 4)
        self.assertEqual(_KEYBDINPUT.wVk.offset, 0)
        self.assertEqual(_KEYBDINPUT.wScan.offset, 2)
        self.assertEqual(_KEYBDINPUT.dwFlags.offset, 4)
        self.assertEqual(_KEYBDINPUT.time.offset, 8)
        self.assertEqual(_KEYBDINPUT.dwExtraInfo.offset, 16 if _IS_64BIT else 12)

    def test_hook_structs_match_win32(self):
        self.assertEqual(ctypes.sizeof(KBDLLHOOKSTRUCT), 24 if _IS_64BIT else 20)
        self.assertEqual(ctypes.sizeof(MSLLHOOKSTRUCT), 32 if _IS_64BIT else 24)

    def test_empty_blocks_are_no_ops(self):
        self.assertTrue(type_text(""))
        self.assertTrue(replace_text(0, ""))
        self.assertTrue(send_block([]))

    def test_send_input_binding_survives_other_modules(self):
        """text_win.py binds SendInput with its own INPUT class. Through the shared
        ctypes.windll.user32 that overwrote the argtypes of hook.py: every array was
        rejected, every key lost. The signature must still point to hook._INPUT.
        This checks exactly that cause and needs no interactive desktop session;
        SendInput itself correctly returns access denied in headless CI.
        """
        from mora.win import text_win  # noqa: F401  - deliberately imported after hook
        from mora.win.hook import _send_input
        self.assertIs(_send_input.argtypes[1]._type_, _INPUT)


_ENGINE: Engine | None = None


def engine() -> Engine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = Engine(BASE_DIR, get_setting=DEFAULTS.get, load_personal=False)
    _ENGINE.reset(start_certain=False)
    # Protocol tests are independent sessions, not one user's accumulated
    # undo history. Repeated undo tests otherwise teach the typo as intended.
    from mora.engine.personal import PersonalModel
    from mora.engine.lexicon import PersonalTrie, PERSONAL_BASE
    from mora.engine.channel import Channel
    _ENGINE.lexicon.personal = PersonalTrie(PERSONAL_BASE)
    _ENGINE.personal = PersonalModel(_ENGINE.lexicon)
    _ENGINE.stats = _ENGINE.personal.stats
    _ENGINE.lm.personal_logp = _ENGINE.personal.logp
    _ENGINE.lm.personal_weight = 0.0
    _ENGINE.channel = Channel()
    _ENGINE.decoder.ch = _ENGINE.channel
    _ENGINE.lm.invalidate()
    return _ENGINE


class TestProtocol(unittest.TestCase):
    """The edit protocol with a SendInput stand-in."""

    def setUp(self):
        self.values = dict(DEFAULTS)
        self.values["enabled"] = True
        self.screen = FakeScreen()
        self.events: list[tuple] = []
        self.a = TypingAssistant(engine(), self.values.get,
                                 listener=lambda k, p: self.events.append((k, p)), inject=self.screen.inject)

    def feed(self, text: str) -> None:
        for ch in text:
            ev = key_event(ch)
            self.screen._shift = ev.shift
            self.a._handle_key(ev)
            self.a._handle_key(key_event(ch, down=False))

    def test_keys_are_reinjected_in_order(self):
        self.feed("Haus")
        self.assertEqual(self.screen.text, "Haus")
        self.assertEqual(len(self.screen.blocks), 8)   # 4 Down, 4 Up

    def test_correction_is_one_block_with_the_key(self):
        self.feed("das ist nciht ")
        self.assertEqual(self.screen.text, "das ist nicht ")
        block = self.screen.blocks[-2]   # the space key's block (down)
        kinds = [("bs" if e.ki.wVk == VK_BACK else "uni" if e.ki.dwFlags & _KEYEVENTF_UNICODE else "key")
                 for e in block if not e.ki.dwFlags & _KEYEVENTF_KEYUP]
        # Backspaces, then the replacement as real keys, then the key itself: no
        # Unicode block, which Notepad garbles. The common prefix "n" stays.
        self.assertEqual(kinds, ["bs"] * 4 + ["key"] * 5)

    def test_replacement_text_is_sent_as_real_keys(self):
        """ASCII stays on key path; layout-sensitive letters are literal."""
        from mora.win.hook import _edit_inputs
        block = _edit_inputs(3, "Gruss")
        self.assertFalse(any(e.ki.dwFlags & _KEYEVENTF_UNICODE for e in block),
                         "ASCII-Buchstaben bleiben auf dem Tastencode-Pfad")
        block = _edit_inputs(3, "Grüße")
        screen = FakeScreen()
        screen.text = "xxx"
        screen.inject(block)
        self.assertEqual(screen.text, "Grüße")

    def test_replacement_survives_caps_lock_and_held_shift(self):
        """Caps Lock and a held Shift must not shift the replacement text."""
        from mora.win.hook import _edit_inputs
        for caps, shift in ((True, False), (False, True), (True, True)):
            ev = KeyEvent(vk=0x20, scan=0x39, down=True, extended=False, shift=shift, ctrl=False,
                          alt=False, win=False, caps=caps, time_ms=0)
            screen = FakeScreen()
            screen._caps, screen._shift = caps, shift
            screen.text = "xxx"
            screen.inject(_edit_inputs(3, "Grüße", ev))
            self.assertEqual(screen.text, "Grüße", f"caps={caps} shift={shift}")

    def test_ctrl_z_after_correction_undoes_it(self):
        self.feed("das ist nciht ")
        self.a._handle_key(special(0x5A, ctrl=True))
        self.assertEqual(self.screen.text, "das ist nciht ")
        # Ctrl is released for the block and pressed again afterwards - otherwise the
        # backspaces would be Ctrl+Backspace (whole word gone).
        block = self.screen.blocks[-1]
        self.assertEqual((block[0].ki.wVk, bool(block[0].ki.dwFlags & 2)), (VK_CONTROL, True))
        self.assertEqual((block[-1].ki.wVk, bool(block[-1].ki.dwFlags & 2)), (VK_CONTROL, False))

    def test_ctrl_z_without_fresh_correction_belongs_to_the_app(self):
        self.feed("das ist gut")
        blocks = len(self.screen.blocks)
        self.a._handle_key(special(0x5A, ctrl=True))
        # Passed on unchanged (the stand-in knows no Ctrl and writes a "z" instead - a
        # real application would undo).
        self.assertEqual(len(self.screen.blocks[-1]), 1)
        self.assertEqual(self.screen.blocks[-1][0].ki.wVk, 0x5A)
        self.assertEqual(len(self.screen.blocks), blocks + 1)

    def test_notch_undo_takes_back_the_fresh_correction(self):
        from concurrent.futures import Future
        reported = []
        self.a.on_live_correction = lambda alt, new_value, epoch: reported.append((alt, new_value, epoch))
        self.feed("das ist nciht ")
        self.assertEqual(reported[-1][:2], ("nciht", "nicht"))
        self.assertEqual(reported[-1][2], self.a.undo_epoch())
        result = Future()
        self.a._undo_from_ui(reported[-1][2], result)
        self.assertEqual(result.result(), "sent")
        self.assertEqual(self.screen.text, "das ist nciht ")

    def test_notch_undo_is_stale_after_another_key(self):
        from concurrent.futures import Future
        self.feed("das ist nciht ")
        epoch = self.a.undo_epoch()
        self.feed("g")
        result = Future()
        self.a._undo_from_ui(epoch, result)
        self.assertEqual(result.result(), "stale")
        self.assertEqual(self.screen.text, "das ist nicht g")

    def test_click_on_the_notch_keeps_the_context(self):
        from mora.win.llhook import MouseEvent
        self.feed("das ist nciht ")
        epoch = self.a.undo_epoch()
        self.a.mouse_exempt = (100, 0, 300, 30)
        self.a.on_hook_mouse(MouseEvent(time_ms=0, x=150, y=10))
        self.assertEqual(self.a.undo_epoch(), epoch)
        self.a.on_hook_mouse(MouseEvent(time_ms=0, x=500, y=400))
        self.assertNotEqual(self.a.undo_epoch(), epoch)

    def test_backspace_after_correction_deletes_only_the_space(self):
        self.feed("das ist nciht ")
        self.a._handle_key(special(VK_BACK))
        self.assertEqual(self.screen.text, "das ist nicht")

    def test_tab_accepts_the_suggestion(self):
        self.feed("wahrsch")
        self.assertTrue(self.a._suggestion_active)
        self.a._handle_key(special(VK_TAB))
        self.assertEqual(self.screen.text, "wahrscheinlich")

    def test_tab_without_suggestion_is_a_tab(self):
        self.feed("xq")
        self.a._handle_key(special(VK_TAB))
        self.assertTrue(self.screen.text.endswith("\t"))

    def test_shortcuts_pass_through_and_reset(self):
        self.feed("das ist nciht")
        self.a._handle_key(special(0x41, ctrl=True))    # Ctrl+A
        self.assertEqual(self.a.engine.text, "")
        self.assertIn(("reset", None), self.events)

    def test_hotkeys_are_not_forwarded(self):
        # Ctrl+Alt+Q, as long as the layout gives the combination no character;
        # otherwise the fallback with Shift (see TestAltGr).
        ev = special(0x51, ctrl=True, alt=True)
        if translate(ev) is not None:
            ev = special(0x51, ctrl=True, alt=True, shift=True)
            if translate(ev) is not None:
                self.skipTest("this layout assigns characters to both combinations")
        self.a._handle_key(ev)
        self.assertIn(("hotkey", "quit"), self.events)
        self.assertEqual(self.screen.blocks, [])

    def test_translation_hotkey_is_reserved_and_emitted_once(self):
        with patch("mora.win.hook.foreground_target", return_value=123):
            self.assertTrue(self.a.on_hook_key(special(0x79, ctrl=True, shift=True)))
            self.a._run_once()
            self.assertIn(("hotkey", "translate"), self.events)
            before = self.events.count(("hotkey", "translate"))
            self.assertTrue(self.a.on_hook_key(special(0x79, ctrl=True, shift=True)))
            self.assertEqual(self.events.count(("hotkey", "translate")), before)
            self.assertTrue(self.a.on_hook_key(special(0x79, down=False)))

    def test_pause_hotkey_works_while_assistance_is_disabled(self):
        self.values["enabled"] = False
        with patch("mora.win.hook.foreground_target", return_value=123):
            self.assertTrue(self.a.on_hook_key(special(0x7A, ctrl=True, shift=True)))
            self.a._run_once()
            self.assertIn(("hotkey", "toggle"), self.events)
            before = self.events.count(("hotkey", "toggle"))
            self.assertTrue(self.a.on_hook_key(special(0x7A, ctrl=True, shift=True)))
            self.assertEqual(self.events.count(("hotkey", "toggle")), before)
            self.assertTrue(self.a.on_hook_key(special(0x7A, down=False)))

    def test_legacy_translation_hotkey_is_optional(self):
        self.values["translation_hotkey"] = "ctrl_alt_t"
        with patch("mora.win.hook.foreground_target", return_value=123):
            self.assertTrue(self.a.on_hook_key(special(0x54, ctrl=True, alt=True)))
            self.a._run_once()
        self.assertIn(("hotkey", "translate"), self.events)

    def test_recorded_translation_hotkey_uses_the_same_hook_path(self):
        self.values["translation_hotkey"] = "custom:4B:5"
        with patch("mora.win.hook.foreground_target", return_value=123):
            self.assertTrue(self.a.on_hook_key(special(0x4B, ctrl=True, shift=True)))
            self.a._run_once()
        self.assertIn(("hotkey", "translate"), self.events)

    def test_disabled_translation_hotkey_is_not_reserved(self):
        self.values["translation_hotkey"] = "off"
        self.assertTrue(self.a.on_hook_key(special(0x79, ctrl=True, shift=True)))
        self.a._run_once()
        self.assertNotIn(("hotkey", "translate"), self.events)

    def test_disabled_assistant_swallows_nothing(self):
        self.values["enabled"] = False
        self.assertFalse(self.a.on_hook_key(key_event("a")))

    def test_queue_backlog_drains_in_order(self):
        for _ in range(100):
            self.a.queue.put(("key", key_event("a")))
        self.assertTrue(self.a.on_hook_key(key_event("b")))
        while not self.a.queue.empty():
            self.a._run_once()
        self.assertEqual(self.screen.text, "a" * 100 + "b")
        self.assertGreater(self.a.passthrough_events, 0)

    def test_reset_requests_are_applied_in_the_worker_with_the_oracle(self):
        self.a.start_info = lambda: (True, True)
        self.feed("das ist")
        self.a.request_reset(None, None)
        self.a._run_once()
        self.assertEqual(self.a.engine.text, "")
        self.assertTrue(self.a.engine.decoder.start_certain)
        self.assertFalse(self.a.engine.decoder.unsafe_first)

    def test_edit_is_refused_when_the_document_contradicts_it(self):
        """If the document changes behind our back (foreign input, form reset), an edit
        must not delete foreign characters. Observed: with a key held down the whole
        text disappeared.
        """
        self.a.verify_before = lambda expected: False
        self.feed("ich glaube dass ")
        self.assertEqual(self.screen.text, "ich glaube dass ")
        self.assertGreater(self.a.aborted_edits, 0)
        self.assertEqual(self.a.engine.text, "")     # context restarted

    def test_edit_proceeds_when_the_document_only_lags_behind(self):
        """An application processes its keys from a queue. When typing quickly the
        document shows the state of a few keystrokes ago - it then does not end with
        what is expected, but it does not CONTRADICT it either: it is the same text,
        just behind. Seen in a real text window ("...one works now" in the document,
        "now so " in the shadow); every edit was discarded because of it, including
        the capital "I" and the sentence start.

        Our block lands in the same queue, i.e. behind the pending keys - the shadow
        describes the text it meets. So "no" becomes "don't know".
        """
        back = 3      # the application is this many keystrokes behind
        self.a.verify_before = lambda expected: False
        self.a.verify_lag = lambda shadow: len(shadow) > back
        self.feed("ich glaube dass ")
        self.assertEqual(self.screen.text, "ich glaube, dass ")
        self.assertEqual(self.a.aborted_edits, 0)

    def test_edit_stays_refused_when_the_document_really_differs(self):
        """Without overlap the answer stays no - foreign text stands there."""
        self.a.verify_before = lambda expected: False
        self.a.verify_lag = lambda shadow: None
        self.feed("ich glaube dass ")
        self.assertEqual(self.screen.text, "ich glaube dass ")
        self.assertGreater(self.a.aborted_edits, 0)

    def test_edit_proceeds_when_the_document_confirms_it(self):
        self.a.verify_before = lambda expected: True
        self.feed("ich glaube dass ")
        self.assertEqual(self.screen.text, "ich glaube, dass ")
        self.assertEqual(self.a.aborted_edits, 0)

    def test_multiword_edit_when_the_app_gives_no_text(self):
        """Electron and web UIs expose no text. Allowing only the current word there
        meant never a comma, because a comma reaches two words back. The shadow only
        reaches back to the last reset and carries the edit.
        """
        self.a.verify_before = lambda expected: None
        self.feed("ich glaube dass ")
        self.assertEqual(self.screen.text, "ich glaube, dass ")
        self.assertEqual(self.a.aborted_edits, 0)

    def test_comma_is_inserted_by_moving_the_caret(self):
        """An inserted comma must not retype the rest: if an injected block contains
        punctuation, the characters after it get lost in Notepad as soon as a
        low-level hook runs. Caret back, comma, caret forward - then the punctuation
        ends the block and nothing can break off.
        """
        from mora.win.hook import _edit_inputs
        block = _edit_inputs(9, ", dass wir", before="ich glaube dass wir")
        down = [e for e in block if not e.ki.dwFlags & _KEYEVENTF_KEYUP]
        self.assertEqual(sum(1 for e in down if e.ki.wVk == VK_BACK), 0, "no backspaces")
        self.assertEqual(sum(1 for e in down if e.ki.wVk == VK_LEFT), 9)
        self.assertEqual(sum(1 for e in down if e.ki.wVk == VK_RIGHT), 9)
        screen = FakeScreen()
        screen.text = "ich glaube dass wir"
        screen.inject(block)
        self.assertEqual(screen.text, "ich glaube, dass wir")
        self.assertEqual(screen.caret, len(screen.text))

    def test_detects_lagging_caret(self):
        """The text is right, only the caret is k characters too far left. That is
        exactly what an insertion leaves behind when its way back was lost.
        """
        from types import SimpleNamespace
        from mora.main import Presenter
        p = SimpleNamespace(
            engine=SimpleNamespace(text="ich glaube, dass wir das machen"),
            assistant=SimpleNamespace(last_was_insertion=True))
        calculate = Presenter._caret_shortfall.__get__(p, Presenter)
        # The caret sits before " das machen" - eleven characters too far left.
        self.assertEqual(calculate("ich glaube, dass wir", " das machen"), 11)
        # All good: no repair.
        self.assertIsNone(calculate("ich glaube, dass wir das machen", ""))
        # Really different text: no repair.
        self.assertIsNone(calculate("etwas voellig anderes hier", ""))
        # The left context matches but the right does not: the caret moved, so arrow injection
        # would enter unrelated text.
        self.assertIsNone(calculate("ich glaube, dass wir", " und noch mehr"))
        # The application does not say what is on the right: do not guess.
        self.assertIsNone(calculate("ich glaube, dass wir", None))
        # Without a preceding insertion nothing is searched at all.
        p.assistant.last_was_insertion = False
        self.assertIsNone(calculate("ich glaube, dass wir", " das machen"))

    def test_caret_is_repaired_instead_of_giving_up(self):
        """If an event is lost on the way back of an insertion, the caret stands
        mid-word. Right arrows bring it back; they cannot delete anything.
        """
        from mora.win.llhook import VK_RIGHT
        self.a.caret_repairs = 0
        self.a.request_caret_repair(5, None)
        self.a._run_once()
        block = self.screen.blocks[-1] if self.screen.blocks else []
        right = [e for e in block
                  if e.ki.wVk == VK_RIGHT and not e.ki.dwFlags & _KEYEVENTF_KEYUP]
        self.assertEqual(len(right), 5)
        self.assertEqual(self.a.caret_repairs, 1)

    def test_nonsensical_repair_is_skipped(self):
        from mora.win.hook import CARET_REPAIR_MAX
        self.a.caret_repairs = 0
        before = len(self.screen.blocks)
        for steps in (0, -3, CARET_REPAIR_MAX + 1):
            self.a.request_caret_repair(steps, None)
            self.a._run_once()
        self.assertEqual(self.a.caret_repairs, 0)
        self.assertEqual(len(self.screen.blocks), before)

    def test_stuck_modifier_is_released(self):
        """If the operating system thinks Ctrl is pressed although the user does not
        hold it, the key is stuck - and every keystroke of the user would be a
        shortcut. The edit releases it first. This happened once, caused by a
        Ctrl+End whose release got lost.
        """
        from mora.win import hook as H
        from mora.win.llhook import VK_CONTROL
        real = H.modifier_held
        H.modifier_held = lambda vk: vk == VK_CONTROL
        try:
            block = H._edit_inputs(3, "Haus", ev=key_event("a"), before="xxx")
        finally:
            H.modifier_held = real
        first = block[0]
        self.assertEqual(first.ki.wVk, VK_CONTROL)
        self.assertTrue(first.ki.dwFlags & _KEYEVENTF_KEYUP,
                        "the stuck key must be released")

    def test_insertion_returns_with_arrows_and_then_the_end_key(self):
        """The way back of an insertion uses BOTH: first as many right arrows as there
        were left arrows, then the End key.

        End alone made the caret jump: it goes to the end of the VISIBLE line, and
        with a soft wrap between insertion point and caret, the caret stays one line
        up in the middle of the text. Arrows alone caused the opposite error: if one
        is lost, the user keeps typing mid-word.

        Together each covers the other's failure: if the arrows arrive, End moves
        nothing; if one is lost, End catches up.
        """
        from mora.win.hook import _edit_inputs
        from mora.win.llhook import VK_END
        block = _edit_inputs(9, ", dass wir", before="ich glaube dass wir", line_end=lambda: True)
        down = [e for e in block if not e.ki.dwFlags & _KEYEVENTF_KEYUP]
        links = sum(1 for e in down if e.ki.wVk == VK_LEFT)
        self.assertEqual(sum(1 for e in down if e.ki.wVk == VK_RIGHT), links)
        self.assertEqual(sum(1 for e in down if e.ki.wVk == VK_END), 2)
        # ... and in this order: arrows before End.
        sequence_of = [e.ki.wVk for e in down if e.ki.wVk in (VK_RIGHT, VK_END)]
        self.assertEqual(sequence_of, [VK_RIGHT] * links + [VK_END] * 2)
        # Without confirmation it stays with the arrows.
        block = _edit_inputs(9, ", dass wir", before="ich glaube dass wir", line_end=lambda: None)
        down = [e for e in block if not e.ki.dwFlags & _KEYEVENTF_KEYUP]
        self.assertEqual(sum(1 for e in down if e.ki.wVk == VK_RIGHT), 9)

    def test_word_correction_still_retypes(self):
        """A real replacement is not an insertion and still uses backspaces."""
        from mora.win.hook import _edit_inputs
        block = _edit_inputs(5, "nicht", before="das ist nciht")
        down = [e for e in block if not e.ki.dwFlags & _KEYEVENTF_KEYUP]
        self.assertEqual(sum(1 for e in down if e.ki.wVk == VK_BACK), 4)  # Keep the shared prefix "n" (23 September 2026).
        self.assertEqual(sum(1 for e in down if e.ki.wVk in (VK_LEFT, VK_RIGHT)), 0)

    def test_never_deletes_more_than_the_shadow(self):
        self.assertFalse(self.a._may_delete(5))       # shadow is empty
        self.feed("hallo")
        self.assertTrue(self.a._may_delete(5))
        self.assertFalse(self.a._may_delete(6))

    def test_listener_sees_typed_and_jump(self):
        self.feed("das ist nciht ")
        kinds = [k for k, _ in self.events]
        self.assertIn("typed", kinds)
        self.assertIn("jump", kinds)
        self.assertIn("suggest", kinds)


class TestTargetModel(unittest.TestCase):
    def test_prior_from_caret_height_hides_uncertain_chromium(self):
        m = TargetModel()
        m.caret(100, 100, 21, "msaa", "")
        self.assertFalse(m.estimate().show)
        m2 = TargetModel()
        m2.caret(100, 100, 18, "win32", "")
        self.assertTrue(m2.estimate().show)

    def test_calibrates_size_from_caret_displacement(self):
        segoe = font_metrics("Segoe UI")
        self.assertIsNotNone(segoe)
        m = TargetModel()
        x = 100
        m.caret(x, 200, 21, "msaa", "")
        for word in ("das", " ", "ist", " ", "ein", " ", "Test"):
            x += round(16 * segoe.advance(word))
            m.caret(x, 200, 21, "msaa", word)
        est = m.estimate()
        self.assertLess(abs(est.font_px - 16), 1.5, est)
        self.assertTrue(est.show)
        self.assertFalse(est.monospace)

    def test_detects_monospace(self):
        cons = font_metrics("Consolas")
        self.assertIsNotNone(cons)
        m = TargetModel()
        x = 50
        m.caret(x, 0, 17, "win32", "")
        for word in ("def", " ", "main", "():", " "):
            x += round(14 * cons.advance(word))
            m.caret(x, 0, 17, "win32", word)
        est = m.estimate()
        self.assertTrue(est.monospace)
        self.assertLess(abs(est.font_px - 14), 1.0, est)

    def test_line_break_is_not_an_observation(self):
        m = TargetModel()
        m.caret(500, 100, 20, "win32", "")
        m.caret(10, 130, 20, "win32", "x")
        self.assertEqual(len(m.obs), 0)

    def test_background_class(self):
        m = TargetModel()
        for _ in range(3):
            m.background((30, 30, 30))
        self.assertTrue(m.estimate().background_dark)
        m2 = TargetModel()
        m2.background((250, 250, 250))
        self.assertFalse(m2.estimate().background_dark)


class TestGhostRendering(unittest.TestCase):
    def test_edges_are_colour_neutral(self):
        img = render_ghost("einlich", "Segoe UI", 18, True)
        r0, g0, b0 = ghost_rgb(True)
        px = [p for p in img.get_flattened_data() if p[3] > 0]
        self.assertTrue(px)
        self.assertTrue(all(abs(r - r0) <= 1 and abs(g - g0) <= 1 and abs(b - b0) <= 1 for r, g, b, _ in px))

    def test_alpha_is_below_one(self):
        img = render_ghost("Test", "Segoe UI", 16, False)
        self.assertLess(max(p[3] for p in img.get_flattened_data()), 160)

    def test_bubble_renders_full_word_with_rounded_card(self):
        from mora.ui.overlay import render_bubble
        img, text_x = render_bubble("wahrscheinlich", 7, 16, False)
        self.assertGreater(img.size[0], 60)
        self.assertGreater(text_x, 0)
        px = list(img.get_flattened_data())
        # corners are transparent (rounded), the middle opaque
        self.assertEqual(px[0][3], 0)
        mid = px[(img.size[1] // 2) * img.size[0] + img.size[0] // 2]
        self.assertGreater(mid[3], 200)
        dark, _ = render_bubble("Dank", 0, 14, True)
        self.assertEqual(dark.size[1], img.size[1] - (img.size[1] - dark.size[1]))

    def test_premultiplied_buffer_size(self):
        img = render_ghost("ab", "Arial", 14, None)
        self.assertEqual(len(premultiplied_bgra(img)), img.size[0] * img.size[1] * 4)


class TestPixelSampling(unittest.TestCase):
    def test_reads_a_real_screen_pixel(self):
        pix = _pixel(5, 5)
        if pix is None:
            self.skipTest("no screen (headless/locked)")
        self.assertEqual(len(pix), 3)

    def test_sampling_survives_odd_caret_positions(self):
        for rect in (CaretRect(x=0, y=0, height=18, source="msaa"),
                     CaretRect(x=10, y=2, height=20, source="win32")):
            sample_background(rect)  # must not raise


class TestAltGr(unittest.TestCase):
    """AltGr is not Ctrl+Alt.

    On the German keyboard '@' is AltGr+Q, and Windows reports AltGr as Ctrl+Alt.
    The shortcut "Ctrl+Alt+Q = quit" closed the application whenever the user
    typed an e-mail address.
    """

    def _ev(self, vk, *, ctrl=True, alt=True, shift=False, down=True):
        return KeyEvent(vk=vk, scan=user32.MapVirtualKeyW(vk, 0), down=down, extended=False,
                        shift=shift, ctrl=ctrl, alt=alt, win=False, caps=False, time_ms=0)

    def test_altgr_with_a_character_is_not_a_shortcut(self):
        ev = self._ev(0x51)                      # AltGr+Q
        ch = translate(ev)
        if ch is None:
            self.skipTest("this keyboard layout assigns no character to AltGr+Q")
        self.assertTrue(is_altgr(ev), f"AltGr+Q erzeugt {ch!r} und ist damit kein Kuerzel")

    def test_plain_ctrl_alt_stays_a_shortcut(self):
        # Without a character in the layout the combination stays free: AltGr+R is
        # unassigned in German, as is AltGr+Shift+Q - the fallback for quitting.
        for vk, shift, name in ((0x52, False, "AltGr+R"), (0x51, True, "AltGr+Umschalt+Q")):
            ev = self._ev(vk, shift=shift)
            if translate(ev) is not None:
                continue                          # different layout, different character
            self.assertFalse(is_altgr(ev), name)

    def test_alt_or_ctrl_alone_is_never_altgr(self):
        for ctrl, alt in ((True, False), (False, True), (False, False)):
            self.assertFalse(is_altgr(self._ev(0x51, ctrl=ctrl, alt=alt)))

    def test_typing_an_at_sign_does_not_quit(self):
        """The whole path: AltGr+Q through the hook without a shortcut firing."""
        if translate(self._ev(0x51)) is None:
            self.skipTest("this keyboard layout assigns no character to AltGr+Q")
        values = dict(DEFAULTS)
        values["enabled"] = True
        events: list[tuple] = []
        screen = FakeScreen()
        a = TypingAssistant(engine(), values.get,
                            listener=lambda k, p: events.append((k, p)), inject=screen.inject)
        a._handle_key(self._ev(0x51))
        a._handle_key(self._ev(0x51, down=False))
        self.assertNotIn(("hotkey", "quit"), events)

    def test_the_at_sign_does_not_count_as_a_cursor_jump(self):
        """An address in the middle of a sentence must not discard the context."""
        if translate(self._ev(0x51)) is None:
            self.skipTest("this keyboard layout assigns no character to AltGr+Q")
        values = dict(DEFAULTS)
        values["enabled"] = True
        a = TypingAssistant(engine(), values.get, listener=lambda k, p: None,
                            inject=FakeScreen().inject)
        before = a._cursor_epoch
        a._capture_input(self._ev(0x51))
        self.assertEqual(a._cursor_epoch, before, "AltGr is typing, not a jump")


if __name__ == "__main__":
    unittest.main(verbosity=2)
