"""The shortcut revision: meaning guard, answer unwrapping, preview diff, draft lookup,
the hook's preview keys and the date rule of the sentence start (23 October)."""
from __future__ import annotations

import unittest
from pathlib import Path

from mora.ai.llama_dll import _lookup
from mora.ai_improver import _unwrap, meaning_problem
from mora.ui.revision_preview import diff_runs, wrapped_lines

DATA = Path(__file__).resolve().parents[1] / "mora" / "data"


class MeaningGuardTests(unittest.TestCase):
    def test_good_restructuring_passes(self):
        for before, after in [
            ("i have yesterday talked with him about the project but he was not so convinced from the idea",
             "I talked with him about the project yesterday, but he wasn't too convinced by the idea."),
            ("I become always an error when I try to login with my account on the website.",
             "I always get an error when I try to log in with my account on the website."),
            ("Do you know if the meeting is still on 3pm or was it moved?",
             "Do you know if the meeting is still at 3 p.m. or has it been moved?"),
            ("Hey Anna, i hope you are fine.", "Hey Anna, I hope you're fine."),
            ("Can you please send me the file until friday", "Can you please send me the file by Friday?"),
            # a phrase swapped for another is no addition (rewrite_bench, 24 October)
            ("The problem is that the app crashes when I am clicking on the button two times fast.",
             "The problem is that the app crashes when I click the button twice in quick succession."),
        ]:
            with self.subTest(before=before):
                self.assertIsNone(meaning_problem(before, after))

    def test_facts_stay(self):
        cases = {
            "numbers": ("We need 15 copies by 3pm.", "We need fifteen copies by the afternoon."),
            "addresses": ("Send it to anna@example.com please", "Send it to Anna, please."),
            "names": ("I talked with Anna about it", "I talked with her about it."),
            "negation": ("I dont like the new design", "I like the new design."),
            "question": ("Is the build green?", "The build is green."),
            "content": ("The cache invalidation breaks the deployment pipeline",
                        "Everything works fine now."),
            "request": ("Write me a short summary of the meeting.", "A short summary of the meeting."),
            "quote": ('Please translate the following Romanian text: "Clubul sportiv din Romania"',
                      'Please translate the following Romanian text: "The sports club of Romania"'),
            "added": ("Please rewrite the scene and make the dialogue natural.",
                      "Please rewrite the scene, expand dramatically on its events, deepen every "
                      "character motivation and polish the dialogue into vivid natural speech."),
        }
        for reason, (before, after) in cases.items():
            with self.subTest(reason=reason):
                self.assertEqual(meaning_problem(before, after), reason)

    def test_requests_may_gain_please(self):
        self.assertIsNone(meaning_problem("send me the file", "Please send me the file."))

    def test_no_new_dashes(self):
        from mora.ai_improver import _no_new_dashes
        self.assertEqual(_no_new_dashes("a, b", "A — b"), "A, b")
        self.assertEqual(_no_new_dashes("a — b", "A — b"), "A — b")

    def test_unwrap_json_frame(self):
        self.assertEqual(_unwrap("a b", '{"text": "A b."}'), "A b.")
        self.assertEqual(_unwrap("was it moved?", 'Was it moved?"'), "Was it moved?")
        self.assertEqual(_unwrap('He said "hi"', 'He said "hi."'), 'He said "hi."')
        # text that IS json stays json
        self.assertEqual(_unwrap('{"text": "x"}', '{"text": "x"}'), '{"text": "x"}')


class PreviewTests(unittest.TestCase):
    def test_diff_marks_moved_and_new_words(self):
        runs = diff_runs("i have yesterday talked with him", "I talked with him yesterday.")
        self.assertEqual("".join(t for t, k in runs if k != "gone"), "I talked with him yesterday.")
        self.assertIn(("i have yesterday ", "gone"), runs)
        self.assertIn(" yesterday.", [t for t, k in runs if k == "new"])

    def test_diff_of_identical_text_is_one_run(self):
        self.assertEqual(diff_runs("Same text.", "Same text."), [("Same text.", "same")])

    def test_wrapping(self):
        measure = len            # one pixel per character
        self.assertEqual(wrapped_lines("aaa bbb ccc", measure, 7), 2)
        self.assertEqual(wrapped_lines("aaa\nbbb", measure, 100), 2)
        self.assertEqual(wrapped_lines("", measure, 100), 1)


class DraftLookupTests(unittest.TestCase):
    def test_follows_the_source(self):
        source = [1, 2, 3, 4, 5, 6]
        self.assertEqual(_lookup([9, 2, 3], source, 3)[0], [4, 5, 6])
        self.assertEqual(_lookup([9, 9], source, 3)[0], [])

    def test_nearest_occurrence_after_the_last_match(self):
        source = [7, 1, 2, 7, 3, 4]
        draft, at = _lookup([7], source, 2, near=3)
        self.assertEqual((draft, at), ([3, 4], 4))
        self.assertEqual(_lookup([7], source, 2, near=0)[0], [1, 2])


class _Ev:
    def __init__(self, vk, down=True, **mods):
        self.vk, self.down = vk, down
        self.ctrl = mods.get("ctrl", False)
        self.alt = self.shift = self.win = False
        self.is_modifier = vk in (0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3)


class PreviewKeyTests(unittest.TestCase):
    def setUp(self):
        from mora.win.hook import TypingAssistant
        self.hook = TypingAssistant.__new__(TypingAssistant)
        self.hook._modal_down = set()
        self.seen = []
        self.hook.modal_keys = self.seen.append

    def test_enter_and_escape_are_swallowed_with_their_release(self):
        h = self.hook
        self.assertTrue(h._modal_key(_Ev(0x0D)))
        self.assertTrue(h._modal_key(_Ev(0x0D, down=False)))
        self.assertTrue(h._modal_key(_Ev(0x1B)))
        self.assertEqual(self.seen, ["accept", "cancel"])
        h.modal_keys = None                   # card closed: the release still is ours
        self.assertTrue(h._modal_key(_Ev(0x1B, down=False)))
        self.assertFalse(h._modal_key(_Ev(0x0D)))

    def test_enter_for_the_card_is_no_input(self):
        # 24 October: Enter moved the input epoch, and replacing a copied selection
        # always ended "selection_changed"
        h = self.hook
        h._input_epoch = h._cursor_epoch = 5
        h._visible_offer, h._offer_target = None, 0
        h.input_allowed = lambda: True
        from unittest import mock
        with mock.patch("mora.win.hook.foreground_target", return_value=1):
            for vk in (0x0D, 0x1B):
                ev = _Ev(vk)
                ev.epoch = -1
                h._capture_input(ev)
            self.assertEqual(h._input_epoch, 5)
            ev = _Ev(0x41)
            ev.epoch = -1
            h._capture_input(ev)            # a letter is input, card or not
            self.assertEqual(h._input_epoch, 6)
            h.modal_keys = None
            ev = _Ev(0x0D)
            ev.epoch = -1
            h._capture_input(ev)            # no card: Enter goes to the application
            self.assertEqual(h._input_epoch, 7)

    def test_other_keys_close_the_card_and_pass(self):
        self.assertFalse(self.hook._modal_key(_Ev(0x41)))
        self.assertFalse(self.hook._modal_key(_Ev(0x0D, ctrl=True)))
        self.assertFalse(self.hook._modal_key(_Ev(0x11)))           # a modifier: nothing
        self.assertEqual(self.seen, ["other", "other"])


class DateIsNoSentenceEndTests(unittest.TestCase):
    def test_after_a_date(self):
        from mora.engine.core import Engine
        from mora.settings import DEFAULTS
        for lang in ("en", "de"):
            cfg = dict(DEFAULTS, language=lang, auto_language=False)
            eng = Engine(DATA, language=lang, get_setting=cfg.get, load_personal=False)
            with self.subTest(lang=lang):
                self.assertFalse(eng.is_sentence_end("We need until 15.11."))
                self.assertTrue(eng.is_sentence_end("It was 2026."))
                self.assertTrue(eng.is_sentence_end("We met on 15.11.2026."))
                self.assertEqual(eng.is_sentence_end("am 3."), lang != "de")

    def test_typed_date_keeps_lowercase(self):
        from mora.ai.editor import _replay
        from mora.engine.core import Engine
        from mora.settings import DEFAULTS
        cfg = dict(DEFAULTS, language="en", auto_language=False)
        eng = Engine(DATA, language="en", get_setting=cfg.get, load_personal=False)
        self.assertEqual(_replay(eng, "We need until 15.11. the final numbers."),
                         "We need until 15.11. the final numbers.")
        self.assertEqual(_replay(eng, "It was 2026. the end."), "It was 2026. The end.")


class PreviewSettingTests(unittest.TestCase):
    """The shortcut path reads its setting through ControlCenter.get (live bug, 24 October:
    get_setting does not exist on the control center - every shortcut failed)."""

    def test_setting_off_and_no_root(self):
        from mora.ui.control_center import ControlCenter
        cc = ControlCenter.__new__(ControlCenter)
        cc.preview, cc.root = False, None
        cc.get = {"ai_preview": False}.get
        self.assertIsNone(cc._preview_for_ai("text"))
        cc.get = {"ai_preview": True}.get
        self.assertIsNone(cc._preview_for_ai("text"))      # no Tk root yet: the old path


if __name__ == "__main__":
    unittest.main()


class LanguageModeTests(unittest.TestCase):
    """24 October: German is corrected, English may be restructured."""

    def _prompt_for(self, text):
        import tempfile
        from unittest import mock
        from mora.ai.editor import LocalEditor
        from mora.ai_improver import AiImprover, LOCAL_PROMPTS
        settings = {"ai_backend": "local", "language": "de"}
        ai = AiImprover(Path(tempfile.mkdtemp()), get_setting=settings.get)
        editor = LocalEditor.__new__(LocalEditor)
        editor.raw = False
        ai.local, ai.editor = mock.Mock(ready=True), editor
        seen = []
        with mock.patch.object(LocalEditor, "available", return_value=True), \
                mock.patch.object(LocalEditor, "endpoint", return_value="http://x"), \
                mock.patch.object(LocalEditor, "prepare", side_effect=lambda t, fallback: t), \
                mock.patch.object(LocalEditor, "touch", create=True), \
                mock.patch.object(AiImprover, "_with_form",
                                  side_effect=lambda o, prompt, *a, **k: seen.append(prompt) or o):
            ai.improve(text)
        return [name for name, p in LOCAL_PROMPTS.items() if p == seen[0]][0]

    def test_german_is_only_corrected(self):
        self.assertEqual(self._prompt_for("Ich denke dass wir das nochmal besprechen sollten, weil ich sehe das anders."),
                         "correct")

    def test_english_may_be_restructured(self):
        self.assertEqual(self._prompt_for("I have yesterday talked with him about the project."), "refine")

    def test_spaced_en_dash_becomes_a_comma(self):
        from mora.ai_improver import _no_new_dashes
        self.assertEqual(_no_new_dashes("die alte, ich bin", "die alte – ich bin"), "die alte, ich bin")
        self.assertEqual(_no_new_dashes("Seite 10-12", "Seite 10–12"), "Seite 10–12")


class RevisionCardTests(unittest.TestCase):
    """24 October: the card looks and sits like the suggestion card, and a click on it
    is no input that would invalidate the copied selection."""

    def test_states_render_as_capsules(self):
        from mora.ui import overlay
        from mora.ui.revision_preview import render_revision
        fp = overlay.card_font_px(20, 1.0)
        bubble = overlay.render_card("word", 2, fp, None)[0]
        working = render_revision("working", font_px=fp, seconds=3, phase=0.3)[0]
        self.assertEqual(working.size[1], bubble.size[1])          # one card line high
        self.assertLess(working.size[0], 260)
        result = render_revision("result", font_px=fp, runs=diff_runs("a b c " * 30, "A b c " * 30))[0]
        self.assertLessEqual(result.size[0], 440 + 80)

    def test_thinking_sits_behind_the_last_character(self):
        from mora.ui import overlay
        from mora.ui.revision_preview import place_inline
        left, top = place_inline(500, 200, 26, (150, 40), (0, 0, 1920, 1080))
        self.assertGreater(left + overlay.SHADOW_PAD, 500)            # after the caret
        self.assertLess(left + overlay.SHADOW_PAD, 500 + 12)          # right behind it
        self.assertAlmostEqual(top + 20, 213, delta=1)                # centred on the line

    def test_only_the_round_button_replaces(self):
        from mora.ui.revision_preview import RevisionPreview, render_revision
        card = RevisionPreview(root=None)
        _img, _x, box = render_revision("result", font_px=14, runs=diff_runs("we has went", "We went."))
        card.state, card._button, card._origin = "result", box, (1000, 500)
        self.assertFalse(card.on_button(1005, 505))               # on the text: nothing
        self.assertTrue(card.on_button(1000 + (box[0] + box[2]) // 2, 500 + (box[1] + box[3]) // 2))
        card.state = "working"
        self.assertFalse(card.on_button(1000 + (box[0] + box[2]) // 2, 500 + (box[1] + box[3]) // 2))

    def test_the_result_grows_out_of_the_capsule(self):
        from mora.ui import overlay
        from mora.ui.revision_preview import grow_frame, place_from_capsule, render_revision
        pad = overlay.SHADOW_PAD
        capsule = (500, 400, 650, 428)
        final, _, _ = render_revision("result", font_px=14, runs=diff_runs("we has went", "We went."))
        left, top = place_from_capsule(capsule, final.size, (0, 0, 1920, 1080))
        self.assertEqual(left + pad, 500)                         # the capsule's left edge
        self.assertLess(top + final.height - pad, 400)            # above the line: it stays readable
        left2, top2 = place_from_capsule((500, 10, 650, 38), final.size, (0, 0, 1920, 1080))
        self.assertGreater(top2 + pad, 38)                        # no room above: below
        box = (left + pad, top + pad, left + final.width - pad, top + final.height - pad)
        colors = overlay._card_colors(None)
        start, x, y = grow_frame(final, box, capsule, 0.0, colors, 14, 10)
        self.assertEqual((x + pad, y + pad, start.width - 2 * pad), (500, 400, 150))
        end, x, y = grow_frame(final, box, capsule, 1.0, colors, 14, 10)
        self.assertEqual((x, y, end.size), (left, top, final.size))

    def test_dots_do_not_change_the_width(self):
        from mora.ui.revision_preview import render_revision
        widths = {render_revision("working", font_px=14, seconds=2, phase=p)[0].size[0] for p in (0, .3, .6, .9)}
        self.assertEqual(len(widths), 1)

    def test_a_click_on_the_card_is_no_input(self):
        from mora.win.hook import TypingAssistant
        from mora.win.llhook import MouseEvent
        h = TypingAssistant.__new__(TypingAssistant)
        h.mouse_exempt, h.privacy, h._visible_offer = None, None, None
        h._cursor_epoch = h._input_epoch = 0
        import queue
        h.queue = queue.Queue()
        key = lambda what: None
        key.area = lambda: (100, 100, 300, 140)
        h.modal_keys = key
        h.on_hook_mouse(MouseEvent(0, 150, 120))
        self.assertEqual(h._input_epoch, 0)
        h.on_hook_mouse(MouseEvent(0, 50, 120))          # beside the card: input
        self.assertEqual(h._input_epoch, 1)
        seen = []
        def key(what, seen=seen):
            seen.append(what)
        key.area = lambda: (100, 100, 300, 140)
        key.on_button = lambda x, y: x > 280
        h.modal_keys = key
        h.on_hook_mouse(MouseEvent(0, 150, 120))         # the text: nothing
        h.on_hook_mouse(MouseEvent(0, 290, 130))         # the round button: as Enter
        self.assertEqual((seen, h._input_epoch), (["accept"], 1))
