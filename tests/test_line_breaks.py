'Caret movement in soft-wrapped fields: End refers to the visual line rather than the whole input. Every correction must return the caret to its intended text position, including capitalization edits.'
import unittest
from unittest.mock import patch

from mora.engine.core import DEFAULTS, Engine
from mora.win.hook import TypingAssistant
from mora.win.llhook import VK_END, VK_LEFT, VK_RIGHT
from test_win import FakeScreen, engine, key_event

_KEYEVENTF_KEYUP = 0x0002


class WrappingScreen(FakeScreen):
    'A soft-wrapped text field whose End key refers to the visual line.'

    def __init__(self, width: int = 16, swallowed_keys: int = 0) -> None:
        super().__init__()
        self.width = width
        # Drop every nth event on the return trip. Outbound arrows remain intact: a lost outbound
        # arrow requires document verification, since End cannot repair a misplaced comma.
        self.swallowed_keys = swallowed_keys
        self._arrows = 0

    def lines(self) -> list[tuple[int, int]]:
        'Yield line number, context, continuation, optional confidence and original line.'
        text, lines, start = self._text, [], 0
        while start <= len(text):
            if len(text) - start <= self.width:
                lines.append((start, len(text)))
                break
            cut = text.rfind(" ", start, start + self.width + 1)
            cut = start + self.width if cut <= start else cut + 1
            lines.append((start, cut))
            start = cut
        return lines or [(0, 0)]

    def _end_of_line(self) -> int:
        for start, end in self.lines():
            if start <= self.caret <= end:
                return end
        return len(self._text)

    def inject(self, events: list) -> bool:
        for e in events:
            ki = e.ki
            if ki.wVk == VK_END and not ki.dwFlags & _KEYEVENTF_KEYUP:
                self.caret = self._end_of_line()
                continue
            if ki.wVk == VK_END:
                continue
            if ki.wVk == VK_RIGHT and not ki.dwFlags & _KEYEVENTF_KEYUP:
                self._arrows += 1
                if self.swallowed_keys and self._arrows % self.swallowed_keys == 0:
                    continue        # The target application discarded this event.
            # Deliver events separately to preserve ordering between End and the following
            # characters.
            super().inject([e])
        return True


def _assistant(screen, **overrides):
    e = engine()
    config = dict(DEFAULTS, enabled=True, **overrides)
    a = TypingAssistant(e, config.get, inject=screen.inject)
    a.line_end = lambda: screen.caret == len(screen.text)
    return e, config, a


def _typing(a, text: str) -> None:
    for ch in text:
        a.on_hook_key(key_event(ch))
        a.on_hook_key(key_event(ch, down=False))
        while not a.queue.empty():
            a._run_once()


class TestCaretInWrap(unittest.TestCase):
    'Every edit must leave the caret at the intended end of the text.'

    def test_comma_across_soft_wrap(self):
        screen = WrappingScreen(width=14)
        e, config, a = _assistant(screen)
        with patch.object(e, "_get", side_effect=config.get), \
                patch("mora.win.hook.foreground_target", return_value=1):
            _typing(a, "ich glaube dass wir das machen ")
        self.assertEqual(screen.text, "ich glaube, dass wir das machen ")
        self.assertEqual(screen.caret, len(screen.text))

    def test_wrap_exactly_between_comma_and_caret(self):
        # Varying widths place the wrap at different positions, including between insertion and
        # caret: the reported failure.
        for width in range(8, 33):
            with self.subTest(width=width):
                screen = WrappingScreen(width=width)
                e, config, a = _assistant(screen)
                with patch.object(e, "_get", side_effect=config.get), \
                        patch("mora.win.hook.foreground_target", return_value=1):
                    _typing(a, "ich glaube dass wir das heute machen ")
                self.assertEqual(screen.text, "ich glaube, dass wir das heute machen ")
                self.assertEqual(screen.caret, len(screen.text))

    def test_swallowed_arrow_is_recovered_by_end_key(self):
        # Without wrapping, End catches every lost return arrow, its original purpose.
        for n in (2, 3, 5):
            with self.subTest(swallowed_keys=n):
                screen = WrappingScreen(width=400, swallowed_keys=n)
                e, config, a = _assistant(screen)
                with patch.object(e, "_get", side_effect=config.get), \
                        patch("mora.win.hook.foreground_target", return_value=1):
                    _typing(a, "ich glaube dass wir das machen ")
                self.assertEqual(screen.text, "ich glaube, dass wir das machen ")
                self.assertEqual(screen.caret, len(screen.text))



class TestCaretForCasing(unittest.TestCase):
    'Casing replacements require the same correct caret return as other edits.'

    def test_capitalization_across_soft_wrap(self):
        for width in range(8, 33):
            with self.subTest(width=width):
                screen = WrappingScreen(width=width)
                e, config, a = _assistant(screen)
                with patch.object(e, "_get", side_effect=config.get),                         patch("mora.win.hook.foreground_target", return_value=1):
                    _typing(a, "das unternehmen hat heute ")
                self.assertEqual(screen.text, "das Unternehmen hat heute ")
                self.assertEqual(screen.caret, len(screen.text))

    def test_swallowed_arrow_during_capitalization(self):
        for n in (2, 3, 5):
            with self.subTest(swallowed_keys=n):
                screen = WrappingScreen(width=400, swallowed_keys=n)
                e, config, a = _assistant(screen)
                with patch.object(e, "_get", side_effect=config.get),                         patch("mora.win.hook.foreground_target", return_value=1):
                    _typing(a, "das unternehmen hat heute ")
                self.assertEqual(screen.text, "das Unternehmen hat heute ")
                self.assertEqual(screen.caret, len(screen.text))


if __name__ == "__main__":
    unittest.main()
