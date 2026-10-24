'Expandable tools UI: handle, toolbar, workspace, snippet editor and settings. Each UI test uses disposable settings and closes its own Tk window.'
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

from mora.ui import screens
from mora.ui.control_center import DOT, MODES, PANEL_W, CALC_W, ROWS, ControlCenter, INSERT_OUTCOMES
from mora.settings import DEFAULTS
from mora.snippets import SnippetStore


def event(x=0, y=0):
    return types.SimpleNamespace(x_root=x, y_root=y, x=0, y=0, delta=0)


class UiCase(unittest.TestCase):
    'Run a test body inside its own active window, then close it.'

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.values = dict(DEFAULTS)
        self.values["start_with_windows"] = False
        self.changes = []
        self.languages = []

    def change(self, key, value):
        self.changes.append((key, value))
        self.values[key] = value

    def drive(self, body, **kwargs):
        failures = []
        executed = []
        case = self

        class Probe(ControlCenter):
            def _poll(self):
                executed.append(True)
                try:
                    body(self)
                except Exception as exc:              # noqa: BLE001 - propagate to the test
                    failures.append(exc)
                finally:
                    self.root.destroy()

        access = kwargs.pop("access_mode", "context")
        panel = Probe(self.values.get, self.change, self.languages.append,
                      base_dir=self.dir, **kwargs)
        # The UI offers island or keyboard-only access. Legacy context/edge tests still exercise
        # their original access mode.
        panel.ui.set("access_mode", access)
        with patch('mora.win.app_lifecycle.starts_with_windows', lambda: case.values['start_with_windows']), \
             patch('mora.win.app_lifecycle.set_start_with_windows', lambda v: case.change('start_with_windows', v)):
            panel._run()
        if failures:
            raise failures[0]
        self.assertTrue(executed, "UI initialization failed before the test could run")
        return panel


class TestStages(UiCase):
    def test_dot_is_small_and_expands_to_bar(self):
        seen = {}

        def body(ui):
            seen["dot"] = ui._size()
            self.assertEqual(ui.stage, "dot")
            self.assertEqual(ui._size(), (ui.p(DOT), ui.p(DOT)))
            # A click without movement expands the toolbar.
            ui._press(event(500, 500))
            ui._release(event(500, 500))
            self.assertEqual(ui.stage, "bar")
            seen["bar"] = ui._size()
            self.assertLessEqual(seen["bar"][1], ui.p(DOT + 12), "the toolbar remains flat")
            # Click the handle to collapse again.
            ui._press(event(500, 500))
            ui._release(event(500, 500))
            self.assertEqual(ui.stage, "dot")

        self.drive(body)
        self.assertLessEqual(seen["dot"][0], 26, "the dot must stay small")
        self.assertGreater(seen["bar"][0], seen["dot"][0])

    def test_each_bar_icon_opens_its_section(self):
        def body(ui):
            for mode in MODES:
                ui._open_mode(mode)
                self.assertEqual(ui.stage, "panel")
                self.assertEqual(ui.mode, mode)
                self.assertEqual(ui._size()[0], ui.p(CALC_W if mode == "calc" else PANEL_W))
                self.assertIsNotNone(ui.entry)
                self.assertTrue(ui.items, mode)

        self.drive(body)

    def test_escape_collapses_and_app_keeps_running(self):
        def body(ui):
            ui._open_mode("search")
            ui.root.update_idletasks()
            ui._collapse()
            self.assertEqual(ui.stage, "dot")
            self.assertEqual(ui.root.state(), "normal", "the dot remains visible")
            self.assertEqual(ui._size(), (ui.p(DOT), ui.p(DOT)))
            self.assertTrue(ui.root.winfo_exists())

        self.drive(body)

    def test_tab_switches_section(self):
        def body(ui):
            ui._open_mode("snippets")
            ui._cycle_mode(1)
            self.assertEqual(ui.mode, "calc")
            ui._cycle_mode(-1)
            self.assertEqual(ui.mode, "snippets")
            self.assertEqual(ui._stop(ui._cycle_mode, 1), "break")

        self.drive(body)

    def test_dot_can_be_hidden_and_tray_stays(self):
        def body(ui):
            ui._change("bubble_visible", False)
            self.assertEqual(ui.root.state(), "withdrawn")
            self.assertFalse(ui.ui.get("bubble_visible"))
            # Opening through the tray still focuses the entry.
            ui.commands.put(("open", ""))
            ui.commands.get_nowait()
            ui._open_mode("search")
            self.assertEqual(ui.stage, "panel")

        self.drive(body)


class TestPlacementAndScale(UiCase):
    def test_field_stays_in_work_area(self):
        def body(ui):
            area = screens.work_area(0, 0)
            for spot in ((area.left + 4, area.top + 4), (area.right - 30, area.bottom - 30),
                         (area.right - 30, area.top + 4)):
                ui.pos = spot
                ui._open_mode("search")
                ui.root.update_idletasks()
                w, h = ui._size()
                x, y = ui.root.winfo_x(), ui.root.winfo_y()
                self.assertGreaterEqual(x, area.left, spot)
                self.assertGreaterEqual(y, area.top, spot)
                self.assertLessEqual(x + w, area.right, spot)
                self.assertLessEqual(y + h, area.bottom, spot)

        self.drive(body)

    def test_scale_follows_monitor(self):
        def body(ui):
            with patch('mora.ui.screens.dpi_scale', lambda *a: 1.5), \
                 patch('mora.ui.screens.work_area', lambda *a: screens.Rect(0, 0, 2560, 1400)):
                self.assertTrue(ui._apply_scale())
            self.assertAlmostEqual(ui.scale, 1.5, places=2)
            self.assertEqual(ui.p(DOT), round(DOT * 1.5))
            with patch('mora.ui.screens.dpi_scale', lambda *a: 2.0), \
                 patch('mora.ui.screens.work_area', lambda *a: screens.Rect(0, 0, 1024, 600)):
                ui._apply_scale()
                ui.stage = "panel"
                self.assertLessEqual(ui._size()[1], 600)

        self.drive(body)


class TestAtTheInput(UiCase):
    def test_dot_follows_resting_caret(self):
        caret = (400, 300, 20)

        def body(ui):
            ui.ui.set("bubble_follow", True)
            ui._caret = lambda: caret
            start = ui.pos
            ui._follow_caret()                 # First sighting: remember the location only.
            self.assertEqual(ui.pos, start, "caret movement does not reposition it")
            ui._follow_caret()
            ui._follow_caret()                 # still twice: now move
            x, y, height = caret
            self.assertGreater(ui.pos[0], x, "the dot sits to the right of the caret")
            self.assertLess(abs(ui.pos[1] + ui.p(DOT) // 2 - (y + height // 2)), ui.p(4),
                            "at line height, leaving space for the card above")

        self.drive(body)

    def test_fixed_position_is_default(self):
        def body(ui):
            self.assertFalse(ui.ui.get("bubble_follow"),
                             "the bubble defaults to the bottom right")
            self.assertTrue(ui.ui.get("bubble_visible"))

        self.drive(body)

    def test_caret_source_may_be_state_rect_or_tuple(self):
        'Accept a tracker state, CaretRect or plain coordinate tuple.'
        import types as _t

        def body(ui):
            rect = _t.SimpleNamespace(x=300, y=200, height=18)
            state = _t.SimpleNamespace(rect=rect)
            for source, expected in ((lambda: state, (300, 200, 18)),
                                     (lambda: rect, (300, 200, 18)),
                                     (lambda: (300, 200, 18), (300, 200, 18)),
                                     (lambda: None, None),
                                     (lambda: _t.SimpleNamespace(rect=None), None),
                                     (lambda: "unsinn", None)):
                ui.get_caret = source
                self.assertEqual(ui._caret(), expected)

        self.drive(body)

    def test_moving_caret_leaves_dot_in_place(self):
        rects = iter([(100, 100, 20), (140, 100, 20), (180, 100, 20)])

        def body(ui):
            ui.ui.set("bubble_follow", True)
            ui._caret = lambda: next(rects)
            start = ui.pos
            for _ in range(3):
                ui._follow_caret()
            self.assertEqual(ui.pos, start)

        self.drive(body)

    def test_placed_by_hand_means_pinned(self):
        def body(ui):
            ui.ui.set("bubble_follow", True)
            ui._press(event(500, 500))
            ui._move_window(event(430, 460))
            ui._release(event(430, 460))
            self.assertFalse(ui.ui.get("bubble_follow"), "the handle stays where it was dragged")
            self.assertEqual(ui.ui.get("bubble_x"), ui.pos[0])
            self.assertEqual(ui.ui.get("bubble_y"), ui.pos[1])
            ui._caret = lambda: (900, 700, 20)
            before = ui.pos
            for _ in range(3):
                ui._follow_caret()
            self.assertEqual(ui.pos, before)

        self.drive(body)
        from mora.ui.ui_state import UiState
        self.assertIsInstance(UiState(self.dir / "ui_state.json").get("bubble_x"), int)

    def test_without_caret_nothing_changes(self):
        def body(ui):
            ui.ui.set("bubble_follow", True)
            ui._caret = lambda: None
            before = ui.pos
            for _ in range(3):
                ui._follow_caret()
            self.assertEqual(ui.pos, before)

        self.drive(body)

    def test_open_command_opens_at_caret_with_slash(self):
        'A typed slash opens the tools beside the input caret.'
        def body(ui):
            ui.ui.set("bubble_follow", True)
            ui._caret = lambda: (500, 400, 18)
            # the same as _poll does for ("open", "/")
            ui.pos = ui._caret_spot(ui._caret())
            ui._open_mode("search", "/")
            self.assertEqual(ui.stage, "panel")
            self.assertEqual(ui.entry.get(), "/")
            self.assertGreater(ui.pos[0], 500)
            self.assertTrue(any(i.title.startswith("/") for i in ui.items),
                            "Die Befehlsliste steht sofort da")

        self.drive(body)

    def test_open_command_is_queued(self):
        center = ControlCenter(self.values.get, self.change, self.languages.append,
                               base_dir=self.dir, capture_target=lambda: 4711)
        center.thread = threading.current_thread()          # do not start a window
        center.open_command("/")
        self.assertEqual(center._target, 4711)
        self.assertEqual(center.commands.get_nowait(), ("open", "/"))


class TestBefehlsfeld(UiCase):
    def test_calculate_search_and_help(self):
        def body(ui):
            ui.snippets.add("Grußformel", "gruss", "Viele Grüße\nElisabeth")
            ui._open_mode("calc")
            ui.entry.insert(0, "12,5 * 4")
            ui._on_query()
            self.assertEqual(ui.items[0].title, "50")
            ui._open_mode("search", "/hilfe")
            ui._on_query()
            self.assertIn("/snippet", " ".join(i.title for i in ui.items))
            ui.selected = 1
            ui._activate_selected()
            self.assertTrue(ui.entry.get().startswith("/calc"))
            ui._open_mode("snippets", "gruß")
            ui._on_query()
            self.assertEqual(ui.items[0].kind, "snippet")
            ui._open_mode("search", "/hilfe")
            ui._move(3)
            self.assertEqual(ui.selected, 3)
            self.assertGreaterEqual(ui.offset, 0)

        self.drive(body)

    def test_list_grows_and_shrinks_with_hits(self):
        def body(ui):
            ui._open_mode("search", "/hilfe")
            ui.root.update_idletasks()
            tall = ui._size()[1]
            ui._open_mode("search", "2+2")
            ui.root.update_idletasks()
            short = ui._size()[1]
            self.assertLess(short, tall, "one result needs less room than seven")
            self.assertLessEqual(len(ui.items[ui.offset:ui.offset + ROWS]), ROWS)

        self.drive(body)


class TestSettingsAsList(UiCase):
    def test_enter_toggles_and_cycles_values(self):
        def body(ui):
            ui._open_mode("settings")
            titles = [i.title for i in ui.items]
            for expected in ("Writing", "Tools", "AI & translation",
                             "App & shortcuts", "Words"):
                self.assertIn(expected, titles)
            self.assertEqual(set(ui._hotkey_buttons),
                             set())
            # toggle
            ui._open_mode("settings", "Complete words")
            index = 0
            ui.selected = index
            before = bool(ui._value("autofill"))
            ui._activate_selected()
            self.assertIs(bool(ui._value("autofill")), not before)
            self.assertEqual(ui.items[index].subtitle, "Off" if before else "On")
            # The language appears compactly above the list and remains accessible through search
            # and keyboard navigation.
            ui._open_mode("settings", "Writing language")
            titles = [i.title for i in ui.items]
            ui.selected = titles.index("Writing language")
            # Test cycling without duplicating the default-language setting.
            start = self.values["language"]
            other = "de" if start == "en" else "en"
            ui._activate_selected()
            self.assertEqual(self.values["language"], other)
            ui._activate_selected()
            self.assertEqual(self.values["language"], start)

        self.drive(body)
        self.assertEqual(self.languages, ["de", "en"] if self.values["language"] == "en" else ["en", "de"])

    def test_settings_are_searchable(self):
        def body(ui):
            ui._open_mode("settings", "commas")
            ui._on_query()
            self.assertEqual([i.title for i in ui.items], ["Add commas"])

        self.drive(body)

    def test_all_settings_are_reachable(self):
        def body(ui):
            from mora.ui.control_center import SETTINGS
            ui._open_mode("settings")
            for key, label, kind in SETTINGS:
                ui._open_mode("settings", label)
                self.assertIn(f"{kind}:{key}", [i.action for i in ui.items])

        self.drive(body)

    def test_all_hotkeys_are_recorded_directly(self):
        def body(ui):
            ui._open_mode("settings")
            gestures = (
                ("tools_hotkey", 0x20, "space", 0x20004, "custom:20:3"),
                ("ai_hotkey", 0x4B, "k", 0x0005, "custom:4B:5"),
                ("translation_hotkey", 0x54, "t", 0x20004, "custom:54:3"),
                ("toggle_hotkey", 0x7A, "F11", 0x0005, "custom:7A:5"),
            )
            for key, vk, keysym, state, expected in gestures:
                ui._open_mode("settings", dict((k, label) for k, label, _kind in __import__("importlib").import_module("mora.ui.control_center").SETTINGS + __import__("importlib").import_module("mora.ui.control_center").ADVANCED_SETTINGS)[key])
                button = ui._hotkey_buttons[key]
                ui._begin_hotkey_recording(key, button)
                # Synthetic events must not inherit modifiers held on the desktop.
                with patch.object(ui, "_key_is_down", return_value=False):
                    result = ui._record_hotkey_event(
                        types.SimpleNamespace(keycode=vk, keysym=keysym, state=state))
                self.assertEqual(result, "break")
                self.assertEqual(self.values[key], expected)

        self.drive(body)

    def test_windows_autostart_uses_app_lifecycle(self):
        def body(ui):
            ui._open_mode("settings", "Launch at login")
            ui._on_query()
            ui.selected = 0
            ui._activate_selected()

        self.drive(body)
        self.assertIn(("start_with_windows", True), self.changes)


class TestSnippets(UiCase):
    def test_new_snippet_captures_the_existing_selection(self):
        marker = object()

        def body(ui):
            ui._target = marker
            ui._open_editor(None)
            self.assertEqual(ui.f_text.get("1.0", "end-1c"), "Already written\ntext")
            self.assertIn("Selection captured", ui.footer.cget("text"))
            ui.f_name.insert(0, "Captured")
            ui._save_snippet()
            self.assertEqual(ui.snippets.find("Captured")[0].text, "Already written\ntext")

        self.drive(body, selection_text=lambda target:
                   "Already written\ntext" if target is marker else None)

    def test_create_edit_favorite_and_delete(self):
        def body(ui):
            ui._open_editor(None)
            self.assertEqual(ui.stage, "editor")
            self.assertFalse(hasattr(ui, "f_abbr"), "Kein Abkuerzungsfeld mehr (25.09.2026)")
            ui.f_name.insert(0, "Grußformel")
            ui.f_text.insert("1.0", "Viele Grüße\nElisabeth")
            ui._save_snippet()
            self.assertEqual(ui.stage, "panel")
            snippet = ui.snippets.all()[0]
            self.assertEqual(snippet.abbr, "")
            self.assertEqual(snippet.text, "Viele Grüße\nElisabeth")
            ui._open_editor(snippet.id)
            ui.f_name.delete(0, "end")
            ui.f_name.insert(0, "Gruß kurz")
            ui._save_snippet()
            self.assertEqual(ui.snippets.get(snippet.id).name, "Gruß kurz")
            ui._open_mode("snippets", "Gruß")
            ui._favorite_selected()
            self.assertTrue(ui.snippets.get(snippet.id).favorite)
            ui._edit_selected()
            self.assertEqual(ui.stage, "editor")
            ui._delete_snippet(ui.editing)
            self.assertEqual(ui.snippets.all(), [])
            self.assertIn("deleted", ui.notice)

        self.drive(body)
        self.assertEqual(SnippetStore(self.dir / "snippets.json").all(), [])

    def test_several_snippets_without_abbreviation(self):
        # Snippet abbreviations are optional; two snippets without one must not block each other.
        def body(ui):
            ui.snippets.add("Erster", "", "eins")
            ui._open_editor(None)
            ui.f_name.insert(0, "Zweiter")
            ui.f_text.insert("1.0", "zwei")
            ui._save_snippet()
            self.assertEqual(ui.stage, "panel")
            self.assertEqual(len(ui.snippets.all()), 2)

        self.drive(body)

    def test_broken_snippet_file_only_disables_snippets(self):
        (self.dir / "snippets.json").write_text("{kaputt", encoding="utf-8")

        def body(ui):
            self.assertTrue(ui.snippets.read_only)
            ui._open_mode("snippets")
            self.assertIn("damaged", ui.notice)
            ui._open_mode("calc", "2+2")           # The remaining controls stay usable.
            self.assertEqual(ui.items[0].title, "4")

        self.drive(body)
        self.assertEqual((self.dir / "snippets.json").read_text(encoding="utf-8"), "{kaputt")


class TestInsert(UiCase):
    def test_without_callback_no_insertion_is_claimed(self):
        def body(ui):
            ui.snippets.add("Grußformel", "gruss", "Viele Grüße")
            ui._open_mode("snippets", "gruss")
            ui._activate_selected()
            self.assertIn("Copied", ui.notice)
            self.assertNotIn("Inserted", ui.notice)
            self.assertEqual(ui.root.clipboard_get(), "Viele Grüße")

        self.drive(body)

    def test_callback_gets_text_and_target(self):
        inserted = []

        def body(ui):
            ui._open_mode("search", "/calc 20 + 22")
            ui._activate_selected()
            self.assertEqual(ui.notice, "Inserted")
            self.assertEqual(ui.stage, "dot", "the dot is small again after insertion")

        self.drive(body, on_insert=lambda text, target: inserted.append((text, target)) or True,
                   capture_target=lambda: 4711)
        self.assertEqual(inserted, [("42", None)])

    def test_single_argument_callback_is_supported(self):
        seen = []
        self.drive(lambda ui: (ui._open_mode("calc", "1+1"), ui._activate_selected()),
                   on_insert=lambda text: seen.append(text) or True)
        self.assertEqual(seen, ["2"])

    def test_insertion_outcomes(self):
        for code, (good, _) in INSERT_OUTCOMES.items():
            with self.subTest(code=code):
                def body(ui, code=code, good=good):
                    ui._open_mode("calc", "2+2")
                    ui._activate_selected()
                    if good:
                        self.assertEqual(ui.stage, "dot", code)
                        self.assertNotIn("Nicht", ui.notice)
                    else:
                        self.assertEqual(ui.stage, "panel", code)
                        self.assertIn("Ctrl+C", ui.notice)

                def answer(text, target, code=code):
                    future = Future()
                    future.set_result(code)
                    return future

                self.drive(body, on_insert=answer)

    def test_failed_insert_expands_again(self):
        def body(ui):
            ui._open_mode("calc", "2+2")
            ui._activate_selected()
            self.assertIn("Not inserted", ui.notice)
            self.assertEqual(ui.stage, "panel")
            self.assertEqual(ui.query, "2+2", "input text is retained")

        self.drive(body, on_insert=lambda text, target: False)

    def test_error_in_callback_stays_visible(self):
        def boom(text, target):
            raise RuntimeError("Zielfenster weg")

        def body(ui):
            ui._open_mode("calc", "2+2")
            ui._activate_selected()
            self.assertIn("failed", ui.notice)
            self.assertEqual(ui.stage, "panel")

        self.drive(body, on_insert=boom)

    def test_unanswered_future_blocks_nothing(self):
        pending = Future()

        def body(ui):
            ui._open_mode("calc", "2+2")
            ui._activate_selected()
            self.assertNotIn("Sent", ui.notice)
            self.assertTrue(ui.root.winfo_exists())
            pending.set_result("sent")
            deadline = time.monotonic() + 3
            while "Sent" not in ui.notice and time.monotonic() < deadline:
                ui.root.update()
                time.sleep(0.02)
            self.assertIn("Sent", ui.notice)

        self.drive(body, on_insert=lambda text, target: pending)

    def test_copy_remains_as_fallback(self):
        def body(ui):
            ui.snippets.add("Anschrift", "adr", "Musterweg 3\n10115 Berlin")
            ui._open_mode("snippets", "adr")
            ui._copy_selected()
            self.assertEqual(ui.root.clipboard_get(), "Musterweg 3\n10115 Berlin")
            self.assertIn("clipboard", ui.notice)

        self.drive(body, on_insert=lambda text, target: "sent")

    def test_target_is_captured_before_opening(self):
        center = ControlCenter(self.values.get, self.change, self.languages.append,
                               base_dir=self.dir, capture_target=lambda: 1234)
        center.thread = threading.current_thread()
        center.open()
        self.assertEqual(center._target, 1234)
        self.assertEqual(center.commands.get_nowait(), ("open", ""))

    def test_target_is_captured_on_hover(self):
        def body(ui):
            self.assertIsNone(ui._target)
            ui._capture()
            self.assertEqual(ui._target, 99)
            ui.capture_target = lambda: 0
            ui._capture()
            self.assertEqual(ui._target, 99, "an empty target must not replace a valid target")

        self.drive(body, capture_target=lambda: 99)

    def test_start_requests_no_field(self):
        started = threading.Event()

        class Probe(ControlCenter):
            def _run(self):
                started.set()

        center = Probe(self.values.get, self.change, self.languages.append, base_dir=self.dir)
        center.start()
        self.assertTrue(started.wait(5), "start() must start the UI thread")
        self.assertTrue(center.commands.empty(), "start() must not request a text field")
        center.open()
        self.assertEqual(center.commands.get_nowait(), ("open", ""))


class TestWorkAreas(unittest.TestCase):
    'Pure placement arithmetic must keep windows inside their work area.'

    def test_window_is_moved_into_work_area(self):
        area = screens.Rect(0, 0, 1920, 1040)
        self.assertEqual(screens.clamp(100, 100, 300, 400, area), (100, 100))
        self.assertEqual(screens.clamp(1900, 100, 300, 400, area), (1612, 100))
        self.assertEqual(screens.clamp(-50, -50, 300, 400, area), (8, 8))
        self.assertEqual(screens.clamp(100, 900, 300, 400, area), (100, 632))

    def test_second_monitor_with_negative_coordinates(self):
        left = screens.Rect(-1920, -200, 0, 880)
        x, y = screens.clamp(-100, 800, 300, 400, left)
        self.assertGreaterEqual(x, left.left)
        self.assertLessEqual(x + 300, left.right)
        self.assertLessEqual(y + 400, left.bottom)

    def test_window_larger_than_area_starts_top_left(self):
        small = screens.Rect(0, 0, 200, 200)
        self.assertEqual(screens.clamp(150, 150, 300, 400, small), (8, 8))

    def test_real_work_area_is_plausible(self):
        area = screens.work_area(0, 0)
        self.assertGreater(area.width, 100)
        self.assertGreater(area.height, 100)
        self.assertGreaterEqual(screens.dpi_scale(0, 0), 0.5)


if __name__ == "__main__":
    unittest.main()


class TestSurface(UiCase):
    'Shared icon dimensions, soft surfaces and consistent layout from the September UI redesign.'

    def test_all_glyphs_have_same_size(self):
        'No icon should appear substantially larger or smaller than the others.'
        from mora.ui import glyphs
        sizes = {}
        for name, render in glyphs.ICONS.items():
            with self.subTest(chars=name):
                picture = render(20)
                self.assertEqual(picture.size, (20, 20))
                rand = picture.getbbox()
                self.assertIsNotNone(rand, name)
                width, height = rand[2] - rand[0], rand[3] - rand[1]
                sizes[name] = max(width, height)
                self.assertLessEqual(max(width, height), 20, name)
                self.assertGreaterEqual(max(width, height), 13, name)
        self.assertLessEqual(max(sizes.values()) - min(sizes.values()), 5,
                             f"sizes differ too much: {sizes}")

    def test_no_glyph_is_a_solid_block(self):
        'Puzzle and settings icons must have visible internal detail rather than dominating the toolbar as solid shapes.'
        from mora.ui import glyphs
        for name in ("ai", "search", "calc", "snippets", "settings", "trash", "copy"):
            with self.subTest(chars=name):
                picture = glyphs.ICONS[name](20)
                covered = sum(1 for p in picture.convert("RGBA").getchannel("A").tobytes() if p > 128)
                self.assertLess(covered, 20 * 20 * 0.5, name)

    def test_pill_has_glyph_size(self):
        def body(ui):
            quiet_mode = ui._pad_icon("calc", "#B5BFB8", None)
            chosen = ui._pad_icon("calc", "#BECCFF", "#353F38")
            self.assertEqual((quiet_mode.width(), quiet_mode.height()),
                             (chosen.width(), chosen.height()),
                             "selection must not move the toolbar")

        self.drive(body)

    def test_placeholder_only_in_empty_field(self):
        def body(ui):
            ui._open_mode("snippets")
            self.assertIsNotNone(ui.hint)
            self.assertTrue(ui.hint.winfo_ismapped() or ui.hint.place_info(),
                            "leeres Feld zeigt den Platzhalter")
            ui.entry.insert(0, "gr")
            ui._show_hint()
            self.assertFalse(ui.hint.place_info(), "getippter Text verdeckt ihn")
            ui.entry.delete(0, "end")
            ui._show_hint()
            self.assertTrue(ui.hint.place_info(), "leer wieder sichtbar")

        self.drive(body)

    def test_trash_only_on_selected_row(self):
        store = SnippetStore(self.dir / "snippets.json")
        for name, abbr in (("Gruss", "gr"), ("Termin", "tm"), ("Danke", "dk")):
            store.add(name, abbr, name + " Text")
        store.save()

        def count_up(widget):
            bucket = getattr(widget, "action_name", "") == "Delete"
            for kind in widget.winfo_children():
                bucket += count_up(kind)
            return bucket

        def body(ui):
            ui._open_mode("snippets")
            self.assertGreaterEqual(len(ui.items), 3)
            self.assertEqual(count_up(ui.list_frame), 1, "exactly one trash button")

        self.drive(body)

    def test_motion_ends_exactly_at_target_size(self):
        'Animation can change intermediate geometry but must end at the exact requested dimensions.'
        seen = {}

        def body(ui):
            import time
            ui._open_mode("snippets")
            target = ui._geometry
            seen["ziel"] = target
            # Animation follows elapsed time rather than frame count; wait for it to finish.
            deadline = time.perf_counter() + 3.0
            while time.perf_counter() < deadline:
                ui.root.update()
                if (ui.root.winfo_width(), ui.root.winfo_height()) == target[:2]:
                    break
                time.sleep(.005)
            seen["ende"] = (ui.root.winfo_width(), ui.root.winfo_height())
            self.assertEqual(seen["ende"], target[:2])

        self.drive(body, animate=True)
        self.assertEqual(seen["ende"], seen["ziel"][:2])

    def test_without_animate_size_is_immediate(self):
        def body(ui):
            ui._open_mode("settings")
            self.assertEqual(ui._geometry[:2], ui._size())

        self.drive(body)


class TestAiSettings(UiCase):
    'Edit provider mode and custom prompts in the settings UI.'

    def test_mode_can_be_cycled(self):
        def body(ui):
            ui._open_mode("settings", "What the AI may change")
            self.assertTrue(ui.items, "the row must be reachable through search")
            ui.selected = 0
            self.assertEqual(ui._value("ai_mode"), "refine")
            seen = [ui.items[0].subtitle]
            for _ in range(3):
                ui._activate_selected()
                seen.append(ui.items[0].subtitle)
            # Cycle all three modes and return to the start.
            self.assertEqual(seen[0], seen[3])
            self.assertEqual(len(set(seen)), 3)
            self.assertEqual(ui._value("ai_mode"), "refine")

        self.drive(body)

    def test_each_mode_comes_from_ai_improver(self):
        from mora.ai_improver import MODES
        from mora.ui.control_center import CYCLES
        self.assertEqual({value for _, value in CYCLES["ai_mode"]}, set(MODES))

    def test_empty_text_field_shows_default(self):
        def body(ui):
            ui._open_mode("settings", "Your instructions for the AI")
            self.assertTrue(ui.items)
            self.assertEqual(ui.items[0].subtitle, "Default",
                             "empty means use the default")

        self.drive(body)

    def test_prompt_fields_only_expand_for_custom(self):
        def body(ui):
            ui._settings_page = "ai"
            ui._open_mode("settings")
            titles = [item.title for item in ui.items]
            self.assertIn("AI prompt", titles)
            self.assertIn("Translation prompt", titles)
            self.assertNotIn("Your instructions for the AI", titles)
            self.assertNotIn("Your translation instructions", titles)

            ui._change("ai_prompt_mode", "custom")
            ui._change("translation_prompt_mode", "custom")
            ui._refresh_items()
            titles = [item.title for item in ui.items]
            self.assertIn("Your instructions for the AI", titles)
            self.assertIn("Your translation instructions", titles)

        self.drive(body)

    def test_new_prompt_field_starts_with_standard_prompt(self):
        from mora.ai_improver import MODES as AI_MODES, TRANSLATION_PROMPTS
        from mora.settings import DEFAULTS

        def body(ui):
            ai_window = ui._edit_text_setting("ai_prompt")
            ai_field = self._field(ai_window, "Text")
            # the built-in instruction of the default mode ("refine" since 23 October)
            self.assertEqual(ai_field.get("1.0", "end-1c"), AI_MODES[DEFAULTS["ai_mode"]])
            ai_window.destroy()

            translation_window = ui._edit_text_setting("translation_prompt")
            translation_field = self._field(translation_window, "Text")
            self.assertEqual(translation_field.get("1.0", "end-1c"),
                             TRANSLATION_PROMPTS["en"])
            translation_window.destroy()

        self.drive(body)

    @staticmethod
    def _button(window, label):
        'Find the intended button before invoking it.'
        found = []

        def search_through(kind):
            try:
                if kind.winfo_class() == "Button" and kind.cget("text") == label:
                    found.append(kind)
            except Exception:
                return
            for grandchild in kind.winfo_children():
                search_through(grandchild)

        for kind in window.winfo_children():
            search_through(kind)
        return found[0] if found else None

    @staticmethod
    def _field(window, category):
        found = []

        def search_through(kind):
            if kind.winfo_class() == category:
                found.append(kind)
            for grandchild in kind.winfo_children():
                search_through(grandchild)

        for kind in window.winfo_children():
            search_through(kind)
        return found[0] if found else None

    def test_text_field_saves_and_shows_value(self):
        def body(ui):
            window = ui._edit_text_setting("ai_prompt")
            field = self._field(window, "Text")
            self.assertIsNotNone(field, "the prompt needs a multi-line field")
            field.delete("1.0", "end")
            field.insert("1.0", "Schreibe immer in Du-Form.")
            save = self._button(window, "Save")
            self.assertIsNotNone(save)
            save.invoke()
            self.assertEqual(self.values.get("ai_prompt"), "Schreibe immer in Du-Form.")
            ui._open_mode("settings", "Your instructions for the AI")
            self.assertEqual(ui.items[0].subtitle, "Schreibe immer in Du-Form.")

        self.drive(body)

    def test_cancel_keeps_value(self):
        def body(ui):
            self.values["ai_prompt"] = "Alter Wunsch"
            window = ui._edit_text_setting("ai_prompt")
            field = self._field(window, "Text")
            field.delete("1.0", "end")
            field.insert("1.0", "Verworfener Text")
            cancel = self._button(window, "Cancel")
            self.assertIsNotNone(cancel)
            cancel.invoke()
            self.assertEqual(self.values.get("ai_prompt"), "Alter Wunsch")

        self.drive(body)

    def test_endpoint_and_model_are_single_line(self):
        def body(ui):
            for key in ("ai_endpoint", "ai_model"):
                window = ui._edit_text_setting(key)
                self.assertIsNotNone(self._field(window, "Entry"), key)
                self.assertIsNone(self._field(window, "Text"), key)
                window.destroy()

        self.drive(body)

    def test_long_value_is_shortened_in_row(self):
        def body(ui):
            self.values["ai_prompt"] = "x" * 200
            ui._open_mode("settings", "Your instructions for the AI")
            self.assertLessEqual(len(ui.items[0].subtitle), 28)
            self.assertTrue(ui.items[0].subtitle.endswith("…"))

        self.drive(body)
