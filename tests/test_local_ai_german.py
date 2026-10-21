"""The German local model: autofill with German spelling, word corrections from the model."""
from __future__ import annotations

import math

from mora.ai.scorer import Lex, Scorer
from mora.engine.core import DEFAULTS, Engine
from tests.test_local_ai import BASE_DIR, Screen

_LEX = None


def lex_de() -> Lex:
    global _LEX
    if _LEX is None:
        _LEX = Lex(BASE_DIR / "dict_de.tsv", top=30000)
    return _LEX


class FakeDE:
    lang = "de"

    def __init__(self, words):
        self.ready = True
        self.jobs = []
        self.lex = lex_de()
        self.dist = [(" " + w, math.log(p)) for w, p in words.items()]

    def scorer(self, ctx):
        return Scorer(self.lex, self.dist)

    def request_dist(self, ctx):
        pass

    def request_correct(self, job):
        self.jobs.append(job)


def _engine(words):
    values = dict(DEFAULTS, language="de", tab_space=True)
    eng = Engine(BASE_DIR, language="de", get_setting=values.get, load_personal=False)
    eng.ai = FakeDE(words)
    eng.reset(start_certain=True, clean_start=True)
    return eng


def test_umlauts_and_nouns_keep_their_spelling():
    lx = lex_de()
    assert lx.known("schön") and lx.case["termin"] == "Termin"


def test_next_word_card_is_a_capitalised_noun():
    eng = _engine({"termin": 0.7, "tag": 0.1})
    Screen(eng).type("Wir haben morgen einen ")
    assert eng.decoder.current is not None and eng.decoder.current.form == "Termin"


def test_typed_lowercase_noun_is_completed_capitalised():
    eng = _engine({"termin": 0.7, "tag": 0.1})
    Screen(eng).type("Wir haben morgen einen ter")
    sug = eng.decoder.current
    assert sug is not None and sug.form == "Termin"


def test_model_corrections_in_german_see_nouns(monkeypatch):
    # since 2026-10-21 (eval/local_ai_bench.py --lang de: 72 % fixed, 0 % broken)
    eng = _engine({"termin": 0.7})
    Screen(eng).type("Wir haben morgen einen Termni ")
    assert any(j["typed"] == "Termni" for j in eng.ai.jobs)     # a capital noun mid-sentence too


def test_first_known_word_is_not_sent_to_the_model():
    eng = _engine({"termin": 0.7})
    Screen(eng).type("Er sagte ")
    assert not any(j["typed"] == "Er" for j in eng.ai.jobs)     # "Er" -> "Der" without context


def test_no_model_corrections_in_german_when_switched_off(monkeypatch):
    monkeypatch.setattr(Engine, "AI_CORRECT_DE", False)
    eng = _engine({"termin": 0.7})
    Screen(eng).type("Wir haben morgen einen Termni ")
    assert eng.ai.jobs == []


class FakeExact(FakeDE):
    """With the exact completion (mora/ai/complete.py): answers per (ctx, typed)."""

    def __init__(self, words, completions):
        super().__init__(words)
        self.completions = completions
        self.asked = []

    def completion_near(self, ctx, typed):
        p = typed.lower()
        for n in range(len(p), 0, -1):
            if p[:n] in self.completions:
                return [(w, q) for w, q in self.completions[p[:n]] if w.startswith(p)], n == len(p)
        return None, False

    def request_complete(self, ctx, typed):
        self.asked.append(typed)


def test_exact_completion_decides_the_card():
    eng = _engine({"termin": 0.7})
    eng.ai = FakeExact({"termin": 0.7}, {"wa": [("waschmaschine", 0.8)]})
    Screen(eng).type("Ich habe vergessen, die wa")
    sug = eng.decoder.current
    assert sug is not None and sug.form == "Waschmaschine"


def test_exact_completion_pending_asks_and_uses_the_shorter_start():
    eng = _engine({"termin": 0.7})
    eng.ai = FakeExact({"termin": 0.7}, {"wa": [("waschmaschine", 0.8), ("wahl", 0.1)]})
    Screen(eng).type("Ich habe vergessen, die was")
    assert "was" in eng.ai.asked                       # computed in the background
    sug = eng.decoder.current
    assert sug is not None and sug.form == "Waschmaschine"   # from "wa", cut to "was"


def test_exact_completion_nothing_yet_keeps_a_fitting_card():
    eng = _engine({"termin": 0.7})
    eng.ai = FakeExact({"termin": 0.7}, {})
    eng.ai.completions = {"wa": [("waschmaschine", 0.8)]}
    s = Screen(eng)
    s.type("Ich habe vergessen, die wa")
    eng.ai.completions = {}                            # e.g. the cache was trimmed
    s.type("s")
    sug = eng.decoder.current
    assert sug is not None and sug.form == "Waschmaschine"


def test_exact_completion_below_bound_shows_nothing():
    eng = _engine({"termin": 0.7})
    eng.ai = FakeExact({"termin": 0.7}, {"wa": [("wahl", 0.2)]})
    Screen(eng).type("Ich habe vergessen, die wa")
    assert eng.decoder.current is None


def test_the_ending_comes_from_the_context():
    sc = Scorer(lex_de(), [(" mach", math.log(0.5)), (" das", math.log(0.2))])
    plain = sc.logp("mache"), sc.logp("machen")
    assert plain[1] > plain[0]                      # the lexicon alone prefers "machen"
    sc.sub["mach"] = {"e": math.log(0.7), "en": math.log(0.1)}
    assert sc.logp("mache") > sc.logp("machen")     # after "ich" the model says "mache"
