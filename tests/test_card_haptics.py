"""The suggestion card as a native feature: placement, exact casing, phrase and
repair display, the width glide, cheap fades, quick caret measurement."""
import queue
import threading
import time
from types import SimpleNamespace

from PIL import ImageChops

from mora.ui import overlay

AREA = (0, 0, 1920, 1040)


def test_card_sits_above_the_line_flush_with_the_word():
    img, word_x = overlay.render_card("received", 3, 14, False)
    left, top, below = overlay.place_card(500, 300, 20, img.size, word_x, AREA)
    assert not below and left + word_x == 500
    assert top + img.height <= 300 - 3          # sample_background reads at y - 3


def test_at_the_top_it_goes_below_and_never_over_the_line():
    img, word_x = overlay.render_card("received", 3, 14, False)
    left, top, below = overlay.place_card(500, 4, 20, img.size, word_x, AREA)
    assert below and top + overlay.SHADOW_PAD >= 4 + 20
    # no room below either (tiny work area): stays above rather than over the text
    left, top, below = overlay.place_card(500, 4, 20, img.size, word_x, (0, 0, 1920, 40))
    assert not below


def test_card_stays_inside_the_monitor_sideways():
    img, word_x = overlay.render_card("Überarbeitung", 2, 16, True)
    left, _, _ = overlay.place_card(1900, 300, 20, img.size, word_x, AREA)
    assert left + img.width - overlay.SHADOW_PAD <= 1920
    left, _, _ = overlay.place_card(1920 + 50, 300, 20, img.size, word_x, (1920, 0, 3840, 1040))
    assert left + overlay.SHADOW_PAD >= 1920      # second monitor: its own edges
    left, _, _ = overlay.place_card(-5, 300, 20, img.size, word_x, AREA)
    assert left + overlay.SHADOW_PAD >= 0


def test_font_scales_with_the_monitor_and_has_a_calm_ceiling():
    assert overlay.card_font_px(20) == 14
    assert overlay.card_font_px(60) == 18
    assert overlay.card_font_px(30, 1.5) == 22
    assert overlay.card_font_px(8, 2.0) == 24


def _presenter(tab_space=True):
    from mora import main
    p = main.Presenter.__new__(main.Presenter)
    p.settings = SimpleNamespace(get=lambda k: {"tab_space": tab_space}.get(k))
    return p


def test_the_card_shows_exactly_what_tab_inserts():
    p = _presenter()
    s = lambda form, typed: SimpleNamespace(form=form, typed=typed)
    assert p.card_parts(s("received", "rec")) == (3, 8, False)
    assert p.card_parts(s("Termin", "ter")) == (0, 6, False)       # the T changes: all bright
    assert p.card_parts(s("receive", "recie")) == (3, 7, True)     # a repair
    assert p.card_parts(s("forward to hearing", "for")) == (3, 18, False)  # Tab takes the phrase
    assert p.card_parts(s("help", "")) == (0, 4, False)
    assert _presenter(False).card_parts(s("forward to hearing", "for"))[1] == 18
    from mora.engine.core import Engine
    import unittest.mock
    with unittest.mock.patch.object(Engine, "TAB_WORD_BY_WORD", True):
        assert p.card_parts(s("forward to hearing", "for")) == (3, 7, False)  # word by word


def test_phrase_and_repair_render_and_keep_their_width_on_every_key():
    widths = {overlay.render_card("forward to hearing", k, 16, False, take=7)[0].size for k in range(1, 7)}
    assert len(widths) == 1
    plain, x0 = overlay.render_card("receive", 3, 16, False)
    fixed, x1 = overlay.render_card("receive", 3, 16, False, fix=True)
    # no check mark on a repair (user, 24 October): the same card
    assert (x1, fixed.size) == (x0, plain.size)


def test_alternatives_widen_the_card_quietly():
    one, _ = overlay.render_card("tomorrow", 3, 16, True)
    more, _ = overlay.render_card("tomorrow", 3, 16, True, alts=("tonight", "Tom", "x", "y"))
    assert more.width > one.width
    assert overlay._layout("tomorrow", 3, 0, False, False, ("a", "b", "c", "d"), 16).alts == ("a", "b", "c")


class _Card(overlay.GhostOverlay):
    def __init__(self):
        super().__init__()
        self.sent = []

    def _blit(self, hwnd, img, x, y, alpha=255):
        self.sent.append((img.width, x, y, int(alpha)))


def test_a_new_width_for_the_same_place_glides():
    c = _Card()
    c._hidden_at = time.perf_counter()
    c.show_bubble("received", 3, 400, 300, 20, False)
    first = c.sent[-1][0]
    c.show_bubble("receiving", 4, 400, 300, 20, False)
    assert c._glide is not None and c.sent[-1][0] == first          # starts from the old edge
    end = time.perf_counter() + (overlay.GLIDE_MS + 40) / 1000
    while time.perf_counter() < end:
        c.tick()
        time.sleep(0.005)
    assert c._glide is None and c.sent[-1][0] > first
    widths = [w for w, *_ in c.sent]
    assert widths == sorted(widths)                                 # only grows, no jump back
    c.show_bubble("world", 2, 700, 300, 20, False)                  # another word: no glide
    assert c._glide is None
    c.destroy()


def test_fades_reuse_the_picture():
    c = overlay.GhostOverlay()
    try:
        c._hidden_at = 0
        c.show_bubble("received", 3, -3000, -3000, 20, False)
        img = c._surfaces[c.hwnd][0]
        end = time.perf_counter() + (overlay.BUBBLE_IN_MS + 40) / 1000
        while time.perf_counter() < end:
            c.tick()
            time.sleep(0.005)
        assert c._surfaces[c.hwnd][0] is img and c._surfaces[c.hwnd][3] == 255
        assert c.mark_hwnd is None                                  # made on first use
    finally:
        c.hide(now=True)
        c.destroy()


def test_queue_put_wakes_the_overlay_loop():
    q = queue.Queue()
    overlay._wake_on_put(q, 0)          # thread 0: the post fails quietly
    q.put(("hide", None))
    assert q.get_nowait() == ("hide", None)
    overlay._wake_on_put(q, 0)
    assert q._mora_wakes == 0


def test_a_late_suggestion_asks_for_a_quick_measurement():
    from mora import main
    p = main.Presenter.__new__(main.Presenter)
    p._lock = threading.Lock()
    p.ui = queue.Queue()
    calls = []
    p.tracker = SimpleNamespace(request=lambda: calls.append("settle"),
                                request_quick=lambda: calls.append("quick"))
    p._typed_since, p._jumped, p._edits_to_verify = "", False, 0
    p._last_typed, p._calm_timer, p._suggestion, p._card_extra = 0.0, None, None, ""
    p._shown_form, p._stale = "", None
    p.on_worker_event("typed", "r")
    p.on_worker_event("suggest", SimpleNamespace(typed="r", form="received", replaces=False))
    assert calls == ["settle", "settle"]        # the letter is not measured yet
    p._typed_since = ""                          # the caret thread measured it
    p.on_worker_event("suggest", SimpleNamespace(typed="r", form="ready", replaces=False))
    assert calls[-1] == "quick"
