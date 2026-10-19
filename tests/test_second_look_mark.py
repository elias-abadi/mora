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


def test_the_mark_sits_under_the_corrected_word():
    from mora import main

    p = main.Presenter.__new__(main.Presenter)
    p._lock = threading.Lock()
    p.ui = queue.Queue()
    p._mark = ("desk", " ")
    est = SimpleNamespace(observations=3, family="Segoe UI", font_px=20.0)
    model = SimpleNamespace(estimate=lambda: est)
    rect = SimpleNamespace(x=500, y=100, height=24)
    p._draw_mark(rect, model)
    cmd, (x, y, w, lh) = p.ui.get_nowait()
    assert cmd == "mark" and x < 500 and 20 < w < 80 and x + w < 500 and 100 < y <= 124


def test_no_font_estimate_no_mark():
    from mora import main

    p = main.Presenter.__new__(main.Presenter)
    p._lock = threading.Lock()
    p.ui = queue.Queue()
    p._mark = ("desk", " ")
    p._draw_mark(SimpleNamespace(x=500, y=100, height=24),
                 SimpleNamespace(estimate=lambda: SimpleNamespace(observations=0)))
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
