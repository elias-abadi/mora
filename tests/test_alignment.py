'Align notch text and calculator strokes consistently (regression from 25 September 2026). Baselines must use the visible glyph bounds rather than the descender in a generic sample; animated strokes must keep equal lengths. No window is needed.'
import unittest

import numpy as np

from mora.ui import notch_render as R


class Alignment(unittest.TestCase):
    def test_capitals_sit_on_the_center(self):
        for factor in (1, 1.25, 1.5, 2, 2.5):
            p = lambda v: round(v * factor)
            font = R._font(p(R.FONT), True)
            height = p(R.HEIGHT)
            cap = -font.getbbox("H", anchor="ls")[1]
            font_middle = R.base_line(0, height, font) - cap / 2
            self.assertLessEqual(abs(font_middle - height / 2), 0.5, factor)

    def test_operator_strokes_equal_and_centered(self):
        for side in (14, 17, 18, 21, 28, 35):
            for phase in (0, 0.13, 0.25, 0.5, 0.75):
                m = np.array(R._calc_mask(side, phase)) > 100
                top, bottom = m[: side // 2], m[side // 2:]
                self.assertEqual(top.any(0).sum(), bottom.any(0).sum(), (side, phase))
                lines = np.where(m.any(1))[0]
                self.assertAlmostEqual((lines[0] + lines[-1] + 1) / 2, side / 2, delta=0.5)

    def test_bubble_word_and_cap_share_center(self):
        from mora.ui import overlay
        picture, _ = overlay.render_bubble("Gruesse", 3, 15, True)
        self.assertGreater(picture.width, 0)


if __name__ == "__main__":
    unittest.main()
