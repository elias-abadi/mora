"""The first-start introduction is readable and persists only on completion."""
from unittest.mock import patch
from test_control_center import UiCase
from mora.ui.ui_state import UiState

def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)

class TestOnboarding(UiCase):
    def test_completion_persists_and_welcome_is_not_queued_again(self):
        def body(ui):
            ui._show_welcome()
            window = ui._welcome_window
            ui.root.update()
            text = ' '.join(str(w.cget('text')) for w in descendants(window)
                            if w.winfo_class() == 'Label')
            for required in ('Tab', 'Ctrl+Z', 'Password', 'locally', 'optional'):
                self.assertIn(required.lower(), text.lower())
            button = next(w for w in descendants(window) if w.winfo_class() == 'Button')
            with patch.object(ui, 'greet') as greet:
                button.invoke()
                greet.assert_called_once()
            self.assertTrue(UiState(ui.ui.path).get('onboarding_complete'))
            self.assertIsNone(ui._welcome_window)
            with patch.object(ui, '_ensure_thread') as start:
                ui.welcome()
                start.assert_not_called()
        self.drive(body)

    def test_dismissal_does_not_complete_and_layout_fits_at_common_scales(self):
        def body(ui):
            for scale in (1, 1.25, 1.5, 2):
                ui.scale = scale
                ui._show_welcome()
                window = ui._welcome_window
                ui.root.update()
                for widget in descendants(window):
                    if widget.winfo_class() in ('Label', 'Button') and widget.winfo_manager():
                        self.assertGreaterEqual(widget.winfo_height(), widget.winfo_reqheight(), (scale, window.geometry(), widget.cget("text")))
                        self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(),
                                             window.winfo_rooty() + window.winfo_height())
                window.destroy()
                self.assertFalse(UiState(ui.ui.path).get('onboarding_complete'))
        self.drive(body)

    def test_preview_never_starts_the_introduction(self):
        def body(ui):
            ui.preview = True
            with patch.object(ui, '_ensure_thread') as start:
                ui.welcome()
                start.assert_not_called()
        self.drive(body)
