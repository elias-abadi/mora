'Sentence regressions reported on 8 September 2026: indirect questions, subordinate clauses, nominalization, ranked native suggestions and English contractions.'
import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


def _type_text(engine: Engine, text: str) -> str:
    engine.recent.reset()
    engine.reset(start_certain=False, clean_start=True)
    doc = ""
    for ch in text + " ":
        for action in engine.key(ch):
            if action[0] == "edit":
                back, replacement = action[1], action[2]
                doc = doc[:-back] if back else doc
                doc += replacement
        doc += ch
    return doc.strip()


def _german(**overrides) -> Engine:
    values = dict(DEFAULTS, language="de", **overrides)
    return Engine(BASE, language="de", get_setting=values.get, load_personal=False)


class TestCommaWithoutDass(unittest.TestCase):
    'A subordinate clause without an explicit conjunction still needs its comma.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _german()

    def test_comma_is_added(self):
        for typed, wanted in (
                ("Ich glaube du musst einige Tests machen",
                 "Ich glaube, du musst einige Tests machen"),
                ("ich denke er kommt heute noch",
                 "ich denke, er kommt heute noch"),
                ("wir hoffen es klappt beim ersten Mal",
                 "wir hoffen, es klappt beim ersten Mal"),
                ("er sagt sie ist schon da",
                 "er sagt, sie ist schon da")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)

    def test_no_comma_without_own_clause(self):
        # An object rather than a subordinate clause, or no finite verb follows.
        for sentence in ("Ich glaube dir das nicht",
                     "Ich finde das gut so",
                     "ich denke sehr oft daran",
                     "das denke ich auch",
                     "ich glaube das nicht wirklich"):
            with self.subTest(sentence=sentence):
                self.assertEqual(_type_text(self.engine, sentence), sentence)


class TestIndirectQuestion(unittest.TestCase):
    'Indirect questions require a clause-boundary comma.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _german()

    def test_imperative_at_sentence_start(self):
        for typed, wanted in (
                ("Schau dir den letzten Satz an was da steht",
                 "Schau dir den letzten Satz an, was da steht"),
                ("schau dir das an wie das geht",
                 "schau dir das an, wie das geht")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)

    def test_no_comma_without_question_verb(self):
        for sentence in ("der Mann wie immer",
                     "so schnell wie möglich"):
            with self.subTest(sentence=sentence):
                self.assertEqual(_type_text(self.engine, sentence), sentence)


class TestNominalization(unittest.TestCase):
    'Language names and nominalized adjectives receive noun casing.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _german()

    def test_language_name_is_capitalized(self):
        for typed, wanted in (
                ("das steht auf englisch da", "das steht auf Englisch da"),
                ("sein englisch ist wirklich gut", "sein Englisch ist wirklich gut"),
                ("von deutsch nach englisch ist das leicht",
                 "von Deutsch nach Englisch ist das leicht"),
                ("sei es bei deutsch oder englisch",
                 "sei es bei Deutsch oder Englisch"),
                ("sei es bei deutsch oder englisch.",
                 "sei es bei Deutsch oder Englisch.")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)

    def test_inflected_form_decided_by_next_word(self):
        self.assertEqual(_type_text(self.engine, "beim englischen wird das anders"),
                         "beim Englischen wird das anders")
        self.assertEqual(_type_text(self.engine, "im englischen Text steht das anders"),
                         "im englischen Text steht das anders")

    def test_no_capital_where_none_belongs(self):
        for sentence in ("am besten machen wir das so",
                     "das ist im ganzen Haus so",
                     "im letzten Jahr war das anders",
                     "mit deutschen Kollegen geht das gut"):
            with self.subTest(sentence=sentence):
                self.assertEqual(_type_text(self.engine, sentence), sentence)


class TestWeightingSuggestions(unittest.TestCase):
    'Rank multiple spell-checker suggestions rather than abandoning the correction.'

    @classmethod
    def setUpClass(cls):
        cls.sp = None
        try:
            from mora.win.spelling_win import SpellingWorker
            cls.sp = SpellingWorker("de")
            cls.sp.ready.wait(5)
            if cls.sp.available is False:
                cls.sp = None
        except Exception:
            cls.sp = None
        values = dict(DEFAULTS, language="de")
        cls.engine = Engine(BASE, language="de", get_setting=values.get,
                            load_personal=False, spelling=cls.sp)

    @classmethod
    def tearDownClass(cls):
        if cls.sp is not None:
            cls.sp.close()

    def _warm(self, text: str) -> None:
        import time
        for word in text.split():
            for _ in range(80):
                if self.sp.lookup(word) is not None:
                    break
                time.sleep(0.01)

    def test_a_clear_typo_is_corrected(self):
        if self.sp is None:
            self.skipTest("German Windows spelling provider unavailable")
        self._warm("ich habe zu schnell getiptp")
        self.assertEqual(_type_text(self.engine, "ich habe zu schnell getiptp"),
                         "ich habe zu schnell getippt")

    def test_two_equal_readings_are_kept(self):
        # "hatbe" could mean habe, hatte or halbe, each one key away. Do not edit without a clear
        # majority.
        if self.sp is None:
            self.skipTest("German Windows spelling provider unavailable")
        self._warm("ich hatbe das gemacht")
        self.assertEqual(_type_text(self.engine, "ich hatbe das gemacht"),
                         "ich hatbe das gemacht")

    def test_product_name_is_kept(self):
        # The provider suggests "chattet" for "chatgpt", but two distant substitutions are not a
        # typo. The reviewed brand spelling ChatGPT may change casing; the provider must not
        # replace the word.
        if self.sp is None:
            self.skipTest("German Windows spelling provider unavailable")
        self._warm("chatgpt hat eine neue Oberflaeche")
        result = _type_text(self.engine, "chatgpt hat eine neue Oberflaeche")
        self.assertTrue(result.lower().startswith("chatgpt "), result)
        self.assertNotIn("chattet", result)

    def test_word_piece_before_apostrophe_is_not_a_word(self):
        # "doesn" begins "doesn't"; accepting the provider's "does" used to produce "does't".
        if self.sp is None:
            self.skipTest("German Windows spelling provider unavailable")
        values = dict(DEFAULTS, language="en")
        try:
            from mora.win.spelling_win import SpellingWorker
            sp_en = SpellingWorker("en")
            sp_en.ready.wait(5)
        except Exception:
            self.skipTest("English Windows spelling provider unavailable")
        if sp_en.available is False:
            sp_en.close()
            self.skipTest("English Windows spelling provider unavailable")
        try:
            engine = Engine(BASE, language="en", get_setting=values.get,
                            load_personal=False, spelling=sp_en)
            import time
            for word in ("it", "still", "doesn", "does", "work"):
                for _ in range(80):
                    if sp_en.lookup(word) is not None:
                        break
                    time.sleep(0.01)
            self.assertEqual(_type_text(engine, "it still doesn't work"),
                             "it still doesn't work")
        finally:
            sp_en.close()


class TestEnglishCommas(unittest.TestCase):
    'English conjunctions but, so and yet need context-sensitive comma handling.'

    @classmethod
    def setUpClass(cls):
        values = dict(DEFAULTS, language="en")
        cls.engine = Engine(BASE, language="en", get_setting=values.get,
                            load_personal=False)

    def test_compound_sentence_gets_a_comma(self):
        for typed, wanted in (
                ("I wanted to go but it was too late",
                 "I wanted to go, but it was too late"),
                ("she likes tea but he prefers coffee",
                 "she likes tea, but he prefers coffee"),
                ("it was raining so we stayed home",
                 "it was raining, so we stayed home"),
                ("he was tired yet he kept working",
                 "he was tired, yet he kept working")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)

    def test_no_comma_with_shared_subject(self):
        for sentence in ("I have a blue car and a red bicycle",
                     "we went to the shop and the park"):
            with self.subTest(sentence=sentence):
                self.assertEqual(_type_text(self.engine, sentence), sentence)

    def test_german_mode_does_not_know_this_rule(self):
        # This fixture deliberately selects German while typing English; it isolates the
        # language-setting behavior.
        german_value = _german()
        # Only the comma before "but" is under test, independent of other German-mode
        # interpretations.
        self.assertNotIn(", but", _type_text(german_value, "I wanted to go but it was too late"))


class TestRegularContractions(unittest.TestCase):
    'Reported English contractions must be represented and corrected in context.'

    @classmethod
    def setUpClass(cls):
        values = dict(DEFAULTS, language="en")
        cls.engine = Engine(BASE, language="en", get_setting=values.get,
                            load_personal=False)

    def test_im_is_always_contracted(self):
        for typed, wanted in (
                ("im ready now", "I'm ready now"),
                ("im tired today", "I'm tired today"),
                ("im at the office", "I'm at the office"),
                ("im on my way", "I'm on my way"),
                ("im in a meeting", "I'm in a meeting"),
                ("im working on it", "I'm working on it")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)

    def test_cant_and_wont_in_all_three_positions(self):
        # Subject before, subject after (question), infinitive after.
        for typed, wanted in (
                ("i cant go now", "I can't go now"),
                ("i cant really go", "I can't really go"),
                ("sorry i cant", "sorry I can't"),
                ("cant do that now", "can't do that now"),
                ("cant you see that", "can't you see that"),
                ("wont be long", "won't be long"),
                ("wont he come along", "won't he come along")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)

    def test_rare_nouns_are_kept(self):
        # Noun readings of cant and wont follow an article or possessive with no following verb.
        for sentence in ("the cant of politicians", "his wont was to travel",
                     "a cant of the trade", "that cant is tiresome"):
            with self.subTest(sentence=sentence):
                self.assertEqual(_type_text(self.engine, sentence), sentence)


if __name__ == "__main__":
    unittest.main()
