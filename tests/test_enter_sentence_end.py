'Enumeration commas and word-final corrections must run before Enter or punctuation completes the sentence. Preserve German subordinate-clause verbs and tolerate casing already applied by the target application (23 September 2026).'
from __future__ import annotations

import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"
ENTER = "|"


def _type_text(engine: Engine, text: str) -> str:
    engine.recent.reset()
    engine.reset(start_certain=False, clean_start=True)
    doc = ""
    for ch in text:
        for action in (engine.finish_line() if ch == ENTER else engine.key(ch)):
            if action[0] == "edit":
                back, replacement = action[1], action[2]
                doc = doc[:-back] if back else doc
                doc += replacement
        doc += "" if ch == ENTER else ch
    return doc


def _engine(language):
    values = dict(DEFAULTS, language=language)
    return Engine(BASE, language=language, get_setting=values.get, load_personal=False)


class German(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = _engine("de")

    def check(self, cases):
        for typed, wanted in cases:
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)

    def test_enumeration_without_period(self):
        self.check([
            ("wir treffen uns montag dienstag und mittwoch ",
             "wir treffen uns Montag, Dienstag und Mittwoch "),
            ("wir treffen uns montag dienstag und mittwoch|",
             "wir treffen uns Montag, Dienstag und Mittwoch"),
            ("wir treffen uns montag dienstag und mittwoch.",
             "wir treffen uns Montag, Dienstag und Mittwoch."),
            ("im januar februar und märz. ", "im Januar, Februar und März. "),
        ])

    def test_single_weekday_unchanged(self):
        self.check([("ich war am montag beim arzt ", "ich war am Montag beim Arzt ")])

    def test_enter_decides_the_last_word(self):
        self.check([
            ("ich warte auf den bus|", "ich warte auf den Bus"),
            ("hast du morgen zeit|", "hast du morgen Zeit"),
            ("ich habe keine lust|", "ich habe keine Lust"),
            ("wir sehen uns am abend|", "wir sehen uns am Abend"),
            ("auf englisch|", "auf Englisch"),
        ])

    def test_enter_keeps_correct_text(self):
        self.check([
            ("was machst du morgen|", "was machst du morgen"),
            ("ich gehe jetzt essen|", "ich gehe jetzt essen"),
            ("schau auf youtube.com|", "schau auf youtube.com"),
            ("ok|", "ok"),
        ])


class English(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = _engine("en")

    def test_enter(self):
        for typed, wanted in (("i think so|", "I think so"),
                                    ("see you on monday|", "see you on Monday"),
                                    ("i dont know|", "I don't know")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)


class GermanVerbAtEnd(unittest.TestCase):
    'A German subordinate-clause verb must not become a nominalized infinitive at punctuation.'

    @classmethod
    def setUpClass(cls):
        cls.engine = _engine("de")

    def test_verb_stays_lowercase(self):
        for typed, wanted in (
                ("ich denke das wir das schaffen|", "ich denke, dass wir das schaffen"),
                ("ich glaube das wir das schaffen. ", "ich glaube, dass wir das schaffen. "),
                ("wir werden das schaffen|", "wir werden das schaffen"),
                ("ich würde das machen|", "ich würde das machen"),
                ("weil sie das essen|", "weil sie das essen"),
                ("ich hoffe das wir uns sehen|", "ich hoffe, dass wir uns sehen")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)

    def test_noun_stays_capitalized(self):
        for typed, wanted in (
                ("dass wir das essen genießen|", "dass wir das Essen genießen"),
                ("wir haben das essen|", "wir haben das Essen"),
                ("ich warte auf das essen|", "ich warte auf das Essen"),
                ("ich finde das essen gut|", "ich finde das Essen gut")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)


class EnglishIts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = _engine("en")

    def test_its(self):
        for typed, wanted in (
                ("its fine dont worry about it|", "it's fine don't worry about it"),
                ("its a good idea|", "it's a good idea"),
                ("its not working|", "it's not working"),
                ("yeah its late|", "yeah it's late"),
                ("but its fine for me|", "but it's fine for me"),
                ("the company changed its name|", "the company changed its name"),
                ("its true meaning is unclear|", "its true meaning is unclear"),
                ("the dog wagged its tail|", "the dog wagged its tail"),
                ("its color is red|", "its color is red")):
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)


class GermanEvening(unittest.TestCase):
    """Open issues from the evening of 23 September 2026."""

    @classmethod
    def setUpClass(cls):
        cls.engine = _engine("de")

    def check(self, cases):
        for typed, wanted in cases:
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)

    def test_noun_as_subject(self):
        self.check([
            ("der zug hat verspätung|", "der Zug hat Verspätung"),
            ("weil der zug verspätung hat|", "weil der Zug Verspätung hat"),
            ("meine mutter hat geburtstag|", "meine Mutter hat Geburtstag"),
            ("das buch hat er gelesen|", "das Buch hat er gelesen"),
            ("der kaffee ist kalt|", "der Kaffee ist kalt"),
        ])

    def test_commas_in_chat(self):
        self.check([
            ("Zudem könnte man wenn er aufzählungen erkennt diese trennen.",
             "Zudem könnte man, wenn er Aufzählungen erkennt, diese trennen."),
            ("ich schreib dir wenn ich zuhause bin|", "ich schreib dir, wenn ich zuhause bin"),
            ("das klingt gut wir machen das so|", "das klingt gut, wir machen das so"),
            ("ich hab das nicht verstanden kannst du das nochmal erklären|",
             "ich hab das nicht verstanden, kannst du das nochmal erklären"),
            ("dann gehen wir essen|", "dann gehen wir essen"),
            ("ich glaube, dass wir das schaffen können|", "ich glaube, dass wir das schaffen können"),
        ])

    def test_dass(self):
        self.check([
            ("ich denke das wir das problem lösen können|",
             "ich denke, dass wir das Problem lösen können"),
            ("ich hoffe das du morgen zeit hast|", "ich hoffe, dass du morgen Zeit hast"),
            ("ich hoffe das es dir gut geht|", "ich hoffe, dass es dir gut geht"),
            ("ich glaube das der zug verspätung hat|", "ich glaube, dass der Zug Verspätung hat"),
            ("ich glaube das buch ist gut|", "ich glaube das Buch ist gut"),
            ("ich weiß das nicht|", "ich weiß das nicht"),
        ])

    def test_file_names_and_sentence_end(self):
        self.check([
            ("ich habe eine frage.", "ich habe eine Frage."),
            ("ich habe bericht.txt geschickt ", "ich habe bericht.txt geschickt "),
            ("Die Datei heisst bericht.txt bitte", "Die Datei heisst bericht.txt bitte"),
            ("ich habe den bericht.|", "ich habe den Bericht."),
            ("ich bin zuhause|", "ich bin zuhause"),
        ])


class DocumentCasingOnly(unittest.TestCase):
    'Accept casing already changed by Notepad without discarding a pending comma edit.'

    def _presenter(self, text):
        from mora import main

        class Ctx:
            is_verified, source, selection, text_before = True, "win32_edit", None, text

        class Inspector:
            def get_context(self, **_):
                return Ctx()
        p = main.Presenter.__new__(main.Presenter)
        p.input_inspector = Inspector()
        return p

    def test_casing_only_is_not_a_conflict(self):
        self.assertTrue(self._presenter("ich kaufe Brot milch").verify_before("brot milch"))

    def test_other_text_is_a_conflict(self):
        self.assertFalse(self._presenter("ich kaufe Brot milk").verify_before("brot milch"))


class HookCommasAndCapitalization(unittest.TestCase):
    'Preserve Shift state while combining word casing and comma correction in the live input path.'

    def test_steps(self):
        from mora.win import hook
        self.assertEqual(hook._commas_and_capitalization(" Dienstag und mittwoch", ", Dienstag und Mittwoch"),
                         [(14, "gross", "M"), (0, "komma", ",")])
        self.assertEqual(hook._commas_and_capitalization("abc", "abc,"), ())      # Comma only.
        self.assertEqual(hook._commas_and_capitalization("nciht", "nicht"), ())   # different edit

    def test_screen_shows_the_text(self):
        from mora.win import hook
        alt, new_value = "ag dienstag und mittwoch", "ag, Dienstag und Mittwoch"
        screen_, cursor = list(alt), len(alt)
        for position, kind_value, chars in hook._commas_and_capitalization(alt, new_value):
            if kind_value == "gross":
                screen_[position] = chars
            else:
                screen_.insert(position, chars)
            cursor = position + 1
        self.assertEqual("".join(screen_), new_value)
        self.assertEqual(len(new_value) - cursor, hook._caret_travel(alt, new_value))


if __name__ == "__main__":
    unittest.main()
