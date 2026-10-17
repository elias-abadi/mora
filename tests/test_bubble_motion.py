"""The suggestion card stays calm while typing fast: it fades in only after a pause,
disappears at once, and a Tab gives one short dip."""
import time

from mora.ui import overlay


class _Card(overlay.GhostOverlay):
    def __init__(self):
        super().__init__()
        self.frames = []

    def _paint(self, args, fade):       # no window: record what would be drawn
        self._visible = True
        self.frames.append((round(fade, 2), self._dy))


def _run(card, ms):
    end = time.perf_counter() + ms / 1000
    while time.perf_counter() < end:
        card.tick()
        time.sleep(0.005)


def test_after_a_pause_it_fades_in_then_holds_still():
    c = _Card()
    c.show_bubble("hello", 2, 100, 100, 20, True)
    assert c.frames[0] == (0.0, 0)
    _run(c, overlay.BUBBLE_IN_MS + 30)
    assert c.frames[-1] == (1.0, 0)
    n = len(c.frames)
    c.show_bubble("hello", 2, 100, 100, 20, True)       # same card: no redraw
    _run(c, 30)
    assert len(c.frames) == n


def test_while_typing_fast_it_appears_at_once():
    c = _Card()
    c.show_bubble("hello", 2, 100, 100, 20, True)
    _run(c, overlay.BUBBLE_IN_MS + 30)
    c.hide()
    assert not c._visible                               # hides at once
    c.show_bubble("help", 2, 100, 100, 20, True)
    assert c.frames[-1] == (1.0, 0) and c._motion is None


def test_accept_dips_once_and_a_new_card_cuts_it_short():
    c = _Card()
    c.show_bubble("hello", 2, 100, 100, 20, True)
    _run(c, overlay.BUBBLE_IN_MS + 30)
    c.accept()
    c.hide()                    # the presenter hides right after: the dip continues
    assert c._visible
    _run(c, overlay.ACCEPT_MS + 30)
    assert not c._visible
    c.show_bubble("there", 0, 100, 100, 20, True, True)
    assert c.frames[-1] == (1.0, 0)                     # right after Tab: no fade
    c.accept()
    c.show_bubble("world", 0, 100, 100, 20, True, True)
    assert c._motion is None and c.frames[-1] == (1.0, 0)
