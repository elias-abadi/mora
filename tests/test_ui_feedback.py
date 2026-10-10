"""Exercise animation lifetime and interaction with real Tk widgets."""
from unittest.mock import Mock, patch

from test_control_center import UiCase


class FeedbackTests(UiCase):
    def test_saved_feedback_survives_list_refresh_and_editor_reserves_its_line(self):
        def body(ui):
            ui._open_mode("settings", "Complete words")
            ui._set_notice("Saved")
            pending = ui._notice_job
            ui._refresh_items()
            ui._draw_items()
            self.assertEqual(ui.footer.cget("text"), "Saved")
            ui.root.after_cancel(pending)
            ui._expire_notice("Saved")
            self.assertEqual(ui.footer.cget("text"), "")

            ui._open_editor(None)
            self.assertTrue(ui.footer.winfo_ismapped())
            ui._set_notice("Name is required", timeout=0)
            self.assertEqual(ui.footer.cget("text"), "Name is required")
        self.drive(body)

    def test_snippet_rows_fit_two_lines_and_save_button_stays_inside_editor(self):
        def body(ui):
            ui.snippets.add("Greeting", "hello", "Hello and welcome to the team")
            ui._open_mode("snippets")
            ui.root.update_idletasks()
            row = ui.list_frame.winfo_children()[0]
            self.assertLessEqual(row.winfo_height(), ui._row_pixels())
            # Compact since 28 September 2026: no fixed minimum height, but
            # both text lines must fit completely.
            self.assertGreaterEqual(row.winfo_height(), row.winfo_children()[0].winfo_reqheight())
            subtitle = [child.cget("text") for child in row.winfo_children()[0].winfo_children()
                        if child.winfo_class() == "Label"][-1]
            self.assertIn("hello", subtitle)

            for theme in ("light", "dark"):
                ui._set_theme(theme)
                for scale in (1, 1.25, 1.5, 2):
                    ui.scale = scale
                    ui.icon_photos.clear()
                    ui._open_editor(None)
                    ui.root.update_idletasks()
                    button = ui._snippet_save
                    self.assertTrue(button.winfo_ismapped())
                    self.assertLessEqual(button.winfo_y() + button.winfo_height(),
                                         ui.body.winfo_height() - ui.p(2),
                                         (theme, scale))
        self.drive(body)

    def test_frames_reuse_canvas_items_including_completion(self):
        def body(ui):
            ui._show_ai_status("Wird bearbeitet", busy=True)
            ribbon = ui._activity
            items = ribbon.find_all()
            for _ in range(100):
                ribbon._paint()
            ribbon.complete()
            ribbon._paint()
            self.assertEqual(ribbon.find_all(), items)
            self.assertEqual(ribbon.itemcget(ribbon._arc, "state"), "hidden")
            self.assertEqual(ribbon.itemcget(ribbon._check, "state"), "normal")
        self.drive(body)

    def test_buttons_do_not_read_back_images_and_reuse_cached_photos(self):
        def body(ui):
            with patch("PIL.ImageTk.getimage", side_effect=AssertionError("Unnecessary image readback")):
                ui._open_mode("calc")
                first = ui._soft_button(ui.body, "Test", lambda: None)
                second = ui._soft_button(ui.body, "Test", lambda: None)
                self.assertIs(first.normal_photo, second.normal_photo)
                first.feedback.state(inside=True)
                self.assertEqual(str(first.cget("image")), str(first.hover_photo))
                first.feedback.state(down=True)
                self.assertEqual(str(first.cget("image")), str(first.pressed_photo))
        self.drive(body, animate=True)

    def test_surface_hover_reuses_images_and_focus_checks_do_not_accumulate(self):
        def body(ui):
            ui._open_mode("settings")
            surface = ui._surface(ui.body, width=80, height=30)
            surface.pack()
            ui.root.update_idletasks()
            surface.paint(ui.colors.HOVER)
            surface.paint(ui.colors.FIELD)
            items = surface.find_all()
            with patch("PIL.ImageTk.PhotoImage", side_effect=AssertionError("Rebuilt a cached surface")):
                for _ in range(10):
                    surface.paint(ui.colors.HOVER)
                    surface.paint(ui.colors.FIELD)
            self.assertEqual(items, surface.find_all())
            ui._maybe_collapse()
            first = ui._focus_check_job
            ui._maybe_collapse()
            self.assertNotIn(first, ui.root.tk.call("after", "info"))
            pending = ui._focus_check_job
            ui._open_mode("calc")
            self.assertNotIn(pending, ui.root.tk.call("after", "info"))
        self.drive(body)

    def test_both_tools_animate_and_stop_when_replaced(self):
        def body(ui):
            for mode in ("ai", "translate"):
                getattr(ui, f"_show_{mode}_status")("Die Auswahl wird bearbeitet.", busy=True)
                ui.root.update_idletasks()
                ribbon = ui._activity
                self.assertIsNotNone(ribbon.job)
                self.assertLessEqual(ribbon.winfo_y() + ribbon.winfo_height(), ui.body.winfo_height())
                ui._open_mode("settings")
                self.assertIsNone(ribbon.job)
                self.assertFalse(ribbon.winfo_exists())
        self.drive(body, animate=True)

    def test_completion_is_readable_and_timer_cannot_close_next_tool(self):
        def body(ui):
            ui._show_translate_status("Übersetzung läuft", busy=True)
            ui._show_translate_success()
            self.assertTrue(ui._activity.completed)
            self.assertNotIn("läuft", ui._status_message.cget("text"))
            timer = ui._ai_anim_job
            self.assertIsNotNone(timer)
            ui._open_mode("settings")
            self.assertNotIn(timer, ui.root.tk.call("after", "info"))
            ui._collapse = Mock()
            ui._show_translate_success()
            ui._collapse.assert_not_called()
            self.assertIsNone(ui._ai_anim_job)
        self.drive(body)

    def test_no_motion_and_success_timer_cleanup(self):
        def body(ui):
            ui._show_ai_status("Wird bearbeitet", busy=True)
            ribbon = ui._activity
            self.assertIsNone(ribbon.job)
            ui._show_ai_success()
            self.assertIsNone(ribbon.job)
            self.assertTrue(ribbon.completed)
            ui._collapse()
            self.assertIsNone(ui._ai_anim_job)
        self.drive(body, animate=False)

    def test_press_drag_out_cancels_action_and_keyboard_works(self):
        def body(ui):
            ui._open_mode("settings")
            action = Mock()
            button = ui._icon_button(ui.body, "ai", command=action)
            ui.root.update_idletasks()
            button.event_generate("<Button-1>", x=5, y=5)
            action.assert_not_called()
            button.event_generate("<ButtonRelease-1>", x=-5, y=5)
            action.assert_not_called()
            button.event_generate("<Button-1>", x=5, y=5)
            button.event_generate("<ButtonRelease-1>", x=5, y=5)
            action.assert_called_once()
            button.focus_force()
            ui.root.update()
            button.event_generate("<Return>")
            self.assertEqual(action.call_count, 2)
            button.feedback.state(inside=True)
            feedback = button.feedback
            button.destroy()
            self.assertIsNone(feedback.job)
        self.drive(body, animate=True)

    def test_status_content_fits_both_themes_at_common_scales(self):
        def body(ui):
            for theme in ("light", "dark"):
                ui._set_theme(theme)
                for scale in (1, 1.25, 1.5, 2):
                    ui.scale = scale
                    ui.icon_photos.clear()
                    for mode in ("ai", "translate"):
                        getattr(ui, f"_show_{mode}_status")(
                            "Grammatik und Rechtschreibung werden verbessert …", busy=True)
                        ui.root.update_idletasks()
                        for widget in (ui._status_message, ui._activity):
                            self.assertTrue(widget.winfo_ismapped())
                            self.assertLessEqual(widget.winfo_y() + widget.winfo_reqheight(),
                                                 ui.body.winfo_height(), (theme, scale, mode))
        self.drive(body)

    def test_two_line_snippet_and_settings_rows_are_not_clipped(self):
        def body(ui):
            ui.snippets.add("Greeting", "hello", "Hello and welcome to the team")
            for theme in ("light", "dark"):
                ui._set_theme(theme)
                for scale in (1, 1.25, 1.5, 2):
                    ui.scale = scale
                    ui.icon_photos.clear()
                    for mode in ("snippets", "settings"):
                        if mode == "settings":
                            ui._settings_page = "home"
                        ui._open_mode(mode)
                        ui.root.update_idletasks()
                        for row in ui.list_frame.winfo_children():
                            inner = row.winfo_children()[0]
                            for label in inner.winfo_children():
                                if label.winfo_class() == "Label" and label.winfo_ismapped():
                                    self.assertLessEqual(
                                        label.winfo_y() + label.winfo_height(),
                                        inner.winfo_height(),
                                        (theme, scale, mode, label.cget("text")),
                                    )
        self.drive(body)
