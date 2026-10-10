"""English punctuation through the real incremental engine and rule guards."""
import unittest
from pathlib import Path

from mora.app_paths import data_dir

DATA_DIR = data_dir()
from mora.engine.core import DEFAULTS, Engine
from eval.cases import run_case


class EnglishCommas(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.values = dict(DEFAULTS, auto_language=False)
        cls.engine = Engine(DATA_DIR, language="en",
                            get_setting=cls.values.get, load_personal=False)
        cls.grammar = cls.engine.decoder.grammar

    def test_incremental_commas(self):
        for typed, wanted in (
            ("Because it was raining we stayed home", "Because it was raining, we stayed home"),
            ("Since you are here please help me", "Since you are here, please help me"),
            ("However I can help", "However, I can help"),
            ("Unfortunately we missed the train", "Unfortunately, we missed the train"),
            ("I sent the file and she checked it", "I sent the file, and she checked it"),
            ("I was tired so I went home", "I was tired, so I went home"),
            ("You can stay or you can leave", "You can stay, or you can leave"),
            ("I was tired yet I finished the report", "I was tired, yet I finished the report"),
            ("When you are ready please call me", "When you are ready, please call me"),
            ("It worked which surprised me", "It worked, which surprised me"),
            ("He was late which means we missed it", "He was late, which means we missed it"),
            # English comma regression coverage: imperative main clauses, indefinite subjects,
            # inverted questions, multiword openers and fronted sentence adverbs. Each exercises
            # a separate clause-detection path.
            ("If you need help just ask", "If you need help, just ask"),
            ("Unless something changes we meet at nine", "Unless something changes, we meet at nine"),
            ("Before we start can you share your screen", "Before we start, can you share your screen"),
            ("As soon as I know more I will write", "As soon as I know more, I will write"),
            ("Even if it rains we will go", "Even if it rains, we will go"),
            ("Actually I think we should ask first", "Actually, I think we should ask first"),
            ("Unfortunately the server was down", "Unfortunately, the server was down"),
            ("Finally the build is green", "Finally, the build is green"),
            ("Honestly I would wait a day", "Honestly, I would wait a day"),
        ):
            with self.subTest(typed=typed):
                self.engine.recent.reset()
                self.assertEqual(run_case(self.engine, typed, lambda _: None), wanted)

    def test_no_false_boundaries(self):
        for text in (
            "I know that you work and she studies ",
            "If you work and she studies ",
            "I work and play ", "We need tea and milk ",
            "Call me when you get home ", "I stayed home because I was tired ",
            "However hard you try ", "Since Monday we work here ",
            "When you can call me ", "However I wor", "I work and she stud",
            "I work\nand she studies ", '"I work and she studies" ',
            "https://example.com/and she works ",
            "The file which contains the data is missing ",
            "I wonder which works best ", "I will call if you need help ",
            "It is small but useful ", "I tried so hard ",
        ):
            with self.subTest(text=text):
                self.assertIsNone(self.grammar.comma_edit(text, 0))

    def test_language_switch_keeps_pending_clause(self):
        from test_core import Screen
        old = Engine(DATA_DIR, language="de",
                     get_setting=self.values.get, load_personal=False)
        for prefix, tail, wanted in (
            ("If you want ", "I can help ", "If you want, I can help "),
            ("I was tired so ", "I went home ", "I was tired, so I went home "),
            ("I tried but ", "it failed ", "I tried, but it failed "),
            ("It worked which ", "surprised me ", "It worked, which surprised me "),
        ):
            with self.subTest(prefix=prefix):
                old.reset(start_certain=True)
                old.decoder.refeed(prefix)
                self.engine.inherit_context(old)
                screen = Screen(self.engine)
                screen.buf = list(prefix)
                self.assertEqual(screen.type(tail).text, wanted)

    def test_reported_sentences_in_both_styles(self):
        from test_core import Screen
        for style in ("neutral", "informal"):
            self.values["style"] = style
            self.engine.refresh_settings()
            try:
                for typed, wanted in (
                    ("let's see if this one works now so I think that we still dont see any commas. ",
                     "Let's see if this one works now, so I think that we still don't see any commas. "),
                    ("if this is the case I really dont know why nothing changed in this case. ",
                     "If this is the case, I really don't know why nothing changed in this case. "),
                    ("dont worry ", "Don't worry "),
                    ("i don't think that it worked but let's see. So i dont see any changes yet. ",
                     "I don't think that it worked, but let's see. So I don't see any changes yet. "),
                    ("It works. dont worry ", "It works. Don't worry "),
                ):
                    with self.subTest(style=style, typed=typed):
                        self.engine.recent.reset()
                        self.engine.reset(start_certain=True, clean_start=True)
                        self.assertEqual(Screen(self.engine).type(typed).text, wanted)
            finally:
                self.values["style"] = DEFAULTS.get("style", "neutral")
                self.engine.refresh_settings()

    def test_embedded_if_and_determiners_remain_unpunctuated(self):
        for text in ("Let's see if this one works ", "I wonder if this is the case ",
                     "If this works and that fails ", "I need this and that "):
            with self.subTest(text=text):
                self.assertIsNone(self.grammar.comma_edit(text, 0))

    def test_fixed_existing_and_disabled(self):
        self.assertIsNone(self.grammar.comma_edit("However, I can help ", 0))
        self.assertIsNone(self.grammar.comma_edit("However I can help ", 8))
        self.values["commas"] = False
        self.engine.refresh_settings()
        try:
            self.assertEqual(run_case(self.engine, "However I can help", lambda _: None),
                             "However I can help")
        finally:
            self.values["commas"] = True
            self.engine.refresh_settings()

    def test_im_requires_english_context(self):
        for text in ("im ", "im Englischen ", "auch im Chat ", "im going"):
            self.assertIsNone(self.grammar.word_edit(text, 0), text)
        self.assertEqual(self.grammar.word_edit("im ready ", 0), (0, 2, "I'm"))
        for typed, wanted in (("im Englischen", "im Englischen"),
                              ("auch im Chat", "auch im Chat"),
                              ("im ready", "I'm ready")):
            self.engine.recent.reset()
            self.assertEqual(run_case(self.engine, typed, lambda _: None), wanted)

    def test_comma_can_be_undone_immediately(self):
        from test_core import Screen
        self.engine.reset(start_certain=False, clean_start=True)
        screen = Screen(self.engine).type("However I can ")
        self.assertEqual(screen.text, "However, I can ")
        screen.undo()
        self.assertEqual(screen.text, "However I can ")


if __name__ == "__main__":
    unittest.main()
