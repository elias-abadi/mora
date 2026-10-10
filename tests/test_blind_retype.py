# -*- coding: utf-8 -*-
'WhatsApp/WebView2 may expose no verifiable line end and may apply arrows after backspace. Casing edits then corrupt the word and pure insertions used to be dropped. Without line-end confirmation, use backspaces and retyping rather than relative caret moves (21 September 2026).'
from __future__ import annotations

import unittest
from types import SimpleNamespace

from mora.win import hook as H
from mora.win.hook import _KEYEVENTF_KEYUP, TypingAssistant
from mora.win.llhook import VK_BACK, VK_END, VK_LEFT, VK_RIGHT


def _ev(epoch: int = 0):
    return SimpleNamespace(epoch=epoch, shift=False, ctrl=False, alt=False, caps=False)


def _block(back: int, text: str, before: str, line_ending):
    stub = SimpleNamespace(BLIND_MAX=TypingAssistant.BLIND_MAX,
                           _blind_retype=lambda *a: TypingAssistant._blind_retype(stub, *a),
                           line_end=lambda: line_ending, _input_epoch=0,
                           last_was_insertion=False)
    return TypingAssistant._prepare_edit(stub, back, text, _ev(), before)


def _bottom(block):
    return [e.ki.wVk for e in block if not e.ki.dwFlags & _KEYEVENTF_KEYUP]


class WithoutConfirmation(unittest.TestCase):
    'Without readable application text, caret_at_line_end returns None; retype without relative arrows.'

    def test_capitalization_without_arrows(self):
        block = _block(4, "Ich ", "fertig. ich ", None)
        keys = _bottom(block)
        self.assertNotIn(VK_LEFT, keys)
        self.assertNotIn(VK_RIGHT, keys)
        self.assertEqual(keys.count(VK_BACK), 4)

    def test_missing_letter_is_retyped(self):
        block = _block(7, "beheben ", "wir das behebn ", None)
        self.assertIsNotNone(block, "the correction must not be dropped")
        keys = _bottom(block)
        self.assertNotIn(VK_LEFT, keys)
        self.assertEqual(keys.count(VK_BACK), 2)  # Keep the shared prefix "beheb" (23 September 2026).

    def test_comma_is_retyped(self):
        # In WhatsApp gemessen: 9 von 9 Kommabloecken unversehrt.
        block = _block(15, "ich glaube, dass", "ich glaube dass", None)
        self.assertIsNotNone(block)
        keys = _bottom(block)
        self.assertNotIn(VK_LEFT, keys)
        self.assertEqual(keys.count(VK_BACK), 5)  # Keep the shared prefix "ich glaube" (23 September 2026).

    def test_not_more_than_blind_max(self):
        before = "a" * 30 + " und dann noch etwas"
        new_value = "a" * 30 + ", und dann noch etwas"
        self.assertIsNone(_block(len(before), new_value, before, None))


class WithConfirmation(unittest.TestCase):
    'A confirmed line end permits the shorter caret-movement path.'

    def test_capitalization_with_arrows_and_end(self):
        keys = _bottom(_block(4, "Ich ", "fertig. ich ", True))
        self.assertIn(VK_LEFT, keys)
        self.assertIn(VK_END, keys)

    def test_comma_with_arrows(self):
        keys = _bottom(_block(12, "glaube, dass ", "ich glaube dass ", True))
        self.assertIn(VK_LEFT, keys)
        self.assertNotIn(VK_BACK, keys)


class WithoutTextSource(unittest.TestCase):
    'Protocol clients without a line-end oracle retain their established behavior.'

    def test_edit_inputs_unchanged(self):
        keys = _bottom(H._edit_inputs(4, "Ich ", before="fertig. ich "))
        self.assertIn(VK_LEFT, keys)


if __name__ == "__main__":
    unittest.main()
