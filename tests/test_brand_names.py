'Native spelling suggestions must not split brand names such as OpenAI, YouTube and PayPal. The English spell checker proposes separated variants; accepting them solely because letters stay unchanged destroys known names. Reproduce the policy with synthetic suggestions.'
from __future__ import annotations

import unittest
from dataclasses import dataclass, field
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine
from mora.engine.spelling import separator_only

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


@dataclass
class _Result:
    correct: bool = False
    replacement: str | None = None
    suggestions: tuple = field(default_factory=tuple)


class TestSplitting(unittest.TestCase):
    def test_inner_capital_is_never_split(self):
        for word, suggestion in (("OpenAi", "Open Ai"), ("OpenAI", "Open AI"),
                                ("MarketBeat", "Market Beat")):
            with self.subTest(word=word):
                self.assertIsNone(separator_only(word, _Result(suggestions=(suggestion,))))

    def test_single_letter_is_not_a_word_part(self):
        # clean_dict.trennzeichen_form: "kinda" -> "kind a", "usa" -> "us a".
        for word, suggestion in (("kinda", "kind a"), ("usa", "us a")):
            with self.subTest(word=word):
                self.assertIsNone(separator_only(word, _Result(suggestions=(suggestion,))))

    def test_real_splits_are_kept(self):
        for word, suggestion, should in (("vorallem", "vor allem", "vor allem"),
                                      ("Vorallem", "Vor allem", "Vor allem"),
                                      ("garnicht", "gar nicht", "gar nicht"),
                                      ("dont", "don't", "don't"),
                                      ("youre", "you're", "you're")):
            with self.subTest(word=word):
                self.assertEqual(separator_only(word, _Result(suggestions=(suggestion,))), should)


class TestBrandForm(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engines = {}
        for language in ("en", "de"):
            values = dict(DEFAULTS, language=language)
            cls.engines[language] = Engine(BASE, language=language, get_setting=values.get,
                                          load_personal=False)

    def test_known_brands(self):
        for language in ("en", "de"):
            e = self.engines[language]
            for typed, should in (("OpenAi", "OpenAI"), ("openai", "OpenAI"),
                                  ("OpenAI", "OpenAI"),
                                  ("Youtube", "YouTube"), ("Github", "GitHub"),
                                  ("ChatGpt", "ChatGPT"), ("Linkedin", "LinkedIn")):
                with self.subTest(language=language, typed=typed):
                    self.assertEqual(e._brand_form(typed), should)

    def test_no_brand(self):
        # "FIrst" is corpus Caps Lock noise; "us" has its own lowercase form. The old iPhone
        # failure was missing data: vocabulary_<language>.tsv now contains the correct brand
        # casing.
        e = self.engines["en"]
        for word in ("first", "us", "open"):
            with self.subTest(word=word):
                self.assertIsNone(e._brand_form(word))

    def test_brand_with_lowercase_start(self):
        'Brands beginning in lowercase, such as iPhone and macOS, still need their internal capitals. The internal-casing protection must not shield known brand misspellings.'
        for language in ("de", "en"):
            e = self.engines[language]
            for typed, should in (("iphone", "iPhone"), ("ipad", "iPad"),
                                  ("ebay", "eBay"), ("macos", "macOS"),
                                  ("paypal", "PayPal")):
                with self.subTest(language=language, typed=typed):
                    self.assertEqual(e._brand_form(typed), should)


class TestCasingAsKeys(unittest.TestCase):
    'Notepad turned a multi-character casing edit into repeated copies of the final Unicode character after backspace. Send these replacements as real keys; a single-character casing change can still use Unicode.'

    KEYEVENTF_UNICODE = 0x0004

    def _unicode_chars(self, back, text, before):
        import sys
        if sys.platform != "win32":
            self.skipTest("braucht Windows")
        from mora.win import hook
        events = hook._edit_inputs(back, text, None, before=before)
        return [e.ki.wScan for e in events
                if e.ki.dwFlags & self.KEYEVENTF_UNICODE and not e.ki.dwFlags & 0x2]

    def test_several_chars_go_as_keys(self):
        self.assertEqual(self._unicode_chars(9, "OpenAI is", "we use openai is"), [])

    def test_single_char_stays_unicode(self):
        self.assertEqual(self._unicode_chars(1, "I", "i"), [ord("I")])


class Abbreviations(unittest.TestCase):
    'Abbreviation casing belongs to the word, including its first letter. Copying user casing back onto a selected abbreviation produced partial capitals in the middle of a sentence.'

    def test_abbreviation_carries_its_own_casing(self):
        from mora.engine.decoder import is_abbreviation, has_own_casing
        for word in ("KI", "API", "UI", "URL", "WLAN", "EU"):
            with self.subTest(word=word):
                self.assertTrue(is_abbreviation(word))
                self.assertTrue(has_own_casing(word))

    def test_not_an_ordinary_word(self):
        from mora.engine.decoder import is_abbreviation, has_own_casing
        for word in ("Haus", "haus", "gehen", "Frage", "A", "I", ""):
            with self.subTest(word=word):
                self.assertFalse(is_abbreviation(word), "a single letter is not an abbreviation")
        for word in ("Haus", "haus", "gehen"):
            self.assertFalse(has_own_casing(word))

    def test_brand_name_stays_included(self):
        from mora.engine.decoder import has_own_casing
        for word in ("ChatGPT", "OpenAI", "macOS", "YouTube"):
            with self.subTest(word=word):
                self.assertTrue(has_own_casing(word))

    def test_casing_is_not_half_applied(self):
        'An all-capitals abbreviation must never become a partially capitalized word.'
        from mora.engine.decoder import _apply_case_of
        self.assertEqual(_apply_case_of("ki", "KI"), "KI")
        self.assertEqual(_apply_case_of("api", "API"), "API")
        self.assertEqual(_apply_case_of("ui", "UI"), "UI")
        self.assertEqual(_apply_case_of("chatgpt", "ChatGPT"), "ChatGPT")

    def test_ordinary_words_follow_the_user(self):
        'The brand exception must not override ordinary casing rules.'
        from mora.engine.decoder import _apply_case_of
        self.assertEqual(_apply_case_of("haus", "Haus"), "haus")
        self.assertEqual(_apply_case_of("Haus", "haus"), "Haus")
        self.assertEqual(_apply_case_of("die frage", "die Frage"), "die frage")

    def test_ui_is_in_reviewed_vocabulary(self):
        'The runtime needs an entry even when Windows accepts both casings. Use the same reviewed-word frequency floor as the other technical abbreviations.'
        lines = (BASE / "vocabulary_de.tsv").read_text(encoding="utf-8").splitlines()
        entries = dict(z.split("\t")[:2] for z in lines
                         if z and not z.startswith("#") and "\t" in z)
        self.assertIn("UI", entries)


if __name__ == "__main__":
    unittest.main()
