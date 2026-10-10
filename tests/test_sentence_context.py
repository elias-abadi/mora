"""Sentence scope, local ambiguity and generated long-distance contexts."""
import unittest
from test_core import engine


class TestSentenceContext(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.grammar = engine().decoder.grammar

    def test_generated_long_distance_modals(self):
        subjects = ("ich kann", "du musst", "wir möchten", "ihr sollt", "sie wollen")
        phrases = ("nach der Besprechung", "mit den neuen Kollegen", "trotz der langen Verzögerung",
                   "heute im Büro", "nach einer ausführlichen Prüfung", "an diesem schönen Morgen")
        count = 0
        for subject in subjects:
            for left in phrases:
                for right in phrases:
                    for repeats in (1, 3, 8):
                        before = subject + " " + (left + " ") * repeats + right + " "
                        with self.subTest(before=before):
                            self.assertEqual(self.grammar.expectation(before)[0], "infinitive")
                            self.assertGreater(self.grammar.factor(before, "arbeiten"),
                                               self.grammar.factor(before, "arbeitet"))
                        count += 1
        self.assertEqual(count, 540)

    def test_noun_slot_overrides_distant_modal(self):
        for text in ("wir möchten nach der Besprechung eine ",
                     "wir können morgen mit der neuen ", "ich will eine wichtige "):
            self.assertEqual(self.grammar.expectation(text)[0], "nominal", text)
            self.assertGreater(self.grammar.factor(text, "Fragen"), self.grammar.factor(text, "fragen"))
        self.assertLess(self.grammar.factor("die neue ", "Spiel"), 0.01)
        self.assertLess(self.grammar.factor("eine neue ", "Herausforderungen"), 0.01)

    def test_relative_clause_restores_main_modal(self):
        text = "wir möchten den Bericht, den du gestern geschrieben hast, heute "
        self.assertEqual(self.grammar.expectation(text)[0], "infinitive")

    def test_visible_long_sentence_completions(self):
        from test_core import screen
        for text, expected in [
            ("wir möchten nach der ausführlichen Besprechung mit den neuen Kollegen heute spi", "spielen"),
            ("ich glaube, dass du die neue Anwendung heute test", "testest"),
            ("wir möchten den Bericht, den du gestern geschrieben hast, heute prü", "prüfen"),
        ]:
            suggestion = screen(text).suggestion
            self.assertIsNotNone(suggestion, text)
            self.assertEqual(suggestion.form, expected)
        suggestion = screen("wir möchten nach der ausführlichen Besprechung mit den neuen Kollegen die Spi").suggestion
        if suggestion:
            self.assertNotEqual(suggestion.form, "Spiel")

    def test_subordinate_subject_spans_object(self):
        for text in ("weil du die neue Anwendung heute ", "ich glaube, dass du die neue Anwendung heute "):
            self.assertEqual(self.grammar.expectation(text), ("finite", frozenset({1})))
            self.assertGreater(self.grammar.factor(text, "testest"), self.grammar.factor(text, "testen"))

    def test_sentence_boundary_and_completed_modal(self):
        self.assertIsNone(self.grammar.expectation("wir müssen arbeiten. Die Kollegen ")[0])
        # A subject and finite verb establish the midfield.
        self.assertEqual(self.grammar.expectation("wir können heute arbeiten ")[0], "mittelfeld")

    def test_long_sentence_survives_decoder_compaction(self):
        e = engine()
        prefix = "wir möchten " + "nach der heutigen Besprechung mit den Kollegen " * 12
        for ch in prefix:
            e.key(ch, defer_suggestion=True)
        self.assertTrue(e.decoder.context_prefix)
        self.assertEqual(e.decoder.context_prefix + e.text, prefix)
        self.assertEqual(e.decoder.grammar.expectation(e.decoder.context_prefix + e.text)[0], "infinitive")
        for ch in ". ":
            e.key(ch, defer_suggestion=True)
        self.assertEqual(e.decoder.context_prefix, "")

    def test_backspace_into_read_only_context_invalidates_it(self):
        e = engine()
        e.decoder.context_prefix = "wir möchten "
        e.backspace()
        self.assertEqual(e.decoder.context_prefix, "")
        self.assertTrue(e.decoder.unsafe_first)
