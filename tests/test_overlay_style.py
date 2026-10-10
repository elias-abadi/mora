"""Renderer contracts: neutral surfaces, safe cache ownership and cursor offset."""
import unittest
from mora.ui.overlay import render_bubble, render_ghost, ghost_rgb


class OverlayStyle(unittest.TestCase):
    def test_suggestions_have_no_color_cast_in_either_theme(self):
        for dark in (False, True):
            for next_word in (False, True):
                for size in (12, 16, 22):
                    image, offset = render_bubble("Überarbeitung", 3, size, dark, next_word=next_word)
                    self.assertGreater(offset, 0)
                    self.assertLess(offset, image.width)
                    r, g, b, _ = image.split()
                    self.assertEqual(r.tobytes(), g.tobytes())
                    self.assertEqual(g.tobytes(), b.tobytes())
        for dark in (None, False, True):
            r, g, b = ghost_rgb(dark)
            self.assertEqual((r, r, r), (r, g, b))

    def test_fading_preserves_size_and_cursor_alignment(self):
        for next_word in (False, True):
            full, offset = render_bubble("tomorrow", 2, 16, True, next_word=next_word)
            faded, other_offset = render_bubble("tomorrow", 2, 16, True, fade=.5, next_word=next_word)
            self.assertEqual((full.size, offset), (faded.size, other_offset))
            self.assertLessEqual(faded.getchannel("A").getextrema()[1], 127)
            full.paste((255, 0, 0, 255), (0, 0, *full.size))
            fresh, _ = render_bubble("tomorrow", 2, 16, True, next_word=next_word)
            self.assertNotEqual(full.tobytes(), fresh.tobytes())

    def test_ghost_text_keeps_transparent_background(self):
        image = render_ghost("tomorrow", "Segoe UI", 16, True)
        self.assertEqual(image.getchannel("A").getextrema()[0], 0)
        self.assertLess(image.getchannel("A").getextrema()[1], 255)
