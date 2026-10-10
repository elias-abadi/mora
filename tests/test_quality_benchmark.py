# -*- coding: utf-8 -*-
'Quality regressions from 14 September 2026: word boundaries, cautious unsolicited cards, corpus-supported phrases, weekdays and months, and reliable language evidence.'
from __future__ import annotations

import unittest
from pathlib import Path

from mora.engine import core
from mora.engine.core import DEFAULTS, Engine, CARD_WITHOUT_PREFIX
from mora.engine.decoder import LINE_BREAK, is_punct_token
from mora.engine.writing_patterns import FIXED_PHRASE, phrases

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


class Screen:
    """Visible text after applying engine edits."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.text = ""

    def type_text(self, text: str) -> "Screen":
        for ch in text:
            self._apply(self.engine.key(ch))
            self.text += ch
        return self

    def enter(self) -> "Screen":
        'Like the hook: apply the pending edit, insert the line break, then reset.'
        self._apply(self.engine.finish_line())
        self.text += "\n"
        self.engine.reset(start_certain=True, clean_start=True)
        return self

    def _apply(self, actions) -> None:
        for a in actions:
            if a[0] == "edit":
                _, back, new_value = a
                if back:
                    self.text = self.text[:-back]
                self.text += new_value


def _engine(language: str, **values) -> Engine:
    settings_ = dict(DEFAULTS)
    settings_["language"] = language
    settings_.update(values)
    return Engine(BASE, language=language, get_setting=settings_.get,
                  load_personal=False)


def _fresh(engine: Engine) -> Screen:
    engine.recent.reset()
    engine.guess.reset()
    engine.reset(start_certain=False, clean_start=True)
    return Screen(engine)


# ---------------------------------------------------------------- 1 Address

class AddressSplitsAtWhitespace(unittest.TestCase):
    '_is_inside_address must split at every whitespace character, not only space.'

    def test_line_break_separates_like_a_space(self):
        for text, start, end in (("Hallo.\ni", 7, 8),
                                  ("Hallo.\nteh", 7, 10),
                                  ("Ende.\tdas", 6, 9)):
            with self.subTest(text=text):
                self.assertFalse(core._is_inside_address(text, start, end))

    def test_real_addresses_stay_protected(self):
        for text, start, end in (("www.beispiel.de", 4, 12),
                                  ("test@beispiel.de", 5, 13),
                                  ("Schreib an www.beispiel.de", 15, 23),
                                  ("Datei c:/tmp/name.txt", 13, 17)):
            with self.subTest(text=text):
                self.assertTrue(core._is_inside_address(text, start, end))

    def test_final_period_stays_punctuation(self):
        # "Haus." ends a sentence rather than an address. Delay only while nothing follows the
        # period.
        self.assertTrue(core._is_inside_address("Haus.", 0, 4))
        self.assertFalse(core._is_inside_address("Haus. ", 0, 4))


# ---------------------------------------------------------- 2 Line breaks

class LineBreakInLattice(unittest.TestCase):
    'A line break is punctuation rather than an unknown character.'

    @classmethod
    def setUpClass(cls):
        cls.en = _engine("en")
        cls.de = _engine("de")

    def test_line_break_counts_as_punctuation(self):
        for chars in LINE_BREAK:
            with self.subTest(chars=repr(chars)):
                self.assertTrue(is_punct_token(chars))
        self.assertFalse(is_punct_token("the"))
        self.assertFalse(is_punct_token(None))

    def test_no_invented_space_before_line_break(self):
        # Previously Enter after "Hello" inserted a space because the newline was treated as a
        # word.
        for engine, text in ((self.en, "Hello\nthe cat "), (self.de, "Hallo\ndas Haus ")):
            with self.subTest(text=text):
                self.assertNotIn(" \n", _fresh(engine).type_text(text).text)

    def test_correction_works_in_the_new_line(self):
        self.assertEqual(_fresh(self.en).type_text("Hello.\nteh cat ").text,
                         "Hello.\nthe cat ")
        self.assertEqual(_fresh(self.en).type_text("Hello\nteh cat ").text,
                         "Hello\nthe cat ")

    def test_lattice_reads_new_line_as_words(self):
        screen = _fresh(self.en).type_text("Hello.\nthe cat ")
        lattice = self.en.decoder
        best = max(lattice.beam, key=lambda st: st[0])
        tokens = [h.token for h in best[1].chain(0)]
        self.assertIn("\n", tokens)
        self.assertIn("the", tokens)
        self.assertEqual(screen.text, "Hello.\nthe cat ")


# English first-person pronoun.

class EnglishPronoun(unittest.TestCase):
    """Typed lowercase, written capitalized - in every position."""

    @classmethod
    def setUpClass(cls):
        cls.en = _engine("en")
        cls.de = _engine("de")

    def test_mid_sentence_and_at_sentence_start(self):
        cases = [
            ("i think so. ", "I think so. "),
            ("he said i was right. ", "he said I was right. "),
            ("yes. i will. ", "yes. I will. "),
            ("hello. i am here. ", "hello. I am here. "),
            ("what do i do? ", "what do I do? "),
            ("sorry, i was busy. ", "sorry, I was busy. "),
        ]
        for input_text, expected in cases:
            with self.subTest(input_text=input_text):
                self.assertEqual(_fresh(self.en).type_text(input_text).text, expected)

    def test_shorthands(self):
        for input_text, expected in (("i'm fine. ", "I'm fine. "),
                                  ("i've been there. ", "I've been there. "),
                                  ("i'll call you. ", "I'll call you. "),
                                  ("i'd rather not. ", "I'd rather not. ")):
            with self.subTest(input_text=input_text):
                self.assertEqual(_fresh(self.en).type_text(input_text).text, expected)

    def test_at_start_of_a_new_line(self):
        # Exercise both paths: typed lattice newline and hook Enter, finish_line, reset.
        self.assertEqual(_fresh(self.en).type_text("Hello.\ni think so. ").text,
                         "Hello.\nI think so. ")
        screen = _fresh(self.en).type_text("Hello.").enter().type_text("i think so. ")
        self.assertEqual(screen.text, "Hello.\nI think so. ")

    def test_even_with_german_selected(self):
        # While switching from German to English, language-specific rules pause. Capital "I" is
        # still correct because isolated lowercase "i" is a word in neither supported language.
        screen = _fresh(self.de).type_text("hello there. i think we should meet. ")
        self.assertIn("I think", screen.text)

    def test_no_capital_i_in_a_foreign_language(self):
        # Language guessing distinguishes only German and English. English evidence cannot
        # justify changing "i" in a third language.
        foreign = _engine("en")
        foreign.language = "xx"
        foreign.guess.note("the")
        foreign.decoder.refeed("i ")
        self.assertIsNone(foreign._pronoun_edit())
        foreign.language = "en"
        self.assertIsNotNone(foreign._pronoun_edit())

    def test_even_if_app_does_not_expose_text(self):
        'The unambiguous pronoun rule works even when preceding application text is unavailable.'
        for certain in (True, False):
            for input_text, expected in (("i think so. ", "I think so. "),
                                      ("i ", "I "),
                                      ("i'm fine ", "I'm fine "),
                                      ("i said i would ", "I said I would ")):
                with self.subTest(certain=certain, input_text=input_text):
                    self.en.recent.reset()
                    self.en.guess.reset()
                    self.en.reset(start_certain=certain, clean_start=False)
                    self.assertTrue(self.en.decoder.unsafe_first)
                    screen = Screen(self.en).type_text(input_text)
                    self.assertEqual(screen.text, expected)

    def test_uncertain_start_leaves_everything_else(self):
        'Only the pronoun exception applies; other first words keep user casing when the start is unknown.'
        for input_text in ("teh cat ", "adn then ", "hello there ", "is that right "):
            with self.subTest(input_text=input_text):
                self.en.recent.reset()
                self.en.guess.reset()
                self.en.reset(start_certain=True, clean_start=False)
                self.assertEqual(Screen(self.en).type_text(input_text).text, input_text)

    def test_enter_ends_the_word(self):
        # Without finish_line, corrections requiring a word boundary were lost.
        self.assertEqual(_fresh(self.en).type_text("i").enter().text, "I\n")
        self.assertEqual(_fresh(self.en).type_text("i think i").enter().text, "I think I\n")
        self.assertEqual(_fresh(self.de).type_text("auf englisch").enter().text,
                         "auf Englisch\n")

    def test_enter_without_pending_edit_changes_nothing(self):
        for engine, text in ((self.en, "the cat"), (self.de, "das Haus"), (self.de, "")):
            with self.subTest(text=text):
                self.assertEqual(_fresh(engine).type_text(text).enter().text, text + "\n")


# Suggestions without a typed prefix.

class CardWithoutPrefix(unittest.TestCase):
    'An unsolicited whole-word card needs strong evidence.'

    @classmethod
    def setUpClass(cls):
        cls.en = _engine("en")
        cls.de = _engine("de")

    def _card(self, engine, text):
        screen = _fresh(engine).type_text(text)
        sug = engine.decoder.current
        if sug is None or sug.typed != "" or sug.replaces:
            return None
        return sug

    def test_reported_blocks_no_longer_appear(self):
        for text in ("I've put the receipt in the ",
                     "the letter is in the blue envelope by the ",
                     "she asked me to be ",
                     "I wish you all the "):
            with self.subTest(text=text):
                self.assertIsNone(self._card(self.en, text))
        for text in ("das ist in der ", "der Termin steht bis zum ",
                     "wir treffen uns unter anderem "):
            with self.subTest(text=text):
                self.assertIsNone(self._card(self.de, text))

    def test_a_real_phrase_still_appears(self):
        for engine, text, word in ((self.en, "please let me ", "know"),
                                   (self.de, "mit freundlichen ", "Grüßen"),
                                   (self.de, "auf jeden ", "Fall")):
            with self.subTest(text=text):
                card = self._card(engine, text)
                self.assertIsNotNone(card)
                self.assertEqual(card.form, word)

    def test_no_card_below_threshold(self):
        # No suggestion may appear below the no-prefix display threshold.
        for engine, file in ((self.de, "eval/sentences_de.txt"),
                              (self.en, "eval/sentences_en.txt")):
            sentences = [z.strip() for z in (ROOT / file).read_text(encoding="utf-8").splitlines()
                      if z.strip() and not z.startswith("#")][:40]
            for sentence in sentences:
                screen = _fresh(engine)
                for ch in sentence:
                    screen.type_text(ch)
                    sug = engine.decoder.current
                    if sug is not None and sug.typed == "" and not sug.replaces:
                        self.assertGreaterEqual(sug.p, CARD_WITHOUT_PREFIX,
                                                f"{sentence!r} -> {sug.form!r}")


class PhraseListIsSupported(unittest.TestCase):
    'Fixed-phrase entries must agree with measured corpus continuations.'

    LIMIT = 1000      # Minimum observations for a reliable measurement.

    def test_no_unsupported_fixed_phrase(self):
        from tools.data import check_phrases as pw
        for language in ("de", "en"):
            rows = pw.lines(language)
            k1 = {r[1].lower() for r in rows if len(r[1].split()) == 1}
            k2 = {r[1].lower() for r in rows if len(r[1].split()) == 2}
            m1 = pw.load(pw.ngram_file(language, 2), k1)
            m2 = pw.load(pw.ngram_file(language, 3), k2)
            for _, key, form, sure, _raw in rows:
                promised = FIXED_PHRASE if sure is None else sure
                if promised < FIXED_PHRASE:
                    continue
                parts = key.lower().split()
                mess = m1.get(key.lower()) if len(parts) == 1 else (
                    m2.get(key.lower()) if len(parts) == 2 else None)
                if mess is None or mess[0] < self.LIMIT:
                    continue
                share = mess[1].get(form.lower(), 0.0) / mess[0]
                with self.subTest(key=key, form=form):
                    self.assertGreaterEqual(
                        share, CARD_WITHOUT_PREFIX,
                        f"{key!r} -> {form!r} verspricht {promised}, "
                        f"gemessen {share:.3f} bei n={mess[0]:.0f}")

    def test_list_loads_with_both_languages(self):
        for language in ("de", "en"):
            self.assertGreater(len(phrases(language)), 50, language)


# ------------------------------------- 5 Wochentage, Monate, Sprachbelege

class MandatoryCapitalization(unittest.TestCase):
    'Weekdays and unambiguous month names are capitalized in both languages.'

    @classmethod
    def setUpClass(cls):
        cls.de = _engine("de")
        cls.en = _engine("en")

    def test_german(self):
        for input_text, expected in (
                ("am dienstag kommt er ", "am Dienstag kommt er "),
                ("bis montag ", "bis Montag "),
                ("wir sehen uns am mittwoch ", "wir sehen uns am Mittwoch "),
                ("der termin ist am 3. februar ", "der Termin ist am 3. Februar "),
                ("im mai ist es schoen ", "im Mai ist es schoen ")):
            with self.subTest(input_text=input_text):
                self.assertEqual(_fresh(self.de).type_text(input_text).text, expected)

    def test_english(self):
        for input_text, expected in (
                ("it is friday today ", "it is Friday today "),
                ("see you on tuesday ", "see you on Tuesday "),
                ("we meet in january ", "we meet in January "),
                ("i will call you on wednesday and thursday ",
                 "I will call you on Wednesday and Thursday ")):
            with self.subTest(input_text=input_text):
                self.assertEqual(_fresh(self.en).type_text(input_text).text, expected)

    def test_ambiguous_english_months_stay_lowercase(self):
        'may, march and august also have ordinary senses; a calendar occurrence alone does not establish them.'
        for word in ("may", "march", "august"):
            self.assertNotIn(word, self.en.decoder.grammar.always_capital)
        for input_text in ("i may go there ", "we march to the gate "):
            with self.subTest(input_text=input_text):
                result = _fresh(self.en).type_text(input_text).text
                self.assertIn(input_text.split()[1], result)

    def test_no_weekday_inside_an_identifier(self):
        for engine, input_text in ((self.de, "die datei heisst montag.pdf "),
                                (self.en, "the file is monday.pdf ")):
            with self.subTest(input_text=input_text):
                self.assertIn("montag.pdf" if engine is self.de else "monday.pdf",
                              _fresh(engine).type_text(input_text).text)

    def test_derived_adverb_stays_lowercase(self):
        'A derived German weekday adverb remains lowercase.'
        self.assertTrue(_fresh(self.de).type_text("montags ist er da ").text
                        .startswith("montags "))


class LanguageEvidenceIsReliable(unittest.TestCase):
    'Language evidence must be substantially more frequent in its own language.'

    RATIO = 5.0

    @staticmethod
    def _rates(file):
        rates, total = {}, 0.0
        for line in (BASE / file).read_text(encoding="utf-8", errors="replace").splitlines():
            columns_value = line.split(chr(9))
            if len(columns_value) < 2:
                continue
            try:
                number_value = float(columns_value[1])
            except ValueError:
                continue
            word = columns_value[0].lower()
            rates[word] = rates.get(word, 0.0) + number_value
            total += number_value
        return rates, max(total, 1.0)

    @classmethod
    def setUpClass(cls):
        cls.de, cls.de_total = cls._rates("dict_de.tsv")
        cls.en, cls.en_total = cls._rates("dict_en.tsv")

    def _share(self, word, rates, total):
        return rates.get(word, 0.0) / total * 1e6

    def test_each_evidence_word_is_clearly_more_frequent_in_its_language(self):
        from mora.engine.language_guess import _GERMAN_WORDS, _ENGLISH_WORDS
        for word in sorted(_ENGLISH_WORDS):
            d = self._share(word, self.de, self.de_total)
            e = self._share(word, self.en, self.en_total)
            if d < 20:
                continue          # rare in German anyway
            with self.subTest(evidence_="en", word=word):
                self.assertGreaterEqual(e, self.RATIO * d,
                                        f"{word!r}: englisch {e:.1f} je Mio, deutsch {d:.1f}")
        for word in sorted(_GERMAN_WORDS):
            d = self._share(word, self.de, self.de_total)
            e = self._share(word, self.en, self.en_total)
            if e < 20:
                continue
            with self.subTest(evidence_="de", word=word):
                self.assertGreaterEqual(d, self.RATIO * e,
                                        f"{word!r}: deutsch {d:.1f} je Mio, englisch {e:.1f}")

    def test_am_and_falls_are_no_evidence(self):
        from mora.engine.language_guess import evidence
        for word in ("am", "falls"):
            self.assertIsNone(evidence(word), word)

    def test_unambiguous_evidence_is_kept(self):
        from mora.engine.language_guess import evidence
        for word, language in (("the", "en"), ("you", "en"), ("i", "en"),
                              ("der", "de"), ("ich", "de"), ("nicht", "de")):
            self.assertEqual(evidence(word), language, word)


if __name__ == "__main__":
    unittest.main()
