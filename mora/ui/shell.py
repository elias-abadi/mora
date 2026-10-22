"""mora's two ways in: the tray flyout and the app window.

    tray icon, click        -> TrayFlyout (flyout.py): quick switches
    tray icon, right-click  -> small native menu
    flyout "Settings", Start menu, second start -> AppWindow (app_window.py)

Both live on the Tk thread that ``ControlCenter`` owns (the island and the
selection tools keep running there). Other threads - the tray, the
single-instance listener - only call ``toggle_flyout``/``open_window``; the
work is handed over with a virtual event so that a click shows the flyout at
once instead of on the next poll of the control centre.

The shell holds no settings of its own: it reads and writes through the
callbacks of ``main`` (``set_setting`` refreshes the engine, quiet mode and the
tray) and through ``ControlCenter._change`` for UI-only values.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from pathlib import Path

from mora import shortcuts
from mora.app_version import APP_VERSION

__all__ = ["Shell"]

SAMPLE_MS = 5000
# A click on the tray icon while the flyout is open first takes the focus away
# (the flyout hides itself) and then arrives as a click: within this window
# that click means "close", not "open again".
REOPEN_GUARD = 0.4
SHELL_THEMES = (("System", "system"), ("Light", "light"), ("Dark", "dark"))
LANGUAGE_MODES = (("Detect automatically", "auto"), ("German", "de"), ("English", "en"))


class Shell:
    def __init__(self, centre, *, get_setting, set_setting, change_language, on_quit,
                 on_report=None, get_counters=None, data_dir=None, preview=False):
        self.centre = centre
        self.get = get_setting
        self.set_setting = set_setting
        self.change_language = change_language
        self.on_quit = on_quit
        self.on_report = on_report
        self.get_counters = get_counters
        self.preview = preview
        self.version = APP_VERSION
        self.tray_icon = None
        self.root = None
        self.tk = None
        self.flyout = None
        self.window = None
        self._pending: "queue.Queue" = queue.Queue()
        self._language_lock = threading.Lock()
        self._sample_job = None
        from mora.ui.usage import DailyUsage
        self.usage = DailyUsage(Path(data_dir) / "usage.json" if data_dir and not preview else None)

    # -- any thread ------------------------------------------------------------

    def migrate(self) -> None:
        """Once: the island at the top edge is no longer the way in.

        Stored profiles from before the flyout had access "notch" as their
        default; they now start with the tab off. The live island (activity at
        the top edge) stays on; the tab can be switched back on in the app.
        """
        ui = self.centre.ui
        if not ui.get("shell_v2"):
            if ui.get("access_mode") == "notch":
                ui.set("access_mode", "keyboard")
            ui.set("shell_v2", True)

    def post(self, fn) -> None:
        """Run ``fn`` on the Tk thread as soon as possible."""
        self._pending.put(fn)
        root = self.root
        if root is not None:
            try:
                root.event_generate("<<MoraShell>>", when="tail")
                return
            except Exception:
                pass                    # not in the main loop yet: the poll picks it up
        try:
            self.centre.commands.put(("call", self._drain))
        except Exception:
            logging.exception("shell request could not be queued")

    def toggle_flyout(self) -> None:
        # Take the foreground right from the tray click (the shell grants it to the
        # process owning the icon); the Tk thread then hands it to the flyout.
        icon = self.tray_icon
        hwnd = getattr(icon, "_hwnd", None)
        if hwnd:
            from mora.ui.win11 import bring_to_front
            bring_to_front(hwnd)
        self.post(self._toggle_flyout)

    def open_window(self, page: str | None = None) -> None:
        self.post(lambda: self._open_window(page))

    def close(self) -> None:
        """At shutdown: keep today's counts."""
        try:
            if callable(self.get_counters):
                self.usage.sample(self.get_counters())
            self.usage.save()
        except Exception:
            logging.exception("usage could not be saved")

    # -- Tk thread ---------------------------------------------------------------

    def install(self) -> None:
        """Called on the Tk thread once the control centre's root exists."""
        self.root = self.centre.root
        self.tk = self.centre.tk
        self.root.bind("<<MoraShell>>", lambda _e: self._drain(), add="+")
        self.root.bind("<Destroy>", self._on_destroy, add="+")
        from mora.ui import win11
        win11.set_app_id()
        try:
            from mora.ui.flyout import TrayFlyout
            self.flyout = TrayFlyout(self)
            self.flyout.prepare()
        except Exception:
            logging.exception("tray flyout could not be prepared")
        self._sample()
        self._drain()

    def _on_destroy(self, event) -> None:
        """The Tk thread ends: drop every widget reference on this thread.

        A Tk object freed later on another thread aborts the process ("async
        handler deleted by the wrong thread"); the control centre collects the
        remaining cycles on its thread right after this.
        """
        if event.widget is not self.root:
            return
        self.flyout = None
        self.window = None
        self._sample_job = None
        self.root = None

    def _drain(self) -> None:
        while True:
            try:
                fn = self._pending.get_nowait()
            except queue.Empty:
                return
            try:
                fn()
            except Exception:
                logging.exception("shell request failed")

    def _sample(self) -> None:
        self._sample_job = None
        if callable(self.get_counters):
            try:
                self.usage.sample(self.get_counters())
            except Exception:
                logging.exception("usage sample failed")
        if self.root is not None:
            try:
                self._sample_job = self.root.after(SAMPLE_MS, self._sample)
            except Exception:
                pass

    def _toggle_flyout(self) -> None:
        if self.flyout is None:
            self._open_window(None)
            return
        if self.flyout.visible:
            self.flyout.hide()
        elif time.monotonic() - self.flyout.hidden_at < REOPEN_GUARD and self.flyout.hidden_by_focus:
            return
        else:
            self.flyout.show()

    def _open_window(self, page) -> None:
        if self.flyout is not None and self.flyout.visible:
            self.flyout.hide()
        if self.window is None:
            from mora.ui.app_window import AppWindow
            self.window = AppWindow(self)
        self.window.show(page)

    # -- values ------------------------------------------------------------------

    def value(self, key):
        if key == "language_mode":
            return self.language_mode()
        if key in ("shell_theme", "shell_v2"):
            return self.centre.ui.get(key)
        if key == "notch_tab":
            return self.centre.ui.get("access_mode") == "notch"
        return self.centre._value(key)

    def change(self, key, value) -> None:
        """Change one setting from the flyout or the window (Tk thread)."""
        if key == "language_mode":
            self.set_language_mode(value)
        elif key == "notch_tab":
            self.centre._change("access_mode", "notch" if value else "keyboard")
        elif key == "shell_theme":
            self.centre.ui.set("shell_theme", value)
        elif key == "language":
            self._set_language(value)
        elif key in ("enabled", "auto_language") or key in shortcuts.HOTKEY_KEYS:
            if self.set_setting(key, value) is False:
                logging.warning("setting %s could not be saved", key)
        else:
            self.centre._change(key, value)
        flyout = self.flyout
        if flyout is not None and flyout.visible:
            flyout.refresh()

    def language_mode(self) -> str:
        if self.get("auto_language"):
            return "auto"
        return str(self.get("language") or "en")

    def set_language_mode(self, mode: str) -> None:
        if mode == "auto":
            self.set_setting("auto_language", True)
            return
        self.set_setting("auto_language", False)
        self._set_language(mode)

    def _set_language(self, code: str) -> None:
        if code not in ("de", "en") or code == self.get("language"):
            return
        self.set_setting("language", code)
        if self.preview:
            return

        def switch():
            # Building the other language's engine can take a second: never on the
            # Tk thread, and never two switches at once.
            with self._language_lock:
                try:
                    self.change_language(code)
                except Exception:
                    logging.exception("language switch failed")

        threading.Thread(target=switch, daemon=True, name="language-switch").start()

    def language_label(self) -> str:
        names = {"de": "German", "en": "English"}
        current = names.get(str(self.get("language")), "English")
        return f"{current} (detected)" if self.get("auto_language") else current

    def state_text(self) -> str:
        if not self.get("enabled"):
            return "Paused"
        if getattr(self.centre, "quiet_mode", False):
            return "Quiet in full screen"
        return "On"

    def today(self) -> dict:
        if callable(self.get_counters):
            try:
                self.usage.sample(self.get_counters())
            except Exception:
                pass
        return self.usage.today()

    def last_days(self, days=7) -> dict:
        return self.usage.last_days(days)

    def local_ai_summary(self) -> str:
        try:
            return self.centre._local_ai_summary()
        except Exception:
            return "On this PC"

    def hotkey_label(self, key) -> str:
        return shortcuts.label(key, self.get(key))

    def hotkey_rows(self):
        from mora.ui.control_center import FOCUSED
        rows = (("ai_hotkey", "Improve selection", "Select text, press the shortcut"),
                ("toggle_hotkey", "Pause or resume", "Also wakes mora from quiet mode"))
        if not FOCUSED:
            rows = (("tools_hotkey", "Tools", "Opens snippets, AI and translation"),) + rows + (
                ("translation_hotkey", "Translate selection", ""),
                ("calc_hotkey", "Calculate selection", ""))
        return rows

    # -- words -------------------------------------------------------------------

    @property
    def words(self):
        return self.centre.uncertainty

    def word_action(self, operation: str, word: str):
        """Future of an engine word action ("add", "remove", "ignore")."""
        return self.words.request(operation, word)

    def phrase_memory(self):
        try:
            return self.centre._phrase_memory()
        except Exception:
            return None

    # -- actions -----------------------------------------------------------------

    def quit(self) -> None:
        if self.flyout is not None:
            self.flyout.hide()
        if callable(self.on_quit):
            threading.Thread(target=self.on_quit, daemon=True, name="quit").start()

    def report(self) -> None:
        if callable(self.on_report):
            try:
                self.on_report()
            except Exception:
                logging.exception("diagnostics folder could not be opened")
