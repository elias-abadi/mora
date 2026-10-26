"""The user's own recurring phrases (mora/engine/phrase_memory.py), learned only
with consent: what is kept, how it is predicted, and that it can be deleted."""
from __future__ import annotations

import math

from mora.engine.core import DEFAULTS, Engine
from mora.engine.phrase_memory import PhraseMemory
from tests.test_local_ai import BASE_DIR, FakeAI, Screen


def _twice(m):
    for _ in range(2):
        m.learn("Let me know if that works for you.")
        m.learn("Best regards, Lena", continues=True)


def test_seen_once_is_only_a_hash():
    m = PhraseMemory()
    m.learn("Let me know if that works for you.")
    assert m.next == {} and m.phrases() == []
    assert all("know" not in h for h in m.seen)          # keyed hashes, no text


def test_a_phrase_written_twice_is_predicted():
    m = PhraseMemory()
    _twice(m)
    tok, p, n, k = m.predict("Sure. Let me know if")
    assert tok == "that" and p >= 0.5 and k >= 2
    assert m.predict("Fine, works for you.")[0] == "Best"   # the sign-off after the closing line
    assert m.continuation("Thanks.", "Best") == " regards, Lena"


def test_numbers_and_links_never_become_part_of_a_phrase():
    m = PhraseMemory()
    for _ in range(3):
        m.learn("call me at 0151 2345 today")
        m.learn("see https://example.com now")
    assert not any("0151" in p or "example" in p for p, _ in m.phrases())


def test_a_single_common_word_is_no_habit():
    m = PhraseMemory()
    for _ in range(2):
        m.learn("the cat sat")
    assert m.predict("I saw the") is None                  # one word of context, seen twice


def test_shown_merged_and_deletable():
    m = PhraseMemory()
    _twice(m)
    assert m.phrases() == [("let me know if that works for you. Best regards, Lena", 2)]
    m.forget("let me know if that works for you. Best regards, Lena")
    assert m.phrases() == [] and m.predict("Let me know if") is None
    _twice(m)
    m.clear()
    assert m.phrases() == [] and m.seen == {}


def test_saved_encrypted_and_loaded(tmp_path):
    path = tmp_path / "phrases.bin"
    m = PhraseMemory(path)
    _twice(m)
    m.save()
    assert b"regards" not in path.read_bytes()              # DPAPI, not plain JSON
    assert PhraseMemory(path).predict("Ok, works for you.")[0] == "Best"


def _engine(learn):
    values = dict(DEFAULTS, language="en", tab_space=True, learn_phrases=learn)
    eng = Engine(BASE_DIR, language="en", get_setting=values.get, load_personal=False)
    ai = FakeAI({"the": 0.3, "a": 0.2})
    ai.phrases = PhraseMemory()
    eng.ai = ai
    return eng, ai


def test_engine_learns_and_offers_own_phrase_only_with_consent():
    eng, ai = _engine(True)
    for _ in range(2):
        eng.reset(start_certain=True, clean_start=True)
        Screen(eng).type("Please let me know if that works for you. ")
    eng.reset(start_certain=True, clean_start=True)
    screen = Screen(eng)
    screen.type("Sure, let me know if ")
    sug = eng.decoder.current
    assert sug is not None and sug.form.startswith("that works")

    eng, ai = _engine(False)
    for _ in range(2):
        eng.reset(start_certain=True, clean_start=True)
        Screen(eng).type("Please let me know if that works for you. ")
    assert ai.phrases.seen == {}                              # nothing kept without consent


def test_a_habit_at_the_start_of_a_field():
    from mora.engine.phrase_memory import PhraseMemory, SHORT_CONTEXT_COUNT
    mem = PhraseMemory()
    for _ in range(SHORT_CONTEXT_COUNT):
        mem.learn("Liebe Grüße, Eli")
    got = mem.predict("")
    assert got is not None and got[0] == "Liebe"
    assert mem.continuation("", "Liebe").startswith(" Grüße")
