'Headless correction-block invariants; no real keystrokes are sent.'
import itertools
import random
import unittest
from unittest.mock import patch

from mora.win import hook
from mora.win.hook import _KEYEVENTF_UNICODE, _sections, _char_inputs, _edit_inputs
from mora.win.simulated_input import FakeScreen


class TestEditInvariants(unittest.TestCase):
    def test_sections_keep_all_events_and_split_packet_from_key(self):
        key_activity = hook._backspace_inputs(1)
        packet = _char_inputs("ü")
        for length in range(1, 7):
            for form in itertools.product((key_activity, packet), repeat=length):
                block = [event for pair in form for event in pair]
                parts = _sections(block)
                with self.subTest(form="".join("P" if pair is packet else "T" for pair in form)):
                    self.assertEqual([event for part in parts for event in part], block)
                    self.assertTrue(all(len(part) % 2 == 0 for part in parts))
                    for part in parts:
                        seen_packet = False
                        for event in part:
                            if event.ki.dwFlags & _KEYEVENTF_UNICODE:
                                seen_packet = True
                            else:
                                self.assertFalse(seen_packet, "Taste hinter Paket im selben SendInput")

    def test_tsf_editor_keeps_following_text_after_split_packets(self):
        'The TSF stand-in drops real keys after a Unicode packet within one block.'
        screen = FakeScreen()
        screen.text = "fur ihn"
        block = _edit_inputs(7, "für ihn", before="fur ihn", arrows=False)
        send_calls = []

        def tsf_send(count, array, _size):
            events = list(array[:count])
            send_calls.append(events)
            accepted = []
            seen_packet = False
            for event in events:
                is_packet = bool(event.ki.dwFlags & _KEYEVENTF_UNICODE)
                if is_packet:
                    seen_packet = True
                if is_packet or not seen_packet:
                    accepted.append(event)
            screen.inject(accepted)
            return count

        with patch("mora.win.hook._send_input", side_effect=tsf_send), patch("mora.win.hook.time.sleep"):
            self.assertTrue(hook.send_block(block))
        self.assertGreater(len(send_calls), 1)
        self.assertEqual(screen.text, "für ihn")

        # Negative control: the unsplit input block must lose its following text in the simulated
        # editor.
        screen.text = "fur ihn"
        send_calls.clear()
        with patch("mora.win.hook._send_input", side_effect=tsf_send), \
             patch("mora.win.hook._sections", return_value=[block]), \
             patch("mora.win.hook.time.sleep"):
            self.assertTrue(hook.send_block(block))
        self.assertEqual(len(send_calls), 1)
        self.assertNotEqual(screen.text, "für ihn")

    def test_replacements_preserve_untouched_prefix(self):
        rng = random.Random(230923)
        alphabet = "abcde ,üß"
        for case in range(300):
            prefix = "".join(rng.choices(alphabet, k=rng.randrange(0, 8)))
            old_tail = "".join(rng.choices(alphabet, k=rng.randrange(1, 9)))
            replacement = "".join(rng.choices(alphabet, k=rng.randrange(0, 9)))
            before = prefix + old_tail
            screen = FakeScreen()
            screen.text = before
            screen.inject(_edit_inputs(len(old_tail), replacement, before=before, arrows=False))
            with self.subTest(case=case, before=before, back=len(old_tail), text=replacement):
                self.assertEqual(screen.text, prefix + replacement)
                self.assertEqual(screen.caret, len(screen.text))


if __name__ == "__main__":
    unittest.main()
