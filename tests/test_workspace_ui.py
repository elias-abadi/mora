"""Workspace flows with temporary settings, no engine or network."""
from unittest.mock import patch
from test_control_center import UiCase
from mora.ui.workspace_ui import tool_items


class TestWorkspace(UiCase):
    def test_search_motion_can_be_interrupted_by_navigation(self):
        def body(ui):
            ui._open_mode("search")
            ui.root.update_idletasks()
            ui.animate = True
            ui.entry.insert(0, "rewrite")
            ui._on_query()
            self.assertIsNotNone(ui._motion_job)
            ui._open_mode("settings")
            self.assertIsNone(ui._motion_job)
            self.assertEqual(ui._size(), (ui.root.winfo_width(), ui.root.winfo_height()))
        self.drive(body)

    def test_intent_search_respects_disabled_tools(self):
        self.assertEqual(tool_items("rewrite", lambda _: True)[0].action, "tool:ai")
        self.assertEqual(tool_items("übersetzen", lambda _: True)[0].action, "tool:translate")
        self.assertEqual(tool_items("rewrite", lambda k: k != "ai"), [])

    def test_favorites_search_escape_and_shortcut_preserve_target(self):
        def body(ui):
            favorite = ui.snippets.add("Follow-up", ";follow", "Thanks!", favorite=True)
            ui.snippets.add("Other", ";other", "Hello")
            ui._target = 123
            ui._open_mode("search")
            self.assertEqual([i.snippet_id for i in ui.items if i.snippet_id], [favorite.id])
            ui._open_mode("search", "rewrite")
            self.assertNotIn("No matches", ui.notice)
            with patch.object(ui, "_start_ai") as start:
                ui._workspace_quick_action(0)
                start.assert_called_once()
            self.assertEqual(ui._target, 123)
            ui._escape()
            self.assertEqual(ui.query, "")
            self.assertEqual(ui.stage, "panel")
            ui.ui.set("snippets_enabled", False)
            ui._open_mode("search")
            self.assertFalse(any(i.snippet_id for i in ui.items))
        self.drive(body)

    def test_status_pause_failure_and_dpi_layout(self):
        def body(ui):
            for scale in (1, 1.25, 1.5, 2):
                ui.scale = scale
                ui._open_mode("search")
                ui.root.update_idletasks()
                self.assertGreaterEqual(ui.list_viewport.winfo_height(), len(ui.items) * ui._row_pixels())
                self.assertLess(ui.list_viewport.winfo_rooty() + ui.list_viewport.winfo_height(),
                                ui.footer.winfo_rooty())
            self.values["enabled"] = True
            ui._toggle_workspace_assistance()
            self.assertFalse(self.values["enabled"])
            self.assertEqual(ui._workspace_status.cget("text"), "Paused")
            with patch.object(ui, "set", return_value=False):
                ui._toggle_workspace_assistance()
            self.assertEqual(ui._workspace_status.cget("text"), "Paused")
            self.assertEqual(ui._feedback_text, "Could not save changes")
        self.drive(body)
