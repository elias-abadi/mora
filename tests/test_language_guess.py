'Language detection using language-specific evidence.'
from __future__ import annotations

import unittest

from mora.app_paths import data_dir

DATA_DIR = data_dir()
from mora.engine.language_guess import LanguageGuess, evidence


def rate(text: str, window: int = 6):
    g = LanguageGuess(window)
    g.note_text(text)
    return g.guess()


class TestEvidence(unittest.TestCase):
    def test_whole_contractions_count_like_typed_words(self):
        for contraction in ("don't", "don’t", "dont"):
            g = LanguageGuess()
            for word in ("i", contraction, "think", "that", "it"):
                g.note(word)
            self.assertEqual(g.other_language("de"), "en", contraction)
            self.assertEqual(rate(f"i {contraction} think that it"), "en")

    def test_shared_words_are_no_evidence(self):
        # These forms exist in both languages and must never count as language evidence.
        for word in ("in", "is", "an", "so", "war", "hat", "die", "man",
                     "was", "will", "kind", "bald", "fast", "gift", "hell",
                     "list", "rat", "arm", "hut", "boot", "band", "brand"):
            with self.subTest(word=word):
                self.assertIsNone(evidence(word))

    def test_unambiguous_words_are_evidence(self):
        self.assertEqual(evidence("weil"), "de")
        self.assertEqual(evidence("because"), "en")
        self.assertEqual(evidence("dass"), "de")
        self.assertEqual(evidence("they"), "en")


class TestDetection(unittest.TestCase):
    def test_german_sentences(self):
        for sentence in ("ich habe heute keine Zeit und melde mich morgen",
                     "kannst du mir bitte sagen wann der Termin ist",
                     "wir haben das Problem gelöst weil du geholfen hast"):
            with self.subTest(sentence=sentence):
                self.assertEqual(rate(sentence), "de")

    def test_english_sentences(self):
        for sentence in ("i think we can go there tomorrow if you want",
                     "please let me know what you think about the plan",
                     "he was tired so he went home and slept",
                     "i was tired so i went home",
                     "if i can help", "i dont think that it worked"):
            with self.subTest(sentence=sentence):
                self.assertEqual(rate(sentence), "en")

    def test_too_little_evidence_stays_silent(self):
        self.assertIsNone(rate("Hallo"))
        self.assertIsNone(rate("Meeting Deployment Sprint"))
        self.assertIsNone(rate("und"))

    def test_german_sentences_with_english_terms(self):
        # Technical terms are not function words and must not trigger a language switch.
        for sentence in ("das Deployment ist durchgelaufen und der Build ist grün",
                     "ich schaue mir den Pull Request an und melde mich dann",
                     "wir haben den Commit gemergt aber der Test ist rot"):
            with self.subTest(sentence=sentence):
                self.assertEqual(rate(sentence), "de")

    def test_mixed_stays_undecided(self):
        self.assertIsNone(rate("ich habe the meeting und we will"))

    def test_switch_is_reported_after_the_window(self):
        g = LanguageGuess(window=6)
        g.note_text("ich habe heute keine Zeit und melde mich morgen")
        self.assertEqual(g.guess(), "de")
        self.assertIsNone(g.other_language("de"))
        g.note_text("please let me know what you think about the plan")
        self.assertEqual(g.other_language("de"), "en")


class TestIncrementalLanguageSwitch(unittest.TestCase):
    def test_foreign_sentence_survives_until_cached_engine_switches(self):
        from pathlib import Path
        from mora.engine.core import Engine, DEFAULTS
        from test_core import Screen
        engines = {lang: Engine(DATA_DIR, language=lang,
                               get_setting=DEFAULTS.get, load_personal=False)
                   for lang in ("de", "en")}
        for typed, wanted in (
            ("I was tired so I went home ", "I was tired, so I went home "),
            ("If you want I can help ", "If you want, I can help "),
        ):
            engine = engines["de"]
            engine.reset(start_certain=True)
            engine.guess.reset()
            screen = Screen(engine)
            for ch in typed:
                screen.type(ch)
                other = engine.suggested_language()
                if other:
                    replacement = engines[other]
                    replacement.inherit_context(engine)
                    engine = replacement
                    screen.e = engine
            self.assertEqual(screen.text, wanted)


if __name__ == "__main__":
    unittest.main(verbosity=2)
