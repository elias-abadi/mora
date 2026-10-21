"""Second look at the previous word (applied in a typing pause) and the fine line
under a corrected word (decided 2026-10-19)."""
from __future__ import annotations

import queue
import threading
from types import SimpleNamespace

from mora.ai.runtime import LocalAI
from mora.engine.channel import Channel
from tests.test_local_ai import BASE_DIR, lex


def _ai():
    ai = LocalAI(BASE_DIR / "dict_en.tsv", Channel())
    ai.lex = lex()
    return ai


def _job(abs_, typed, ctx, base=0, gen=1, cookie=(5, 1)):
    return {"gen": gen, "abs": abs_, "typed": typed, "ctx": ctx, "base": base, "cookie": cookie}


def test_a_suspicious_word_gets_a_second_look_once_the_next_is_there():
    ai = _ai()
    ai._queue_look(_job(3, "ths", "Ok"), "ths")
    assert not ai._looks                                    # nothing after it yet
    ai._queue_look(_job(7, "is", "Ok ths"), "is")
    look = ai._looks[0]
    assert look["abs"] == 3 and look["text"] == "ths" and look["next"] == "is"


def test_a_plain_known_word_is_left_alone():
    ai = _ai()
    ai._queue_look(_job(3, "the", "Ok"), "the")
    ai._queue_look(_job(7, "cat", "Ok the"), "cat")
    assert not ai._looks


def test_another_window_or_a_gap_breaks_the_chain():
    ai = _ai()
    ai._queue_look(_job(3, "ths", "Ok"), "ths")
    ai._queue_look(_job(7, "is", "Ok ths", cookie=(6, 1)), "is")
    assert not ai._looks
    ai._queue_look(_job(3, "ths", "Ok"), "ths")
    ai._queue_look(_job(12, "is", "Ok ths and"), "is")     # "and" came between
    assert not ai._looks


def test_the_result_goes_the_typing_pause_path(monkeypatch):
    ai = _ai()
    out = []
    ai.on_result = out.append
    monkeypatch.setattr("mora.ai.suggest.second_look", lambda *a, **k: "this")
    ai._second_look({"gen": 1, "abs": 3, "text": "Ths", "typed": "Ths", "ctx": "Ok", "next": "is",
                     "cookie": (5, 1)})
    assert out and out[0][0] == "sentence" and out[0][2] == "This"


def _presenter(rects=None, calls=None):
    import time

    from mora import main

    p = main.Presenter.__new__(main.Presenter)
    p._lock = threading.Lock()
    p.ui = queue.Queue()
    p._mark = ("desk", " ", time.monotonic())

    def word_rects(needle, length):
        if calls is not None:
            calls.append((needle, length))
        return rects() if callable(rects) else rects

    p.tracker = SimpleNamespace(word_rects=word_rects, request=lambda: None)
    return p


def test_the_mark_sits_under_the_corrected_word():
    p = _presenter()                     # no readable text: estimated from the caret
    est = SimpleNamespace(observations=3, family="Segoe UI", font_px=20.0)
    model = SimpleNamespace(estimate=lambda: est)
    rect = SimpleNamespace(x=500, y=100, height=24)
    p._draw_mark(rect, model)
    cmd, (x, y, w, lh) = p.ui.get_nowait()
    assert cmd == "mark" and x < 500 and 20 < w < 80 and x + w < 500 and 100 < y <= 124


def test_no_font_estimate_no_mark():
    p = _presenter()
    p._draw_mark(SimpleNamespace(x=500, y=100, height=24),
                 SimpleNamespace(estimate=lambda: SimpleNamespace(observations=0)))
    assert p.ui.empty()


def test_a_measured_word_wins_over_the_estimate_and_keeps_its_line():
    # After a space at a soft wrap the caret is already on the NEXT line (x=12): the
    # estimate put the line there. The measured word stays on its own line.
    calls = []
    p = _presenter(rects=[(410, 60, 46, 0)], calls=calls)
    est = SimpleNamespace(observations=3, family="Segoe UI", font_px=20.0)
    p._draw_mark(SimpleNamespace(x=12, y=84, height=24), SimpleNamespace(estimate=lambda: est))
    cmd, (x, y, w, lh) = p.ui.get_nowait()
    assert calls == [("desk ", 4)]
    assert (cmd, x, w, lh) == ("mark", 410, 46, 24) and 60 < y <= 84


def test_a_word_not_yet_in_the_application_is_asked_again():
    p = _presenter(rects=[])
    p._draw_mark(SimpleNamespace(x=500, y=100, height=24), SimpleNamespace(estimate=lambda: None))
    assert p.ui.empty() and p._mark is not None and p._mark[0] == "desk"


def test_without_a_caret_only_a_measured_line():
    p = _presenter(rects=[(300, 40, 50, 22)])
    p._draw_mark(None, SimpleNamespace(estimate=lambda: None))
    cmd, (x, y, w, lh) = p.ui.get_nowait()
    assert (cmd, x, w, lh) == ("mark", 300, 50, 22) and 40 < y <= 62
    p = _presenter()
    p._draw_mark(None, SimpleNamespace(estimate=lambda: None))
    assert p.ui.empty()


def test_mark_image_is_a_thin_green_line():
    from mora.ui.overlay import render_mark
    img = render_mark(60, 20)
    assert img.size == (60, 2) and img.getpixel((30, 0))[1] > 150


def test_without_a_caret_the_card_sits_above_a_small_input_field():
    from mora import main
    from mora.ui.screens import Rect

    p = main.Presenter.__new__(main.Presenter)
    field = SimpleNamespace(editable=True, bounds=Rect(100, 700, 900, 740))
    p.field_tracker = SimpleNamespace(latest=lambda: field)
    place = p._field_place()
    assert place is not None and place.x == 114 and place.y == 704
    field.bounds = Rect(100, 100, 900, 900)            # a whole document: no guess
    assert p._field_place() is None
    p.field_tracker = SimpleNamespace(latest=lambda: None)
    assert p._field_place() is None


def test_one_empty_caret_measurement_does_not_move_the_card_to_the_field():
    from mora import main
    from mora.ui.screens import Rect

    p = main.Presenter.__new__(main.Presenter)
    p._lock = threading.Lock()
    p.ui = queue.Queue()
    p._typed_since, p._jumped, p._edits_to_verify, p._hwnd = "", False, 0, 7
    p._mark, p._shown_form, p._stale, p._anchor, p.shown, p.engine = None, "", None, None, 0, None
    p.settings = SimpleNamespace(get=lambda k: {"overlay": True, "overlay_style": "bubble"}.get(k))
    est = SimpleNamespace(observations=0, background_dark=False)
    model = SimpleNamespace(caret=lambda *a: None, background=lambda b: None,
                            estimate=lambda: est, forget_position=lambda: None)
    p.targets = SimpleNamespace(for_window=lambda h: model)
    p.field_tracker = SimpleNamespace(latest=lambda: SimpleNamespace(
        editable=True, bounds=Rect(100, 700, 900, 740)))
    p._suggestion = SimpleNamespace(form="desk", typed="", replaces=False)
    caret = SimpleNamespace(x=400, y=300, height=20, source="msaa")
    p.on_caret_update(SimpleNamespace(rect=caret, background=None))
    first = p.ui.get_nowait()[1][1]
    p._suggestion = SimpleNamespace(form="desks", typed="", replaces=False)
    p.on_caret_update(SimpleNamespace(rect=None, background=None))     # one empty answer
    second = p.ui.get_nowait()[1][1]
    assert first[3] == second[3] == 300                                # same line, not y=704
