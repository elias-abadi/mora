"""Apostrophes and umlauts must not depend on synthetic Shift or OEM keys."""
import unittest
from unittest.mock import patch
from mora.win.hook import (_typed_inputs, _edit_inputs, _char_inputs,
                  _KEYEVENTF_UNICODE, _KEYEVENTF_KEYUP)
from mora.win.text_win import send_input_replace_selection, send_input_text
from test_win import key_event


class LiteralCharacters(unittest.TestCase):
    def test_literal_packets_for_german_characters_and_quotes(self):
        for char in "'\"äöüÄÖÜß’😀":
            for caps in (False, True):
                with self.subTest(char=char, caps=caps), patch("mora.win.hook.key_for_char") as mapping:
                    events = _typed_inputs(char, None, caps)
                    mapping.assert_not_called()
                    down = [e.ki for e in events if not e.ki.dwFlags & _KEYEVENTF_KEYUP]
                    self.assertTrue(all(e.wVk == 0 and e.dwFlags & _KEYEVENTF_UNICODE for e in down))
                    self.assertEqual(b"".join(e.wScan.to_bytes(2, "little") for e in down)
                                     .decode("utf-16-le"), char)

    def test_inserted_apostrophe_does_not_use_hash_key(self):
        # The existing pure-insertion path moves left, inserts ', then returns.
        events = _edit_inputs(4, "don't", key_event(" "), before="dont")
        chars = [e.ki.wScan for e in events if e.ki.dwFlags == _KEYEVENTF_UNICODE]
        self.assertEqual(chars, [ord("'")])
        self.assertFalse(any(e.ki.wVk == 0x10 for e in events))

    def test_single_character_helper_preserves_emoji(self):
        down = [e.ki.wScan for e in _char_inputs("😀") if e.ki.dwFlags == _KEYEVENTF_UNICODE]
        self.assertEqual(down, [0xD83D, 0xDE00])

    def test_external_text_insertion_preserves_emoji(self):
        captured = []

        def accept(count, events, _size):
            captured.extend(events[index].u.ki for index in range(count))
            return count

        with patch("mora.win.text_win._send_input", side_effect=accept):
            self.assertTrue(send_input_text("A😀"))
        down = [event.wScan for event in captured
                if event.dwFlags == _KEYEVENTF_UNICODE]
        self.assertEqual(down, [ord("A"), 0xD83D, 0xDE00])

    def test_selection_replacement_deletes_before_typing_in_one_block(self):
        captured = []

        def accept(count, events, _size):
            captured.extend(events[index].u.ki for index in range(count))
            return count

        with patch("mora.win.text_win._send_input", side_effect=accept):
            self.assertTrue(send_input_replace_selection("Neu"))
        down = [event for event in captured
                if not event.dwFlags & _KEYEVENTF_KEYUP]
        self.assertEqual(down[0].wVk, 0x2E)
        self.assertEqual(
            [event.wScan for event in down[1:]],
            [ord("N"), ord("e"), ord("u")],
        )
        self.assertTrue(all(event.dwFlags & _KEYEVENTF_UNICODE
                            for event in down[1:]))
