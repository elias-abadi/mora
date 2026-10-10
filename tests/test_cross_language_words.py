'Cross-language grammar must not capitalize an English progressive verb merely because a learned German profile prefers the capitalized form. Also cover commas after corrected words and sentence-initial loanwords (23 September 2026).'
import unittest
from pathlib import Path

from mora.app_paths import data_dir

DATA_DIR = data_dir()
from mora.engine.core import Engine
from test_core import VALUES, Screen

# Use a separate engine: these sentences leave language evidence and learned words that would
# affect test_core's shared engine.
_KERN = None


def type_text(text: str) -> str:
    global _KERN
    if _KERN is None:
        _KERN = Engine(DATA_DIR, get_setting=VALUES.get,
                       load_personal=False)
    _KERN.guess.reset()
    _KERN.reset(start_certain=False)
    return Screen(_KERN).type(text).text


class EnglishProgressive(unittest.TestCase):
    def test_lowercase_after_am(self):
        self.assertEqual(type_text("wir sind am winning "), "wir sind am winning ")

    def test_with_article_it_may_be_a_noun(self):
        self.assertEqual(type_text("das debugging "), "das Debugging ")

    def test_germanized_nouns_stay_capitalized(self):
        for text, should in (("am meeting ", "am Meeting "), ("beim training ", "beim Training "),
                           ("die deadline ", "die Deadline ")):
            with self.subTest(text=text):
                self.assertEqual(type_text(text), should)


class LearnedWinning(unittest.TestCase):
    'The profile had learned the incorrect capitalized progressive form with excessive weight.'

    def test_profile_does_not_disable_the_rule(self):
        type_text("")
        _KERN.lexicon.personal.add("Winning", -6.0)
        try:
            self.assertEqual(type_text("wir sind am winning "), "wir sind am winning ")
        finally:
            _KERN.lexicon.personal.remove("Winning")


class CommaAfterCorrection(unittest.TestCase):
    'A corrected word must not hide a required following comma.'

    def test_comma_after_corrected_word(self):
        for text, should in (("weiss nciht ob er kommt ", "weiss nicht, ob er kommt "),
                           ("sie sagt nciht was sie will ", "sie sagt nicht, was sie will "),
                           ("er sagt dsas er kommt ", "er sagt, dass er kommt ")):
            with self.subTest(text=text):
                self.assertEqual(type_text(text), should)

    def test_no_comma_where_none_belongs(self):
        for text in ("das ist nciht gut ", "ich komme nciht und er auch nicht "):
            with self.subTest(text=text):
                self.assertNotIn(",", type_text(text))


class LoanwordAtSentenceStart(unittest.TestCase):
    'Sentence-start loanword capitalization applies only to words known in the other language.'

    def test_english_word_at_sentence_start_capitalized(self):
        self.assertEqual(type_text("Gut. winning ist gut. "), "Gut. Winning ist gut. ")

    def test_unknown_stays_as_typed(self):
        for text in ("Gut. mora ", "Gut. xyzqw ", "Gut. www.test.de "):
            with self.subTest(text=text):
                self.assertEqual(type_text(text), text)


class SentenceEndLanguageLock(unittest.TestCase):
    def test_english_sentence_in_german_engine(self):
        self.assertEqual(type_text("we are winning. "), "we are winning. ")

    def test_german_sentence_unchanged(self):
        self.assertEqual(type_text("hast du heute abend zeit? "), "hast du heute Abend Zeit? ")


if __name__ == "__main__":
    unittest.main()
