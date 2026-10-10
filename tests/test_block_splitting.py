'A Unicode packet in a SendInput block can discard subsequent real keys in TSF editors. Send commas as real keys where possible and split after each packet followed by real keys. Regressions from 23 September 2026.'
import unittest
from unittest.mock import patch

from mora.win import hook
from mora.win.hook import (_KEYEVENTF_KEYUP, _KEYEVENTF_UNICODE, _sections, _backspace_inputs,
                  _char_inputs, _edit_inputs, _typed_inputs)


def _packet(e):
    return bool(e.ki.dwFlags & _KEYEVENTF_UNICODE)


class Comma(unittest.TestCase):
    def test_comma_without_shift_is_real_key(self):
        with patch("mora.win.hook.key_for_char", return_value=(0xBC, 0x33, False)):
            events = _typed_inputs(",", None, False)
        self.assertFalse(any(_packet(e) for e in events))
        self.assertEqual([e.ki.wVk for e in events], [0xBC, 0xBC])

    def test_comma_with_shift_stays_packet(self):
        with patch("mora.win.hook.key_for_char", return_value=(0x32, 0x03, True)):
            events = _typed_inputs(",", None, False)
        self.assertTrue(all(_packet(e) for e in events))

    def test_comma_without_key_stays_packet(self):
        with patch("mora.win.hook.key_for_char", return_value=None):
            events = _typed_inputs(",", None, False)
        self.assertTrue(all(_packet(e) for e in events))


class Splitting(unittest.TestCase):
    def test_keys_only_stay_one_block(self):
        block = _backspace_inputs(3) + _backspace_inputs(2)
        self.assertEqual(len(_sections(block)), 1)

    def test_packets_only_stay_one_block(self):
        block = _char_inputs("für") + _char_inputs("Grüße")
        self.assertEqual(len(_sections(block)), 1)

    def test_packet_at_end_stays_one_block(self):
        block = _backspace_inputs(2) + _char_inputs("ü")
        self.assertEqual(len(_sections(block)), 1)

    def test_split_after_each_packet_with_following_keys(self):
        block = (_backspace_inputs(3) + _char_inputs("ü") + _backspace_inputs(1)
                 + _char_inputs("ß") + _backspace_inputs(1))
        parts = _sections(block)
        self.assertEqual(len(parts), 3)
        for part in parts[:-1]:
            self.assertTrue(_packet(part[-1]) and part[-1].ki.dwFlags & _KEYEVENTF_KEYUP)
        self.assertEqual(sum(len(t) for t in parts), len(block))

    def test_send_block_sends_everything_in_order(self):
        sent = []

        def send(n, array, _size):
            sent.extend(array[i].ki.wScan or array[i].ki.wVk for i in range(n))
            return n

        block = (_backspace_inputs(1) + _char_inputs("ü") + _backspace_inputs(1))
        with patch("mora.win.hook._send_input", side_effect=send), patch("mora.win.hook.time.sleep") as sleep_:
            self.assertTrue(hook.send_block(block))
        self.assertEqual(sent, [e.ki.wScan or e.ki.wVk for e in block])
        sleep_.assert_called_once_with(hook.PACKET_PAUSE_S)

    def test_umlaut_correction_with_follower(self):
        'The word following a Unicode packet must be sent in a separate block.'
        with patch("mora.win.hook.foreground_layout", return_value=None), \
             patch("mora.win.hook.key_for_char", side_effect=lambda ch, *_: (ord(ch.upper()), 1, False)):
            block = _edit_inputs(7, "für ihn", before="fur ihn", arrows=False)
        parts = _sections(block)
        self.assertEqual(len(parts), 2)
        self.assertTrue(_packet(parts[0][-1]))
        self.assertFalse(any(_packet(e) for e in parts[1]))


class SharedStart(unittest.TestCase):
    'Preserve the shared prefix and delete only from the first difference; every backspace adds risk.'

    def _on_screen(self, before, back, text):
        from mora.win.simulated_input import FakeScreen
        screen = FakeScreen()
        screen.text = before
        screen.inject(_edit_inputs(back, text, before=before, arrows=False))
        return screen.text

    def test_result_is_unchanged(self):
        for before, back, text in (("weiss nciht", 11, "weiß nicht"),
                                   ("ich glaube dass", 15, "ich glaube, dass"),
                                   ("das behebn ", 7, "beheben "),
                                   ("teh", 3, "the"), ("abc", 3, "abc")):
            with self.subTest(before=before):
                self.assertEqual(self._on_screen(before, back, text),
                                 before[:len(before) - back] + text)

    def test_fewer_backspaces(self):
        block = _edit_inputs(11, "weiß nicht", before="weiss nciht", arrows=False)
        bottom = [e for e in block if not e.ki.dwFlags & _KEYEVENTF_KEYUP]
        self.assertEqual(sum(1 for e in bottom if e.ki.wVk == 0x08), 8)

    def test_without_before_unchanged(self):
        block = _edit_inputs(3, "the", arrows=False)
        bottom = [e for e in block if not e.ki.dwFlags & _KEYEVENTF_KEYUP]
        self.assertEqual(sum(1 for e in bottom if e.ki.wVk == 0x08), 3)


if __name__ == "__main__":
    unittest.main()
