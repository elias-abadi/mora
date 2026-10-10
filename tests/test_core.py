"""Tests for the engine - they run without Windows, keyboard or windows.

    python -m pytest tests/test_core.py

They check the behaviour of the foundation (docs/ARCHITECTURE.md), not single
rules: one currency, one threshold, deferral, undo, learning, and the
invariants. The benchmark numbers are in test_typing_benchmark.py.
"""
from __future__ import annotations

import math
import sys
import tempfile
import unittest
from pathlib import Path

from mora.engine.channel import Channel, key_distance
from mora.engine.charmodel import CharModel
from mora.engine.core import DEFAULTS, Engine, Shortcuts, is_word_char
from mora.engine.decoder import Decoder, Hyp, render
from mora.engine.lexicon import Lexicon, PersonalTrie, PERSONAL_BASE
from mora.engine.lm import COMMA, LanguageModel
from mora.engine.personal import PersonalModel

ROOT = Path(__file__).resolve().parents[1]
BASE_DIR = ROOT / "mora" / "data"

_ENGINE: Engine | None = None


VALUES = dict(DEFAULTS)
VALUES["min_prefix"] = 2


def engine() -> Engine:
    """One engine for all tests (loading takes ~2 s)."""
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = Engine(BASE_DIR, get_setting=VALUES.get, load_personal=False)
    _ENGINE.reset(start_certain=False)
    _ENGINE.personal.counts.clear()
    _ENGINE.personal.total = 0.0
    _ENGINE._rejected.clear()
    # Language evidence from an earlier test ("we are winning.") would otherwise
    # lock the German rules in the next one (core._language_lock).
    _ENGINE.guess.reset()
    return _ENGINE


class Screen:
    """Screen stand-in: applies the engine's actions the way hook.py does."""

    def __init__(self, e: Engine) -> None:
        self.e = e
        self.buf: list[str] = []
        self.suggestion = None

    def _apply(self, actions) -> bool:
        edited = False
        for a in actions:
            if a[0] == "edit":
                if a[1]:
                    del self.buf[len(self.buf) - a[1]:]
                self.buf.extend(a[2])
                edited = True
            elif a[0] == "suggest":
                self.suggestion = a[1]
        return edited

    def type(self, text: str) -> "Screen":
        for ch in text:
            self._apply(self.e.key(ch))
            self.buf.append(ch)
            assert "".join(self.buf).endswith(self.e.text), (self.text, self.e.text)
        return self

    def backspace(self) -> "Screen":
        if not self._apply(self.e.backspace()) and self.buf:
            self.buf.pop()
        return self

    def undo(self) -> "Screen":
        """Ctrl+Z: undoes the edit or belongs to the application."""
        self._apply(self.e.undo())
        return self

    def tab(self) -> "Screen":
        self._apply(self.e.accept())
        return self

    @property
    def text(self) -> str:
        return "".join(self.buf)


def screen(text: str = "", certain: bool = False) -> Screen:
    e = engine()
    e.reset(start_certain=certain)
    return Screen(e).type(text)


# ---------------------------------------------------------------------------

class TestOfferSetting(unittest.TestCase):
    """The display threshold is a preference, not a heuristic."""

    def test_offers_setting_reaches_the_decoder(self):
        values = dict(DEFAULTS)
        values["offers"] = 0.3
        eng = Engine(BASE_DIR, get_setting=values.get, load_personal=False)
        self.assertAlmostEqual(eng.decoder.show_cost, 0.3)
        values["offers"] = 0.8
        eng.refresh_settings()
        self.assertAlmostEqual(eng.decoder.show_cost, 0.8)

    def test_offers_setting_is_bounded(self):
        """Nonsense falls back to the measured value, not to a number.

        The fallback in `_show_cost` and the measured default in `core.DEFAULTS` must
        be the same number; otherwise the fallback wins - also in `settings.py`,
        where `offers` once was a user setting and never let 0.60 through.
        """
        values = dict(DEFAULTS)
        values["offers"] = "unsinn"
        eng = Engine(BASE_DIR, get_setting=values.get, load_personal=False)
        self.assertAlmostEqual(eng.decoder.show_cost, DEFAULTS["offers"])

    def test_measured_value_reaches_the_engine(self):
        """`settings.py` must not override `offers`."""
        from mora import settings as settings_
        for key in ("offers", "min_prefix", "caution"):
            self.assertNotIn(key, settings_.DEFAULTS,
                             f"{key} is a measured constant rather than a setting")
        eng = Engine(BASE_DIR, get_setting=lambda k: None, load_personal=False)
        self.assertAlmostEqual(eng.decoder.show_cost, DEFAULTS["offers"])


class TestWordChar(unittest.TestCase):
    def test_letters_including_umlauts(self):
        for ch in "aZäöüß":
            self.assertTrue(is_word_char(ch), ch)

    def test_non_letters(self):
        for ch in "1 _-.,\t":
            self.assertFalse(is_word_char(ch), repr(ch))


class TestLexicon(unittest.TestCase):
    def test_trie_and_prefix_mass(self):
        lex = engine().lexicon
        node = lex.lookup("versteh")
        self.assertGreater(node, 0)
        best = lex.node_best(node)
        self.assertEqual(best[0][1], "verstehe")
        # prefix mass is a probability and falls with the prefix
        self.assertLess(lex.prefix_lp(lex.lookup("verst")), lex.prefix_lp(lex.lookup("ver")))
        self.assertLessEqual(lex.prefix_lp(0), 0.0)

    def test_both_spellings_are_kept(self):
        forms = dict(engine().lexicon.forms_of("dank"))
        self.assertIn("Dank", forms)
        self.assertIn("dank", forms)

    def test_minority_spelling_exists_with_small_share(self):
        # The word list has "Fragen" only capitalised; the lowercase form gets a small
        # share instead of probability zero.
        forms = dict(engine().lexicon.forms_of("fragen"))
        self.assertIn("fragen", forms)
        self.assertLess(forms["fragen"], forms["Fragen"])

    def test_personal_trie(self):
        t = PersonalTrie(PERSONAL_BASE)
        t.add("Versandetikett", -8.0)
        node = t.root
        for ch in "versand":
            node = t.child(node, ch)
            self.assertGreaterEqual(node, PERSONAL_BASE)
        self.assertEqual(t.node_best(node)[0][1], "Versandetikett")
        t.remove("Versandetikett")
        self.assertEqual(t.node_best(t.root), [])


class TestChannel(unittest.TestCase):
    def test_all_costs_are_log_probabilities(self):
        ch = Channel()
        for v in (ch.log_match, ch.log_del, ch.log_transp, ch.log_space_omit, ch.log_comma_omit,
                  ch.log_sub("a", "s"), ch.log_ins("s", "a", "")):
            self.assertLessEqual(v, 0.0)

    def test_neighbour_substitution_is_cheaper_than_far(self):
        ch = Channel()
        self.assertGreater(ch.log_sub("a", "s"), ch.log_sub("a", "p"))
        self.assertLess(key_distance("a", "s"), key_distance("a", "p"))

    def test_learns_from_backspace_pairs(self):
        ch = Channel()
        before = ch.rate("transp")
        for _ in range(20):
            ch.learn_pair("nciht", "nicht")
        self.assertGreater(ch.rate("transp"), before)

    def test_case_only_pairs_count_as_shift_events(self):
        ch = Channel()
        before = ch.rate("case_omit")
        ch.learn_pair("fehler", "Fehler")
        self.assertGreater(ch.rate("case_omit"), before)


class TestCharModel(unittest.TestCase):
    def test_wellformed_beats_garbage(self):
        cm = engine().charmodel
        self.assertGreater(cm.logp_word("dennoch"), cm.logp_word("deonnch"))
        self.assertGreater(cm.logp_word("krimihandlung"), cm.logp_word("xqzvk"))


class TestLanguageModel(unittest.TestCase):
    def test_context_changes_the_answer(self):
        lm = engine().lm
        self.assertGreater(lm.logp_next("ich", "habe"), lm.logp_next("wir", "habe"))
        self.assertGreater(lm.logp_next("vielen", "Dank"), lm.logp_next("vielen", "Das"))

    def test_subordinator_without_comma_is_unlikely(self):
        lm = engine().lm
        # "glaube dass" without a comma is practically unattested in German
        self.assertLess(lm.logp_next("glaube", "dass"), lm.logp_next(COMMA, "dass"))
        # no comma belongs after "so", "auch", "und"
        self.assertGreater(lm.logp_next("so", "dass"), lm.logp_next("glaube", "dass"))

    def test_compound_parts_are_a_distribution(self):
        lm = engine().lm
        self.assertGreater(lm.logp_part("jugend", head=False), lm.logp_part("wir", head=False))


# ---------------------------------------------------------------------------

class TestCorrection(unittest.TestCase):
    """One computation for all kinds of errors; an edit only above the threshold."""

    def test_transposition(self):
        self.assertEqual(screen("das ist nciht ").text, "das ist nicht ")

    def test_missing_letter(self):
        self.assertEqual(screen("zu behebn ").text, "zu beheben ")

    def test_two_edits_are_within_reach(self):
        self.assertEqual(screen("keiner deonnch gibt ").text, "keiner dennoch gibt ")

    def test_high_caution_still_reaches_the_right_word(self):
        # The principle: decide when the evidence is enough - not earlier. With the
        # sentence model in the lattice it is enough at the space: the corpus knows
        # "und dennoch" (139 times), the form rises from -10.39 to -6.04.
        #
        # So the rule is checked: with high caution the right word stands at the end,
        # and nothing else is touched.
        e = engine()
        VALUES["caution"] = 200.0
        e.refresh_settings()
        try:
            s = Screen(e).type("und deonnch ")
            self.assertIn(s.text, ("und deonnch ", "und dennoch "))
            s.type("gibt ")
            self.assertEqual(s.text, "und dennoch gibt ")
        finally:
            VALUES["caution"] = DEFAULTS["caution"]
            e.refresh_settings()

    def test_numbers_and_punctuation_keep_their_spacing(self):
        # No space is invented where the user typed none.
        for text in ("das kostet 12,50 Euro ", "um 8:30 Uhr ", "Version 1.2.3 ist da ",
                     "100% sicher ", "am 3. Januar 2026 "):
            self.assertEqual(screen(text).text, text, text)

    def test_ascii_transcription_of_umlauts(self):
        # "ae" for "ä" is a channel operation like a typo, not a rule.
        self.assertEqual(screen("ich habe 5 Aepfel ").text, "ich habe 5 Äpfel ")
        self.assertEqual(screen("waehrend der Woche ").text, "während der Woche ")
        self.assertEqual(screen("in Muenchen ").text, "in München ")

    def test_missing_space(self):
        self.assertEqual(screen("So testenwir das ").text, "So testen wir das ")
        self.assertEqual(screen("gibt e s ein ").text, "gibt es ein ")

    def test_comma_before_subordinate_clause(self):
        self.assertEqual(screen("ich glaube dass ").text, "ich glaube, dass ")
        self.assertEqual(screen("ich glaube nicht dass ").text, "ich glaube nicht, dass ")
        self.assertEqual(screen("ich weiß nicht ob ").text, "ich weiß nicht, ob ")

    def test_word_correction_and_comma_are_applied_together(self):
        self.assertEqual(screen("ich glaube wwwwwwweil ").text, "ich glaube, weil ")

    def test_comma_before_indirect_question(self):
        self.assertEqual(screen("kannst du sagen wann ").text, "kannst du sagen, wann ")
        self.assertEqual(screen("ich verstehe nicht warum ").text, "ich verstehe nicht, warum ")
        self.assertEqual(screen("wir sind gespannt wie ").text, "wir sind gespannt, wie ")

    def test_no_comma_inside_fixed_phrases(self):
        self.assertEqual(screen("es geht so dass ").text, "es geht, so dass ")
        self.assertEqual(screen("ich komme auch wenn ").text, "ich komme, auch wenn ")
        self.assertEqual(screen("das ist besser als ").text, "das ist besser als ")
        self.assertEqual(screen("es ist so wie ").text, "es ist so wie ")

    def test_existing_comma_is_never_duplicated(self):
        self.assertEqual(screen("ich glaube, dass ").text, "ich glaube, dass ")

    def test_typed_punctuation_is_never_removed(self):
        self.assertEqual(screen("nicht, aber ").text, "nicht, aber ")

    def test_ambiguous_word_is_left_alone(self):
        # "wier": wie, wir, wer, vier - none reaches the threshold
        self.assertEqual(screen("das wier ").text, "das wier ")

    def test_bounce_is_repaired_where_the_context_decides(self):
        # With the sentence model, key bounce is decided: after "ich denke" German only
        # allows "dass", and then the comma belongs there too.
        self.assertEqual(screen("ich denke ddaasss ").text, "ich denke, dass ")

    def test_bounce_is_left_alone_where_it_stays_ambiguous(self):
        # The restraint still applies to the class - just no longer to every single
        # case. Without decisive context the bounce stays (8 of 10 bounce cases are
        # repaired correctly, the ambiguous ones stay untouched).
        for typed in ("ddasss Haus ", "das wier "):
            with self.subTest(typed=typed):
                self.assertEqual(screen(typed).text, typed)

    def test_bounce_is_repaired_when_the_word_is_unambiguous(self):
        for typed, should in (("wir haabben es ", "wir haben es "),
                              ("er sagtte mirr ", "er sagte mir "),
                              ("vieelen Dank ", "vielen Dank ")):
            with self.subTest(typed=typed):
                self.assertEqual(screen(typed).text, should)

    def test_known_words_are_never_touched(self):
        for w in ("nicht", "Arbeit", "Baum", "arbeiten", "Sinfonie", "krumm", "separat"):
            self.assertEqual(screen(f"und {w} ").text, f"und {w} ", w)

    def test_unknown_compounds_and_inflections_survive(self):
        for w in ("Krimihandlung", "Seniorentreff", "Sinfonien", "Hotelzimmern", "Sportjugend"):
            self.assertEqual(screen(f"die {w} ").text, f"die {w} ", w)

    def test_new_compounds_are_never_split(self):
        # The most frequent real damage in everyday use: a newly formed word becomes
        # two words. German forms new compounds all the time.
        for w in ("Grafikkarte", "Bildschirmrand", "Tastaturbelegung", "Kaffeetasse",
                  "Einblendungsfehler", "Passwortolaf"):
            self.assertEqual(screen(f"die {w} ist ").text, f"die {w} ist ", w)

    def test_names_and_brands_are_left_alone(self):
        for w in ("iPhone", "GmbH", "Bockenheim"):
            self.assertEqual(screen(f"bei {w} ").text, f"bei {w} ", w)

    def test_short_words_are_corrected_only_when_unambiguous(self):
        # No minimum length: "udn" has exactly one reading ...
        self.assertEqual(screen("ich udn du ").text, "ich und du ")
        # ... "dre" has many (der, drei, dem, den).
        self.assertEqual(screen("ich dre du ").text, "ich dre du ")

    def test_capitalisation_from_context_on_tab(self):
        s = screen("vielen da")
        self.assertEqual(s.suggestion.form, "Dank")
        s.tab()
        self.assertEqual(s.text, "vielen Dank")

    def test_lowercase_nouns_are_capitalised_after_an_article(self):
        # The previous word says whether a noun follows: after "keine" 76 % of the
        # followers are capitalised, after "der" 69 %, after "dich" 0 %. Measured from
        # the word pairs, no rule list (lm.log_case_after).
        self.assertEqual(screen("ich habe keine ahnung ").text, "ich habe keine Ahnung ")
        self.assertEqual(screen("der grafikfehler ist ").text, "der Grafikfehler ist ")
        self.assertEqual(screen("das leerzeichen fehlt ").text, "das Leerzeichen fehlt ")

    def test_verbs_stay_lowercase_after_pronouns(self):
        # The same computation protects the other direction: no noun follows "dich" or
        # "sehr", so the verb stays lowercase.
        for text in ("ich wollte dich fragen ", "das ist sehr gut ",
                     "wir muessen viel arbeiten ", "du sollst gerne kommen "):
            self.assertEqual(screen(text).text, text.replace("muessen", "müssen"), text)

    def test_compound_case_comes_from_the_last_part(self):
        # "leer" + "Zeichen" is a noun, "zusammen" + "gefügt" is not.
        self.assertEqual(screen("wir haben es zusammengefügt ").text,
                         "wir haben es zusammengefügt ")
        self.assertEqual(screen("das ist hausgemacht ").text, "das ist hausgemacht ")

    def test_uncertain_sentence_start_keeps_the_users_case(self):
        self.assertEqual(screen("so ist es ").text, "so ist es ")
        self.assertEqual(screen("So ist es ").text, "So ist es ")

    def test_certain_sentence_start_is_capitalised(self):
        self.assertEqual(screen("so ist es ", certain=True).text, "So ist es ")

    def test_after_an_unclean_start_the_first_word_is_never_touched(self):
        # Click or focus change without oracle: the caret may stand inside a word -
        # the first word is untouchable, the second is not.
        e = engine()
        e.reset(start_certain=False, clean_start=False)
        s = Screen(e).type("nciht nciht ")
        self.assertEqual(s.text, "nciht nicht ")


class TestShortcuts(unittest.TestCase):
    def test_user_shortcut_expands(self):
        e = engine()
        e.shortcuts = Shortcuts(mapping={"bvzw": "bzw."})
        try:
            self.assertEqual(Screen(e).type("das bvzw ").text, "das bzw. ")
        finally:
            e.shortcuts = Shortcuts(BASE_DIR / "autocorrect.txt", language="de")

    def test_language_sections_do_not_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.txt"
            path.write_text("[de]\nnciht=nicht\n[en]\nteh=the\n", encoding="utf-8")
            de = Shortcuts(path=path, language="de")
            en = Shortcuts(path=path, language="en")
            self.assertEqual(de.expand("nciht"), "nicht")
            self.assertIsNone(de.expand("teh"))
            self.assertEqual(en.expand("teh"), "the")


class TestUndo(unittest.TestCase):
    def test_undo_right_after_an_edit_restores_the_typed_text(self):
        s = screen("das ist nciht ")
        self.assertEqual(s.text, "das ist nicht ")
        s.undo()
        self.assertEqual(s.text, "das ist nciht ")

    def test_undo_is_evidence_for_the_personal_model(self):
        s = screen("das ist nciht ")
        s.undo()
        self.assertGreater(s.e.personal.counts.get("nciht", 0.0), 0.5)

    def test_after_undo_the_word_is_not_corrected_again(self):
        s = screen("das ist nciht ")
        s.undo()
        s.type("gut ")
        self.assertEqual(s.text, "das ist nciht gut ")

    def test_undo_without_a_fresh_edit_does_nothing(self):
        s = screen("das ist nciht g")
        self.assertEqual(s.e.undo(), [])
        self.assertEqual(s.text, "das ist nicht g")

    def test_ordinary_backspace_deletes_one_character(self):
        s = screen("wort")
        s.backspace()
        self.assertEqual(s.text, "wor")
        self.assertEqual(s.e.text, "wor")


class TestBackspaceAfterEdit(unittest.TestCase):
    """Backspace right after a correction must not undo it when only a space was
    meant to go.
    """

    def test_backspace_after_an_edit_only_deletes_the_space(self):
        s = screen("das ist nciht ")
        self.assertEqual(s.text, "das ist nicht ")
        s.backspace()
        self.assertEqual(s.text, "das ist nicht")
        self.assertEqual(s.e.text, "das ist nicht")

    def test_space_then_comma_keeps_the_correction(self):
        s = screen("das ist nciht ")
        s.backspace().type(", oder")
        self.assertEqual(s.text, "das ist nicht, oder")

    def test_deleting_the_correction_and_retyping_is_respected(self):
        s = screen("das ist nciht ")
        for _ in range(len("nicht ")):
            s.backspace()
        self.assertEqual(s.text, "das ist ")
        s.type("nciht gut ")
        self.assertEqual(s.text, "das ist nciht gut ")

    def test_lowercase_abbreviation_keeps_its_case(self):
        'Regression from 23 September 2026: "mind." was incorrectly changed to "Mind.".'
        for sentence in ("wir brauchen mind. drei Tests ", "das kostet ca. zehn Euro "):
            with self.subTest(sentence=sentence):
                self.assertEqual(screen(sentence).text, sentence)

    def test_old_behaviour_stays_available(self):
        VALUES["backspace_undo"] = True
        try:
            s = screen("das ist nciht ")
            s.backspace()
            self.assertEqual(s.text, "das ist nciht ")
        finally:
            VALUES["backspace_undo"] = False


class TestSuggestions(unittest.TestCase):
    def test_context_decides_the_completion(self):
        self.assertEqual(screen("ich ha").suggestion.form, "habe")
        self.assertEqual(screen("wir ha").suggestion.form, "haben")

    def test_completion_fixes_the_spelling_on_tab(self):
        s = screen("vielen da")
        self.assertEqual(s.suggestion.form, "Dank")
        self.assertTrue(s.suggestion.replaces)
        s.tab()
        self.assertEqual(s.text, "vielen Dank")

    def test_completion_of_a_misspelled_prefix(self):
        s = screen("vileich")
        self.assertIsNotNone(s.suggestion)
        self.assertEqual(s.suggestion.form, "vielleicht")

    def test_common_word_is_not_extended(self):
        self.assertIsNone(screen("der").suggestion)

    def test_typed_space_is_never_hidden_by_a_compound_suggestion(self):
        # Compound hypotheses may help autocorrection, but must not merge two
        # deliberately separated words in the suggestion card (e.g. "morgen z" ->
        # "Morgenzum").
        for text in ("bis morgen z", "wir haben s", "das Treffen w"):
            sug = screen(text).suggestion
            if sug is not None:
                self.assertNotIn(" ", sug.typed, (text, sug.form, sug.typed))

    def test_suggestion_survives_until_the_word_is_finished(self):
        # Below the minimum confidence (core.DEFAULTS "offer_floor") the bubble stays
        # silent for "erfo" (Erfolg p=0.25) and "erfolg" (erfolgreich p=0.16) - instead
        # of jumping from Erfolg to erfolgreich. It appears at "erfolgr" and then stays.
        s = screen("erfolgr")
        form = s.suggestion.form if s.suggestion else None
        self.assertIsNotNone(form)
        for ch in form[7:-1]:
            s.type(ch)
            self.assertIsNotNone(s.suggestion, f"Suggestion disappeared at {s.text!r}")
            self.assertEqual(s.suggestion.form, form)

    def test_floor_keeps_long_guesses_silent(self):
        for text in ("erfo", "erfolg"):
            self.assertIsNone(screen(text).suggestion, text)

    def test_next_word_stays_silent_without_adjacency_data(self):
        # The Leipzig co-occurrences say which words belong together, not which one
        # follows immediately. 33 % hits - so show nothing until real adjacency counts
        # exist.
        e = engine()
        self.assertEqual(e.lm.bigram_kind, "cooccurrence")
        for text in ("wir gehen auf ", "das ist "):
            e.reset(start_certain=False)
            self.assertIsNone(Screen(e).type(text).suggestion, text)

    def test_next_word_works_once_the_data_allows_it(self):
        e = engine()
        e.lm.bigram_kind = "adjacency"
        try:
            e.reset(start_certain=False)
            s = Screen(e).type("stellen wir zur ")
            self.assertIsNotNone(s.suggestion)
            self.assertEqual(s.suggestion.form, "Verfügung")
            self.assertEqual(s.suggestion.typed, "")
            s.tab()
            self.assertEqual(s.text, "stellen wir zur Verfügung")
        finally:
            e.lm.bigram_kind = "cooccurrence"

    def test_tab_learns_the_word(self):
        s = screen("ich ha")
        s.tab()
        self.assertGreaterEqual(s.e.personal.counts.get("habe", 0.0), 1.0)


class TestLearning(unittest.TestCase):
    def test_typos_are_not_learned_as_words(self):
        s = screen("")
        for _ in range(5):
            s.e.reset(False)
            s = Screen(s.e).type("das ist nciht gut und schoen ")
        # "nicht" was corrected; "nciht" gets almost nothing
        self.assertLess(s.e.personal.counts.get("nciht", 0.0), 0.5)

    def test_new_words_are_learned_and_completed(self):
        s = screen("")
        for _ in range(3):
            s.e.reset(False)
            s = Screen(s.e).type("das Versandetikett kommt morgen und dann ")
        self.assertGreaterEqual(s.e.personal.counts.get("Versandetikett", 0.0), 1.5)
        s.e.reset(False)
        s = Screen(s.e).type("das Versandet")
        self.assertIsNotNone(s.suggestion)
        self.assertEqual(s.suggestion.form, "Versandetikett")

    def test_personal_model_saves_only_counters(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = PersonalModel(engine().lexicon, Path(tmp) / "p.json")
            p.observe("Haus", 1.0)
            p.record_undo("nciht", "nicht")
            p.save()
            text = (Path(tmp) / "p.json").read_text(encoding="utf-8")
            self.assertIn('"Haus"', text)
            self.assertNotIn("Haus nicht", text)


class TestInvariants(unittest.TestCase):
    def test_shadow_text_equals_screen(self):
        s = screen("So testenwir das ganze mal, wieso wurde das ganze jetzt zusammen gefügt weiß "
                   "wirklich keiner deonnch gibt es eingei Fehler die es zu behebn gibt, alleine ")
        self.assertTrue(s.text.endswith(s.e.text))

    def test_threshold_is_a_cost_ratio(self):
        values = dict(DEFAULTS)
        values["caution"] = 50.0
        e = Engine.__new__(Engine)   # only check the formula
        e._get = values.get
        self.assertAlmostEqual(Engine._theta(e), 50.0 / 51.0)

    def test_render_capitalises_only_certain_sentence_starts(self):
        root = Hyp(None, None, 0, 0, 0.0, False)
        w = Hyp(root, "so", 0, 2, 0.0, True, typed_upper=False)
        self.assertEqual(render([w], True), "So")
        self.assertEqual(render([w], False), "so")

    def test_latency_budget(self):
        import time
        s = screen("")
        text = "Die Kinder spielen im Garten, während wir das Essen vorbereiten und dann "
        t0 = time.perf_counter()
        s.type(text)
        per_key = (time.perf_counter() - t0) / len(text) * 1000
        self.assertLess(per_key, 8.0, f"{per_key:.2f} ms je Taste")


if __name__ == "__main__":
    run = unittest.main(verbosity=2, exit=False)
    sys.exit(0 if run.result.wasSuccessful() else 1)
