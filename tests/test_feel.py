"""mora/feel.py: durations and counts of how typing feels - and nothing else."""
import json

from mora.feel import EDGES, FEEL, Feel, Histogram, describe


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t

    def ms(self, n):
        self.t += n / 1000.0


def test_histogram_quantiles_are_class_edges():
    h = Histogram()
    for ms in [1] * 90 + [30] * 9 + [5000]:
        h.add(ms)
    assert h.quantile(0.5) == 2 and h.quantile(0.99) == 35 and h.quantile(1.0) == 5000
    assert h.share_over(20) == 0.1 and h.share_over(50) == 0.01
    assert sum(h.summary()["counts"]) == 100 and len(h.summary()["counts"]) == len(EDGES) + 1


def test_key_to_application_counts_queue_wait_and_work():
    clock = Clock()
    f = Feel(clock)
    f.key(clock())
    at = clock()
    clock.ms(7)
    f.delivered(at)
    s = f.snapshot()
    assert s["keys"] == 1 and s["key_to_app_ms"]["n"] == 1 and s["key_to_app_ms"]["p50"] == 10
    f.delivered(0.0)                      # a key that never got a stamp is not counted
    assert f.snapshot()["key_to_app_ms"]["n"] == 1


def test_card_after_key_and_same_word_growing_is_one_card():
    clock = Clock()
    f = Feel(clock)
    f.key(clock())
    clock.ms(60)
    f.card(True)                          # the card answers the key after 60 ms
    f.key(clock())
    clock.ms(20)
    f.card(False)                         # same word, one more letter: not a new card
    s = f.snapshot()
    assert s["cards"] == 1 and s["cards_replaced"] == 0
    assert s["key_to_card_ms"]["n"] == 1 and s["key_to_card_ms"]["p50"] == 75


def test_replaced_flashed_and_accepted_cards():
    clock = Clock()
    f = Feel(clock)
    f.key(clock())
    f.card(True)
    clock.ms(40)
    f.card(True)                          # another word after 40 ms: the first one flashed
    clock.ms(900)
    f.card_gone(accepted=True)
    f.key(clock(), word_end=True)
    f.key(clock())
    f.card(True)
    clock.ms(500)
    f.card_gone()                         # ignored, but it stood long enough to be read
    f.card_gone()                         # hiding twice counts once
    f.key(clock(), word_end=True)
    f.key(clock(), word_end=True)         # a word without any card
    s = f.snapshot()
    assert (s["cards"], s["cards_replaced"], s["cards_flashed"], s["cards_accepted"]) == (3, 1, 1, 1)
    assert (s["words"], s["words_with_card"], s["words_with_changing_card"]) == (3, 2, 1)
    assert s["cards_per_100_words"] == 100.0 and s["card_life_ms"]["n"] == 3


def test_a_late_card_is_not_an_answer_to_the_last_key():
    clock = Clock()
    f = Feel(clock)
    f.key(clock())
    clock.ms(8000)
    f.card(True)
    assert f.snapshot()["cards"] == 1 and f.snapshot()["key_to_card_ms"]["n"] == 0


def test_snapshot_holds_numbers_only_and_reads_as_text():
    clock = Clock()
    f = Feel(clock)
    f.key(clock(), word_end=True)
    f.card(True)
    snap = f.snapshot()

    def leaves(v):
        if isinstance(v, dict):
            for x in v.values():
                yield from leaves(x)
        elif isinstance(v, list):
            for x in v:
                yield from leaves(x)
        else:
            yield v
    assert all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in leaves(snap))
    json.dumps(snap)
    assert "key -> application" in describe(snap) and describe(FEEL.snapshot())


def test_wrong_calls_never_raise():
    f = Feel()
    f.delivered("x")
    f.key(None)
    f.card_gone()
    assert f.snapshot()["cards"] == 0
