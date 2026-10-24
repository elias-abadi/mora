"""The local model inside the engine and the hook, with a stand-in for the model.

The real model is measured by eval/local_ai_session.py; here a fake with a
fixed next-word distribution checks the plumbing: which job is posted at a
word end, when a late result may still be applied, that autofill reads the
distribution, and that the hook writes the correction into a real Edit control.
"""
from __future__ import annotations

import math
import unittest
from pathlib import Path
from unittest.mock import patch

from mora.ai.scorer import Lex, Scorer
from mora.engine.core import DEFAULTS, Engine

BASE_DIR = Path(__file__).resolve().parents[1] / "mora" / "data"
_LEX = None


def lex() -> Lex:
    global _LEX
    if _LEX is None:
        _LEX = Lex(BASE_DIR / "dict_en.tsv", top=20000)
    return _LEX


class FakeAI:
    """Answers every context with the same distribution; records jobs."""

    def __init__(self, words: dict[str, float]):
        self.ready = True
        self.jobs: list[dict] = []
        self.dists: list[str] = []
        self.dist = [(" " + w, math.log(p)) for w, p in words.items()]

    def scorer(self, ctx: str):
        return Scorer(lex(), self.dist)

    def request_dist(self, ctx: str) -> None:
        self.dists.append(ctx)

    def request_correct(self, job: dict) -> None:
        self.jobs.append(job)


class Screen:
    def __init__(self, eng: Engine):
        self.eng = eng
        self.buf: list[str] = []

    def apply(self, actions):
        for a in actions:
            if a[0] == "edit":
                _, back, text = a
                if back:
                    del self.buf[len(self.buf) - back:]
                self.buf.extend(text)

    def type(self, text: str):
        for ch in text:
            self.apply(self.eng.key(ch))
            self.buf.append(ch)

    @property
    def text(self) -> str:
        return "".join(self.buf)


class TestEngineWithLocalAI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        values = dict(DEFAULTS, language="en")
        cls.eng = Engine(BASE_DIR, language="en", get_setting=values.get, load_personal=False)

    def setUp(self):
        self.ai = FakeAI({"desk": 0.5, "table": 0.2, "door": 0.1})
        self.eng.ai = self.ai
        self.eng.recent.reset()
        self.eng.reset(start_certain=True, clean_start=True)
        self.screen = Screen(self.eng)

    def tearDown(self):
        self.eng.ai = None

    def test_word_end_posts_a_job_with_left_context(self):
        self.screen.type("I left it on my dsek ")
        job = self.ai.jobs[-1]
        self.assertEqual(job["typed"], "dsek")
        self.assertEqual(job["ctx"], "I left it on my")

    def test_capital_mid_sentence_never_reaches_the_model(self):
        # "Ikea" and "Aoife" are in the word list; the model turned them into idea / alice
        self.screen.type("Lars said the Ikea one ")
        typed = [j["typed"] for j in self.ai.jobs]
        self.assertNotIn("Ikea", typed)
        self.assertIn("one", typed)

    def test_late_result_is_applied_while_typing_goes_on(self):
        self.screen.type("I left it on my dsek ")
        job = self.ai.jobs[-1]
        self.screen.type("so ")
        self.screen.apply(self.eng.ai_apply(job, "desk"))
        self.assertEqual(self.screen.text, "I left it on my desk so ")
        self.assertTrue(self.screen.text.endswith(self.eng.text))

    def test_applied_while_close_to_the_word(self):
        self.screen.type("I left it on my desk ")
        job = [j for j in self.ai.jobs if j["typed"] == "desk"][-1]
        self.screen.apply(self.eng.ai_apply(job, "disk"))
        self.assertEqual(self.screen.text, "I left it on my disk ")

    def test_too_late_is_dropped_instead_of_jumping_back(self):
        # Reaching back into the line made the caret jump while typing on.
        self.screen.type("I left it on my desk ")
        job = [j for j in self.ai.jobs if j["typed"] == "desk"][-1]
        self.screen.type("so we ")
        self.assertEqual(self.eng.ai_apply(job, "disk"), [])

    def test_result_is_dropped_after_a_reset(self):
        self.screen.type("I left it on my dsek ")
        job = self.ai.jobs[-1]
        self.eng.reset(start_certain=False, clean_start=False)
        self.assertEqual(self.eng.ai_apply(job, "desk"), [])

    def test_result_is_dropped_if_the_word_changed(self):
        self.screen.type("I left it on my dsek ")
        job = dict(self.ai.jobs[-1], typed="dsk")
        self.assertEqual(self.eng.ai_apply(job, "desk"), [])

    def test_word_in_previous_sentence(self):
        self.screen.type("I left it on my dsek. ")
        job = [j for j in self.ai.jobs if j["typed"] == "dsek"][-1]
        self.screen.type("Thanks ")
        self.screen.apply(self.eng.ai_apply(job, "desk"))
        self.assertEqual(self.screen.text, "I left it on my desk. Thanks ")

    def test_contraction_rule_is_not_overruled(self):
        self.screen.type("I dont know ")
        job = [j for j in self.ai.jobs if j["typed"] == "dont"]
        if job:  # the contraction rule edited the word; the model must not turn it into "done"
            self.screen.apply(self.eng.ai_apply(job[-1], "done"))
        self.assertIn("don't", self.screen.text)

    def test_autofill_reads_the_distribution(self):
        self.screen.type("I left it on my d")
        sug = self.eng.decoder.current
        self.assertIsNotNone(sug)
        self.assertEqual(sug.form, "desk")

    def test_next_word_card_needs_confidence(self):
        self.ai.dist = [(" desk", math.log(0.45)), (" table", math.log(0.3))]
        self.screen.type("I left it on my ")
        card = self.eng.decoder.current
        self.assertFalse(card is not None and card.form == "desk")   # 0.45 < card bound 0.5
        self.ai.dist = [(" desk", math.log(0.8))]
        self.eng.reset(start_certain=True, clean_start=True)
        self.screen = Screen(self.eng)
        self.screen.type("I left it on my ")
        self.assertEqual(self.eng.decoder.current.form, "desk")

    def test_unchanged_suggestion_keeps_its_identity(self):
        # Redrawing an identical suggestion flickered and made a displayed one stale for Tab.
        self.screen.type("I left it on my d")
        first = self.eng.decoder.current
        self.eng.suggestion_actions("d")
        self.assertIs(self.eng.decoder.current, first)

    def test_no_fallback_while_the_model_decides(self):
        # Showing mora's own guess until the model answered made the text flip between two.
        class Pending(FakeAI):
            def scorer(self, ctx):
                return None
        self.eng.ai = Pending({})
        self.screen.type("I left it on my d")
        self.assertIsNone(self.eng.decoder.current)

    def test_addresses_and_acronyms_are_not_sent(self):
        self.screen.type("mail me at bob@exmaple.com or ASAP ")
        typed = [j["typed"] for j in self.ai.jobs]
        self.assertNotIn("exmaple", typed)
        self.assertNotIn("com", typed)
        self.assertNotIn("ASAP", typed)


class TestPersonalWords(unittest.TestCase):
    """The user's own words: kept, found as correction targets, completed."""

    def setUp(self):
        self.lex = Lex(BASE_DIR / "dict_en.tsv", top=20000)
        self.lex.set_own({"kubectl": 3.0, "pnpm": 3.0})
        from mora.engine.channel import Channel
        self.ch = Channel()
        self.sc = Scorer(self.lex, [(" the", math.log(0.3)), (" npm", math.log(0.01)),
                                     (" yarn", math.log(0.01))])

    def test_own_word_is_kept(self):
        self.assertEqual(self.sc.correct("kubectl", self.ch)[0], "kubectl")

    def test_typo_of_own_word_becomes_it(self):
        self.assertEqual(self.sc.correct("kubetcl", self.ch)[0], "kubectl")

    def test_own_word_completes(self):
        self.assertIn("kubectl", [w for w, _ in self.sc.complete("kub", n=3)])

    def test_engine_never_sends_an_own_word(self):
        values = dict(DEFAULTS, language="en")
        eng = Engine(BASE_DIR, language="en", get_setting=values.get, load_personal=False)
        ai = FakeAI({"desk": 0.5})
        eng.ai = ai
        eng.personal.add_word("kubctl")
        eng.reset(start_certain=True, clean_start=True)
        Screen(eng).type("Please run kubctl now ")
        self.assertNotIn("kubctl", [j["typed"] for j in ai.jobs])


class TestSelfTuningThreshold(unittest.TestCase):
    """The display bound follows how often the model's offers were right."""

    def setUp(self):
        values = dict(DEFAULTS, language="en")
        self.eng = Engine(BASE_DIR, language="en", get_setting=values.get, load_personal=False)
        for k in list(self.eng.stats):
            if k.startswith("ai_p"):
                del self.eng.stats[k]

    def test_default_without_evidence(self):
        self.assertEqual(self.eng.ai_threshold(), Engine.AI_COMPLETE_MIN)

    def test_lowers_when_low_confidence_offers_are_right(self):
        for j in range(3, 10):
            self.eng.stats[f"ai_p{j}"] = 40
            self.eng.stats[f"ai_p{j}_ok"] = 36
        self.assertEqual(self.eng.ai_threshold(), 0.3)

    def test_a_later_card_taken_does_not_make_the_first_right(self):
        # 24 October: "accepted" counted the first (wrong, p 0.3) offer as right
        # whenever a later card was taken, and the bound sank to 0.3
        self.eng._word_offer, self.eng._word_offer_ai, self.eng._word_taken = ("Italian", 1, 0.35), True, True
        self.eng._score_offer("If")
        self.assertEqual(self.eng.stats.get("ai_p3"), 1)
        self.assertEqual(self.eng.stats.get("ai_p3_ok", 0), 0)
        self.eng._word_offer, self.eng._word_offer_ai = ("files are still", 2, 0.85), True
        self.eng._score_offer("files")
        self.assertEqual(self.eng.stats.get("ai_p8_ok"), 1)

    def test_rises_when_mid_confidence_offers_miss(self):
        for j in range(3, 10):
            self.eng.stats[f"ai_p{j}"] = 40 if j >= 7 else 80
            self.eng.stats[f"ai_p{j}_ok"] = 38 if j >= 7 else 5
        self.assertEqual(self.eng.ai_threshold(), 0.7)


class TestAgreement(unittest.TestCase):
    """Another form of the same verb when the model expects it much more."""

    def setUp(self):
        from mora.engine.channel import Channel
        self.ch = Channel()
        self.lex = Lex(BASE_DIR / "dict_en.tsv", top=20000)

    def test_wrong_form_is_replaced(self):
        sc = Scorer(self.lex, [(" has", math.log(0.40)), (" have", math.log(0.01)), (" was", math.log(0.1))])
        self.assertEqual(sc.correct("have", self.ch)[0], "has")

    def test_close_call_stays(self):
        sc = Scorer(self.lex, [(" has", math.log(0.20)), (" have", math.log(0.10))])
        self.assertEqual(sc.correct("have", self.ch)[0], "have")

    def test_tense_is_never_changed(self):
        sc = Scorer(self.lex, [(" went", math.log(0.60)), (" go", math.log(0.01))])
        self.assertEqual(sc.correct("go", self.ch)[0], "go")


class TestSentenceCheck(unittest.TestCase):
    """Finished sentences: only safe repairs, applied where the sentence still stands."""

    def test_safe_edits(self):
        from mora.ai.sentence import safe_edits
        self.assertEqual(safe_edits("When you get home could you call me.",
                                    "When you get home, could you call me?"),
                         "When you get home, could you call me?")
        self.assertEqual(safe_edits("she dont know where he live.", "She doesn't know where he lives."),
                         "She doesn't know where he lives.")
        # rewording is refused, the safe part (Friday) stays; no full stop is added at the end
        self.assertEqual(safe_edits("The meeting was moved to friday", "The meeting has been postponed to Friday."),
                         "The meeting was moved to Friday")
        self.assertEqual(safe_edits("All good here.", "All good here."), "All good here.")

    def test_safe_edits_keeps_spacing(self):
        from mora.ai.sentence import safe_edits
        # a change elsewhere must not tear numbers, hyphens, slashes or apostrophes apart
        self.assertEqual(safe_edits("the car does 0.74 m/s with 14,000 kg and drag-and-drop",
                                    "The car does 0.74 m/s with 14,000 kg and drag-and-drop."),
                         "The car does 0.74 m/s with 14,000 kg and drag-and-drop")
        self.assertEqual(safe_edits("one employee's 11 years' seniority dont count",
                                    "One employee's 11 years' seniority don't count."),
                         "One employee's 11 years' seniority don't count")
        self.assertEqual(safe_edits("If you can come call me (soon).", "If you can come, call me (soon)."),
                         "If you can come, call me (soon).")
        # a made-up name is not "repaired" through its ending, a real ending is
        self.assertEqual(safe_edits("Names: Squid, Aarifjop, Xyrt.", "Names: Squid, Aarifop, Xyrt."),
                         "Names: Squid, Aarifjop, Xyrt.")
        self.assertEqual(safe_edits("she study hard.", "She studies hard."), "She studies hard.")
        # a small word may not be traded for a full stop - that splits the sentence
        self.assertEqual(safe_edits("Lisa was late is a complex sentence.", "Lisa was late. A complex sentence."),
                         "Lisa was late is a complex sentence.")
        self.assertEqual(safe_edits("I am agree with you.", "I agree with you."), "I agree with you.")
        # changing the end mark is still allowed
        self.assertEqual(safe_edits("can you call me.", "Can you call me?"), "Can you call me?")

    def test_finished_sentence_is_sent_and_applied(self):
        values = dict(DEFAULTS, language="en")
        eng = Engine(BASE_DIR, language="en", get_setting=values.get, load_personal=False)
        jobs = []

        class Ai(FakeAI):
            def request_sentence(self, job):
                jobs.append(job)
        eng.ai = Ai({"the": 0.5})
        eng.reset(start_certain=True, clean_start=True)
        scr = Screen(eng)
        scr.type("We were late because of the traffic. ")
        job = jobs[-1]
        self.assertEqual(job["text"], "We were late because of the traffic.")
        scr.type("Sorry")
        scr.apply(eng.ai_sentence_apply(job, "We were late, because of the traffic."))
        self.assertEqual(scr.text, "We were late, because of the traffic. Sorry")
        self.assertTrue(scr.text.endswith(eng.text))


class TestHookAppliesModelResult(unittest.TestCase):
    """A queued model result reaches a real Edit control."""

    def test_correction_in_real_edit_control(self):
        from tests.test_e2e import RealWin32EditWindow, key_event
        from mora.win.hook import TypingAssistant
        values = dict(DEFAULTS, language="en", enabled=True)
        eng = Engine(BASE_DIR, language="en", get_setting=values.get, load_personal=False)
        ai = FakeAI({"desk": 0.5})
        eng.ai = ai
        win = RealWin32EditWindow(visible=False)
        try:
            with patch("mora.win.hook.foreground_target", return_value=0):
                a = TypingAssistant(eng, values.get, inject=win.inject)
                for ch in "I left it on my dsek so":
                    ev = key_event(ch)
                    win._shift = ev.shift
                    a._handle_key(ev)
                    a._handle_key(key_event(ch, down=False))
                win.pump()
                job = [j for j in ai.jobs if j["typed"] == "dsek"][-1]
                a._ai_result(("correct", job, "desk", 9.0))
                win.pump()
            self.assertEqual(win.get_text(), "I left it on my desk so")
        finally:
            win.destroy()


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestOfferBucketCleanup(unittest.TestCase):
    """24 October: the offer counts of older profiles are forgotten once."""

    def test_buckets_go_once_and_the_card_stays(self):
        import json
        import tempfile
        from unittest.mock import Mock
        from mora.engine.personal import PersonalModel
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "personal_en.json"
            path.write_text(json.dumps({"stats": {"ai_p3": 60, "ai_p3_ok": 40, "w_k1": 9, "w_k1_ok": 7,
                                                  "w_p4": 3, "w_karte": 5, "w_karte_ok": 2, "keys": 100}}),
                            encoding="utf-8")
            lex = Mock()
            lex.base_forms.return_value = ()
            lex.is_known.return_value = False
            p = PersonalModel(lex, path)
            self.assertFalse([k for k in p.stats if k.startswith(("ai_p", "w_k1", "w_p"))])
            self.assertEqual((p.stats["w_karte"], p.stats["keys"]), (5, 100))
            p.stats["ai_p5"] = 4
            p.save()
            self.assertEqual(PersonalModel(lex, path).stats["ai_p5"], 4)
