"""Notepad RichEdit offsets must match text after hard paragraph breaks."""
import unittest
from mora.win.text_win import _edit_text, _native_slice, _plain_lines


class NotepadOffsets(unittest.TestCase):
    def test_second_line_does_not_lose_its_last_letter(self):
        text = _edit_text("first line\r\ni", "RichEditD2DPT")
        self.assertEqual(_plain_lines(_native_slice(text, 0, 12)), "first line\ni")
        self.assertEqual(_native_slice(text, 12), "")

    def test_selection_after_multiple_paragraphs_and_emoji(self):
        text = _edit_text("😀\r\nfirst\r\ndont next", "RichEdit50W")
        self.assertEqual(_native_slice(text, 9, 13), "dont")
        self.assertEqual(_plain_lines(_native_slice(text, 0, 13)), "😀\nfirst\ndont")
        self.assertEqual(_native_slice(text, 13), " next")

    def test_plain_edit_and_legacy_rich_edit_keep_crlf_positions(self):
        for name in ("Edit", "RichEdit"):
            text = _edit_text("first\r\ni", name)
            self.assertEqual(_plain_lines(_native_slice(text, 0, 8)), "first\ni")
            self.assertEqual(_native_slice(text, 7, 8), "i")
