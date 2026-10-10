"""Redesign regressions: readable headings and a cancellable secret sheet."""
from test_control_center import UiCase
from mora.ui.control_center import SETTINGS_SECTIONS


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


class RedesignUi(UiCase):
    def test_category_titles_are_visible_above_their_summaries(self):
        def body(ui):
            for scale in (1, 1.25, 1.5, 2):
                ui.scale = scale
                ui._settings_home()
                ui.root.update_idletasks()
                for row, (_key, title, _hint) in zip(ui.list_frame.winfo_children(), SETTINGS_SECTIONS):
                    label = next(w for w in descendants(row)
                                 if w.winfo_class() == "Label" and w.cget("text") == title)
                    self.assertTrue(label.winfo_ismapped(), (scale, title))
                    self.assertGreater(label.winfo_height(), 0)
                    self.assertLessEqual(label.winfo_rooty() + label.winfo_height(),
                                         row.winfo_rooty() + row.winfo_height())
                    self.assertIs(label.master, label.pack_info()["in"])
        self.drive(body)

    def test_connection_key_is_masked_empty_submit_stays_and_escape_cancels(self):
        def body(ui):
            ui._settings_home()
            observed = []
            def inspect():
                dialog = next(w for w in ui.root.winfo_children() if w.winfo_class() == "Toplevel")
                entry = next(w for w in descendants(dialog) if w.winfo_class() == "Entry")
                observed.append(entry.cget("show"))
                dialog.event_generate("<Return>")
                observed.append(bool(dialog.winfo_exists()))
                entry.insert(0, "test-only-never-saved")
                dialog.event_generate("<Escape>")
            ui.root.after(50, inspect)
            self.assertIsNone(ui._ask_connection_key())
            self.assertEqual(observed, ["•", True])
            self.assertFalse((self.dir / "ai-key.bin").exists())
        self.drive(body)

    def test_connection_submit_returns_trimmed_input_without_persisting_it(self):
        def body(ui):
            ui._settings_home()
            def submit():
                dialog = next(w for w in ui.root.winfo_children() if w.winfo_class() == "Toplevel")
                entry = next(w for w in descendants(dialog) if w.winfo_class() == "Entry")
                entry.insert(0, "  test-only-never-saved  ")
                dialog.event_generate("<Return>")
            ui.root.after(50, submit)
            self.assertEqual(ui._ask_connection_key(), "test-only-never-saved")
            self.assertFalse((self.dir / "ai-key.bin").exists())
        self.drive(body)
