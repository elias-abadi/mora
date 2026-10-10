'WhatsApp may expose focus on a WinUI pane rather than its nested Chromium input. Locate the focused child and handle a caret rectangle whose reported height is zero. Regressions from 23 September 2026.'
import unittest

from mora.win.caret_win import CaretRect, UiaCaret


class Rng:
    def __init__(self, rects, back=None):
        self.rects = rects
        self.back = back

    def GetBoundingRectangles(self):
        return [v for r in self.rects for v in r]

    def Clone(self):
        return Rng(self.back or [])

    def MoveEndpointByUnit(self, *_):
        return -1


class Element:
    def __init__(self, kind_, rng=None, kind=None, focus=True):
        self.CurrentControlType = kind_
        self.rng = rng
        self.kind = kind
        self.CurrentHasKeyboardFocus = focus
        self.search = 0

    def FindFirst(self, *_):
        self.search += 1
        return self.kind


class Uia:
    def __init__(self, focus):
        self.focus = focus

    def GetFocusedElement(self):
        return self.focus

    def CreatePropertyCondition(self, *_):
        return object()


def caret(focus):
    c = UiaCaret.__new__(UiaCaret)
    c.available = True
    c._uia = Uia(focus)
    c._caret_range = lambda element: element.rng
    return c


# Last letter "o" in "hallo", measured live: left 571, width 8.
FIELD = Rng([(0.0, 0.0, 1.0, 0.0)], back=[(571.0, 984.0, 8.0, 19.0)])


class CaretUnderShell(unittest.TestCase):
    def test_field_under_the_shell_is_found(self):
        field = Element(50004, FIELD)
        shell = Element(50033, None, kind=field)
        self.assertEqual(caret(shell).get(),
                         CaretRect(x=579, y=984, height=19, source="uia"))

    def test_found_field_is_reused(self):
        field = Element(50004, FIELD)
        shell = Element(50033, None, kind=field)
        c = caret(shell)
        c.get()
        c.get()
        self.assertEqual(shell.search, 1)
        field.CurrentHasKeyboardFocus = False
        c.get()
        self.assertEqual(shell.search, 2)

    def test_no_search_outside_a_shell(self):
        field = Element(50004, FIELD, kind=Element(50004, FIELD))
        self.assertIsNotNone(caret(field).get())
        self.assertEqual(field.search, 0)

    def test_rect_without_height_is_no_position(self):
        field = Element(50004, Rng([(0.0, 0.0, 1.0, 0.0)]))
        self.assertIsNone(caret(field).get())


if __name__ == "__main__":
    unittest.main()
