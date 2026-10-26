"""The local model learns the user's own words - in German too (26 October)."""
import math
from pathlib import Path

from mora.ai import runtime
from mora.ai.runtime import LocalAI, _key

DATA = Path(__file__).resolve().parents[1] / "mora" / "data"


def _ai():
    ai = LocalAI(DATA / "dict_de.tsv", None, runtime_dir=Path("."))
    ai._completions[(_key("ich will"), "ei")] = (
        {"eine": math.log(0.30), "eigentlich": math.log(0.25), "einen": math.log(0.20)},
        math.log(0.25), True)
    return ai


def test_an_own_word_climbs_above_a_word_never_used():
    ai = _ai()
    before, exact = ai.completion_near("ich will", "ei")
    assert exact and before[0][0] == "eine"
    ai.update_personal({"eigentlich": 6.0, "Ich": 20.0})
    after, _ = ai.completion_near("ich will", "ei")
    assert after[0][0] == "eigentlich"
    # bounded: at most 1 + OWN_BOOST times its own probability
    assert after[0][1] < 0.25 * (1 + runtime.OWN_BOOST) / 0.9


def test_german_engine_hands_its_words_to_the_model():
    from mora.engine.core import Engine

    class _Fake:
        words = None

        def update_personal(self, words):
            self.words = dict(words)

    eng = Engine(DATA, language="de", load_personal=False)
    eng.personal.counts["Kommasetzung"] = 3.0
    fake = _Fake()
    eng.ai_attach(fake)
    assert fake.words is not None and fake.words.get("Kommasetzung") == 3.0


def test_a_habit_after_this_context_tilts_the_ranking():
    from mora.engine.phrase_memory import PhraseMemory
    mem = PhraseMemory()
    for _ in range(2):
        mem.learn("ich will eigentlich nur testen.")
    habit = mem.candidates("ich will ")
    assert habit.get("eigentlich", 0) > 0.5
    ai = _ai()
    got, _ = ai.completion_near("ich will", "ei", habit=habit)
    assert got[0][0] == "eigentlich"
