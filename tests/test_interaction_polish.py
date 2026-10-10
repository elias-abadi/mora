"""Real-widget checks for release semantics, text fitting and keyboard feedback."""
from types import SimpleNamespace
from unittest.mock import Mock, patch
from test_control_center import UiCase


class InteractionPolish(UiCase):
    def test_copy_confirmation_expires_and_failed_copy_never_confirms(self):
        def body(ui):
            snippet = ui.snippets.add("Follow-up", ";follow", "Thank you.")
            ui._open_mode("snippets")
            with patch.object(ui, "_copy", return_value=False):
                ui._copy_selected()
                self.assertIsNone(ui._copied_snippet)
            with patch.object(ui, "_copy", return_value=True):
                ui._copy_selected()
                self.assertEqual(ui._copied_snippet, snippet.id)
            ui._set_notice("Copied", timeout=0)
            ui._expire_notice("Copied")
            self.assertIsNone(ui._copied_snippet)
            self.assertEqual(ui.items[0].title, "Follow-up")
        self.drive(body)

    def test_row_release_cancel_and_child_hover(self):
        def body(ui):
            ui._settings_home()
            ui.root.update_idletasks()
            row = ui.list_frame.winfo_children()[1]
            feedback = row.feedback
            inside = SimpleNamespace(x_root=row.winfo_rootx()+8, y_root=row.winfo_rooty()+8)
            outside = SimpleNamespace(x_root=row.winfo_rootx()-1, y_root=row.winfo_rooty()+8)
            with patch.object(ui, "_click") as clicked:
                feedback.enter(inside)
                feedback.leave(inside)  # Moving from a label to its sibling.
                self.assertEqual(feedback._shown, ui.colors.HOVER)
                feedback.press(inside)
                clicked.assert_not_called()
                feedback.leave(outside)
                feedback.enter(inside)
                feedback.release(inside)
                clicked.assert_not_called()
                feedback.press(inside)
                feedback.release(inside)
                clicked.assert_called_once_with(1)
        self.drive(body)

    def test_icon_release_without_press_does_not_activate(self):
        def body(ui):
            ui._settings_home()
            action = Mock()
            button = ui._icon_button(ui.body, "ai", command=action)
            ui.root.update_idletasks()
            button.event_generate("<ButtonRelease-1>", x=4, y=4)
            action.assert_not_called()
            button.event_generate("<ButtonPress-1>", x=4, y=4)
            button.event_generate("<Leave>")
            button.event_generate("<Enter>")
            button.event_generate("<ButtonRelease-1>", x=4, y=4)
            action.assert_not_called()
        self.drive(body)

    def test_action_focus_and_field_outline_preserve_geometry(self):
        def body(ui):
            ui._open_mode("snippets")
            action = Mock()
            button = ui._action_button(ui.body, "copy", "Copy", action)
            ui.root.update_idletasks()
            size = ui._size()
            button.feedback.state(focused=True)
            self.assertEqual(str(button.cget("image")), str(button.feedback.hover))
            ui.entry.event_generate("<FocusIn>")
            ui.root.update_idletasks()
            self.assertEqual(ui._size(), size)
            self.assertEqual(ui.entry.cget("selectbackground"), ui.colors.SELECTED)
            button.focus_force()
            ui.root.update()
            button.event_generate("<Return>")
            action.assert_called_once()
        self.drive(body)

    def test_long_names_fit_at_all_scales_and_keep_full_text(self):
        name = "A deliberately long follow-up name for a complicated customer conversation"
        def walk(widget):
            for child in widget.winfo_children():
                yield child
                yield from walk(child)
        def body(ui):
            ui.snippets.add(name, ";long", "The saved message", favorite=True)
            for scale in (1, 1.25, 1.5, 2):
                ui.scale = scale
                for mode in ("snippets", "search"):
                    ui._open_mode(mode)
                    ui.root.update_idletasks()
                    title = next(w for w in walk(ui.list_frame)
                                 if name in getattr(w, "full_text", ""))
                    self.assertTrue(title.cget("text").endswith("…"), (scale, mode))
                    self.assertIn(name, title._tooltip_text)
        self.drive(body)

    def test_ctrl_c_prefers_selected_query_text(self):
        def body(ui):
            ui._open_mode("search", "rewrite")
            ui.entry.selection_range(0, "end")
            with patch.object(ui, "_copy_selected") as copy:
                self.assertIsNone(ui._copy_query_or_item())
                copy.assert_not_called()
                ui.entry.selection_clear()
                self.assertEqual(ui._copy_query_or_item(), "break")
                copy.assert_called_once()
        self.drive(body)
