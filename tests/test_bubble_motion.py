"""The suggestion card rises in, dissolves out and settles into the text on Tab."""
import time

from mora.ui import overlay


class _Card(overlay.GhostOverlay):
    def __init__(self):
        super().__init__()
        self.frames = []

    def _paint(self, args, fade):       # no window: record what would be drawn
        self._visible = True
        self.frames.append((round(fade, 2), self._dy))

    def hide(self, now=False):
        super().hide(now)
        if now:
            self._visible = False


def _run(card, ms):
    end = time.perf_counter() + ms / 1000
    while time.perf_counter() < end:
        card.tick()
        time.sleep(0.005)


def test_rises_in_then_holds_still():
    c = _Card()
    c.show_bubble("hello", 2, 100, 100, 20, True)
    assert c.frames[0] == (0.0, overlay.LIFT_PX)
    _run(c, overlay.BUBBLE_IN_MS + 40)
    assert c.frames[-1] == (1.0, 0)
    n = len(c.frames)
    c.show_bubble("hello", 2, 100, 100, 20, True)       # same card: no redraw
    _run(c, 30)
    assert len(c.frames) == n


def test_hide_fades_out_then_hides():
    c = _Card()
    c.show_bubble("hello", 2, 100, 100, 20, True)
    _run(c, overlay.BUBBLE_IN_MS + 20)
    c.hide()
    assert c._visible
    _run(c, overlay.BUBBLE_OUT_MS + 40)
    assert not c._visible


def test_accept_settles_down_into_text():
    c = _Card()
    c.show_bubble("hello", 2, 100, 100, 20, True)
    _run(c, overlay.BUBBLE_IN_MS + 20)
    c.accept()
    c.hide()                    # the presenter hides right after: the motion continues
    _run(c, overlay.ACCEPT_MS // 2)
    assert c._motion[0] == "accept" and c.frames[-1][1] > 0
    _run(c, overlay.ACCEPT_MS)
    assert not c._visible


def test_new_card_during_fade_out_rises_in_again():
    c = _Card()
    c.show_bubble("hello", 2, 100, 100, 20, True)
    _run(c, overlay.BUBBLE_IN_MS + 20)
    c.hide()
    c.show_bubble("help", 2, 100, 100, 20, True)
    assert c._motion[0] == "in"
