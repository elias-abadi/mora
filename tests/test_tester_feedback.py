'Alpha tester feedback from 23 September 2026: profile cleanup, configurable calculator and snippet shortcuts, and visible calculation progress. No real typing is required.'
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from mora import shortcuts
from mora.calculator import CalculatorError, calculate_selection
from mora.win.llhook import KeyEvent
from mora.engine.personal import PersonalModel
from mora.snippets import SnippetError, SnippetStore


class _Lexicon:
    'The cleanup fixture answers only whether a language knows a word.'

    def __init__(self, words):
        self.words = {w.lower() for w in words}
        self.personal = Mock()
        self.personal.is_known.return_value = False

    def base_forms(self, key):
        return ((key, -5.0),) if key.lower() in self.words else ()

    def is_known(self, key):
        return key.lower() in self.words


def _profile(path, data, words=("werden", "how", "schreibt", "moral", "mora", "autofill")):
    path.write_text(json.dumps(data), encoding="utf-8")
    return PersonalModel(_Lexicon(words), path)


class LearnedTypos(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.path = Path(self._dir.name) / "personal_de.json"

    def tearDown(self):
        self._dir.cleanup()

    def test_undo_of_a_typo_is_forgotten(self):
        p = _profile(self.path, {
            "counts": {"werdeb": 0.86, "hwo": 2.4, "das": 50.0},
            "undo": {"werdeb\twerden": 1.0, "hwo\thow": 2.0},
        })
        self.assertNotIn("werdeb", p.counts)
        self.assertNotIn("werdeb\twerden", p.undo)
        # Two undos learned "hwo" (threshold 1.5). Retain any excess evidence while reducing it
        # below the learned-word threshold.
        self.assertAlmostEqual(p.counts["hwo"], 0.4)
        self.assertEqual(p.counts["das"], 50.0)
        self.assertAlmostEqual(p.total, 50.4)

    def test_casing_and_known_words_are_kept(self):
        p = _profile(self.path, {
            "counts": {"schreibt": 3.0, "moral": 1.0},
            "undo": {"schreibt\tSchreibt": 1.0, "moral\tMora": 1.0, "\t,": 2.0},
        })
        self.assertEqual(p.counts, {"schreibt": 3.0, "moral": 1.0})
        self.assertEqual(len(p.undo), 3)

    def test_words_added_by_the_user_are_kept(self):
        p = _profile(self.path, {
            "counts": {"Pullrequest": 2.0},
            "undo": {"Pullrequest\tPull request": 1.0},
            "dictionary": ["Pullrequest"],
        }, words=("pull", "request"))
        self.assertEqual(p.counts["Pullrequest"], 2.0)

    def test_cleanup_runs_only_once(self):
        p = _profile(self.path, {"counts": {"werdeb": 3.0},
                                "undo": {"werdeb\twerden": 1.0}})
        self.assertAlmostEqual(p.counts["werdeb"], 2.0)
        p.save()
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertIn(PersonalModel.BACKSPACE, saved["bereinigt"])
        # A deliberate new Ctrl+Z after cleanup counts as fresh evidence.
        saved["undo"] = {"werdeb\twerden": 1.0}
        self.path.write_text(json.dumps(saved), encoding="utf-8")
        again = PersonalModel(_Lexicon(("werden",)), self.path)
        self.assertAlmostEqual(again.counts["werdeb"], 2.0)
        self.assertIn("werdeb\twerden", again.undo)


class CalculateInSelection(unittest.TestCase):
    CASES = {
        "12*3,5": "12*3,5 = 42",
        "12 * 3 =": "12 * 3 = 36",
        "12 * 3 = 35": "12 * 3 = 36",
        "200 + 10%": "200 + 10% = 220",
        "12 € + 3,50 €": "12 € + 3,50 € = 15,50 €",
        "$12 + $3.5": "$12 + $3.5 = $15.50",
        "12\n15\n7": "12\n15\n7\n= 34",
        "12 15 7": "12 15 7 = 34",
        "84 : 4": "84 : 4 = 21",
        "12.5*2": "12.5*2 = 25",
        "3 x 4 ": "3 x 4 = 12 ",
        "(2+3)*4\n": "(2+3)*4 = 20\n",
        "1.250,50 + 1": "1.250,50 + 1 = 1251,5",
        "1,250.50 + 1": "1,250.50 + 1 = 1251.5",
        "-5 + 2": "-5 + 2 = -3",
    }

    def test_expression_and_result_are_in_the_text(self):
        for selection, expected in self.CASES.items():
            with self.subTest(selection=selection):
                self.assertEqual(calculate_selection(selection), expected)

    def test_without_expression_there_is_a_readable_message(self):
        for selection in ("Hallo", "", "   ", "1/0", "12 € + 3 $", "10% + 5"):
            with self.subTest(selection=selection):
                with self.assertRaises(CalculatorError):
                    calculate_selection(selection)

    def test_shortcut_has_default_and_can_be_disabled(self):
        self.assertEqual(shortcuts.label("calc_hotkey", None), "Ctrl+Shift+F7")
        self.assertTrue(shortcuts.valid_value("calc_hotkey", "off"))
        self.assertIsNone(shortcuts.resolve("calc_hotkey", "off"))
        attested = [shortcuts.resolve(k, None) for k in shortcuts.HOTKEY_KEYS]
        self.assertEqual(len(attested), len(set(attested)), "zwei Aktionen auf einem Kuerzel")


def _key_cap(vk, down=True, ctrl=False, alt=False, shift=False, win=False):
    return KeyEvent(vk=vk, scan=0, down=down, extended=False, shift=shift, ctrl=ctrl,
                    alt=alt, win=win, caps=False, time_ms=0)


class SnippetShortcuts(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.path = Path(self._dir.name) / "snippets.json"
        self.shortcut = shortcuts.capture(0x31, ctrl=True, shift=True)     # Ctrl+Shift+1

    def tearDown(self):
        self._dir.cleanup()

    def test_shortcut_is_saved_and_reported(self):
        store = SnippetStore(self.path)
        s = store.add("Gruss", "mfg", "Viele Gruesse\nEli", hotkey=self.shortcut)
        again = SnippetStore(self.path)
        self.assertEqual(again.get(s.id).hotkey, self.shortcut)
        self.assertEqual(again.hotkey_bindings(),
                         {shortcuts.Shortcut(0x31, ctrl=True, shift=True): s.id})

    def test_shortcut_belongs_to_one_snippet(self):
        store = SnippetStore(self.path)
        store.add("Eins", "a1", "eins", hotkey=self.shortcut)
        with self.assertRaises(SnippetError):
            store.add("Zwei", "a2", "zwei", hotkey=self.shortcut)
        ambiguous = store.add("Zwei", "a2", "zwei")
        with self.assertRaises(SnippetError):
            store.update(ambiguous.id, hotkey=self.shortcut)
        self.assertEqual(store.update(ambiguous.id, hotkey="").hotkey, "")

    def test_broken_shortcut_only_loses_the_shortcut(self):
        self.path.write_text(json.dumps({"version": 1, "snippets": [
            {"id": "x", "name": "N", "abbr": "n", "text": "t", "hotkey": "custom:zz"}]}),
            encoding="utf-8")
        store = SnippetStore(self.path)
        self.assertIsNone(store.load_error)
        self.assertEqual(store.get("x").hotkey, "")

    def test_app_shortcuts_and_altgr_are_not_allowed(self):
        S = shortcuts.Shortcut
        self.assertIsNotNone(shortcuts.snippet_gesture_problem(S(0x43, ctrl=True)))        # Ctrl+C
        self.assertIsNotNone(shortcuts.snippet_gesture_problem(S(0x51, ctrl=True, alt=True)))  # @
        self.assertIsNotNone(shortcuts.snippet_gesture_problem(S(0x41)))                   # a
        self.assertIsNone(shortcuts.snippet_gesture_problem(S(0x31, ctrl=True, shift=True)))
        self.assertIsNone(shortcuts.snippet_gesture_problem(S(0x75)))                      # F6
        self.assertIsNone(shortcuts.snippet_gesture_problem(S(0x31, win=True, alt=True)))

    def test_hook_swallows_shortcut_once_and_reports_snippet(self):
        from mora.win.hook import TypingAssistant
        events = []
        app = TypingAssistant(Mock(), lambda _k: False,
                              listener=lambda kind, value: events.append((kind, value)))
        app.snippet_bindings = {shortcuts.Shortcut(0x31, ctrl=True, shift=True): "abc"}
        with patch("mora.win.hook.foreground_target", return_value=7):
            self.assertTrue(app.on_hook_key(_key_cap(0x31, ctrl=True, shift=True)))
            self.assertTrue(app.on_hook_key(_key_cap(0x31, ctrl=True, shift=True)))  # repeat
            self.assertTrue(app.on_hook_key(_key_cap(0x31, down=False)))
            # Without Shift this is a different shortcut that belongs to the application.
            self.assertFalse(app.on_hook_key(_key_cap(0x31, ctrl=True)))
            while not app.queue.empty():
                app._run_once()
        self.assertEqual(events.count(("hotkey", ("snippet", "abc", 7))), 1)
        self.assertNotIn("snippet", app._hotkeys_down)

    def test_hook_reports_calculator_shortcut(self):
        from mora.win.hook import TypingAssistant
        events = []
        app = TypingAssistant(Mock(), lambda _k: False,
                              listener=lambda kind, value: events.append((kind, value)))
        with patch("mora.win.hook.foreground_target", return_value=7):
            self.assertTrue(app.on_hook_key(_key_cap(0x76, ctrl=True, shift=True)))
            self.assertTrue(app.on_hook_key(_key_cap(0x76, down=False)))
            while not app.queue.empty():
                app._run_once()
        self.assertEqual(events.count(("hotkey", "calc")), 1)

    def test_insert_types_without_deleting(self):
        'Use Ctrl+V since typed blocks were garbled in Notepad (25 September 2026).'
        from mora.win.hook import TypingAssistant, VK_BACK, VK_V
        sent = []
        app = TypingAssistant(Mock(), lambda _k: False, inject=lambda b: sent.append(b) or True)
        with patch("mora.win.hook.foreground_target", return_value=7), \
             patch("mora.win.hook.modifier_held", return_value=False), \
             patch("mora.win.clipboard_win.save_clipboard", return_value=None), \
             patch("mora.win.clipboard_win.set_text", return_value=5) as clipboard:
            result = app.request_typing('"Das ist ein Test"', 7)
            app._run_once()
        self.assertEqual(result.result(timeout=1), "sent")
        clipboard.assert_called_once_with('"Das ist ein Test"')
        keys = [e.ki.wVk for block in sent for e in block]
        self.assertNotIn(VK_BACK, keys)
        self.assertIn(VK_V, keys)

    def test_multiline_goes_through_clipboard(self):
        'A line break sent as a key could submit a chat message; paste multiline content instead.'
        from mora.win.hook import TypingAssistant, VK_V
        sent = []
        app = TypingAssistant(Mock(), lambda _k: False, inject=lambda b: sent.append(b) or True)
        with patch("mora.win.hook.foreground_target", return_value=7), \
             patch("mora.win.hook.modifier_held", return_value=False), \
             patch("mora.win.clipboard_win.save_clipboard", return_value=None), \
             patch("mora.win.clipboard_win.set_text", return_value=5) as clipboard:
            result = app.request_typing("Viele Gruesse\nEli", 7)
            app._run_once()
        self.assertEqual(result.result(timeout=1), "sent")
        clipboard.assert_called_once_with("Viele Gruesse\nEli")
        self.assertIn(VK_V, [e.ki.wVk for e in sent[0]])

    def test_other_window_in_front_means_no_typing(self):
        from mora.win.hook import TypingAssistant
        sent = []
        app = TypingAssistant(Mock(), lambda _k: False, inject=lambda b: sent.append(b) or True)
        with patch("mora.win.hook.foreground_target", return_value=8):
            result = app.request_typing("Hallo", 7)
            app._run_once()
        self.assertEqual(result.result(timeout=1), "stale")
        self.assertEqual(sent, [])


class CalculateInIsland(unittest.TestCase):
    'Selection calculation shows reliable progress in the notch.'

    def _live(self):
        from mora.ui.notch_live import Live
        self.clock = [100.0]
        return Live(clock=lambda: self.clock[0])

    def test_calculation_starts_even_while_typing(self):
        live = self._live()
        live.key_cap()
        live.calc_start()
        picture = live.display()
        self.assertEqual((picture.kind, picture.running), ("calc", True))

    def test_result_follows_and_stays_while_typing(self):
        live = self._live()
        live.calc_start()
        live.display()
        live.calc_end("42", "12×3,5")
        picture = live.display()
        self.assertEqual((picture.kind, picture.text, picture.beside, picture.running), ("calc", "42", "12×3,5", False))
        self.clock[0] += 1.0
        live.key_cap()
        self.assertEqual(live.display(), picture)
        self.clock[0] += live.DURATION_AI
        self.assertIsNone(live.display())

    def test_calculation_does_not_replace_running_ai(self):
        live = self._live()
        live.ai_start("Improving")
        live.calc_cancel()
        self.assertEqual(live.display().kind, "ai")

    def test_glyphs_and_font(self):
        from mora.ui import notch_render as R
        from mora.ui.notch_live import Display
        run = Display(kind="calc", text="Calculating", running=True)
        done = Display(kind="calc", text="42", beside="12×3,5")
        errors = Display(kind="calc", text="No calculation", ok=False)
        self.assertEqual(R.char_kind(run), "calc")
        self.assertEqual(R.char_kind(done), "gleich")
        self.assertEqual(R.char_kind(errors), "fehler")
        self.assertEqual([s.text for s in R._pieces(done)], ["12×3,5 =  ", "42"])
        # The glyph moves: two phases must yield different images.
        a, b = R._calc_mask(28, 0.0), R._calc_mask(28, 0.25)
        self.assertNotEqual(a.tobytes(), b.tobytes())
        from mora.ui.appearance import LIGHT
        for picture in (run, done, errors):
            R.draw(picture, LIGHT, "#FF00FE", lambda v: v, pulse=5)


class _Root:
    'A Tk-free scheduler records callbacks and runs them on demand.'

    def __init__(self):
        self.plan = []

    def after(self, ms, f):
        self.plan.append((ms, f))

    def all_values(self):
        while self.plan:
            self.plan.pop(0)[1]()


class CalculationThroughUi(unittest.TestCase):
    def _cc(self, selection, replaced="sent"):
        from mora.ui.control_center import ControlCenter
        from mora.ui.notch_live import Live
        cc = ControlCenter.__new__(ControlCenter)
        cc.root = _Root()
        cc.live = Live()
        cc._ai_busy = cc._translate_busy = False
        cc._target = Mock(reason="")
        cc.selection_text = lambda target: selection
        cc.inserted = []
        cc.on_replace_selection = lambda text, target: cc.inserted.append(text) or replaced
        cc._tool_enabled = lambda name: True
        cc._live_enabled = lambda: True
        cc._live_tick = lambda: None
        cc._hotkey_label = lambda key: "Ctrl+Shift+F7"
        cc.copied = []
        cc._copy = lambda text, note: cc.copied.append(text) or True
        cc.get = lambda key: None
        return cc

    def test_animation_then_calculation_then_result(self):
        cc = self._cc("12*3,5")
        with patch("mora.ui.control_center.time.monotonic", return_value=50.0):
            cc._start_calc_selection()
            self.assertEqual(cc.live.display().running, True)
            self.assertEqual(cc.inserted, [], "the notch expands first")
            self.assertEqual(cc.root.plan[0][0], cc.CALC_LEAD_MS)
            cc.root.plan.pop(0)[1]()
        self.assertEqual(cc.inserted, ["12*3,5 = 42"])
        # Show the result after the minimum animation duration.
        self.assertEqual(cc.live.display().running, True)
        self.assertEqual(cc.root.plan[0][0], round(cc.CALC_MIN_S * 1000))
        cc.root.all_values()
        picture = cc.live.display()
        self.assertEqual((picture.text, picture.beside, picture.ok), ("42", "12×3,5", True))

    def test_without_expression_island_shows_reason(self):
        cc = self._cc("Hallo Welt")
        cc._start_calc_selection()
        cc.root.all_values()
        picture = cc.live.display()
        self.assertEqual((picture.text, picture.ok, picture.running), ("No calculation", False, False))
        self.assertEqual(cc.inserted, [])

    def test_without_selection_island_does_not_hang(self):
        cc = self._cc(None)
        cc._start_calc_selection()
        cc.root.all_values()
        self.assertEqual(cc.live.display().text, "Select text first")

    def test_replace_fails_result_is_on_clipboard(self):
        cc = self._cc("84 : 4", replaced="selection_changed")
        cc._start_calc_selection()
        cc.root.all_values()
        picture = cc.live.display()
        self.assertEqual((picture.text, picture.key_cap), ("= 21", "Ctrl+V"))
        self.assertEqual(cc.copied, ["21"])

    def test_replace_raises_result_is_on_clipboard(self):
        cc = self._cc("12*3")

        def broken(text, target):
            raise RuntimeError("window closed")
        cc.on_replace_selection = broken
        with patch("mora.ui.control_center.logging"):
            cc._start_calc_selection()
            cc.root.all_values()
        picture = cc.live.display()
        self.assertEqual((picture.running, picture.key_cap), (False, "Ctrl+V"))
        self.assertEqual(cc.copied, ["36"])

    def test_exception_ends_the_animation(self):
        cc = self._cc("12*3")
        with patch("mora.calculator.calculate_selection", side_effect=RuntimeError("unerwartet")), \
             patch("mora.ui.control_center.logging"):
            cc._start_calc_selection()
            cc.root.all_values()
        picture = cc.live.display()
        self.assertFalse(picture.running)
        self.assertFalse(picture.ok)
        self.assertEqual(cc.inserted, [])

    def test_long_expression_is_shortened_at_the_front(self):
        cc = self._cc("1+2+3+4+5+6+7+8+9+10+11+12+13+14+15")
        cc._start_calc_selection()
        cc.root.all_values()
        picture = cc.live.display()
        self.assertEqual(picture.text, "120")
        self.assertTrue(picture.beside.startswith("…"))
        self.assertLessEqual(len(picture.beside), cc.CALCULATION_CHARS)

    def test_running_ai_keeps_the_island(self):
        cc = self._cc("2*3")
        cc._ai_busy = True
        cc.live.ai_start("Improving")
        cc._start_calc_selection()
        cc.root.all_values()
        self.assertEqual(cc.inserted, ["2*3 = 6"])
        self.assertEqual(cc.live.display().kind, "ai")


if __name__ == "__main__":
    unittest.main()
