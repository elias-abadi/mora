"""Regression checks for the user's frame, mark and feature-control review."""
from concurrent.futures import Future
from unittest.mock import Mock, patch
from test_control_center import UiCase
from mora.ui.brand import mark_image
from mora.ui.control_center import TOOL_SETTINGS
from mora.ui import glyphs


class UiReview(UiCase):
    def test_notch_keeps_tools_and_settings_header_navigates(self):
        def body(ui):
            self.assertEqual(ui._visible_notch_icons(),
                             ["snippets", "translate", "ai", "calc", "settings"])
            ui._open_mode("settings")
            head = ui.body.winfo_children()[0]
            actions = {child.action_name: child for child in head.winfo_children()
                       if getattr(child, "action_name", "")}
            self.assertEqual(list(actions), ["back", "close"])
            ui.root.update_idletasks()
            actions["back"].event_generate("<ButtonPress-1>", x=4, y=4)
            actions["back"].event_generate("<ButtonRelease-1>", x=4, y=4)
            self.assertEqual((ui.stage, ui.mode), ("panel", "search"))

            ui._open_mode("settings")
            head = ui.body.winfo_children()[0]
            close = next(child for child in head.winfo_children()
                         if getattr(child, "action_name", "") == "close")
            ui.root.update_idletasks()
            close.event_generate("<ButtonPress-1>", x=4, y=4)
            close.event_generate("<ButtonRelease-1>", x=4, y=4)
            self.assertEqual(ui.stage, "dot")
        self.drive(body)

    def test_each_tool_has_one_switch_for_feature_and_toolbar_icon(self):
        def body(ui):
            for icon in ("snippets", "translate", "ai", "calc"):
                self.assertIn(icon, ui._visible_notch_icons())
                self.assertTrue(ui._tool_enabled(icon))
                ui._change(TOOL_SETTINGS[icon], False)
                self.assertNotIn(icon, ui._visible_notch_icons())
        self.drive(body)

    def test_settings_use_named_sections_and_global_search(self):
        def body(ui):
            ui._settings_home()
            self.assertEqual([item.title for item in ui.items], [
                "Writing", "Tools", "AI & translation", "App & shortcuts", "Words",
            ])
            self.assertFalse(any("icon in toolbar" in item.title for item in ui.items))
            ui._open_mode("settings", "language")
            self.assertIn("Writing language", [item.title for item in ui.items])
            self.assertIn("Detect writing language", [item.title for item in ui.items])
            ui._open_mode("settings", "startup")
            self.assertIn("App & shortcuts", [item.title for item in ui.items])
        self.drive(body)

    def test_settings_home_summarises_the_current_state(self):
        def body(ui):
            ui._settings_home()
            summaries = {item.title: item.subtitle for item in ui.items}
            self.assertEqual(summaries["Writing"], "Active · English · Auto-detect")
            self.assertEqual(summaries["Tools"], "4 of 4 tools enabled")
            self.assertEqual(summaries["AI & translation"], "Correct · Translate to English")
            self.assertEqual(summaries["App & shortcuts"], "Notch · Light")
            self.assertEqual(summaries["Words"], "0 saved words · none to review")
        self.drive(body, access_mode="notch")

    def test_nested_settings_use_a_header_back_button_and_escape_walks_back(self):
        def body(ui):
            ui._settings_page = "writing"
            ui._open_mode("settings")
            self.assertNotIn("Back to settings", [item.title for item in ui.items])
            heading = ui.body.winfo_children()[1]
            back = next(child for child in heading.winfo_children()
                        if getattr(child, "action_name", "") == "Back to settings")
            back.invoke()
            self.assertEqual(ui._settings_page, "home")

            ui._settings_page = "writing"
            ui._open_mode("settings")
            ui._escape()
            self.assertEqual((ui.stage, ui.mode, ui._settings_page),
                             ("panel", "settings", "home"))
            ui._escape()
            self.assertEqual(ui.stage, "dot")

            ui._open_editor(None)
            ui._escape()
            self.assertEqual((ui.stage, ui.mode), ("panel", "snippets"))
        self.drive(body)

    def test_mark_has_two_separate_shapes_at_every_icon_size(self):
        for size in (16, 20, 24, 32, 64, 256):
            mask = mark_image(size).getchannel("A")
            pixels = {(x, y) for y in range(size) for x in range(size) if mask.getpixel((x, y)) > 128}
            parts = 0
            while pixels:
                parts += 1
                pending = [pixels.pop()]
                while pending:
                    x, y = pending.pop()
                    for point in ((x-1,y), (x+1,y), (x,y-1), (x,y+1)):
                        if point in pixels:
                            pixels.remove(point)
                            pending.append(point)
            self.assertEqual(parts, 2, size)

    def test_notch_border_does_not_grow_with_panel_height(self):
        for height in (36, 320, 640):
            image = glyphs.notch_drawer(320, height, fill="#101010", border="#808080")
            self.assertEqual(image.getpixel((2, height//2)), (16,16,16))

    def test_disabled_tools_are_hidden_and_shortcuts_cannot_bypass_switches(self):
        def body(ui):
            self.assertTrue(all(ui.ui.get(key) for key in TOOL_SETTINGS.values()))
            for mode, key in TOOL_SETTINGS.items():
                ui._change(key, False)
                ui._open_mode("search")
                self.assertNotIn("tool:" + mode, [item.action for item in ui.items])
                ui._open_mode(mode)
                self.assertEqual(ui.mode, "settings")
            ui._open_mode("search", "2+2")
            self.assertFalse(any(item.kind == "calc" for item in ui.items))
            ui.ai = Mock()
            ui.translator = Mock()
            ui._start_ai()
            ui._start_translation()
            ui.ai.submit.assert_not_called()
            ui.translator.submit.assert_not_called()
        self.drive(body)

    def test_disabling_pending_ai_or_translation_prevents_replacement(self):
        def body(ui):
            done = Future()
            done.set_result("Revised text")
            ui.on_replace_selection = Mock()
            ui.ui.set("ai_enabled", False)
            ui.ui.set("translation_enabled", False)
            ui._await_ai(done, "Original", 123)
            ui._await_translation(done, "Original", 123, "en")
            ui.on_replace_selection.assert_not_called()
        self.drive(body)

    def test_settings_panel_has_subtle_boundary_and_no_release_badge(self):
        def body(ui):
            ui.ui.set("access_mode", "notch")
            with patch("mora.ui.glyphs.notch_drawer", wraps=glyphs.notch_drawer) as draw:
                ui._open_mode("settings")
                self.assertEqual(draw.call_args.kwargs["border"], ui.colors.BORDER)
            labels = []
            def visit(widget):
                if "text" in widget.keys():
                    labels.append(str(widget.cget("text")))
                for child in widget.winfo_children():
                    visit(child)
            visit(ui.body)
            self.assertNotIn("ALPHA", labels)
        self.drive(body)

    def test_reenabling_a_tool_does_not_revive_a_cancelled_request(self):
        def body(ui):
            ui._open_mode("settings")
            ui.on_replace_selection = Mock()
            for key, attr, callback in (("ai_enabled", "_ai_job", ui._await_ai),
                                        ("translation_enabled", "_translate_job", ui._await_translation)):
                request = Future()
                request.set_running_or_notify_cancel()
                setattr(ui, attr, request)
                ui._change(key, False)
                ui._change(key, True)
                request.set_result("Old result")
                if key == "ai_enabled":
                    callback(request, "Original", 123)
                else:
                    callback(request, "Original", 123, "en")
            ui.on_replace_selection.assert_not_called()
        self.drive(body)
