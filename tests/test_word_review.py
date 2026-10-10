'Word review and remaining alpha regressions from 22 September 2026.'
from __future__ import annotations

import unittest
from concurrent.futures import Future

from mora.engine.core import DEFAULTS
from mora.win.hook import TypingAssistant
from test_control_center import UiCase
from test_win import FakeScreen, engine, key_event
from mora.ui.uncertainty_ui import UncertaintyUi


def _type_text(eng, text: str) -> str:
    eng.reset(start_certain=False, clean_start=True)
    doc = ""
    for ch in text:
        for action in eng.key(ch):
            if action[0] == "edit":
                doc = doc[:-action[1]] if action[1] else doc
                doc += action[2]
        doc += ch
    return doc


class SentenceEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = engine()

    def test_second_edit_at_sentence_end_is_not_lost(self):
        self.assertEqual(_type_text(self.engine, "hast du heute abend zeit? ok "),
                         "hast du heute Abend Zeit? Ok ")

    def test_casing_does_not_need_word_threshold(self):
        self.assertEqual(_type_text(self.engine, "du hast morgen zeit. ok "), "du hast morgen Zeit. Ok ")
        self.assertEqual(_type_text(self.engine, "hast du am wochenende zeit? ok "),
                         "hast du am Wochenende Zeit? Ok ")

    def test_verbs_and_adverbs_stay_lowercase(self):
        for sentence in ("das machen wir morgen. ok", "wir essen und trinken. ok",
                     "wir fragen ihn morgen. ok", "sie hat recht. ok", "kannst du mir helfen? ok"):
            with self.subTest(sentence=sentence):
                typed = sentence[:-3]
                self.assertEqual(_type_text(self.engine, sentence)[:-3], typed)


class RecentCorrections(unittest.TestCase):
    def test_model_keeps_three_newest_without_duplicates(self):
        model = UncertaintyUi()
        for typed, corrected in (("nciht", "nicht"), ("teh", "the"), ("wrod", "word"),
                                 ("kinderen", "Kindern"), ("teh", "the")):
            model.note_correction(typed, corrected)
        self.assertEqual(model.recent_corrections(),
                         [("teh", "the"), ("kinderen", "Kindern"), ("wrod", "word")])
        model.forget_correction("kinderen")
        self.assertEqual([t for t, _ in model.recent_corrections()], ["teh", "wrod"])

    def test_hook_reports_word_replacement_not_casing(self):
        values = dict(DEFAULTS, enabled=True)
        screen = FakeScreen()
        a = TypingAssistant(engine(), values.get, listener=lambda k, p: None, inject=screen.inject)
        reported = []
        a.on_correction = lambda typed, corrected: reported.append((typed, corrected))
        for ch in "das ist nciht gut ":
            ev = key_event(ch)
            screen._shift = ev.shift
            a._handle_key(ev)
            a._handle_key(key_event(ch, down=False))
        self.assertEqual(screen.text, "das ist nicht gut ")
        self.assertEqual(reported, [("nciht", "nicht")])

    def test_dictionary_action_runs_in_worker_thread(self):
        values = dict(DEFAULTS, enabled=True)
        a = TypingAssistant(engine(), values.get, listener=lambda k, p: None, inject=FakeScreen().inject)
        a.alive = True
        future = a.request_word_action("add", "Morafeld")
        item = a.queue.get_nowait()
        self.assertEqual(item[0], "word")
        a._dispatch(*item)
        self.assertIn("Morafeld", future.result(timeout=1))
        future = a.request_word_action("remove", "Morafeld")
        a._dispatch(*a.queue.get_nowait())
        self.assertNotIn("Morafeld", future.result(timeout=1))
        self.assertIsNotNone(a.request_word_action("explode", "x").exception(timeout=1))


class WorkspaceCorrections(UiCase):
    def test_keep_rows_on_top_and_alt_digits_kept(self):
        def body(ui):
            ui.uncertainty.note_correction("kinderen", "Kindern")
            ui._open_mode("search")
            self.assertEqual(ui.items[0].action, "keep:kinderen")
            self.assertEqual(ui.items[1].action, "tool:snippets")
            self.assertEqual(ui._shortcut_rows()[0], 1)
            completed = Future()
            completed.set_result(("kinderen",))
            requests = []
            ui.uncertainty.action = lambda op, word: requests.append((op, word)) or completed
            ui.selected = 0
            ui._activate_selected()
            ui._await_word_action()
            self.assertEqual(requests, [("add", "kinderen")])
            self.assertEqual(ui.uncertainty.recent_corrections(), [])
            self.assertEqual(ui.items[0].action, "tool:snippets")
            self.assertIn("kinderen", ui._feedback_text or ui.notice or ui.footer.cget("text"))
        self.drive(body)


if __name__ == "__main__":
    unittest.main()
