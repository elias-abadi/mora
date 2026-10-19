"""The German local model: autofill with German spelling, corrections stay with the rules."""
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


def test_no_model_corrections_in_german():
    eng = _engine({"termin": 0.7})
    Screen(eng).type("Wir haben morgen einen Termni ")
    assert eng.ai.jobs == []


def test_the_ending_comes_from_the_context():
    sc = Scorer(lex_de(), [(" mach", math.log(0.5)), (" das", math.log(0.2))])
    plain = sc.logp("mache"), sc.logp("machen")
    assert plain[1] > plain[0]                      # the lexicon alone prefers "machen"
    sc.sub["mach"] = {"e": math.log(0.7), "en": math.log(0.1)}
    assert sc.logp("mache") > sc.logp("machen")     # after "ich" the model says "mache"
