"""The card's final spelling (Engine.card_spelling): the word Tab writes is the one
the autocorrection would have left alone - from the first key on.

The full case collection with the real engine is eval/autofill_case.py."""
import math
from pathlib import Path

import pytest

from mora.ai.complete import Completer
from mora.engine.core import DEFAULTS, Engine

BASE_DIR = Path(__file__).resolve().parents[1] / "mora" / "data"


@pytest.fixture(scope="module")
def de():
    values = dict(DEFAULTS, language="de", auto_language=False)
    eng = Engine(BASE_DIR, language="de", get_setting=values.get, load_personal=False)
    eng.reset(start_certain=True)
    return eng


@pytest.fixture(scope="module")
def en():
    values = dict(DEFAULTS, language="en", auto_language=False)
    eng = Engine(BASE_DIR, language="en", get_setting=values.get, load_personal=False)
    eng.reset(start_certain=True)
    return eng


@pytest.mark.parametrize("before, typed, word, want", [
    ("", "vie", "vielen", "Vielen"),                         # certain start of the field
    ("Wie geht's? ", "hof", "hoffentlich", "Hoffentlich"),   # after a sentence end
    ("Wir können z.B. ", "mor", "Morgen", "Morgen"),         # no sentence end: the word as it came
    ("Er ist gerade beim ", "lauf", "laufen", "Laufen"),     # nominalised after an article word
    ("Wir wollen heute Abend ", "ess", "Essen", "essen"),    # the infinitive of a modal
    ("Das ", "mach", "machen", "machen"),                    # "das machen wir": not decided here
    ("Hast du schon ", "chat", "chatgpt", "ChatGPT"),        # a name
    ("Wir sehen uns am ", "mon", "montag", "Montag"),        # a weekday
    ("Ich habe ", "Ess", "essen", "Essen"),                  # the user's capital
])
def test_german_rules(de, before, typed, word, want):
    assert de.card_spelling(before, typed, word) == want


@pytest.mark.parametrize("model_case, want", [(3.0, "Essen"), (-3.0, "essen"), (0.2, "Essen"), (None, "Essen")])
def test_german_model_casing_where_grammar_is_silent(de, model_case, want):
    # "wir gehen heute essen" - grammar cannot tell; the model can, when it is clear
    assert de.card_spelling("Wir gehen heute ", "ess", "Essen", model_case) == want


@pytest.mark.parametrize("before, typed, word, want", [
    ("That was great. ", "tha", "thanks", "Thanks"),
    ("I asked ", "chat", "chatgpt", "ChatGPT"),
    ("Thank you so ", "muc", "much", "much"),
    ("Yesterday ", "", "i", "I"),
])
def test_english_rules(en, before, typed, word, want):
    assert en.card_spelling(before, typed, word) == want


def test_english_ignores_the_model_casing(en):
    assert en.card_spelling("I bought an ", "app", "apple", 5.0) == "apple"


class _ScriptedModel:
    def __init__(self, table):
        from concurrent.futures import ThreadPoolExecutor
        self.table = table
        self._pool = ThreadPoolExecutor(2)

    def _post(self, path, body):
        pieces = self.table.get(body["prompt"], [(" ", 0.0)])
        return {"completion_probabilities": [{"top_logprobs": [{"token": t, "logprob": lp} for t, lp in pieces]}]}


def test_completer_keeps_the_casing_split():
    ctx = "Wir gehen heute"
    table = {ctx: [(" essen", math.log(0.6)), (" Essen", math.log(0.2)), (" ein", math.log(0.2))],
             ctx + " essen": [(".", 0.0)], ctx + " Essen": [(".", 0.0)]}
    cased = {}
    words, _ = Completer(_ScriptedModel(table)).complete(ctx, "es", cased=cased)
    assert set(cased["essen"]) == {"essen", "Essen"}
    assert cased["essen"]["essen"] > cased["essen"]["Essen"]
    assert math.isclose(math.exp(words["essen"]), 0.8, rel_tol=1e-6)    # the sum is unchanged


def test_runtime_answers_the_casing_per_context():
    from collections import OrderedDict
    import threading
    from mora.ai.runtime import LocalAI
    ai = LocalAI.__new__(LocalAI)
    ai._cv = threading.Condition()
    ai._cases = OrderedDict()
    ai._note_cases("Wir gehen heute", {"essen": {"essen": math.log(0.6), "Essen": math.log(0.2)},
                                       "büro": {"Büro": math.log(0.5)}})
    assert math.isclose(ai.case_of("Wir gehen heute", "essen"), math.log(0.2 / 0.6))
    assert ai.case_of("Wir gehen heute", "Büro") == math.inf
    assert ai.case_of("Ich bin im", "büro") is None
