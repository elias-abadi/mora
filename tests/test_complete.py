"""Exact completion (mora/ai/complete.py) against a scripted model."""
import math
from concurrent.futures import ThreadPoolExecutor

from mora.ai.complete import Completer, ranked

L = math.log


class FakeAI:
    """next pieces per prompt; unknown prompts end the word for sure."""

    def __init__(self, table):
        self.table = table
        self._pool = ThreadPoolExecutor(2)
        self.prompts = []

    def _post(self, path, body):
        if path == "/tokenize":         # " Werks" -> " Werk" + "s"
            c = body["content"]
            first = c[:5] if c[1:].lower().startswith("werk") else c
            return {"tokens": [{"id": 1, "piece": first}]}
        self.prompts.append(body["prompt"])
        pieces = self.table.get(body["prompt"], [(" ", 0.0)])
        return {"completion_probabilities": [{"top_logprobs": [{"token": t, "logprob": lp} for t, lp in pieces]}]}


CTX = "Das Auto muss in die"
TABLE = {
    CTX: [(" Werk", L(0.6)), (" Garage", L(0.3)), (" werk", L(0.05)), (" Stadt", L(0.05))],
    CTX + " Werk": [("statt", L(0.9)), (" ", L(0.05)), ("e", L(0.05))],
    CTX + " werk": [("statt", L(0.5)), (".", L(0.5))],
    CTX + " Werkstatt": [(",", L(0.7)), (" ", L(0.3))],
    CTX + " werkstatt": [(" ", L(1.0))],
    CTX + " Werke": [(" ", L(1.0))],
}


def test_the_model_spells_the_word_and_its_end():
    words, pruned = Completer(FakeAI(TABLE)).complete(CTX, "we")
    # " Werk" alone only ends with 0.05: the long word wins, case variants add up
    assert math.exp(words["werkstatt"]) > 0.55
    assert math.exp(words["werk"]) < 0.06
    top = ranked(words, pruned, "we")
    assert top[0][0] == "werkstatt" and top[0][1] > 0.8


def test_letters_beyond_a_token_must_match():
    words, _ = Completer(FakeAI(TABLE)).complete(CTX, "werks")
    assert set(words) == {"werkstatt"}


def test_typed_word_itself_is_mass_but_no_offer():
    words, pruned = Completer(FakeAI(TABLE)).complete(CTX, "werk")
    r = ranked(words, pruned, "werk")
    assert all(w != "werk" for w, _ in r)


def test_german_negation_survives_a_correction():
    from mora.ai.runtime import LocalAI

    class Lex:
        known = staticmethod(lambda w: w in {"einem", "keinem", "einen", "keinen"})

    ai = LocalAI.__new__(LocalAI)
    ai.lang, ai.lex = "de", Lex()
    assert ai._keep_negation("kienem", "einem") == "keinem"
    assert ai._keep_negation("einme", "einem") == "einem"
    ai.lang = "en"
    assert ai._keep_negation("kienem", "einem") == "einem"


def test_cache_reuses_model_calls():
    ai = FakeAI(TABLE)
    c = Completer(ai)
    c.complete(CTX, "w")
    n = len(ai.prompts)
    c.complete(CTX, "we")
    assert len(ai.prompts) == n
