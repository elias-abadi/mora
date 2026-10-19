"""Typo-tolerant autofill (mora/ai/suggest.py): a typo in the first letters no
longer kills the card - "recie" still offers "receive", and Tab writes it right."""
from __future__ import annotations

import math

from mora.ai import suggest
from mora.ai.scorer import Scorer
from mora.engine.channel import Channel
from mora.engine.core import DEFAULTS, Engine
from tests.test_local_ai import BASE_DIR, FakeAI, Screen, lex

CH = Channel()


def _sc(words):
    return Scorer(lex(), [(" " + w, math.log(p)) for w, p in words.items()])


def test_exact_prefix_scores_best():
    assert suggest.prefix_align(CH, "receive", "rec") > suggest.prefix_align(CH, "receive", "rex")
    assert suggest.prefix_align(CH, "receive", "rec") == CH.log_match * 3


def test_a_typo_in_the_prefix_still_offers_the_word():
    sc = _sc({"receive": 0.7, "received": 0.05, "send": 0.1})
    got = suggest.offer(sc, "recie", CH, lex())
    assert got is not None and got[0] == "receive" and got[2] is True


def test_plain_completion_is_no_repair():
    sc = _sc({"receive": 0.4, "send": 0.3, "reply": 0.1})
    got = suggest.offer(sc, "rece", CH, lex())
    assert got is not None and got[0] == "receive" and got[2] is False


def test_too_few_letters_never_repair():
    sc = _sc({"receive": 0.4, "send": 0.3})
    got = suggest.offer(sc, "rx", CH, lex())
    assert got is None or got[2] is False


def test_engine_offers_and_tab_writes_the_repaired_word():
    values = dict(DEFAULTS, language="en", tab_space=True)
    eng = Engine(BASE_DIR, language="en", get_setting=values.get, load_personal=False)
    ai = FakeAI({"receive": 0.7, "received": 0.05, "send": 0.1})
    ai.channel, ai.lex = CH, lex()
    eng.ai = ai
    eng.reset(start_certain=True, clean_start=True)
    screen = Screen(eng)
    screen.type("Did you recie")
    sug = eng.decoder.current
    assert sug is not None and sug.form == "receive" and sug.replaces
    screen.apply(eng.accept())
    assert screen.text == "Did you receive "
