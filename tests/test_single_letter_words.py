'English "a" and "I" are words and must be representable in the lexicon and decoder. Their membership and casing are separate decisions; otherwise the lattice invents longer words to explain them.'
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine
from mora.engine.lexicon import ONE_LETTER_BY_LANGUAGE, is_word_form

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


def _english():
    values = dict(DEFAULTS, language="en")
    return Engine(BASE, language="en", get_setting=values.get, load_personal=False)


class TestRule(unittest.TestCase):
    def test_form_allows_exactly_three_single_letters(self):
        for word in ("a", "A", "I"):
            self.assertTrue(is_word_form(word), word)
        # English lowercase "i" is a typo for "I". It must remain unknown for spelling correction
        # to handle it.
        for word in ("i", "x", "B", "2", "-"):
            self.assertFalse(is_word_form(word), word)

    def test_german_has_none(self):
        # German news has 1,961 occurrences of "A" from road numbers, initials and lists;
        # assigning rate 101745 to lowercase a would be harmful.
        self.assertEqual(ONE_LETTER_BY_LANGUAGE["de"], frozenset())
        self.assertEqual(ONE_LETTER_BY_LANGUAGE["en"], frozenset({"a", "A", "I"}))

    def test_extend_dict_leaves_german_alone(self):
        r = subprocess.run([sys.executable, "-m", "tools.data.extend_dict",
                            "--lang", "de", "--probe"],
                           capture_output=True, text=True, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("nothing to do", r.stdout)

    def test_german_word_list_has_no_single_letters(self):
        for line in (BASE / "dict_de.tsv").read_text(encoding="utf-8").splitlines():
            word = line.split("\t")[0]
            self.assertGreater(len(word), 1, line)


@unittest.skipUnless((BASE / "dict_en.tsv").exists()
                     and _english().lexicon.is_known("a"),
                     'dict_en.tsv does not contain "a" yet '
                     "(python -m tools.data.extend_dict --lang en)")
class TestDataEffect(unittest.TestCase):
    'The decoder must change once English single-letter words are representable.'

    @classmethod
    def setUpClass(cls):
        cls.e = _english()

    def type_text(self, text):
        e = self.e
        e.recent.reset()
        e.reset(start_certain=False)
        buf = []
        for ch in text:
            for act in e.key(ch):
                if act[0] == "edit":
                    _, back, t = act
                    if back:
                        del buf[len(buf) - back:]
                    buf.extend(t)
            buf.append(ch)
        return "".join(buf)

    def reading_values(self, text):
        e = self.e
        e.recent.reset()
        e.reset(start_certain=False)
        for ch in text:
            e.key(ch, defer_suggestion=True)
            for _ in e.suggestion_actions(ch):
                pass
        output_value = []
        for s in sorted(e.decoder.beam, key=lambda x: -x[0]):
            h = s[1]
            toks = []
            while h is not None and h.token is not None:
                toks.append(h.token)
                h = h.parent
            toks.reverse()
            output_value.append(" ".join(toks))
        return output_value

    def test_both_words_are_known(self):
        for word in ("a", "A", "I"):
            self.assertTrue(self.e.lexicon.is_known(word), word)
        # is_known tests words case-insensitively, so adding "I" makes "i" known too. Casing is a
        # separate decision tested below.
        self.assertTrue(self.e.lexicon.is_known("i"))

    def test_lowercase_i_is_still_capitalized(self):
        for typed, should in (("i am here ", "I am here "),
                              ("i think so ", "I think so "),
                              ("he said i was late ", "he said I was late ")):
            with self.subTest(typed=typed):
                self.assertEqual(self.type_text(typed), should)

    def test_correct_sentences_are_kept(self):
        for sentence in ("I am here ", "a taxi is here ", "That is a good idea "):
            with self.subTest(sentence=sentence):
                self.assertEqual(self.type_text(sentence), sentence)

    def test_the_right_reading_wins(self):
        # Previously "Hi am" scored -28.3 and won because "I am" was absent from the lattice.
        self.assertEqual(self.reading_values("I am here")[0], "I am")
        # Previously "Ma taxi" scored -30.9 and won because "a taxi" was absent from the lattice.
        self.assertEqual(self.reading_values("a taxi is")[0], "a taxi")


if __name__ == "__main__":
    unittest.main()
