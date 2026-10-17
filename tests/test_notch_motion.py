"""The island's motions, frame by frame, without Tk (tools/notch_filmstrip.py)."""
from __future__ import annotations

import unittest

from mora.ui import notch_render
from mora.ui.control_center import NOTCH_H, NOTCH_W
from mora.ui.notch_live import Display
from tools.notch_filmstrip import Stand


def has_content(image) -> bool:
    """Light, unsaturated pixels on the dark island: text or glyph, also half faded
    in (the glow and the colour key are saturated)."""
    rgb = image.convert("RGB")
    return sum(1 for r, g, b in rgb.getdata()
               if min(r, g, b) > 70 and max(r, g, b) - min(r, g, b) < 30) >= 12


class TestNotchMotion(unittest.TestCase):
    def setUp(self):
        self.s = Stand()
        self.a = Display(kind="ai", text="Improving selection", running=True, number=1)
        self.b = Display(kind="ai", text="Selection improved", beside="4 words", number=2)

    def test_switch_is_never_empty(self):
        m = notch_render.measure_display(self.a, self.s.p)
        frames = self.s._live_frames((m.width, m.height), self.b, without_content_of=self.a)
        empty = [i for i, (_, _, im) in enumerate(frames) if not has_content(im)]
        self.assertEqual(empty, [], "the island showed no content while switching")

    def test_open_shows_content_before_the_end(self):
        frames = self.s._live_frames((self.s.p(NOTCH_W), self.s.p(NOTCH_H)), self.a)
        first = next(i for i, (_, _, im) in enumerate(frames) if has_content(im))
        self.assertLessEqual(first, len(frames) * 0.6)

    def test_close_fades_content_while_shrinking(self):
        m = notch_render.measure_display(self.b, self.s.p)
        frames = self.s._live_frames((m.width, m.height), None, without_content_of=self.b)
        self.assertTrue(has_content(frames[0][2]))
        self.assertTrue(has_content(frames[1][2]))
        self.assertLess(frames[2][0], m.width, "the shape already shrinks while the content fades")


if __name__ == "__main__":
    unittest.main(verbosity=2)
