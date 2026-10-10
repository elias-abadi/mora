"""User-facing regressions: grammar, delayed UI, native spelling, text integrity."""
import time
import unittest
from unittest.mock import patch

from test_core import screen, engine, Screen
from mora.engine.spelling import unique_replacement, ambiguous
from mora.win.spelling_win import SpellingResult
import test_win
from test_win import key_event, special
from mora.win.llhook import VK_TAB, VK_BACK


class TestGerman(unittest.TestCase):
    def test_irregular_forms_and_ambiguous_articles(self):
        grammar = engine().decoder.grammar
        for context, good, bad in [("du ", "empfiehlst", "empfehlst"),
                                    ("er ", "lädt", "ladet"),
                                    ("du ", "misst", "messst"),
                                    ("du ", "rätst", "ratest")]:
            with self.subTest(context=context, good=good):
                self.assertIn(good, grammar.completions(context, good[:1]))
                self.assertNotIn(bad, grammar.completions(context, bad[:1]))
        self.assertLess(grammar.factor("das ", "Verbesserung"), 0.01)
        self.assertLess(grammar.factor("eine ", "Herausforderungen"), 0.01)
        for context in ("diese ", "keine ", "meine ", "dieser "):
            self.assertEqual(grammar.agreement(context, "Verbesserungen"), 1.0)
        self.assertEqual(grammar.agreement("ein ", "Sprung"), 1.0)
        self.assertEqual(grammar.agreement("eine ", "Reise"), 1.0)

    def test_reviewed_vocabulary_is_loaded(self):
        lex = engine().lexicon
        for word in ("Wortschatzerweiterung", "Eingabeverzögerungen",
                     "Benachrichtigungseinstellungen", "Rücksendeetiketten"):
            self.assertTrue(lex.is_known(word), word)

    def test_exact_verb_prefix_does_not_offer_wrong_person(self):
        # Check grammatical person rather than which verb the user intends. A fixed whitelist
        # would need updates whenever another correctly conjugated verb wins.
        grammar = engine().decoder.grammar
        for text in ("du empf", "du mis", "du rät"):
            suggestion = screen(text).suggestion
            if suggestion is None:
                continue
            entry = grammar.forms.get(suggestion.form.lower())
            self.assertIsNotNone(entry, f"{text} -> {suggestion.form}")
            self.assertIn(1, entry[0], f"{text} -> {suggestion.form}")

    def test_subject_agreement(self):
        for text, expected in [("wir mach", "machen"), ("du mach", "machst"),
                               ("er mach", "macht"), ("ich arb", "arbeite"),
                               ("du arb", "arbeitest"), ("er arb", "arbeitet"),
                               ("wir spi", "spielen"), ("du spi", "spielst")]:
            with self.subTest(text=text):
                s = screen(text)
                self.assertIsNotNone(s.suggestion)
                self.assertEqual(s.suggestion.form, expected)

    def test_coin_flip_stays_silent(self):
        self.assertIsNone(screen("die Fra").suggestion)

    def test_infinitive_and_noun_contexts(self):
        for text, expected in [("ich kann spi", "spielen"), ("wir können heute arb", "arbeiten"),
                               ("ich wollte dich fra", "fragen"), ("das spi", "Spiel"),
                               ]:
            # "die Fra" to "Frage" has p=0.31 versus Frau at 0.29; the longer context gives
            # p=0.40. Both are below offer_floor and must remain silent.
            with self.subTest(text=text):
                s = screen(text)
                self.assertIsNotNone(s.suggestion)
                self.assertEqual(s.suggestion.form, expected)

    def test_correct_verbs_and_comparisons_are_unchanged(self):
        for text in ["du kritisierst die Arbeit ", "du programmierst das Spiel ",
                     "ich wollte dich fragen ", "ich bin besser als du ",
                     "ich bin so schnell wie du ", "wir gehen während der Pause ",
                     "sie arbeitet als Lehrerin ", "wir warten bis morgen ",
                     "ich weiß es so wie du "]:
            with self.subTest(text=text):
                self.assertEqual(screen(text).text, text)

    def test_clause_commas(self):
        for original, expected in [
            ("ich weiß nicht warum er kommt ", "ich weiß nicht, warum er kommt "),
            ("wir sind gespannt wie es geht ", "wir sind gespannt, wie es geht "),
            ("ich glaube dass es funktioniert ", "ich glaube, dass es funktioniert "),
            ("ich bleibe hier weil es regnet ", "ich bleibe hier, weil es regnet "),
            ("es geht so dass wir weiterkommen ", "es geht, so dass wir weiterkommen "),
        ]:
            with self.subTest(text=original):
                self.assertEqual(screen(original).text, expected)

    def test_segmentation(self):
        for original, expected in [("testenwir das mal ", "testen wir das mal "),
                                   ("das gefä llt mir ", "das gefällt mir "),
                                   ("die Grafikkarte funktioniert ", "die Grafikkarte funktioniert ")]:
            self.assertEqual(screen(original).text, expected)

    def test_native_splits_are_real_decoder_tokens(self):
        e = engine()
        class Native:
            available = True
            def lookup(self, word):
                if word == "testenwir":
                    return SpellingResult(False, ("testen wir", "Testen wir"))
                return SpellingResult(True)
        e.spelling = Native()
        try:
            s = Screen(e).type("testenwir das mal ")
            self.assertEqual(s.text, "testen wir das mal ")
            self.assertTrue(s.text.endswith(e.text))
        finally:
            e.spelling = None

    def test_native_protects_correct_words_and_ambiguous_roots(self):
        e = engine()
        class Native:
            available = True
            def lookup(self, word):
                if word == "einbeldung":
                    return SpellingResult(False, ("Einbildung", "Einblendung"))
                return SpellingResult(True)
        e.spelling = Native()
        try:
            self.assertFalse(e._allow_edit("kritisierst", "kritisierte", 0))
            self.assertFalse(e._allow_edit("Grafikkarte", "Grafik Karte", 0))
            self.assertFalse(e._allow_edit("einbeldung", "Einbildung", 0))
        finally:
            e.spelling = None

    def test_spelling_policy(self):
        self.assertEqual(unique_replacement("nciht", SpellingResult(False, ("nicht",), "nicht")), "nicht")
        self.assertEqual(unique_replacement("testenwir", SpellingResult(False, ("testen wir", "Testen wir"))), "testen wir")
        self.assertIsNone(unique_replacement("einbeldung", SpellingResult(False, ("Einbildung", "Einblendung"))))

    def test_long_paragraph_keeps_a_bounded_shadow(self):
        text = "wir arbeiten heute an dem Projekt und " * 25
        s = screen(text)
        self.assertEqual(s.text, text)
        self.assertLess(len(s.e.text), 400)
        self.assertTrue(s.text.endswith(s.e.text))


class TestInputSafety(unittest.TestCase):
    setUp = test_win.TestProtocol.setUp
    feed = test_win.TestProtocol.feed
    def test_physical_character_precedes_suggestion_search(self):
        original = self.a.engine.suggestion_actions
        seen = []
        def search(ch):
            seen.append(self.screen.text)
            return original(ch)
        with patch.object(self.a.engine, "suggestion_actions", side_effect=search):
            self.feed("haus")
        self.assertEqual(seen, ["h", "ha", "hau", "haus"])

    def test_backlog_skips_obsolete_searches(self):
        for ch in "haus":
            self.a.on_hook_key(key_event(ch))
        with patch.object(self.a.engine, "suggestion_actions", wraps=self.a.engine.suggestion_actions) as search:
            for _ in "haus":
                self.a._run_once()
            self.assertEqual(search.call_count, 1)
        self.assertEqual(self.screen.text, "haus")

    def test_tab_typo_replaces_only_changed_tail(self):
        from mora.engine.decoder import Suggestion
        self.feed("programier")
        offer = Suggestion("programmieren", "programier", "ren", True, 1.0)
        self.a.engine.decoder.current = offer
        self.a._notify(offer)
        self.a._handle_key(special(VK_TAB))
        self.assertEqual(self.screen.text, "programmieren")
        block = self.screen.blocks[-1]
        backspaces = sum(e.ki.wVk == VK_BACK and not e.ki.dwFlags & 2 for e in block)
        self.assertEqual(backspaces, 3)

    def test_tab_completion_only_decodes_missing_characters(self):
        self.feed("wahrsch")
        dec = self.a.engine.decoder
        with patch.object(dec, "refeed", wraps=dec.refeed) as refeed:
            self.a._handle_key(special(VK_TAB))
        self.assertEqual(self.screen.text, "wahrscheinlich")
        refeed.assert_called_once_with("einlich")

    def test_verifier_reads_original_text_for_correction(self):
        self.a.verify_before = lambda expected: self.screen.text.endswith(expected)
        self.feed("das ist nciht ")
        self.assertEqual(self.screen.text, "das ist nicht ")
        self.assertEqual(self.a.aborted_edits, 0)
        self.a._handle_key(special(0x5A, ctrl=True))
        self.assertEqual(self.screen.text, "das ist nciht ")

    def test_verifier_reads_original_text_for_comma(self):
        self.a.verify_before = lambda expected: self.screen.text.endswith(expected)
        self.feed("ich glaube dass ")
        self.assertEqual(self.screen.text, "ich glaube, dass ")

    def test_symbol_invalidates_shadow(self):
        self.feed("hallo")
        with patch("mora.win.hook.translate", return_value="/"):
            self.a._handle_key(key_event("/"))
        self.assertEqual(self.a.engine.text, "")
        self.assertIsNone(self.a._visible_offer)

    def test_unpainted_suggestion_is_not_accepted(self):
        self.a.require_display_ack = True
        self.feed("wahrsch")
        self.a._handle_key(special(VK_TAB))
        self.assertEqual(self.screen.text, "wahrsch\t")

    def test_painted_suggestion_is_accepted(self):
        self.a.require_display_ack = True
        self.feed("wahrsch")
        self.a.acknowledge_display(self.a.engine.decoder.current)
        self.a._handle_key(special(VK_TAB))
        self.assertEqual(self.screen.text, "wahrscheinlich")

    def test_tab_cannot_accept_an_offer_created_after_key_arrival(self):
        self.a.require_display_ack = True
        self.feed("wahrsch")
        tab = special(VK_TAB)
        self.a.on_hook_key(tab)
        self.a.acknowledge_display(self.a.engine.decoder.current)
        self.a._run_once()
        self.assertEqual(self.screen.text, "wahrsch\t")

    def test_typing_invalidates_even_a_queued_paint(self):
        self.a.require_display_ack = True
        self.feed("wahrsch")
        old = self.a.engine.decoder.current
        self.a.acknowledge_display(old)
        self.a.on_hook_key(key_event("e"))
        self.assertFalse(self.a.can_present(old))
        self.a.on_hook_key(special(VK_TAB))
        self.a._run_once()
        self.a._run_once()
        self.assertEqual(self.screen.text, "wahrsche\t")

    def test_shift_tab_is_navigation(self):
        self.feed("wahrsch")
        ev = special(VK_TAB)
        ev.shift = True
        self.a._handle_key(ev)
        self.assertEqual(self.screen.text, "wahrsch\t")

    def test_programmatic_focus_change_cannot_accept_old_offer(self):
        with patch("mora.win.hook.foreground_target", return_value=11):
            self.feed("wahrsch")
            self.assertIsNotNone(self.a._visible_offer)
        with patch("mora.win.hook.foreground_target", return_value=22):
            self.a._handle_key(special(VK_TAB))
        self.assertEqual(self.screen.text, "wahrsch\t")

    def test_focus_change_after_tab_arrival_cannot_edit_new_window(self):
        with patch("mora.win.hook.foreground_target", return_value=11):
            self.feed("wahrsch")
            self.a.on_hook_key(special(VK_TAB))
        with patch("mora.win.hook.foreground_target", return_value=22):
            self.a._run_once()
        self.assertEqual(self.screen.text, "wahrsch\t")

    def test_denied_edit_leaves_no_ghost_offer_or_changed_shadow(self):
        self.a.verify_before = lambda expected: False
        self.feed("nciht ")
        self.assertEqual(self.screen.text, "nciht ")
        self.assertEqual(self.a.engine.text, "")
        self.assertIsNone(self.a._visible_offer)


class TestBudgets(unittest.TestCase):
    def test_hung_text_provider_does_not_block_typing(self):
        from mora.win.context_worker import ContextWorker
        class Slow:
            def get_context(self, **kwargs):
                time.sleep(0.25)
        w = ContextWorker(Slow, budget=0.005)
        start = time.perf_counter()
        self.assertIsNone(w.get_context())
        self.assertLess(time.perf_counter() - start, 0.05)


if __name__ == "__main__":
    unittest.main(verbosity=2)
