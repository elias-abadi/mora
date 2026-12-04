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


def test_card_stays_standing_while_typing_through_it():
    import queue
    from types import SimpleNamespace
    from mora import main

    p = main.Presenter.__new__(main.Presenter)
    import threading
    p._lock = threading.Lock()
    p.ui = queue.Queue()
    p.tracker = SimpleNamespace(request=lambda: None)
    p._typed_since, p._jumped, p._edits_to_verify = "", False, 0
    p._last_typed, p._calm_timer = 0.0, None
    p._suggestion = SimpleNamespace(typed="he", form="hello", replaces=False)
    p._card_extra = ""
    p._shown_form = "hello"
    p.on_worker_event("typed", "l")             # two keys before the next suggestion
    p.on_worker_event("typed", "l")             # still fit "hello": no hide
    assert p.ui.empty()
    p._stale = None
    s = p._suggestion
    p.on_worker_event("typed", "x")             # "hellx" does not: stale, but no blink -
    assert p.ui.empty() and p._stale is s       # the caret update replaces or hides it
    p.on_worker_event("suggest", SimpleNamespace(typed="hellx", form="hellxyz", replaces=False))
    assert p._stale is None and p.ui.empty()    # a new suggestion is painted in place


def test_the_card_keeps_its_place_while_the_word_grows():
    from types import SimpleNamespace
    from mora import main

    p = main.Presenter.__new__(main.Presenter)
    p._anchor = None
    line = SimpleNamespace(y=200, height=20)
    assert p._anchored(line, "", 100) == 100            # card after a space: at the caret
    assert p._anchored(line, "h", 101) == 100           # estimates wobble by a pixel or two
    assert p._anchored(line, "he", 98) == 100
    assert p._anchored(line, "hel", 102) == 100
    assert p._anchored(line, "w", 160) == 160           # another word: a new place
    assert p._anchored(SimpleNamespace(y=230, height=20), "wo", 161) == 161   # another line


def test_the_card_is_as_wide_on_every_key():
    from mora.ui.overlay import render_bubble
    widths = {render_bubble("received", k, 16, True)[0].size for k in range(1, 8)}
    assert len(widths) == 1


def test_a_new_suggestion_replaces_the_card_in_place():
    import queue
    import threading
    from types import SimpleNamespace
    from mora import main

    p = main.Presenter.__new__(main.Presenter)
    p._lock = threading.Lock()
    p.ui = queue.Queue()
    p.tracker = SimpleNamespace(request=lambda: None)
    p._typed_since, p._jumped, p._edits_to_verify = "", False, 0
    p._last_typed, p._calm_timer = 0.0, None
    p._suggestion = SimpleNamespace(typed="he", form="hello", replaces=False)
    p._card_extra, p._shown_form = "", "hello"
    assert main.Presenter.HESITATE == 0             # no waiting for a pause by default
    p.on_worker_event("suggest", SimpleNamespace(typed="hel", form="help", replaces=False))
    assert p.ui.empty()                             # no hide in between: no blink, no fade
    p.on_worker_event("suggest", None)
    assert p.ui.get_nowait() == ("hide", None)


def test_a_gap_between_words_is_no_pause():
    c = _Card()
    c.show_bubble("hello", 2, 100, 100, 20, True)
    _run(c, overlay.BUBBLE_IN_MS + 30)
    c.hide()
    _run(c, 400)                                    # space + first letters of the next word
    c.show_bubble("world", 1, 100, 100, 20, True)
    assert c.frames[-1] == (1.0, 0) and c._motion is None


def _typing_presenter(form="hello", typed="he"):
    import queue
    import threading
    from types import SimpleNamespace
    from mora import main

    p = main.Presenter.__new__(main.Presenter)
    p._lock = threading.Lock()
    p.ui = queue.Queue()
    p.tracker = SimpleNamespace(request=lambda: None)
    p._typed_since, p._jumped, p._edits_to_verify = "", False, 0
    p._last_typed, p._calm_timer = 0.0, None
    p._suggestion = SimpleNamespace(typed=typed, form=form, replaces=False)
    p._card_extra, p._shown_form, p._stale = "", form, None
    p._waiting, p._hold_until = False, 0.0
    return p


def test_no_card_yet_keeps_the_card_standing():
    # 26 October: with the model on, every key first said "no card yet" and the card
    # popped up anew ~50 ms later. Now it stands until its successor replaces it.
    from types import SimpleNamespace
    p = _typing_presenter()
    old = p._suggestion
    p.on_worker_event("typed", "l")
    p.on_worker_event("wait", None)
    p.on_worker_event("suggest", None)
    assert p.ui.empty() and p._stale is old and p._suggestion is old
    p.on_worker_event("suggest", SimpleNamespace(typed="hel", form="help", replaces=False))
    assert p.ui.empty() and p._stale is None        # replaced in place, never hidden


def test_a_held_card_goes_when_its_time_is_up():
    import time
    p = _typing_presenter()
    p.on_worker_event("typed", "x")                 # no longer fits: the short hold
    assert p.ui.empty() and p._hold_until - time.monotonic() <= p.HOLD_MISS_S + 1e-6  # float rounding
    p._hold_until = time.monotonic() - 0.01         # the answer never came
    p.on_worker_event("suggest", None)              # a real "nothing": hides at once
    assert p.ui.get_nowait() == ("hide", None)


def test_the_overlay_keeps_an_outdated_card_but_tab_does_not_take_it():
    import queue
    import threading

    class _Loop(_Card):
        def tick(self):
            pass
    c = _Loop()
    current = {"ok": True}
    shown = []
    c.offer_guard = lambda s: current["ok"]
    c.keep_guard = lambda s: True
    c.on_present = shown.append
    q = queue.Queue()
    card = object()
    q.put(("offer", ("bubble", ("hello", 2, 100, 100, 20, True), card)))
    t = threading.Thread(target=c.run, args=(q, 5), daemon=True)
    t.start()
    time.sleep(0.05)
    current["ok"] = False                           # a key: the card is no longer current
    time.sleep(0.05)
    assert c._visible and shown[-1] is None         # stands, but Tab no longer takes it
    current["ok"] = True                            # the key confirmed the same card
    time.sleep(0.05)
    assert shown[-1] is card
    current["ok"] = False
    time.sleep(overlay.KEEP_MAX_S + 0.1)            # never confirmed: it goes after all
    assert not c._visible
    q.put(("quit", None))
    t.join(1)
