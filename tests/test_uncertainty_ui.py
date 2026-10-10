import unittest
from unittest.mock import Mock, patch
from mora.ui.uncertainty_ui import UncertaintyUi, UnderlineLayer, WordMark
from mora.ui.overlay import render_bubble


class UncertaintyTests(unittest.TestCase):
    def test_corrections_are_not_marks(self):
        model = UncertaintyUi()
        model.publish(1, [WordMark('a', 0, 1, 'unbekannt'),
                          WordMark('b', 2, 3, 'rechtschreibung', 'B')])
        self.assertEqual([w.text for w in model.snapshot()[2]], ['a'])

    def test_focus_expiry_disable_and_invalidation_hide(self):
        for reason in ('focus', 'expiry', 'disable', 'invalidate'):
            model = UncertaintyUi()
            window = Mock()
            layer = UnderlineLayer(model, lambda: True, lambda: 1, lambda: window)
            with patch('mora.ui.uncertainty_ui.time.monotonic', return_value=10):
                model.publish(1, [WordMark('Test', 0, 4, 'selten', rectangles=((10, 20, 40, 16),))])
                layer.tick()
                window._paint.assert_called_once_with(('underline', 10, 37, 38, None), 1.0)
                if reason == 'focus':
                    layer.foreground = lambda: 2
                elif reason == 'disable':
                    layer.enabled = lambda: False
                elif reason == 'invalidate':
                    model.invalidate()
            with patch('mora.ui.uncertainty_ui.time.monotonic', return_value=11 if reason == 'expiry' else 10):
                layer.tick()
            window.hide.assert_called_once()

    def test_missing_adapter_does_not_claim_saved(self):
        with self.assertRaises(RuntimeError):
            UncertaintyUi().request('add', 'Test')

    def test_next_word_uses_an_inline_mark_at_bubble_height(self):
        for dark in (True, False):
            normal, offset = render_bubble('Tag', 0, 16, dark)
            next_word, next_offset = render_bubble('Tag', 0, 16, dark, next_word=True)
            self.assertEqual(next_word.height, normal.height)
            self.assertGreater(next_word.width, normal.width)
            self.assertGreater(next_offset, offset)
            self.assertEqual(next_word.mode, 'RGBA')

    def test_bubble_geometry_is_reused_while_fading(self):
        from mora.ui.overlay import _render_bubble_base
        _render_bubble_base.cache_clear()
        render_bubble('wiederverwendet', 6, 16, True, fade=1.0)
        before = _render_bubble_base.cache_info()
        render_bubble('wiederverwendet', 6, 16, True, fade=.6)
        after = _render_bubble_base.cache_info()
        self.assertEqual(after.misses, before.misses)
        self.assertEqual(after.hits, before.hits + 1)


if __name__ == '__main__':
    unittest.main()
