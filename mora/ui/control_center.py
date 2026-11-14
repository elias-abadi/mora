"""mora's tools window: the island at the top edge, the tools bar and the
compact workspace.

Three stages in a single borderless window:

    tab      the resting island at the top edge (or nothing)
      |      hover / click / shortcut
    bar      snippets, translate, AI, optional calculator, settings
      |      click on an icon
    field    input line and a list operated with the arrow keys

Escape collapses it again, as does a click outside; writing assistance keeps
running. ``open()``/``close()`` behave as before, the tray is the second way
in.

Light cards and black surfaces form a shared identity with the suggestion
card. Green is reserved for switches that are on.

Commands are evaluated only in this window (``palette.py``). Inserting goes
through the optional callback interface; without a callback the text is
copied, and the UI says so.

``python -m mora.ui.control_center --preview`` opens an isolated preview.
"""
from __future__ import annotations

import inspect
import logging
import queue
import threading
import time
from pathlib import Path

from mora.ui import glyphs
from mora.ui import palette
from mora.ui import screens
from mora import shortcuts
from mora.app_paths import user_data_dir
from mora.app_version import APP_VERSION
from mora.ui.glyphs import ACCENT, BORDER, CARD, HOVER, MUTED, SELECTED, TEXT
from mora.snippets import SnippetError, SnippetStore
from mora.ui.ui_state import ARCHIVED_TOOLS, UiState
from mora.ui.appearance import LIGHT, palette as appearance_palette
from mora.ui.workspace_ui import WorkspaceUi, tool_items

BASE_DIR = user_data_dir()
KEY_COLOR = "#FF00FE"           # colour key for the rounded corners
DANGER = "#A33F36"
# Light input area with a fine border on cream cards.
FIELD = "#F1F3EE"
# Keep placeholder text visibly quieter than real input so it is not mistaken for content.
PLACEHOLDER = "#777B72"

# Logical sizes; everything goes through p() and thus through the monitor scale.
DOT = 22                        # retracted
NOTCH_W = 44                    # Idle tab at the top edge of the screen.
NOTCH_H = 8
NOTCH_SIDE_PAD = 6              # little padding: the drawer follows the number of icons
ICON = 18                       # icons in the bar
GAP = 3
BAR_PAD = 2                     # padding above and below the bar icons
MARGIN = 4                      # margin in which the rounded corner stays visible
PANEL_W = 316
SEARCH_W = 316
# The focused interface is smaller: four tiles on the home, short settings.
FOCUSED_W = 268
TILE_H = 62
TILE_ICON = 22
CALC_W = 256
SEARCH_ROW_H = 40
# Compact. Two text lines at font size+2 need a good 36 points;
# tools/screenshots.py checks at 100/125/150/200 % that nothing is clipped.
ROW_H = 40
SETTINGS_ROW_H = 34
SNIPPET_ROW_H = 44
SNIPPET_BORDER = "#E8EEE5"
ROWS = 5                        # visible rows
CARET_GAP = 14                  # distance of the dot from the caret
MODES = ("snippets", "calc", "settings")
# mora does two things: writing help while typing and the AI revision of a
# selection (ARCHIVE.md). With the archive active the interface shows only
# those; MORA_ARCHIVED_TOOLS=1 brings back the old one for the tests of the
# archived code.
FOCUSED = bool(ARCHIVED_TOOLS)
# Direct tool navigation instead of a search magnifier in front. Disabled
# tools disappear from the bar; settings stay reachable.
NOTCH_ICONS = ("settings",) if FOCUSED else ("snippets", "translate", "ai", "calc", "settings")
HOTKEY_SETTINGS = tuple(row for row in (
    ("tools_hotkey", "Tools"),
    ("ai_hotkey", "AI"),
    ("translation_hotkey", "Translate"),
    ("toggle_hotkey", "Pause or resume"),
    ("calc_hotkey", "Calculate selection"),
) if not FOCUSED or row[0] in ("toggle_hotkey",))
MODE_PREFIX = {"search": "", "calc": "/calc ", "snippets": "/snippet "}
MODE_HINT = {"search": "Search or /command", "calc": "Calculate",
             "snippets": "Click to copy · + new snippet", "settings": "Search or choose a section"}
# Short form for the placeholder in the field. The long hint stays in the
# footer; inside the field it would look like typed text. The calculator line
# gets no placeholder: the large zero below already shows that it calculates.
MODE_PLACEHOLDER = {"search": "Search settings" if FOCUSED else "Search tools and snippets",
                    "snippets": "Find a snippet", "settings": "Find any setting"}
WORKSPACE_HINT = "↑↓  Navigate     ↵  Open     esc  Close"

INSERT_TIMEOUT_MS = 5000
# Outcomes of the insertion path (hook.TypingAssistant.request_text_insert).
# "sent" means: Windows accepted the input - not that the target application
# took over the whole text.
INSERT_OUTCOMES = {
    "sent": (True, "Sent to the target app"),
    "stale": (False, "Not inserted · Target or focus changed"),
    "unverified": (False, "Not inserted · Could not verify the text"),
    "busy": (False, "Release modifier keys and try again"),
    "invalid": (False, "Not inserted · Invalid text or target"),
    "failed": (False, "Insertion failed · Not retried"),
}
AI_REPLACE_OUTCOMES = {
    "sent": (True, "Selection improved"),
    "unchanged": (True, "No changes needed"),
    "busy": (False, "Please release modifier keys"),
    "selection_changed": (False, "The selection changed"),
    "stale": (False, "Target or focus changed"),
    "unverified": (False, "Could not verify the selection"),
    "failed": (False, "Could not replace the selected text"),
}

# The settings are a list like everything else: select, Enter. "toggle"
# switches, "cycle" steps through the values and "hotkey" starts recording the
# next safe keyboard shortcut.
CYCLES = {
    # Two variants: the island, or nothing visible - then only the shortcut.
    "access_mode": [("Notch", "notch"), ("Off", "keyboard")],
    "language": [("German", "de"), ("English", "en")],
    "translation_target": [("English", "en"), ("German", "de")],
    **shortcuts.CHOICES,
    "overlay_style": [("Card", "bubble"), ("Inline", "inline")],
    "card_style": [("Capsule", "capsule"), ("Slim", "slim"), ("Word only", "minimal"), ("Paper", "paper")],
    "suggest_timing": [("At once", "instant"), ("After a pause", "pause")],
    # English contractions: neutral leaves them as typed.
    "style": [("Neutral", "neutral"), ("Casual", "informal"), ("Formal", "formal")],
    # How far the AI may intervene in the selection (ai_improver.MODES). "Correct"
    # is the default.
    "ai_mode": [("Correct", "correct"), ("Refine", "refine"),
                ("Rewrite", "rewrite")],
    "ai_prompt_mode": [("Standard", "standard"), ("Custom", "custom")],
    "translation_prompt_mode": [("Standard", "standard"), ("Custom", "custom")],
}
# Free-text settings: hint in the input field and whether it is multi-line.
TEXT_SETTINGS = {
    "ai_prompt": ("Adjust the prompt or write your own.", True),
    "translation_prompt": ("Adjust the translation prompt or write your own.", True),
    "ai_endpoint": ("Connection address. Leave empty to use the default.", False),
    "ai_model": ("Model name. Leave empty to use the default.", False),
}
PROMPT_MODE_KEYS = {
    "ai_prompt": "ai_prompt_mode",
    "translation_prompt": "translation_prompt_mode",
}
TOOL_SETTINGS = {"snippets": "snippets_enabled", "calc": "calculator_enabled",
                 "ai": "ai_enabled", "translate": "translation_enabled"}
WRITING_SETTINGS = (
    ("enabled", "Writing assistance", "toggle"),
    ("language", "Writing language", "cycle"),
    ("auto_language", "Detect writing language", "toggle"),
    ("autofill", "Complete words", "toggle"),
    ("autocorrect", "Correct spelling", "toggle"),
    ("commas", "Add commas", "toggle"),
    ("fix_case", "Fix capitalization", "toggle"),
    ("overlay", "Show suggestions", "toggle"),
    # "Underline uncertain words" is hidden: no part of the application provides
    # word positions on screen yet (UncertaintyUi.publish is never called). A
    # switch without effect costs trust.
    ("style", "Writing style", "cycle"),
    ("tab_space", "Space after completing with Tab", "toggle"),
)
TOOL_SETTINGS_PAGE = tuple(row for row in (
    ("snippets_enabled", "Snippets", "toggle"),
    ("translation_enabled", "Translate selection", "toggle"),
    ("ai_enabled", "Improve selection", "toggle"),
    ("calculator_enabled", "Calculator", "toggle"),
) if row[0] not in ARCHIVED_TOOLS)
AI_SETTINGS = (
    ("ai_mode", "What the AI may change", "cycle"),
    ("ai_prompt_mode", "AI prompt", "cycle"),
    ("ai_prompt", "Your instructions for the AI", "text"),
    ("translation_target", "Translate to", "cycle"),
    ("translation_prompt_mode", "Translation prompt", "cycle"),
    ("translation_prompt", "Your translation instructions", "text"),
)
CONNECTION_SETTINGS = (
    ("ai_endpoint", "AI endpoint", "text"),
    ("ai_model", "AI model", "text"),
)
SHORTCUT_SETTINGS = tuple(row for row in (
    ("tools_hotkey", "Tools shortcut", "hotkey"),
    ("ai_hotkey", "Improve selection shortcut", "hotkey"),
    ("translation_hotkey", "Translate selection shortcut", "hotkey"),
    ("toggle_hotkey", "Pause or resume shortcut", "hotkey"),
    ("calc_hotkey", "Calculate selection shortcut", "hotkey"),
) if not FOCUSED or row[0] in ("toggle_hotkey",))
# The local model (mora/ai): whether it helps while typing, and the revision of
# a selection on the shortcut. Prompts, translation and the cloud connection
# belong to the archived interface.
LOCAL_AI_SETTINGS = (
    ("local_ai", "AI while typing", "toggle"),
)
APP_SETTINGS = (
    ("access_mode", "Access point", "cycle"),
    ("notch_activity", "Brief action feedback", "toggle"),
    ("start_with_windows", "Launch at login", "toggle"),
    ("overlay_style", "Suggestion style", "cycle"),
) + SHORTCUT_SETTINGS
SETTINGS = ((WRITING_SETTINGS + LOCAL_AI_SETTINGS + APP_SETTINGS) if FOCUSED else
            (WRITING_SETTINGS + TOOL_SETTINGS_PAGE + AI_SETTINGS + CONNECTION_SETTINGS + APP_SETTINGS))
# Import compatibility for older extensions. The UI no longer has a separate
# advanced tier; every visible setting belongs to one named section above.
ADVANCED_SETTINGS = ()
SETTINGS_BY_PAGE = {
    "writing": WRITING_SETTINGS,
    "tools": TOOL_SETTINGS_PAGE,
    "ai": LOCAL_AI_SETTINGS if FOCUSED else AI_SETTINGS,
    "connection": CONNECTION_SETTINGS,
    "appearance": APP_SETTINGS,
}
SETTINGS_PAGE_TITLES = {
    "writing": "Writing",
    "tools": "Tools",
    "ai": "AI" if FOCUSED else "AI & translation",
    "connection": "Connection",
    "appearance": "App & shortcuts",
}
SETTINGS_SECTIONS = ((
    ("writing", "Writing", "Language and correction"),
    ("ai", "AI", "On this PC"),
    ("appearance", "App & shortcuts", "Access and startup"),
    ("words", "Words", "Dictionary and review"),
) if FOCUSED else (
    ("writing", "Writing", "Language and correction"),
    ("tools", "Tools", "Available actions"),
    ("ai", "AI & translation", "Prompts and connection"),
    ("appearance", "App & shortcuts", "Access and startup"),
    ("words", "Words", "Dictionary and review"),
))


class _QuietNotch:
    """Accepts messages and shows nothing (see `ControlCenter.live`)."""

    def __getattr__(self, _name):
        return lambda *args, **kwargs: None


def _changed(before, after_):
    """"4 words changed" - words the AI touched."""
    import difflib
    a, b = str(before).split(), str(after_).split()
    n = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2
            in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes() if tag != "equal")
    if n <= 0:
        return "only spacing"
    return f"{n} word{'s' if n != 1 else ''} changed"


def _create_tk_root(tk, attempts=4, pause=0.15):
    """tk.Tk() with a short retry.

    At process start Windows occasionally refuses to read single Tcl files
    ("couldn't read file .../ttk/combobox.tcl: no such file or directory",
    although it exists) - seen in the test suite on changing files. For a user
    that would mean no tools window for the whole session. A second attempt a
    fraction of a second later succeeds.
    """
    import time
    for attempt in range(attempts):
        try:
            return tk.Tk()
        except tk.TclError:
            if attempt == attempts - 1:
                raise
            logging.warning("Tk start failed, retrying (%d/%d)", attempt + 1, attempts)
            time.sleep(pause * (attempt + 1))


class ControlCenter(WorkspaceUi):
    """Interface: open(), close(), commands.

    Optional:
      on_insert(text, target) - give text to the target application
      capture_target()        - capture the target before the focus moves
      get_caret()             - caret rectangle (x, y, height) of the target
    """

    # Quiet mode (quiet_mode.py, set by main): island and grip disappear.
    quiet_mode = False

    def __init__(self, get_setting, set_setting, change_language, *, preview=False,
                 on_quit=None, on_insert=None, capture_target=None, get_caret=None,
                 base_dir=None, animate=False, get_field=None, ai=None,
                 translator=None, selection_text=None, on_replace_selection=None,
                 uncertainty=None, live=None, on_undo=None, on_notch_area=None,
                 on_type=None, on_snippet_hotkeys=None, on_modal_keys=None):
        from mora.ui.uncertainty_ui import UncertaintyUi
        from mora.ui.notch_live import Live
        self.uncertainty = uncertainty or UncertaintyUi()
        # The live island (notch_live.py): what just happened, without flicker.
        # `on_undo(epoch)` undoes a fresh correction, `on_notch_area(rect)` tells the
        # hook where a click must not discard the input context.
        self.live = live or Live()
        self.on_undo = on_undo
        # `on_modal_keys(callback or None)`: Enter/Esc go to the revision preview
        # through the hook while it is open (revision_preview.py).
        self.on_modal_keys = on_modal_keys
        self._revision_preview = None
        self.on_notch_area = on_notch_area
        # Snippet via its own shortcut: `on_type(text, target)` inserts at the caret
        # (hook.request_typing), `on_snippet_hotkeys` receives {Shortcut: snippet id}
        # for the hook.
        self.on_type = on_type
        self.on_snippet_hotkeys = on_snippet_hotkeys
        self._snippet_hotkey_value = ""
        self._live_image = None
        self._live_job = None
        self._live_metrics = None
        self._live_cap_hover = False
        self._live_pulse = 0
        self._word_page = None
        self._settings_page = "home"
        self._word_job = None
        self.get = get_setting
        self.set = set_setting
        self.change_language = change_language
        self.preview = preview
        # Motion when expanding. Off in tests: they read the geometry right after
        # drawing and must find the final value there, not an intermediate frame.
        from mora.ui.ui_widgets import motion_allowed
        self.animate = bool(animate) and motion_allowed()
        self._geometry = None
        self.on_quit = on_quit
        self.on_insert = on_insert
        self.capture_target = capture_target
        self.get_caret = get_caret
        self.get_field = get_field
        self.ai = ai
        self.translator = translator
        self.selection_text = selection_text
        self.on_replace_selection = on_replace_selection
        self._ai_job = None
        self._ai_message = ""
        self._ai_busy = False
        self._ai_anim_job = None
        self._ai_icon = None
        self._ai_title = None
        self._translate_job = None
        self._translate_message = ""
        self._translate_busy = False
        self._translate_icon = None
        self._translate_title = None
        self._field = None
        self._handle_kind = "field"
        self._handle_dimensions = (32, 18)
        self._handle_hover = False
        self._handle_hover_progress = 0.0
        self._hover_job = None
        self._notch_area = None
        self._notch_entered = None
        self._notch_left = None
        self._notch_rearm = False
        self._hotkey_recording = None
        self._hotkey_buttons = {}
        self._snippet_draft = ""
        self._notice_job = None
        self._feedback_text = ""
        self.commands = queue.Queue()
        self.thread = None
        self._lock = threading.Lock()
        self._target = None
        # The callback may take one argument (text) or two (text, target).
        self._insert_arity = 2
        if callable(on_insert):
            try:
                self._insert_arity = min(2, len([
                    p for p in inspect.signature(on_insert).parameters.values()
                    if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]))
            except (TypeError, ValueError):
                self._insert_arity = 1
        folder = Path(base_dir) if base_dir else BASE_DIR
        suffix = "_preview" if preview else ""
        self.snippets = SnippetStore(folder / f"snippets{suffix}.json")
        self.ui = UiState(folder / f"ui_state{suffix}.json")
        if self.ui.get("access_mode") in ("context", "edge"):
            # Only island or off are offered.
            self.ui.set("access_mode", "notch")
        self._colors = appearance_palette(self.ui.get("theme"))
        self._report_snippet_hotkeys()
        self.card_photos = {}
        self._notch_hover_sets = {}

    @property
    def colors(self):
        return getattr(self, "_colors", LIGHT)

    def _set_theme(self, mode):
        if mode not in ("light", "dark"):
            return
        self.ui.set("theme", mode)
        self._colors = appearance_palette(mode)
        self.icon_photos.clear()
        self.card_photos.clear()
        self._notch_hover_sets.clear()
        self._configure_style()
        self._render()
        if self.entry is not None:
            self.entry.focus_set()

    def _theme_control(self, parent):
        group = self.tk.Frame(parent, bg=self.colors.CARD)
        group.pack(side="right")
        for mode, icon, label in (("light", "sun", "Light"), ("dark", "moon", "Dark")):
            button = self._icon_button(group, icon, active=self.ui.get("theme") == mode,
                                       command=lambda value=mode: self._set_theme(value))
            self._tooltip(button, label)

    # -- outward interface ---------------------------------------

    def start(self):
        """Show only the dot, without the field - for starting in the background."""
        self._ensure_thread()

    def open(self):
        """Request the field. The target is captured here, before the focus moves."""
        self._capture()
        self._ensure_thread()
        self.commands.put(("open", ""))

    def open_command(self, prefix="/"):
        """Open the field at the caret and fill it with ``prefix``.

        Meant for the keyboard path: if the hook sees a "/" at the start of a word,
        this call opens the selection right at the input.
        """
        self._capture()
        self._ensure_thread()
        self.commands.put(("open", str(prefix)))

    def welcome(self):
        """Show the introduction once, including launches at login."""
        if not self.preview and not self.ui.get("onboarding_complete"):
            self._ensure_thread()
            self.commands.put("welcome")

    def _show_welcome(self):
        existing = getattr(self, "_welcome_window", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        tk = self.tk
        window = tk.Toplevel(self.root)
        self._welcome_window = window
        window.title("Welcome to mora")
        window.configure(bg=self.colors.CARD)
        window.resizable(False, False)
        body = tk.Frame(window, bg=self.colors.CARD, padx=self.p(24), pady=self.p(20))
        body.pack(fill="both", expand=True)
        def label(text, size=10, bold=False):
            item = tk.Label(body, text=text, bg=self.colors.CARD, fg=self.colors.TEXT,
                            font=self.font(size, bold=bold),
                            justify="left", anchor="w", wraplength=self.p(460))
            item.pack(fill="x", pady=(0, self.p(8)))
            return item
        label("A little help while you type", 16, True)
        if FOCUSED:
            label("mora completes words and fixes typos as you type, across your Windows apps - "
                  "with a small AI model that runs on this PC. Capitalization and commas for "
                  "German and English come from mora's own rules.")
            label("Tab accepts a visible completion. Ctrl+Z undoes a correction.")
            label(f"Improve a selection: {self._hotkey_label('ai_hotkey')}\n"
                  f"Pause or resume: {self._hotkey_label('toggle_hotkey')}\n"
                  "You can change these shortcuts in Settings.")
            label("Everything runs on this PC, the AI included. Nothing you type is sent anywhere. "
                  "Your profile keeps learned words and counts. Password fields are skipped; "
                  "assistance pauses if field privacy cannot be verified.")
        else:
            label("Spelling, capitalization and commas for German and English, across your Windows apps.")
            label("Tab accepts a visible completion. Ctrl+Z undoes a correction.")
            label(f"Open tools: {self._hotkey_label('tools_hotkey')}\nPause or resume: {self._hotkey_label('toggle_hotkey')}\nYou can change these shortcuts in Settings.")
            label("Assistance runs locally. Your profile keeps learned words and counts. Password fields are skipped; assistance pauses if field privacy cannot be verified.")
            label("AI and translation are optional. AI sends only your selection to the service you connect. Translation uses a local model or your configured provider. Ordinary typing is not sent.")
        status = label("")
        status.pack_forget()
        def finish():
            if self.ui.set("onboarding_complete", True):
                window.destroy()
                self._welcome_window = None
                self.greet()
            else:
                status.configure(text="Could not save the preference. Please try again.")
                status.pack(fill="x", before=button)
        button = tk.Button(body, text="Start writing", command=finish, font=self.font(10, bold=True),
                           bg=self.colors.TEXT, fg=self.colors.CARD,
                           activebackground=self.colors.PRIMARY_HOVER, activeforeground=self.colors.CARD,
                           relief="flat", bd=0, highlightthickness=0, cursor="hand2",
                           padx=self.p(18), pady=self.p(8))
        button.pack(anchor="e", pady=(self.p(4), 0))
        window.bind("<Return>", lambda _event: finish())
        window.update_idletasks()
        # Center on the primary screen; the window has no parent position to follow.
        x = max(0, (window.winfo_screenwidth() - window.winfo_reqwidth()) // 2)
        y = max(0, (window.winfo_screenheight() - window.winfo_reqheight()) // 3)
        window.geometry(f"+{x}+{y}")
        window.lift()
        button.focus_set()

    def greet(self):
        """At start-up: a short hint in the island instead of the menu.

        Opening the menu on every start took the focus away from the editor. With
        the island a calm "mora is on" plus the shortcut is enough; without the
        island the menu still opens - otherwise nothing would be visible at all.
        """
        if self._live_enabled() and getattr(self, "live", None) is not None:
            self.live.hint("mora is on", self._hotkey_label("ai_hotkey" if FOCUSED else "tools_hotkey"))
            return
        if callable(getattr(self, "open_window", None)):
            # The app window (shell.py) is the way in; the tools field is not.
            self.open_window()
            return
        self.open()

    def close(self, timeout=1.0):
        self.commands.put("quit")
        thread = self.thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, float(timeout)))
        return thread is None or not thread.is_alive()

    def toggle(self):
        self._capture()
        self._ensure_thread()
        self.commands.put(("toggle", ""))

    def improve_selection(self):
        """Shortcut path; never reuse a selection captured in an older window."""
        self._target = None
        self._capture(copy=True)
        self._ensure_thread()
        self.commands.put(("ai", ""))

    def translate_selection(self):
        """Shortcut path; capture the current selection and target afresh."""
        self._target = None
        self._capture(copy=True)
        self._ensure_thread()
        self.commands.put(("translate", ""))

    def calculate_selection(self):
        """Shortcut: calculate the selected expression and put the result after it."""
        self._target = None
        self._capture(copy=True)
        self._ensure_thread()
        self.commands.put(("calc_selection", ""))

    def insert_snippet(self, snippet_id, target=0):
        """Snippet shortcut: insert its content at the caret.

        `target`: the window in which the shortcut was pressed (hook). No `_capture`
        - that reads the application's text and returned window 0 in WhatsApp and
        browser fields; then the snippet was only copied.
        """
        self._ensure_thread()
        self.commands.put(("snippet_hotkey", (snippet_id, int(target or 0))))

    def _report_snippet_hotkeys(self):
        if not callable(self.on_snippet_hotkeys):
            return
        try:
            bindings = ({} if self.snippets.read_only or not self._tool_enabled("snippets")
                        else self.snippets.hotkey_bindings())
            self.on_snippet_hotkeys(bindings)
        except Exception:
            logging.exception("snippet shortcuts could not be reported")

    def _ensure_thread(self):
        with self._lock:
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, daemon=True, name="mora-settings")
                self.thread.start()

    def _capture(self, *_, copy=False):
        """Get the caller's target. An empty result does not replace a good one.

        `copy`: AI/translation via shortcut may read the selection through the
        clipboard if the application exposes no text (tool_bridge).
        """
        if not callable(self.capture_target):
            return
        # Hovering the notch (a browser's tab strip sits right there) expanded it
        # again and again, and every expansion read the selection through UI
        # Automation - up to 0.75 s each, 95 times a minute in a real log. The same
        # window within 1.5 s keeps its target; shortcuts (copy=True) always read.
        from mora.win.hook import foreground_target
        now = time.monotonic()
        window = foreground_target()
        last = getattr(self, "_captured_at", None)
        if (not copy and last is not None and last[1] == window
                and now - last[0] < 1.5 and self._target is not None):
            return
        self._captured_at = (now, window)
        try:
            try:
                target = (self.capture_target(copy=True) if copy
                          else self.capture_target())
            except TypeError:
                target = self.capture_target()
        except Exception:
            logging.exception("target window could not be captured")
            return
        if target:
            self._target = target

    # -- Window ----------------------------------------------------------

    def _run(self):
        try:
            import tkinter as tk
            self.tk = tk
            self.root = _create_tk_root(tk)
            self.root.withdraw()
            self.root.overrideredirect(True)
            self.root.title(f"mora {APP_VERSION}")
            from PIL import ImageTk
            from mora.ui.brand import icon_image
            self._window_icon = ImageTk.PhotoImage(icon_image(size=64), master=self.root)
            self.root.iconphoto(True, self._window_icon)
            self.root.configure(bg=KEY_COLOR)
            from tkinter import ttk
            self._configure_style()
            try:
                self.root.attributes("-topmost", True)
                self.root.attributes("-transparentcolor", KEY_COLOR)
            except tk.TclError:
                pass
            self.scale = 1.0
            self.stage = "dot"
            self.mode = "search"
            self.query = ""
            self.selected = 0
            self.offset = 0
            self.items = []
            self.editing = None
            self.notice = ""
            self._feedback_text = ""
            self._notice_job = None
            self.footer = None
            self.list_frame = None
            self.entry = None
            self.body = None
            self.icon_photos = {}
            self.card_photos = {}
            self._notch_hover_sets = {}
            self._drag = None
            self._caret_still = 0
            self._last_caret = None
            self._enabled_shown = None
            self.pos = self._start_position()
            self._apply_scale(force=True)
            self.canvas = tk.Canvas(self.root, highlightthickness=0, bd=0, bg=KEY_COLOR)
            self.canvas.place(x=0, y=0, relwidth=1, relheight=1)
            self.canvas.bind("<Motion>", self._live_pointer, add="+")
            self.canvas.bind("<Enter>", lambda e: self._live_over(True), add="+")
            self.canvas.bind("<Leave>", lambda e: self._live_over(False), add="+")
            self.root.bind("<Escape>", lambda e: self._stop(self._escape))
            self.root.bind("<Destroy>", lambda e: (self._cancel_motion(), self._cancel_focus_check(),
                                                    self._clear_feedback())
                           if e.widget is self.root else None)
            self.root.bind("<Control-Alt-space>", lambda e: self._stop(self._dismiss))
            self.root.bind("<Alt-Left>", lambda e: self._stop(self._go_back))
            self.root.bind("<Control-comma>", lambda e: self._stop(self._settings_home)
                           if self.stage == "panel" else None)
            self.root.bind("<Control-l>", lambda e: self._stop(self._focus_search))
            self.root.bind("<Control-n>", self._new_snippet_shortcut)
            self.root.bind("<FocusOut>", self._maybe_collapse)
            self._render()
            if not callable(self.get_field) and self.ui.get("access_mode") != "keyboard":
                self.root.deiconify()
            self.root.after(60, self._poll)
            self.root.mainloop()
        except Exception:
            logging.exception("mora control center")
        finally:
            # Every widget reference keeps the Tk interpreter alive; they must be released
            # in exactly this thread ("async handler deleted by the wrong thread" if the
            # main thread cleans up later).
            for name in ("root", "canvas", "body", "entry", "footer", "list_frame", "list_viewport", "list_scrollbar",
                         "card_photo", "dot_photo", "icon_photos", "card_photos",
                         "_notch_hover_sets", "tk", "_activity", "_activity_caption",
                         "_status_message", "_ai_icon", "_ai_title", "_translate_icon", "_translate_title",
                         "f_name", "f_text", "_snippet_save", "_window_icon", "_brand_photo",
                         "_hotkey_buttons", "_welcome_window", "calc_display", "calc_value", "_notice_job"):
                self.__dict__.pop(name, None)
            self.items = []
            # Widget cycles (the flyout and the app window of shell.py among them)
            # must be freed on this thread, not by a later collection elsewhere.
            import gc
            gc.collect()

    # -- scale, size, placement ---------------------------------------

    def _configure_style(self):
        from tkinter import ttk
        style = ttk.Style(self.root)
        if style.theme_use() != "clam":
            style.theme_use("clam")
        # With padding=5 the combobox was taller than its row and bumped into its
        # neighbours; in the selection colour it also looked like a second selection
        # on every row. Now inset like every other field and flat enough for the row.
        style.configure("mora.TCombobox", fieldbackground=self.colors.FIELD, background=self.colors.FIELD,
                        foreground=self.colors.TEXT, arrowcolor=self.colors.MUTED, bordercolor=self.colors.FIELD,
                        lightcolor=self.colors.FIELD, darkcolor=self.colors.FIELD, padding=2, arrowsize=10)
        style.map("mora.TCombobox", fieldbackground=[("readonly", self.colors.FIELD)],
                  foreground=[("readonly", self.colors.TEXT), ("active", self.colors.ACCENT)],
                  arrowcolor=[("active", self.colors.ACCENT)],
                  selectbackground=[("readonly", self.colors.FIELD)],
                  selectforeground=[("readonly", self.colors.TEXT)],
                  background=[("active", self.colors.FIELD)])
        self.root.option_add("*TCombobox*Listbox.background", self.colors.SELECTED)
        self.root.option_add("*TCombobox*Listbox.foreground", self.colors.TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", self.colors.BORDER)
        self.root.option_add("*TCombobox*Listbox.selectForeground", self.colors.ACCENT)
        self.root.option_add("*TCombobox*Listbox.font", ("Segoe UI", 10, "normal"))

    def p(self, n):
        return max(1, round(n * self.scale))

    def _font_families(self):
        """Segoe UI Variable where available (Windows 11), otherwise Segoe UI.

        Emphasis uses semibold rather than bold - like the island (notch_render).
        Determined once per window.
        """
        families = getattr(self, "_families", None)
        if families is None:
            families = ("Segoe UI", "Segoe UI", "bold")
            if getattr(self, "root", None) is None:
                return families     # no window yet: do not commit
            try:
                import tkinter.font as tkfont
                present = set(tkfont.families(self.root))
                if {"Segoe UI Variable Text", "Segoe UI Variable Text Semibold"} <= present:
                    families = ("Segoe UI Variable Text", "Segoe UI Variable Text Semibold", "normal")
            except Exception:
                pass
            self._families = families
        return families

    def font(self, size, bold=False):
        normal, semibold, weight = self._font_families()
        return (semibold if bold else normal, -self.p(size + 2 if size <= 12 else size),
                weight if bold else "normal")

    def _start_position(self):
        x, y = self.ui.get("bubble_x"), self.ui.get("bubble_y")
        if isinstance(x, int) and isinstance(y, int):
            return x, y
        area = screens.work_area(0, 0)
        size = round(DOT * screens.dpi_scale(area.left, area.top))
        return area.right - size - 40, area.bottom - size - 40

    def _apply_scale(self, force=False):
        """Adopt the scale of the monitor the dot is currently on."""
        x, y = self.pos
        area = screens.work_area(x, y)
        scale = min(max(screens.dpi_scale(x, y), 1.0), (area.height - 40) / 480.0)
        scale = max(scale, 0.8)
        if not force and abs(scale - self.scale) < 0.01:
            return False
        self.scale = scale
        self.icon_photos = {}
        self.card_photos = {}
        self._notch_hover_sets = {}
        return True

    def _size(self):
        """Size of the window at the current stage."""
        m = self.p(MARGIN)
        if self.stage == "live" and self._live_metrics is not None:
            return self._live_metrics.width, self._live_metrics.height
        if self.stage == "dot":
            if self.ui.get("access_mode") == "notch":
                return self.p(NOTCH_W), self.p(NOTCH_H)
            if callable(self.get_field):
                return tuple(self.p(n) for n in self._handle_dimensions)
            return self.p(DOT), self.p(DOT)
        if self.stage == "bar":
            if self.ui.get("access_mode") == "notch":
                icon_width = self.p(ICON) + 2 * self.p(GAP)
                width = 2 * self.p(NOTCH_SIDE_PAD) + (len(self._visible_notch_icons()) + 1) * icon_width
                return max(self.p(NOTCH_W), width), self.p(30)
            icon, gap = self.p(ICON), self.p(GAP)
            width = 2 * m + self.p(DOT + 12) + (len(self._visible_notch_icons()) + 1) * (icon + 2 * gap)
            return width, self.p(ICON + 2 * BAR_PAD) + 2 * m
        width = self.p(FOCUSED_W if FOCUSED else PANEL_W)
        if self.stage == "panel" and self.mode in ("ai", "translate"):
            # Error text can wrap to two lines and the setup button still has
            # to remain entirely inside the rounded lower edge.
            return width, self.p(184)
        if self.stage == "panel" and self.mode == "calc":
            return self.p(CALC_W), self.p(296)
        if self.stage == "editor":
            # Feedback always has its place, so validation errors appear immediately
            # without making the form jump. The primary action also has a fixed lane and
            # can never be clipped by the text.
            return width, 2 * m + self.p(344)
        rows = self._list_rows()
        if self.mode == "search":
            # The header is one line instead of brand + status line.
            # Tiles need no footer line: 18 px less.
            return (self.p(FOCUSED_W if FOCUSED else SEARCH_W),
                    self.p(80 if self._home_tiles() else 88) + rows * self._row_pixels())
        if self.mode == "snippets":
            return width, self.p(120) + rows * self._row_pixels()
        if self.mode == "settings":
            return width, self.p(120) + rows * self._row_pixels()
        return width, self.p(124) + rows * self.p(ROW_H)

    def _place(self, w, h):
        """Grow out of the dot and stay entirely inside the work area."""
        x, y = self.pos
        area = screens.work_area(x + self.p(DOT) // 2, y + self.p(DOT) // 2)
        keyboard_panel = self.ui.get("access_mode") == "keyboard" and self.stage in ("panel", "editor")
        if keyboard_panel:
            area = getattr(self, "_keyboard_area", None) or area
            centre, top = getattr(self, "_keyboard_anchor", (area.left + area.width // 2,
                                                            area.top + round(area.height * .22)))
            x, y = centre - w // 2, top
        elif self.ui.get("access_mode") == "notch":
            area = self._notch_area or area
            x = area.left + (area.width - w) // 2
            y = area.top
        elif callable(self.get_field) and self.stage != "dot":
            # Popover opens above the stable field corner, away from the line.
            x = self.pos[0] + self.p(self._handle_dimensions[0]) - w
            y = self.pos[1] - h - self.p(6)
            if y < area.top + self.p(4):
                y = self.pos[1] + self.p(self._handle_dimensions[1]) + self.p(6)
        if not keyboard_panel and h > self.p(DOT) and y + h + self.p(8) > area.bottom:
            y = y + self.p(DOT) - h                 # open upwards
        if not keyboard_panel and w > self.p(DOT) and x + w + self.p(8) > area.right:
            x = x + self.p(DOT) - w                 # open to the left
        x, y = screens.clamp(x, y, w, h, area,
                             margin=0 if self.ui.get("access_mode") == "notch" else self.p(4))
        before = self._geometry
        self._geometry = (w, h, x, y)
        self._cancel_motion()
        if self.animate and getattr(self, "_opening", False) and self.stage != "dot" and before is not None:
            self._grow(before, self._geometry)
            return
        self.root.attributes("-alpha", self._surface_opacity())
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self._report_notch_area()

    def _report_notch_area(self):
        """Tell the hook where a click leaves the input context alone.

        Only while the island cannot be activated (tab, bar, display): a click there
        does not move the editor's caret.
        """
        if not callable(self.on_notch_area):
            return
        area = None
        if self._geometry is not None and (
                (self.ui.get("access_mode") == "notch" and self.stage in ("dot", "bar", "live"))
                or self.stage == "live"):
            w, h, x, y = self._geometry
            area = (x, y, x + w, y + h)
        try:
            self.on_notch_area(area)
        except Exception:
            logging.exception("island area could not be reported")

    # -- Drawing -----------------------------------------------------------

    def _surface_opacity(self):
        """Black surfaces stay black instead of borrowing the desktop color."""
        return 1.0

    @staticmethod
    def _mix_color(start, end, amount):
        amount = min(1.0, max(0.0, float(amount)))
        a = tuple(int(start[i:i + 2], 16) for i in (1, 3, 5))
        b = tuple(int(end[i:i + 2], 16) for i in (1, 3, 5))
        return "#" + "".join(f"{round(x + (y - x) * amount):02X}" for x, y in zip(a, b))

    def _card_photo(self, w, h, *, hover=None):
        from PIL import ImageTk
        hover = self._handle_hover if hover is None else bool(hover)
        cache_key = (
            self.stage, self.ui.get("access_mode"), w, h, hover,
            bool(self.get("enabled")), self.colors.CARD, self.colors.FIELD,
            self.colors.HOVER, self.colors.SELECTED, self.colors.BORDER,
            self.colors.ACCENT, self.colors.MUTED,
        )
        cached = self.card_photos.get(cache_key)
        if cached is not None:
            return cached
        radius = w // 2 if self.stage == "dot" else (h // 2 if self.stage == "bar" else self.p(14))
        if self.stage == "dot":
            if self.ui.get("access_mode") == "notch":
                image = glyphs.notch_tab(
                    w, h,
                    fill=self.colors.HOVER if hover else self.colors.CARD,
                    border=self.colors.BORDER,
                    ink=self.colors.SWITCH_ON if self.get("enabled") else self.colors.MUTED,
                    key=KEY_COLOR,
                )
            else:
                image = glyphs.handle(w, h, edge=self._handle_kind == "edge",
                                      hover=hover, key=KEY_COLOR, fill=self.colors.CARD, ink=self.colors.MUTED)
        elif self.ui.get("access_mode") == "notch":
            image = glyphs.notch_drawer(w, h, fill=self.colors.CARD,
                                         border=self.colors.BORDER, key=KEY_COLOR,
                                         radius=self.p(10 if self.stage == "bar" else 18))
        else:
            image = glyphs.card_image(w, h, radius, fill=self.colors.CARD, border=self.colors.BORDER, key=KEY_COLOR)
        photo = ImageTk.PhotoImage(image, master=self.root)
        if len(self.card_photos) >= 64:
            self.card_photos.clear()
        self.card_photos[cache_key] = photo
        return photo

    def _notch_hover_frames(self):
        """Prepare every hover frame before the pointer can request one."""
        key = (self.scale, bool(self.get("enabled")), self.colors.CARD,
               self.colors.HOVER, self.colors.BORDER, self.colors.ACCENT,
               self.colors.TEXT, self.colors.MUTED)
        cached = self._notch_hover_sets.get(key)
        if cached is not None:
            return cached
        from PIL import ImageTk
        normal_w, normal_h = self.p(NOTCH_W), self.p(NOTCH_H)
        hover_w, hover_h = normal_w + self.p(2), normal_h + self.p(2)
        ink_start = self.colors.SWITCH_ON if self.get("enabled") else self.colors.MUTED
        ink_end = self._mix_color(ink_start, self.colors.TEXT, .18)
        frames = []
        for index in range(9):
            amount = index / 8
            width = round(normal_w + (hover_w - normal_w) * amount)
            height = round(normal_h + (hover_h - normal_h) * amount)
            image = glyphs.notch_tab(
                width, height,
                fill=self._mix_color(self.colors.CARD, self.colors.HOVER, amount),
                border=self.colors.BORDER,
                ink=self._mix_color(ink_start, ink_end, amount),
                key=KEY_COLOR,
                mark_scale=1 + .12 * amount,
            )
            frames.append((width, height, ImageTk.PhotoImage(image, master=self.root)))
        self._notch_hover_sets[key] = tuple(frames)
        return self._notch_hover_sets[key]

    def _render(self):
        if getattr(self, "stage", None) == "live":
            # Theme, pause switch, scaling: redraw the same view.
            self._live_state(self._live_image)
            return
        self._cancel_focus_check()
        if self.stage != "dot":
            # A queued hover frame must never resize an already opened drawer.
            self._cancel_hover_motion()
        if self._ai_anim_job is not None:
            try:
                self.root.after_cancel(self._ai_anim_job)
            except Exception:
                pass
            self._ai_anim_job = None
        self._ai_icon = self._ai_title = None
        self._translate_icon = self._translate_title = None
        self._activity = None
        w, h = self._size()
        if self.stage == "dot" and self.ui.get("access_mode") == "notch":
            frames = self._notch_hover_frames()
            frame_index = round(self._handle_hover_progress * (len(frames) - 1))
            w, h, self.card_photo = frames[frame_index]
        else:
            self.card_photo = self._card_photo(w, h)
            if self.stage == "dot":
                # Hover performs a cache lookup only; Pillow is finished here.
                self._card_photo(w, h, hover=not self._handle_hover)
        self.canvas.delete("all")
        self.canvas.configure(width=w, height=h)
        self.canvas.create_image(0, 0, image=self.card_photo, anchor="nw", tags="karte")
        if self.body is not None:
            self.body.destroy()
            self.body = None
        self.footer = self.list_frame = self.entry = self.hint = None
        self._enabled_shown = bool(self.get("enabled"))
        if self.stage != "dot":
            self.body = self.tk.Frame(self.root, bg=self.colors.CARD)
            self._place_body(w, h)
            {"bar": self._fill_bar, "panel": self._fill_panel,
             "editor": self._fill_editor}[self.stage](self.body)
        self._place(w, h)
        self._bind_drag(self.canvas)
        self._passive(self.stage == "dot" or
                      (self.stage == "bar" and self.ui.get("access_mode") == "notch"))
        if self.stage == "dot" and self.ui.get("access_mode") == "keyboard":
            self.root.withdraw()

    def _place_body(self, w, h):
        # Opaque Tk children must stay inside the rounded silhouette. A 4px inset alone
        # paints square corners over a capsule's curved ends.
        x = (self.p(NOTCH_SIDE_PAD) if self.stage == "bar" and self.ui.get("access_mode") == "notch"
             else (h // 2 if self.stage == "bar" else self.p(12)))
        y = (self.p(2) if self.stage == "bar" and self.ui.get("access_mode") == "notch"
             else self.p(MARGIN if self.stage == "bar" else 12))
        self.body.place(x=x, y=y, width=w - 2 * x, height=h - 2 * y)

    def _passive(self, passive):
        """The resting grip must never activate its window over the editor."""
        if (not callable(self.get_field) and self.ui.get("access_mode") != "notch"
                and self.stage != "live"):
            return
        import ctypes
        user = ctypes.windll.user32
        user.GetParent.argtypes = [ctypes.c_void_p]
        user.GetParent.restype = ctypes.c_void_p
        hwnd = user.GetParent(self.root.winfo_id()) or self.root.winfo_id()
        get_style = user.GetWindowLongPtrW
        set_style = user.SetWindowLongPtrW
        get_style.argtypes = [ctypes.c_void_p, ctypes.c_int]
        get_style.restype = ctypes.c_ssize_t
        set_style.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        set_style.restype = ctypes.c_ssize_t
        style = get_style(hwnd, -20)
        set_style(hwnd, -20, (style | 0x08000000 | 0x80) if passive else (style & ~0x08000000))

    def icon(self, name, color=None):
        color = color or self.colors.MUTED
        key = (name, color, self.p(ICON))
        if key not in self.icon_photos:
            from PIL import ImageTk
            self.icon_photos[key] = ImageTk.PhotoImage(
                glyphs.ICONS[name](self.p(ICON), color), master=self.root)
        return self.icon_photos[key]

    def label(self, parent, text, size=10, color=None, bold=False, **kw):
        color = color or self.colors.TEXT
        kw.setdefault("padx", 0)
        kw.setdefault("pady", 0)
        kw.setdefault("bd", 0)
        return self.tk.Label(parent, text=text, font=self.font(size, bold), fg=color,
                             bg=parent.cget("bg"), anchor="w", **kw)

    def _surface(self, parent, fill=None, border="auto", radius=8, shadow=False, **kw):
        """Resizeable, supersampled surface with native interactive children."""
        fill = fill or self.colors.FIELD
        border = self.colors.BORDER if border == "auto" else border
        from PIL import Image, ImageDraw, ImageTk, ImageFilter
        surface = self.tk.Canvas(parent, bg=self.colors.CARD, highlightthickness=0, bd=0, **kw)
        surface._paint_cache = {}
        surface._paint_key = None
        surface._surface_item = None
        def paint(color=fill):
            w, h = surface.winfo_width(), surface.winfo_height()
            if w < 2 or h < 2:
                return
            key = (w, h, color)
            if key == surface._paint_key:
                return
            photo = surface._paint_cache.get(key)
            if photo is None:
                photo = draw_surface(w, h, color)
                if len(surface._paint_cache) >= 4:
                    surface._paint_cache.clear()
                surface._paint_cache[key] = photo
            surface.photo = photo
            surface._paint_key = key
            if surface._surface_item is None:
                surface._surface_item = surface.create_image(0, 0, image=photo, anchor="nw", tags="surface")
                surface.tag_lower("surface")
            else:
                surface.itemconfigure(surface._surface_item, image=photo)

        def draw_surface(w, h, color):
            key = ("surface", w, h, color, border, radius, shadow, self.scale, self.colors.CARD)
            cached = self.card_photos.get(key)
            if cached is not None:
                return cached
            image = Image.new("RGB", (w * 4, h * 4), self.colors.CARD)
            inset = self.p(3) * 4 if shadow else 2
            bounds = (inset, inset, w * 4 - inset - 1, h * 4 - inset - 1)
            if shadow:
                shade = Image.new("RGBA", image.size)
                ImageDraw.Draw(shade).rounded_rectangle(
                    (bounds[0], bounds[1] + 4, bounds[2], bounds[3] + 4),
                    radius=self.p(radius) * 4, fill=(0, 0, 0, 22))
                image = Image.alpha_composite(image.convert("RGBA"),
                    shade.filter(ImageFilter.GaussianBlur(self.p(2) * 4)))
            ImageDraw.Draw(image).rounded_rectangle(
                bounds, radius=self.p(radius) * 4,
                fill=color, outline=border or color, width=4)
            photo = ImageTk.PhotoImage(
                image.resize((w, h), Image.Resampling.LANCZOS), master=self.root)
            if len(self.card_photos) >= 64:
                self.card_photos.clear()
            self.card_photos[key] = photo
            return photo
        def outline(color):
            nonlocal border
            if color == border:
                return
            fill_now = surface._paint_key[2] if surface._paint_key else fill
            border = color
            surface._paint_key = None
            surface._paint_cache.clear()
            paint(fill_now)
        surface.paint = paint
        surface.outline = outline
        surface.bind("<Configure>", lambda e: paint())
        return surface

    def _field_feedback(self, entry, surface):
        entry.configure(selectbackground=self.colors.SELECTED,
                        selectforeground=self.colors.TEXT)
        def focus(active):
            if surface.winfo_exists():
                # A fine neutral ring gives keyboard focus a visible location.
                surface.outline(self.colors.FOCUS if active else None)
        entry.bind("<FocusIn>", lambda e: focus(True), add="+")
        entry.bind("<FocusOut>", lambda e: focus(False), add="+")

    def _soft_button(self, parent, text, command, width=44, height=34,
                     primary=False, size=10):
        """Rounded button images retain native keyboard and invoke behavior."""
        from PIL import ImageTk
        fill = self.colors.ACCENT if primary else self.colors.FIELD
        hover = self.colors.PRIMARY_HOVER if primary else self.colors.HOVER
        button = self.tk.Button(parent, text=text, command=command, compound="center",
                                font=self.font(size, bold=primary), fg=self.colors.CARD if primary else self.colors.TEXT,
                                bg=self.colors.CARD, activebackground=self.colors.CARD,
                                activeforeground=self.colors.CARD if primary else self.colors.TEXT,
                                relief="flat", bd=0, highlightthickness=0,
                                padx=0, pady=0, cursor="hand2", takefocus=True)
        def draw(w, h, color):
            key = ("button", w, h, color, self.p(10))
            if key not in self.icon_photos:
                self.icon_photos[key] = ImageTk.PhotoImage(
                    glyphs.pill(w, h, color, self.p(10)), master=self.root)
            return self.icon_photos[key]
        def resize(w, h):
            if getattr(button, "_image_size", None) == (w, h):
                return
            button._image_size = (w, h)
            button.normal_photo = draw(w, h, fill)
            button.hover_photo = draw(w, h, hover)
            button.pressed_photo = draw(w, h, self.colors.PRIMARY_HOVER if primary else self.colors.SELECTED)
            from mora.ui.ui_widgets import ImageFeedback
            if hasattr(button, "feedback"):
                button.feedback.update_images(button.normal_photo, button.hover_photo, button.pressed_photo)
            else:
                button.feedback = ImageFeedback(button, button.normal_photo, button.hover_photo,
                                                button.pressed_photo, self.animate)
        resize(self.p(width), self.p(height))
        button.bind("<Configure>", lambda e: resize(e.width, e.height))
        return button

    def _grip(self, parent):
        """The dot stays visible as a grip: dragging moves it, a click collapses."""
        from PIL import ImageTk
        self.dot_photo = ImageTk.PhotoImage(glyphs.handle(self.p(DOT - 2), self.p(DOT - 2), key=self.colors.CARD, fill=self.colors.CARD, ink=self.colors.MUTED),
                                            master=self.root)
        grip = self.tk.Label(parent, image=self.dot_photo, bg=self.colors.CARD, cursor="fleur")
        grip.pack(side="left", padx=(self.p(2), self.p(GAP)))
        self._bind_drag(grip)
        return grip

    # -- stage 2: the bar ----------------------------------------------

    def _visible_notch_icons(self):
        # A tool now has one switch, not a second, easily confused "toolbar
        # icon" switch. Turning it off both disables it and removes its icon.
        return [name for name in NOTCH_ICONS
                if name not in TOOL_SETTINGS or self._tool_enabled(name)]

    def _tool_icon_button(self, parent, name, active=False):
        command = {"ai": self._start_ai,
                   "translate": self._start_translation,
                   "settings": self._settings_home,
                   "close": self._dismiss}.get(name)
        return self._icon_button(parent, name, active=active, command=command)

    def _settings_home(self):
        self._word_page = None
        self._settings_page = "home"
        self._open_mode("settings")

    def _fill_bar(self, body):
        if self.ui.get("access_mode") == "notch":
            inner = self.tk.Frame(body, bg=self.colors.CARD)
            inner.pack(expand=True)
            for name in self._visible_notch_icons():
                self._tool_icon_button(inner, name)
            self._power_button(inner)
            return
        self._grip(body)
        for name in self._visible_notch_icons():
            self._tool_icon_button(body, name)
        self._power_button(body)

    def _power_button(self, parent):
        return self._action_button(parent, "close", "Close · Esc", self._dismiss, side="right")

    def _pad_icon(self, name, color, fill=None, opacity=1.0):
        """An icon with the bar's padding around it, optionally on a pill.

        A selection rectangle over the full height of the bar had a hard edge that
        bumped into its neighbours. The pill has space around it and reads as a
        selection rather than a box. Because both states have the same image size,
        nothing jumps when switching.
        """
        opacity = min(1.0, max(0.0, float(opacity)))
        key = (name, color, fill, self.p(ICON), round(opacity, 2))
        if key not in self.icon_photos:
            from PIL import ImageTk
            icon = self.p(ICON)
            w, h = icon + 2 * self.p(GAP), icon + 2 * self.p(BAR_PAD)
            image = glyphs.ICONS[name](icon, color)
            if opacity < 1.0:
                alpha = image.getchannel("A").point(lambda value: round(value * opacity))
                image.putalpha(alpha)
            image = glyphs.on_pill(image, w, h, fill, radius=self.p(7))
            self.icon_photos[key] = ImageTk.PhotoImage(image, master=self.root)
        return self.icon_photos[key]

    def _icon_button(self, parent, name, active=False, command=None, color=None,
                     tooltip=None):
        """An icon of the bar, with a soft selection and soft hover."""
        quiet_mode = self._pad_icon(name, color or (self.colors.ACCENT if active else self.colors.MUTED),
                              self.colors.SELECTED if active else None)
        over = self._pad_icon(name, color or (self.colors.ACCENT if active else self.colors.TEXT),
                               self.colors.SELECTED if active else self.colors.HOVER)
        holder = self.tk.Label(parent, image=quiet_mode, bg=self.colors.CARD, cursor="hand2", bd=0, takefocus=True)
        holder.pack(side="left")
        action = command if command is not None else (lambda n=name: self._open_mode(n))
        pressed = self._pad_icon(name, self.colors.ACCENT, self.colors.SELECTED)
        from mora.ui.ui_widgets import ImageFeedback
        holder.feedback = ImageFeedback(holder, quiet_mode, over, pressed, self.animate)
        armed = [False]
        holder.bind("<ButtonPress-1>", lambda e: armed.__setitem__(0, True), add="+")
        holder.bind("<Leave>", lambda e: armed.__setitem__(0, False), add="+")
        def release(event):
            invoke = armed[0]
            armed[0] = False
            if invoke and 0 <= event.x < holder.winfo_width() and 0 <= event.y < holder.winfo_height():
                action()
        holder.bind("<ButtonRelease-1>", release, add="+")
        holder.bind("<Return>", lambda e: self._stop(action))
        holder.bind("<space>", lambda e: self._stop(action))
        holder.action_name = name
        self._tooltip(holder, tooltip or {
            "search": "Tools and commands",
            "snippets": "Snippets", "calc": "Calculator", "settings": "Settings · Ctrl+,",
            "ai": "Improve selection · " + self._hotkey_label("ai_hotkey"),
            "translate": "Translate selection · " + self._hotkey_label("translation_hotkey"),
            "close": "Close · Esc"}.get(name, name))
        return holder

    # -- stage 3: field and list ------------------------------------------

    def _tooltip(self, widget, text):
        widget._tooltip_text = text
        if getattr(widget, "_tooltip_hooked", False):
            return
        widget._tooltip_hooked = True
        pending = [None]
        tip = [None]
        def hide(_=None):
            if pending[0]:
                self.root.after_cancel(pending[0])
                pending[0] = None
            if tip[0]:
                tip[0].destroy()
                tip[0] = None
            if getattr(self, "_tooltip_close", None) is hide:
                self._tooltip_close = None
        def show():
            pending[0] = None
            if not widget.winfo_exists():
                return
            previous = getattr(self, "_tooltip_close", None)
            if previous is not None:
                previous()
            self._tooltip_close = hide
            tip[0] = self.tk.Toplevel(self.root)
            tip[0].overrideredirect(True)
            tip[0].attributes("-topmost", True)
            self.tk.Label(tip[0], text=widget._tooltip_text[:300], bg=self.colors.SELECTED, fg=self.colors.TEXT,
                          font=self.font(9), wraplength=self.p(230), padx=self.p(8), pady=self.p(5)).pack()
            tip[0].update_idletasks()
            x,y = widget.winfo_rootx(), widget.winfo_rooty()+widget.winfo_height()+4
            x,y = screens.clamp(x,y,tip[0].winfo_width(),tip[0].winfo_height(),screens.work_area(x,y),margin=4)
            tip[0].geometry(f"+{x}+{y}")
        def schedule(_):
            hide()
            pending[0] = self.root.after(500, show)
        widget.bind("<Enter>", schedule, add="+")
        for event in ("<Leave>", "<Button-1>", "<KeyPress>", "<Destroy>"):
            widget.bind(event, hide, add="+")

    def _action_button(self, parent, icon, caption, command, side="left"):
        quiet_mode = self._pad_icon(icon, self.colors.MUTED, None)
        over = self._pad_icon(icon, self.colors.TEXT, self.colors.HOVER)
        button = self.tk.Button(parent, image=quiet_mode, bg=self.colors.CARD, bd=0,
                                activebackground=self.colors.CARD, relief="flat", cursor="hand2",
                                command=command, takefocus=True,
                                highlightthickness=0, padx=0, pady=0)
        button.action_name = caption
        button.pack(side=side)
        from mora.ui.ui_widgets import ImageFeedback
        pressed = self._pad_icon(icon, self.colors.TEXT, self.colors.SELECTED)
        button.feedback = ImageFeedback(button, quiet_mode, over, pressed, self.animate)
        button.bind("<Return>", lambda e: self._stop(button.invoke))
        self._tooltip(button, caption)
        button.bind("<MouseWheel>", self._on_wheel)
        return button

    def _begin_hotkey_recording(self, key, button=None):
        """Arm one compact keycap; its next safe gesture becomes the shortcut."""
        if key not in dict(HOTKEY_SETTINGS):
            return
        self._hotkey_recording = key
        for setting_key, control in tuple(self._hotkey_buttons.items()):
            if control.winfo_exists():
                control.configure(
                    text="Press a shortcut…" if setting_key == key else self._hotkey_label(setting_key),
                    fg=self.colors.ACCENT if setting_key == key else self.colors.TEXT,
                    highlightbackground=self.colors.ACCENT if setting_key == key else self.colors.BORDER,
                )
        target = button or self._hotkey_buttons.get(key)
        if target is not None and target.winfo_exists():
            target.focus_set()
        self._set_notice("Press a shortcut · Esc cancels · Delete disables", timeout=0)

    @staticmethod
    def _key_is_down(vk):
        try:
            import ctypes
            return bool(ctypes.windll.user32.GetKeyState(vk) & 0x8000)
        except Exception:
            return False

    def _record_hotkey_event(self, event):
        key = self._hotkey_recording
        if key is None:
            return None
        keysym = str(getattr(event, "keysym", ""))
        vk = int(getattr(event, "keycode", 0) or 0)
        if keysym == "Escape":
            self._hotkey_recording = None
            button = self._hotkey_buttons.get(key)
            if button is not None and button.winfo_exists():
                button.configure(text=self._hotkey_label(key), fg=self.colors.TEXT,
                                 highlightbackground=self.colors.BORDER)
            self._set_notice("Shortcut unchanged")
            return "break"
        if vk in shortcuts.MODIFIER_VKS or keysym in {
                "Shift_L", "Shift_R", "Control_L", "Control_R",
                "Alt_L", "Alt_R", "Win_L", "Win_R", "Super_L", "Super_R"}:
            return "break"
        state = int(getattr(event, "state", 0) or 0)
        ctrl = bool(state & 0x0004) or self._key_is_down(0x11)
        alt = bool(state & 0x0008 or state & 0x20000) or self._key_is_down(0x12)
        shift = bool(state & 0x0001) or self._key_is_down(0x10)
        win = bool(state & 0x0040) or self._key_is_down(0x5B) or self._key_is_down(0x5C)
        button = self._hotkey_buttons.get(key)
        if keysym in ("Delete", "BackSpace") and not (ctrl or alt or shift or win):
            value = "off"
        else:
            try:
                value = shortcuts.capture(vk, ctrl=ctrl, alt=alt, shift=shift, win=win)
            except ValueError:
                if button is not None and button.winfo_exists():
                    button.configure(text="Use a modifier key", fg=self.colors.DANGER)
                self._set_notice("Include Ctrl, Alt, Shift or Windows")
                return "break"
        binding = shortcuts.resolve(key, value)
        for other_key, _label in HOTKEY_SETTINGS:
            if other_key != key and binding is not None:
                if shortcuts.resolve(other_key, self.get(other_key)) == binding:
                    if button is not None and button.winfo_exists():
                        button.configure(text="Already in use", fg=self.colors.DANGER)
                    self._set_notice("That shortcut is already in use")
                    return "break"
        self._hotkey_recording = None
        self._change(key, value)
        self._refresh_items()
        self._render()
        return "break"

    def _hotkey_button(self, parent, key):
        button = self.tk.Button(
            parent, text=self._hotkey_label(key), command=lambda: self._begin_hotkey_recording(key, button),
            font=self.font(8), fg=self.colors.TEXT, bg=self.colors.FIELD,
            activeforeground=self.colors.TEXT, activebackground=self.colors.HOVER,
            relief="flat", bd=0, padx=self.p(6), pady=self.p(2), cursor="hand2",
            takefocus=True, highlightthickness=self.p(1),
            highlightbackground=self.colors.BORDER, highlightcolor=self.colors.ACCENT,
        )
        button.action_name = "Record shortcut"
        button.bind("<KeyPress>", self._record_hotkey_event)
        button.bind("<MouseWheel>", self._on_wheel)
        self._tooltip(button, "Click, then press a shortcut · Delete to disable")
        self._hotkey_buttons[key] = button
        return button

    def _fill_settings_header(self, head):
        """One navigation bar; secondary controls live on their relevant page."""
        for child in head.winfo_children():
            child.destroy()
        destination = ("words" if self._word_page else
                       "ai" if self._settings_page == "connection" else "home")
        home = self._settings_page == "home" and not self._word_page
        back = self._icon_button(head, "back", command=(
            lambda: self._open_mode("search")) if home else (
            lambda: self._open_settings_page(destination)),
            tooltip="Back to workspace" if home else "Back")
        title = ("Dictionary" if self._word_page == "dictionary" else
                 "Review words" if self._word_page else
                 SETTINGS_PAGE_TITLES.get(self._settings_page, "Settings"))
        self.label(head, title, 14, bold=True).pack(side="left", padx=self.p(5))
        close = self._tool_icon_button(head, "close")
        close.pack_forget()
        close.pack(side="right")
        if self._settings_page == "appearance":
            self._theme_control(head)

    def _fill_tool_header(self, head):
        for child in head.winfo_children():
            child.destroy()
        self._icon_button(head, "back", command=lambda: self._open_mode("search"),
                          tooltip="Back to workspace")
        self.label(head, {"snippets": "Snippets", "calc": "Calculator", "ai": "Improve",
                          "translate": "Translate"}.get(self.mode, "mora"),
                   14, bold=True).pack(side="left", padx=self.p(5))
        close = self._tool_icon_button(head, "close")
        close.pack_forget()
        close.pack(side="right")

    def _fill_panel(self, body):
        tk = self.tk
        head = tk.Frame(body, bg=self.colors.CARD, height=self.p(30))
        head.pack(fill="x", pady=(0, self.p(4)))
        head.pack_propagate(False)
        self._bind_drag(head)
        if self.mode == "search":
            # The workspace as an expanded island: no logo, no wordmark, no close button -
            # Esc and a click outside close it. Pause and settings sit in the search field
            # (workspace_ui._fill_field_tools); "Paused" only appears when it is so.
            head.pack_forget()
        else:
            self._fill_brand_head(head)
        self._fill_panel_body(body, head)

    def _fill_brand_head(self, head):
        tk = self.tk
        from PIL import ImageTk
        from mora.ui.brand import mark_image
        self._brand_photo = ImageTk.PhotoImage(mark_image(self.p(24), self.colors.TEXT), master=self.root)
        brand_mark = tk.Label(head, image=self._brand_photo, bg=self.colors.CARD)
        brand_mark.pack(side="left", padx=(self.p(6), 0))
        brand_name = self.label(head, "mora", 12, bold=True)
        brand_name.pack(side="left", padx=(self.p(3), self.p(8)))
        for brand_widget in (brand_mark, brand_name):
            brand_widget.configure(cursor="hand2", takefocus=True)
            for event in ("<Button-1>", "<Return>", "<space>"):
                brand_widget.bind(event, lambda e: self._stop(self._open_mode, "search"))
            brand_widget.bind("<FocusIn>", lambda e: e.widget.configure(bg=self.colors.SELECTED))
            brand_widget.bind("<FocusOut>", lambda e: e.widget.configure(bg=self.colors.CARD))
            self._tooltip(brand_widget, "Back to your workspace")
        for name in ("search", "close"):
            button = self._tool_icon_button(head, name, active=name == self.mode)
            if name == "ai":
                self._ai_icon = button
            elif name == "translate":
                self._translate_icon = button

    def _fill_panel_body(self, body, head):
        tk = self.tk
        if self.mode == "settings":
            self._fill_settings_header(head)
        elif self.mode != "search":
            self._fill_tool_header(head)
        if self.mode == "ai":
            self._fill_ai_status(body)
            return
        if self.mode == "translate":
            self._fill_translate_status(body)
            return
        if self.mode == "snippets":
            # The same icon grid as the bar instead of a "+" font glyph with a different
            # stroke, baseline and size.
            add = self._icon_button(head, "plus", command=lambda: self._open_editor(None),
                                    color=self.colors.TEXT)
            add.pack_forget()
            add.pack(side="right")
            self._tooltip(add, "Create a snippet · Ctrl+N")
        heading = tk.Frame(body, bg=self.colors.CARD, height=self.p(24))
        heading.pack(fill="x", padx=self.p(8), pady=(self.p(2), 0))
        heading.pack_propagate(False)
        settings_title = ("Personal dictionary" if self._word_page == "dictionary" else
                          "My phrases" if self._word_page == "phrases" else
                          "Words to review" if self._word_page else
                          SETTINGS_PAGE_TITLES.get(
                              self._settings_page, "Settings"))
        if self.mode == "settings" and (self._word_page or self._settings_page != "home"):
            destination = ("words" if self._word_page else
                           "ai" if self._settings_page == "connection" else "home")
            caption = ("Back to words" if self._word_page else
                       "Back to AI & translation" if destination == "ai" else
                       "Back to settings")
            self._action_button(
                heading, "back", caption,
                lambda page=destination: self._open_settings_page(page),
            )
        self.label(heading, {"snippets": "Snippets", "settings": settings_title,
                             "calc": "Calculator"}.get(self.mode, "Your workspace"),
                   13, bold=True).pack(side="left")
        if self.mode == "search":
            heading.pack_forget()
        if self.mode == "settings":
            heading.pack_forget()
        if self.mode in ("snippets", "calc"):
            heading.pack_forget()
        if self.mode == "calc":
            self._fill_calculator(body)
            return
        # A slightly inset area makes the input line read as a field; lying bare on the
        # card, only the caret was visible and it looked as if nothing could be typed
        # there.
        field = self._surface(body, border=None, radius=11)
        self.entry = tk.Entry(field, font=self.font(11), bg=self.colors.FIELD, fg=self.colors.TEXT, relief="flat",
                              insertbackground=self.colors.ACCENT, highlightthickness=0, bd=0)
        self._field_feedback(self.entry, field)
        if self.mode in ("settings", "snippets", "search"):
            field.pack(fill="x", padx=self.p(2),
                      pady=(self.p(4), 0))
            # A magnifier in front of the field, like Spotlight: the field says what it is
            # without a frame.
            search_glyph = tk.Label(field, image=self.icon("search", self.colors.PLACEHOLDER),
                            bg=self.colors.FIELD, bd=0, padx=0, pady=0)
            search_glyph.pack(side="left", padx=(self.p(9), 0))
            search_glyph.bind("<Button-1>", lambda e: self.entry.focus_set())
            if self.mode == "search":
                self._fill_field_tools(field)
            self.entry.pack(side="left", fill="x", expand=True,
                            padx=(self.p(7), self.p(9)), pady=self.p(7))
            self._hint_x = self.p(9) + self.p(ICON) + self.p(7) + self.p(2)
            # Placeholder: next to the text it says what can be typed (in the footer
            # alone it was easy to miss next to the list).
            self.hint = self.label(field, MODE_PLACEHOLDER.get(self.mode, ""), 11, color=self.colors.PLACEHOLDER)
            self.hint.configure(bg=self.colors.FIELD)
            self.hint.bind("<Button-1>", lambda e: self.entry.focus_set())
            if self.mode == "search":
                # Placeholder and pause pill according to the state (workspace_ui).
                self._workspace_state = None
                self._update_workspace_status()
            self._show_hint()
        self.entry.insert(0, self.query)
        self.entry.icursor("end")
        self._show_hint()
        self.entry.bind("<KeyRelease>", self._on_query)
        self.entry.bind("<Key>", lambda e: self.root.after_idle(self._show_hint))
        self.entry.bind("<Down>", lambda e: self._stop(self._move, 1))
        self.entry.bind("<Up>", lambda e: self._stop(self._move, -1))
        self.entry.bind("<Return>", lambda e: self._stop(self._activate_selected))
        if self.ui.get("access_mode") != "keyboard":
            self.entry.bind("<Tab>", lambda e: self._stop(self._cycle_mode, 1))
            self.entry.bind("<Shift-Tab>", lambda e: self._stop(self._cycle_mode, -1))
        self.entry.bind("<Control-e>", lambda e: self._stop(self._edit_selected))
        self.entry.bind("<Control-f>", lambda e: self._stop(self._favorite_selected))
        self.entry.bind("<Control-c>", self._copy_query_or_item)
        if self.mode == "search":
            for number in range(1, 10):
                self.entry.bind(f"<Alt-Key-{number}>",
                                lambda e, i=number - 1: self._workspace_quick_action(i))
        self.entry.focus_set()
        tk.Frame(body, bg=self.colors.CARD,
                 height=self.p(6)).pack(fill="x")
        from mora.ui.ui_widgets import SlimScrollbar
        list_host = tk.Frame(body, bg=self.colors.CARD)
        list_host.configure(height=self._list_rows() * self._row_pixels())
        list_host.pack(fill="x")
        list_host.pack_propagate(False)
        self.list_scrollbar = SlimScrollbar(list_host, command=self._scroll_list, scale=self.scale, colors=self.colors)
        self.list_viewport = tk.Canvas(list_host, bg=self.colors.CARD, bd=0,
                                       highlightthickness=0, yscrollincrement=1)
        self.list_viewport.pack(side="left", fill="both", expand=True)
        self.list_frame = tk.Frame(self.list_viewport, bg=self.colors.CARD)
        self._list_window = self.list_viewport.create_window(0, 0, anchor="nw", window=self.list_frame)
        self.list_viewport.bind("<Configure>", self._layout_list)
        self.list_viewport.bind("<MouseWheel>", self._on_wheel)
        self._scroll_pixels = 0.0
        footer_text = self._feedback_text or self.notice or self._navigation_hint()
        self.footer = self.label(body, footer_text, 8, color=self.colors.MUTED)
        nav = tk.Frame(body, bg=self.colors.CARD)
        nav.pack(side="bottom", fill="x")
        self.footer.place(x=self.p(6), rely=1.0, y=-self.p(2), anchor="sw", width=self._size()[0] - self.p(36))
        self._draw_items()
        if self.mode == "settings":
            self.body.configure(takefocus=True)
            self.body.bind("<Return>", lambda e: self._stop(self._activate_selected))
            self.body.bind("<Down>", lambda e: self._stop(self._move, 1))
            self.body.bind("<Up>", lambda e: self._stop(self._move, -1))
            if self.ui.get("access_mode") != "keyboard":
                self.body.bind("<Tab>", lambda e: self._stop(self._cycle_mode, 1))

    def _fill_ai_status(self, body):
        """Small, non-blocking progress/error card for the direct AI action."""
        title = "Improving selection…" if self._ai_busy else "Improve selection"
        self._ai_title = self.label(body, title, 15, bold=True)
        self._ai_title.pack(anchor="w", padx=self.p(10),
                            pady=(self.p(12), self.p(6)))
        self._status_message = self.label(body, self._ai_message, 10, color=self.colors.MUTED,
                                          wraplength=self.p(PANEL_W - 56), justify="left")
        self._status_message.pack(anchor="w", padx=self.p(10))
        if not self._ai_busy and self.ai is not None:
            self._soft_button(body, "Connect AI", self._configure_ai,
                              width=104, height=30, primary=True).pack(anchor="e", padx=self.p(9), pady=self.p(12))
        elif self._ai_busy:
            self._fill_activity(body)

    def _translation_target(self):
        value = str(self.get("translation_target") or "en")
        return value if value in ("de", "en") else "en"

    def _cycle_translation_target(self):
        target = "de" if self._translation_target() == "en" else "en"
        self._change("translation_target", target)
        self._translate_message = (
            f"Translate selected text to {'German' if target == 'de' else 'English'}.")
        self._show_translate_status(self._translate_message)

    def _fill_translate_status(self, body):
        """Provider, destination and progress for the explicit translation."""
        target = self._translation_target()
        language = "German" if target == "de" else "English"
        title = f"Translate to {language}"
        if self._translate_busy:
            title = f"Translating to {language} …"
        self._translate_title = self.label(body, title, 15, bold=True)
        self._translate_title.pack(anchor="w", padx=self.p(10),
                                   pady=(self.p(12), self.p(6)))
        provider = (self.translator.provider_name(target)
                    if self.translator is not None else "Not connected")
        message = self._translate_message or f"Provider: {provider}"
        self._status_message = self.label(body, message, 10, color=self.colors.MUTED,
                                          wraplength=self.p(PANEL_W - 56), justify="left")
        self._status_message.pack(anchor="w", padx=self.p(10))
        if self._translate_busy:
            self._fill_activity(body)
        else:
            actions = self.tk.Frame(body, bg=self.colors.CARD)
            actions.pack(fill="x", padx=self.p(9), pady=self.p(12))
            self._soft_button(actions, "Change language", self._cycle_translation_target,
                              width=136, height=30).pack(side="left")
            if (self.translator is not None and not self.translator.configured(target)
                    and self.ai is not None):
                self._soft_button(actions, "AI key", self._configure_ai,
                                  width=90, height=30, primary=True).pack(side="right")

    def _fill_activity(self, body):
        from mora.ui.ui_widgets import ActivityRibbon
        self._activity = ActivityRibbon(body, scale=self.scale, colors=self.colors,
                                        animate=self.animate)
        self._activity.pack(fill="x", padx=self.p(12), pady=(self.p(9), 0))
        self._activity_caption = self.label(body, "", 9,
                                            color=self.colors.MUTED)
        # Keep the completion hook without another redundant line of status copy.

    def _finish_activity(self):
        activity = getattr(self, "_activity", None)
        if activity is not None and activity.winfo_exists():
            activity.complete()
            self._status_message.configure(text="Your selection is ready.")
            self._activity_caption.configure(text="", fg=self.colors.ACCENT)

    def _show_ai_success(self, unchanged=False):
        """Confirm the safe write without taking focus; allow time to read it."""
        self._ai_busy = False
        if getattr(self, "mode", "ai") != "ai" or getattr(self, "stage", "panel") != "panel":
            return
        if self._ai_anim_job is not None:
            try:
                self.root.after_cancel(self._ai_anim_job)
            except Exception:
                pass
        self._ai_anim_job = None
        try:
            if self._ai_icon is not None and self._ai_icon.winfo_exists():
                self._ai_icon.configure(image=self._pad_icon("check", self.colors.ACCENT, self.colors.SELECTED))
            if self._ai_title is not None and self._ai_title.winfo_exists():
                self._ai_title.configure(
                    text="No changes needed" if unchanged else "Applied", fg=self.colors.ACCENT)
            self._finish_activity()
            self._ai_anim_job = self.root.after(1100, self._collapse)
        except Exception:
            self._collapse()

    def _show_hint(self):
        """Show the placeholder while the field is empty."""
        hint = getattr(self, "hint", None)
        if hint is None or not hint.winfo_exists() or self.entry is None:
            return
        if self.entry.get():
            hint.place_forget()
        else:
            # Limit the placeholder to the entry's lane, leaving both actions
            # clickable at every DPI and when the assistance is paused.
            hint.configure(anchor="w")
            hint.place(in_=self.entry, x=0, y=0, anchor="nw", relwidth=1, relheight=1)

    def _copy_item(self, index):
        self.selected = index
        self._copy_selected()

    def _draw_items(self):
        tk = self.tk
        if self.list_frame is None or not self.list_frame.winfo_exists():
            return
        for child in self.list_frame.winfo_children():
            child.destroy()
        total = len(self.items)
        self.offset = max(0, min(self.offset, max(0, total - ROWS)))
        if total > ROWS:
            self.list_scrollbar.pack(side="right", fill="y", padx=(0, self.p(3)), before=self.list_viewport)
            self.list_scrollbar.set(self.offset / total, min(1, (self.offset + ROWS) / total))
        else:
            self.list_scrollbar.pack_forget()
        if self._home_tiles():
            self.list_scrollbar.pack_forget()
            self._draw_tiles()
            return
        if not self.items:
            empty = self.tk.Frame(self.list_frame, bg=self.colors.CARD)
            empty.pack(fill="both", expand=True, padx=self.p(10), pady=self.p(4))
            self.label(empty, "No results", 10, bold=True).pack(anchor="w")
            self.label(empty, "Try a tool, snippet or /help." if self.mode == "search" else
                       "Try fewer words or search the setting name.", 8,
                       color=self.colors.MUTED).pack(anchor="w", pady=(self.p(2), 0))
            return
        for index, item in enumerate(self.items):
            chosen = index == self.selected
            base = self.colors.CARD
            bg = self.colors.ACCENT if item.action == "new" else (self.colors.SELECTED if chosen else base)
            # A selection from edge to edge bumped into the card's border. A stripe with
            # space around it reads as a selected row rather than a bar. The space comes
            # from the row's own padding, not from an extra frame: the path through the
            # widget tree stays as test_controls.py expects.
            inset = self.p(2)
            row = self._surface(self.list_frame, fill=bg,
                                # Snippets used to look like a stack of large
                                # bordered cards. Compact, borderless rows keep
                                # the hierarchy while showing more at once.
                                border=None, radius=10,
                                shadow=False,
                                height=self._row_pixels() - 2 * inset)
            row.pack(fill="x", padx=self.p(2), pady=inset)
            row.pack_propagate(False)
            inner = tk.Frame(row, bg=bg)
            inner.pack(fill="both", expand=True, padx=self.p(8),
                       pady=self.p(2))
            row_widgets = [row, inner]
            if self.mode == "search" and item.action != "new":
                inner, extra = self._workspace_row(inner, item, index, bg)
                row_widgets.extend(extra)
            color = self.colors.CARD if item.action == "new" else (self.colors.DANGER if item.kind == "error" else self.colors.TEXT)
            short = {"enabled": "Assistance", "autofill": "Complete", "autocorrect": "Correction",
                     "commas": "Commas", "fix_case": "Capitalization",
                     "translation_target": "Translate to",
                     "tools_hotkey": "Tools shortcut", "ai_hotkey": "AI shortcut",
                     "translation_hotkey": "Translate shortcut",
                     "toggle_hotkey": "Pause shortcut",
                     "calc_hotkey": "Calculate shortcut",
                     "style": "Writing style", "overlay": "Suggestions",
                     "uncertain_underline": "Underline words",
                     "tab_space": "Space after Tab", "start_with_windows": "Launch at login",
                     "bubble_follow": "Follow cursor", "bubble_visible": "Show handle",
                     "auto_language": "Detect language", "access_mode": "Access point",
                     "notch_activity": "Action feedback"}
            key = (item.action or "").partition(":")[2]
            caption = ("+  New snippet" if self.mode == "snippets" and item.action == "new"
                       else item.title if FOCUSED and self.mode == "search" else short.get(key, item.title))
            # Regular instead of semibold: in a list the selection carries the emphasis,
            # not every row. Semibold stays for headings.
            title = self.label(inner, caption, 10, color=color)
            widgets = row_widgets + [title]
            if item.kind == "setting":
                title.place(x=0, rely=0.5, anchor="w")
                self._tooltip(title, (
                    "Brief updates for AI, translation and calculation, even with the notch off."
                    if key == "notch_activity" else
                    "With the notch off, open mora from the tray." if FOCUSED else
                    f"With the notch off, open tools with {self._hotkey_label('tools_hotkey')} or the tray."
                    if key == "access_mode" else item.title))
                kind, _, key = item.action.partition(":")
                if kind == "cycle":
                    from tkinter import ttk
                    choices = CYCLES[key]
                    value = ttk.Combobox(inner, values=[label for label, _ in choices],
                                         state="readonly",
                                         width=12,
                                         font=self.font(9),
                                         style="mora.TCombobox", cursor="hand2")
                    value.set(item.subtitle)
                    value.place(relx=1.0, rely=0.5, anchor="e")
                    def choose(e, control=value, k=key, options=choices):
                        self._change(k, options[control.current()][1])
                        self._refresh_items()
                        self._draw_items()
                    value.bind("<<ComboboxSelected>>", choose)
                    # Block the class binding before it silently cycles values.
                    for wheel in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                        value.bind(wheel, self._on_wheel)
                    def protect_popup(control=value):
                        popup = control.tk.call("ttk::combobox::PopdownWindow", str(control))
                        for wheel in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                            control.tk.call("bind", str(popup) + ".f.l", wheel, "break")
                    value.configure(postcommand=protect_popup)
                elif kind == "hotkey":
                    value = self._hotkey_button(inner, key)
                    value.place(relx=1.0, rely=0.5, anchor="e")
                elif kind == "text":
                    # The value stands on the right like on every other row; the row itself opens
                    # the input window (_activate).
                    value = self.label(inner, item.subtitle, 9, color=self.colors.MUTED)
                    value.place(relx=1.0, rely=0.5, anchor="e")
                else:
                    enabled = bool(self._value(key))
                    # Smaller than before (38x24) and with a visible difference between on and
                    # off: switched off, the switch used to look almost as bright as switched on.
                    width, height = self.p(30), self.p(18)
                    value = tk.Canvas(inner, width=width, height=height,
                                      bg=bg, highlightthickness=0, cursor="hand2")
                    value.place(relx=1.0, rely=0.5, anchor="e")
                    from PIL import ImageTk
                    from mora.ui.brand import switch_image
                    value.photo = ImageTk.PhotoImage(switch_image(enabled, width, height, on=self.colors.SWITCH_ON, off=self.colors.SWITCH_OFF, knob=self.colors.KNOB), master=self.root)
                    value.create_image(0, 0, image=value.photo, anchor="nw")
                    widgets.append(value)
                from mora.ui.ui_widgets import ellipsize
                title.place_configure(relwidth=1, width=-value.winfo_reqwidth() - self.p(10))
                ellipsize(title, caption)
            elif item.snippet_id and self.mode == "search":
                title.place(x=0, rely=.5, anchor="w", relwidth=1)
                self._tooltip(title, item.text or "")
            elif self.mode == "settings" and (item.action or "").startswith("settings_page:"):
                # A readable title and a quieter live summary share one row.
                key = item.action.partition(":")[2]
                name = {"writing": "pen", "tools": "tools", "ai": "ai",
                        "appearance": "keyboard", "words": "book",
                        "connection": "settings"}.get(key, "settings")
                icon = self.tk.Label(inner, image=self.icon(name, self.colors.MUTED), bg=bg, bd=0)
                icon.pack(side="left", padx=(self.p(2), self.p(9)))
                chevron = self.label(inner, "›", 14, color=self.colors.MUTED)
                chevron.pack(side="right", padx=self.p(4))
                text = tk.Frame(inner, bg=bg)
                text.pack(side="left", fill="both", expand=True)
                widgets.remove(title)
                title.destroy()
                title = self.label(text, caption, 10)
                title.pack(anchor="w", fill="x")
                widgets.append(title)
                sub = self.label(text, item.subtitle, 8, color=self.colors.MUTED)
                sub.pack(anchor="w", fill="x", pady=(self.p(1), 0))
                widgets.extend((icon, chevron, text, sub))
                self._tooltip(title, item.subtitle)
            elif item.snippet_id:
                # A trash can in every row is the same warning five times. It belongs to the
                # row in question.
                copied = getattr(self, "_copied_snippet", None) == item.snippet_id
                copy = self._action_button(inner, "check" if copied else "copy",
                                          "Copied · Ctrl+V to paste" if copied else "Copy",
                                          lambda i=index: self._copy_item(i), side="right")
                copy.configure(bg=bg)
                if chosen:
                    delete = self._action_button(inner, "trash", "Delete", lambda i=item.snippet_id: self._delete_snippet(i), side="right")
                    delete.configure(bg=bg)
                # A content preview makes similar names distinguishable before
                # copying. Keep actions on the right and give text its own lane.
                title.pack(anchor="w", fill="x")
                preview = " ".join((item.subtitle or item.text or "").split())
                sub = self.label(inner, preview, 8, color=self.colors.MUTED)
                sub.pack(anchor="w", fill="x")
                widgets.append(sub)
                self._tooltip(title, item.text or "")
            elif self.mode == "search" and (item.action or "").startswith(("tool:", "keep:")):
                if (item.action or "").startswith("tool:"):
                    title.pack(anchor="w", fill="x")
                    sub = self.label(inner, item.subtitle, 8, color=self.colors.MUTED)
                    sub.pack(anchor="w", fill="x", pady=(self.p(1), 0))
                    widgets.append(sub)
                else:
                    title.place(x=0, rely=0.5, anchor="w")
                for target in (row, title):
                    self._tooltip(target, item.subtitle)
            elif item.subtitle and not (self.mode == "snippets" and item.action == "new"):
                title.pack(anchor="w", fill="x")
                sub = self.label(inner, item.subtitle, 8, color=self.colors.MUTED)
                sub.pack(anchor="w", fill="x")
                widgets.append(sub)
            else:
                title.place(x=0, rely=0.5, anchor="w")
            from mora.ui.ui_widgets import RowFeedback, ellipsize
            if item.kind != "setting":
                if title.winfo_manager() == "place":
                    title.place_configure(relwidth=1)
                ellipsize(title, title.cget("text"))
                self._tooltip(title, item.title + "\n" + (item.text or item.subtitle or ""))
                for label in widgets:
                    if label is not title and label.winfo_class() == "Label" and label.winfo_manager() == "pack" and label.pack_info().get("fill") == "x":
                        ellipsize(label, label.cget("text"))
            def tint(color, targets=tuple(widgets), surface=row):
                for w in targets:
                    if w is surface:
                        w.paint(color)
                    else:
                        w.configure(bg=color)
            if item.action or item.text is not None:
                row.feedback = RowFeedback(row, widgets, paint=tint, normal=bg,
                    hover=self.colors.PRIMARY_HOVER if item.action == "new" else (bg if chosen else self.colors.HOVER),
                    pressed=self.colors.PRIMARY_HOVER if item.action == "new" else self.colors.BORDER,
                    command=lambda i=index: self._click(i))
            for widget in widgets:
                widget.bind("<MouseWheel>", self._on_wheel)
        self.list_frame.bind("<MouseWheel>", self._on_wheel)
        self._scroll_pixels = self.offset * self._row_pixels()
        self._layout_list()

    def _fill_calculator(self, body):
        from mora import calculator
        tk = self.tk
        # The calculator line lay invisible on the card: only the blinking caret at
        # the top right was visible and looked like a glitch. It gets the same inset
        # field as the search.
        field = self._surface(body)
        field.pack(fill="x", padx=self.p(3), pady=(self.p(6), 0))
        self.entry = tk.Entry(field, font=self.font(11), bg=self.colors.FIELD, fg=self.colors.TEXT,
                              insertbackground=self.colors.ACCENT, relief="flat", justify="right",
                              highlightthickness=0, bd=0)
        self._field_feedback(self.entry, field)
        self.entry.pack(fill="x", padx=self.p(8), pady=self.p(6))
        self.entry.insert(0, self.query)
        self.calc_result = ""
        self.calc_committed = False
        display = tk.Frame(body, bg=self.colors.CARD)
        display.pack(fill="x", padx=self.p(7), pady=(self.p(10), self.p(6)))
        self.calc_value = tk.StringVar(value="0")
        self.calc_display = tk.Entry(display, textvariable=self.calc_value, state="readonly",
                                     readonlybackground=self.colors.CARD, fg=self.colors.ACCENT, relief="flat", bd=0,
                                     font=self.font(28), justify="right", width=1,
                                     selectbackground=self.colors.ACCENT, selectforeground=self.colors.CARD,
                                     exportselection=False, cursor="xterm")
        self.calc_display.pack(side="left", fill="x", expand=True)
        self.footer = None
        def update(strict=False):
            self.query = self.entry.get()
            try:
                self.calc_result = calculator.evaluate(self.query or "0")
                from tkinter.font import Font
                size = 28
                while size > 13 and Font(font=self.font(size)).measure(self.calc_result) > self.p(CALC_W - 42):
                    size -= 1
                self.calc_value.set(self.calc_result)
                self.calc_display.configure(font=self.font(size), fg=self.colors.ACCENT)
            except calculator.CalculatorError:
                self.calc_result = ""
                self.calc_value.set("Error" if strict else "…")
                self.calc_display.configure(font=self.font(20, True), fg=self.colors.MUTED)
        def replace(text):
            self.entry.delete(0, "end")
            self.entry.insert(0, text)
            self.entry.icursor("end")
        def paste(_=None):
            try:
                text = self.root.clipboard_get()
            except tk.TclError:
                return "break"
            if self.calc_committed:
                replace("")
            if self.entry.selection_present():
                self.entry.delete("sel.first", "sel.last")
            self.entry.insert("insert", text)
            self.calc_committed = False
            update()
            self.entry.focus_set()
            return "break"
        def context_menu(event, widget):
            menu = tk.Menu(self.root, tearoff=False, bg=self.colors.SELECTED, fg=self.colors.TEXT,
                           activebackground=self.colors.BORDER, activeforeground=self.colors.ACCENT)
            menu.add_command(label="Copy", accelerator="Ctrl+C",
                             state="normal" if widget.selection_present() else "disabled",
                             command=lambda: widget.event_generate("<<Copy>>"))
            menu.add_command(label="Paste", accelerator="Ctrl+V", command=paste)
            menu.add_separator()
            menu.add_command(label="Select all", accelerator="Ctrl+A",
                             command=lambda: widget.selection_range(0, "end"))
            try:
                menu.tk_popup(event.x_root,event.y_root)
            finally:
                menu.grab_release()
        for widget in (self.entry, self.calc_display):
            widget.bind("<Button-3>", lambda e, w=widget: context_menu(e,w))
            widget.bind("<Control-a>", lambda e,w=widget: self._stop(w.selection_range,0,"end"))
            widget.bind("<<Paste>>", paste)
            widget.bind("<Control-v>", paste)
            widget.bind("<Shift-Insert>", paste)
        self.calc_display.bind("<Control-c>", lambda e: self._stop(self.calc_display.event_generate,"<<Copy>>"))
        def press(key):
            if key == "=":
                update(True)
                self.calc_committed = bool(self.calc_result)
            elif key == "C":
                replace("")
                self.calc_committed = False
                update()
            elif key in ("±", "%"):
                if self.calc_result:
                    expression = "-(" + self.calc_result + ")" if key == "±" else calculator.percentage_expression(self.entry.get() or "0")
                    replace(calculator.evaluate(expression) if key == "±" else expression)
                    update()
                    self.calc_committed = True
            else:
                if self.calc_committed:
                    replace(self.calc_result if key in ("+", "−", "×", "÷", "⌫") else "")
                    self.calc_committed = False
                if key == "⌫":
                    if self.entry.selection_present():
                        self.entry.delete("sel.first", "sel.last")
                    else:
                        at = self.entry.index("insert")
                        if at:
                            self.entry.delete(at - 1)
                else:
                    if self.entry.selection_present():
                        self.entry.delete("sel.first", "sel.last")
                    self.entry.insert("insert", key)
                update()
            self.entry.focus_set()
            return "break"
        def keypress(event):
            if event.keysym == "Return" or event.char == "=":
                return press("=")
            if event.state & 4:
                return
            if event.char in "0123456789,+-*/.()" and event.char and self.calc_committed:
                replace(self.calc_result if event.char in "+-*/" else "")
                self.calc_committed = False
        grid = tk.Frame(body, bg=self.colors.CARD)
        grid.pack(fill="both", expand=True, padx=self.p(4), pady=self.p(4))
        for r, keys in enumerate((("C", "±", "%", "÷"), ("7", "8", "9", "×"),
                                  ("4", "5", "6", "−"), ("1", "2", "3", "+"),
                                  ("⌫", "0", ",", "="))):
            grid.rowconfigure(r, weight=1)
            for c, key in enumerate(keys):
                grid.columnconfigure(c, weight=1)
                self._soft_button(grid, key, lambda k=key: press(k), primary=key == "=",
                                  size=12).grid(row=r, column=c, sticky="nsew",
                                                padx=self.p(2), pady=self.p(2))
        self.entry.bind("<KeyPress>", keypress)
        self.entry.bind("<KeyRelease>", lambda e: update() if e.keysym not in ("Return", "Control_L", "Control_R") and not e.state & 4 else None)
        self.entry.bind("<Tab>", lambda e: self._stop(self._cycle_mode, 1))
        update()
        self.entry.focus_set()

    # -- Stage 3b: snippet editor ---------------------------------------

    def _fill_editor(self, body):
        tk = self.tk
        snippet = self.snippets.get(self.editing) if self.editing else None
        head = tk.Frame(body, bg=self.colors.CARD, height=self.p(30))
        head.pack(fill="x", pady=(0, self.p(4)))
        head.pack_propagate(False)
        self._bind_drag(head)
        self._icon_button(head, "back", command=lambda: self._open_mode("snippets"),
                          tooltip="Back to snippets")
        self.label(head, "Edit snippet" if snippet else "New snippet", 16,
                   bold=True).pack(side="left", padx=self.p(5))
        close = self._tool_icon_button(head, "close")
        close.pack_forget()
        close.pack(side="right")

        def field(caption, value, height=1):
            self.label(body, caption, 9, color=self.colors.MUTED).pack(anchor="w", padx=self.p(4),
                                                           pady=(self.p(8), self.p(3)))
            surface = self._surface(body, border=None, radius=10)
            if height == 1:
                surface.pack(fill="x", padx=self.p(2))
                widget = tk.Entry(surface, font=self.font(10), bg=self.colors.FIELD, fg=self.colors.TEXT, relief="flat",
                                  insertbackground=self.colors.ACCENT, highlightthickness=0, bd=0)
                widget.pack(fill="x", padx=self.p(8), pady=self.p(6))
                widget.insert(0, value)
            else:
                surface.pack(fill="both", expand=True, padx=self.p(2))
                widget = tk.Text(surface, font=self.font(10), bg=self.colors.FIELD, fg=self.colors.TEXT, relief="flat",
                                 insertbackground=self.colors.ACCENT, highlightthickness=0, bd=0,
                                 wrap="word", height=height, padx=0, pady=0,
                                 spacing1=self.p(2), spacing3=self.p(2))
                widget.pack(fill="both", expand=True, padx=self.p(8), pady=self.p(6))
                if value:
                    widget.insert("1.0", value)
            self._field_feedback(widget, surface)
            return widget

        self.f_name = field("Name", snippet.name if snippet else "")
        self._snippet_hotkey_value = snippet.hotkey if snippet else ""
        self.label(body, "Keyboard shortcut", 9, color=self.colors.MUTED).pack(
            anchor="w", padx=self.p(4), pady=(self.p(8), self.p(3)))
        hotkey_surface = self._surface(body, border=None, radius=10)
        hotkey_surface.pack(fill="x", padx=self.p(2))
        self.f_hotkey = tk.Button(
            hotkey_surface, text=self._snippet_hotkey_text(), anchor="w",
            command=self._begin_snippet_hotkey,
            font=self.font(10), fg=self.colors.TEXT, bg=self.colors.FIELD,
            activeforeground=self.colors.TEXT, activebackground=self.colors.HOVER,
            relief="flat", bd=0, padx=0, pady=self.p(2), cursor="hand2",
            takefocus=True, highlightthickness=self.p(1),
            highlightbackground=self.colors.FIELD, highlightcolor=self.colors.ACCENT)
        self.f_hotkey.pack(fill="x", padx=self.p(10), pady=self.p(6))
        self.f_hotkey.bind("<FocusIn>", lambda e: hotkey_surface.outline(self.colors.FOCUS))
        self.f_hotkey.bind("<FocusOut>", lambda e: hotkey_surface.outline(None))
        self.f_hotkey.bind("<KeyPress>", self._record_snippet_hotkey)
        self._snippet_hotkey_armed = False
        initial_text = snippet.text if snippet else self._snippet_draft
        self.f_text = field("Content", initial_text, height=3)
        row = tk.Frame(body, bg=self.colors.CARD)
        row.pack(fill="x", padx=self.p(4), pady=(self.p(8), self.p(4)))
        self._snippet_save = self._soft_button(
            row, "Save snippet", self._save_snippet,
            width=112, height=32, primary=True, size=10)
        self._snippet_save.pack(side="right")
        if snippet:
            self._action_button(row, "trash", "Delete", lambda: self._delete_snippet(snippet.id), side="right")
        # The message gets a line of its own (next to "Save" it was cut off mid-word)
        # and stays silent while there is nothing to report.
        self.footer = self.label(body, self._feedback_text or self.notice, 8, color=self.colors.MUTED,
                                 wraplength=self.p(PANEL_W - 24), justify="left")
        self.footer.pack(fill="x", padx=self.p(4), pady=(self.p(3), 0), before=row)
        self.f_name.bind("<Return>", lambda e: self._stop(self.f_hotkey.focus_set))
        for control in (self.f_name, self.f_text):
            control.bind("<Control-Return>", lambda e: self._stop(self._save_snippet), add="+")
        self.f_name.focus_set()

    # -- Switch stages ---------------------------------------------------

    def _cancel_motion(self):
        pending = getattr(self, "_motion_job", None)
        if pending is not None:
            self.root.after_cancel(pending)
        self._motion_job = None

    def _grow(self, from_value, until_value, steps=15, tick=16):
        """Short, interruptible ease-out; one timer for all geometry changes."""
        self._cancel_motion()
        from_w, from_h, from_x, from_y = from_value
        to_w, to_h, to_x, to_y = until_value
        duration = .16 if steps <= 12 else .20
        self.root.attributes("-alpha", self._surface_opacity())
        self.root.geometry(f"{from_w}x{from_h}+{from_x}+{from_y}")
        started = time.perf_counter()

        def frame():
            self._motion_job = None
            t = min(1.0, (time.perf_counter() - started) / duration)
            eased = 1 - (1 - t) ** 4
            values = tuple(round(a + (b - a) * eased) for a, b in zip(from_value, until_value))
            width, height, x, y = values
            self.root.geometry(f"{width}x{height}+{x}+{y}")
            if t < 1:
                self._motion_job = self.root.after(tick, frame)
            else:
                self.root.geometry(f"{to_w}x{to_h}+{to_x}+{to_y}")

        self._motion_job = self.root.after_idle(frame)

    def _expand(self):
        # In notch mode this still runs while the editor owns the focus.  Keep
        # that exact selection before a click activates our window.
        self._capture()
        self._opening = self.stage == "dot"
        self.stage = "bar"
        self._render()
        self._opening = False
        if self.ui.get("access_mode") == "notch":
            self.root.deiconify()
        else:
            self._raise()

    def _open_mode(self, mode, prefix=""):
        self._prepare_keyboard_panel()
        self._clear_feedback()
        if mode in TOOL_SETTINGS and not self._tool_enabled(mode):
            # A switched-off tool opens its settings row - an archived one has none
            # any more (ARCHIVE.md), then the settings open plainly.
            prefix = dict((key, label) for key, label, _ in SETTINGS).get(TOOL_SETTINGS[mode], "")
            self._settings_page = "tools" if prefix else None
            mode = "settings"
        if mode != "settings":
            self._word_page = None
        self._opening = self.stage == "dot"
        self.mode = mode
        self.stage = "panel"
        self.query = prefix
        self._copied_snippet = None
        self.selected = self.offset = 0
        self.notice = ""
        self._refresh_items()
        self._render()
        self._opening = False
        self._raise()
        if self.entry is not None:
            self.entry.focus_set()

    def _open_settings_page(self, page):
        """Open one settings level; shared by breadcrumbs, rows and Escape."""
        allowed = {"home", *SETTINGS_BY_PAGE, "words"}
        self._settings_page = page if page in allowed else "home"
        self._word_page = None
        self._open_mode("settings", "")

    def _prepare_keyboard_panel(self, force=False):
        """One anchor per invocation; tool changes never chase a stale caret."""
        if self.ui.get("access_mode") != "keyboard":
            return
        if not force and self.stage in ("panel", "editor") and getattr(self, "_keyboard_area", None):
            return
        self._live_stop()
        from mora.win.field_context import FieldContext, foreground, monitor_point
        try:
            context = self.get_field() if callable(self.get_field) else None
        except Exception:
            context = None
        if context is None:
            context = FieldContext(foreground(), 0)
        area = screens.work_area(*monitor_point(context))
        self._field = context
        self._keyboard_area = area
        self.pos = (area.left + area.width // 2, area.top + area.height // 2)
        self._apply_scale()
        self._keyboard_anchor = (self.pos[0], area.top + round(area.height * .22))
        # There is no visible handle to grow out of in this mode.
        self._geometry = None

    def _go_back(self):
        if self.stage == "panel" and self.mode == "settings":
            destination = ("words" if self._word_page else
                           "ai" if self._settings_page == "connection" else "home")
            if self._settings_page != "home" or self._word_page:
                self._open_settings_page(destination)
                return
        if self.stage == "editor":
            self._open_mode("snippets")
        elif self.stage == "panel" and self.mode != "search":
            self._open_mode("search")
        elif self.stage == "panel":
            self._escape()

    def _focus_search(self):
        if self.stage == "panel" and self.entry is not None:
            self.entry.focus_set()
            self.entry.selection_range(0, "end")

    def _new_snippet_shortcut(self, _event=None):
        if self.stage == "panel" and self.mode in ("search", "snippets") and self._tool_enabled("snippets"):
            return self._stop(self._open_editor, None)

    def _navigation_hint(self):
        if self.stage != "panel":
            return ""
        if self.mode == "search":
            return "" if self._home_tiles() else WORKSPACE_HINT
        if self.ui.get("access_mode") != "keyboard":
            return ""
        if self.mode == "snippets":
            return "↵  Copy     Ctrl E  Edit     Ctrl N  New"
        if self.mode == "settings":
            return "Alt ←  Back     Ctrl L  Search"
        return ""

    def _escape(self):
        """Walk back one visible level before dismissing the whole surface."""
        if self.stage == "panel" and self.mode == "search" and self.query:
            self.entry.delete(0, "end")
            self._on_query()
            self._show_hint()
            return
        if self.stage == "editor":
            self._open_mode("snippets")
            return
        if self.stage == "panel" and self.mode == "settings":
            if self._word_page:
                self._open_settings_page("words")
                return
            if self._settings_page == "connection":
                self._open_settings_page("ai")
                return
            if self._settings_page != "home":
                self._open_settings_page("home")
                return
        self._dismiss()

    def _show_ai_status(self, message, *, busy=False):
        self._prepare_keyboard_panel()
        self._opening = self.stage == "dot"
        self.mode = "ai"
        self.stage = "panel"
        self._ai_message = message
        self._ai_busy = busy
        self._render()
        self._opening = False
        self._raise()

    def _show_translate_status(self, message, *, busy=False):
        self._prepare_keyboard_panel()
        self._opening = self.stage == "dot"
        self.mode = "translate"
        self.stage = "panel"
        self._translate_message = message
        self._translate_busy = busy
        self._render()
        self._opening = False
        self._raise()

    def _ask_connection_key(self):
        """A themed, keyboard-accessible sheet; secrets never enter UI state."""
        tk = self.tk
        window = tk.Toplevel(self.root)
        window.title("Connect AI · mora")
        window.transient(self.root)
        window.configure(bg=self.colors.CARD)
        window.resizable(False, False)
        content = tk.Frame(window, bg=self.colors.CARD)
        content.pack(fill="both", expand=True, padx=self.p(18), pady=self.p(18))
        self.label(content, "Connect your AI", 22, bold=True).pack(anchor="w")
        self.label(content, "Use your own provider to improve and translate text.",
                   10, color=self.colors.MUTED, wraplength=self.p(340),
                   justify="left").pack(anchor="w", pady=(self.p(8), self.p(22)))
        self.label(content, "API key", 9, color=self.colors.MUTED).pack(anchor="w", pady=(0, self.p(6)))
        surface = self._surface(content, border=None, radius=10)
        surface.pack(fill="x")
        entry = tk.Entry(surface, show="•", width=36, font=self.font(11),
                         bg=self.colors.FIELD, fg=self.colors.TEXT,
                         insertbackground=self.colors.TEXT, relief="flat", bd=0)
        entry.pack(fill="x", padx=self.p(10), pady=self.p(8))
        self._field_feedback(entry, surface)
        self.label(content, "Encrypted for your Windows account.", 8,
                   color=self.colors.MUTED).pack(anchor="w", pady=(self.p(8), self.p(22)))
        actions = tk.Frame(content, bg=self.colors.CARD)
        actions.pack(fill="x")
        result = [None]

        def submit(_event=None):
            value = entry.get().strip()
            if not value:
                entry.focus_set()
                return "break"
            result[0] = value
            entry.delete(0, "end")
            window.destroy()
            return "break"

        def cancel(_event=None):
            window.destroy()
            return "break"

        self._soft_button(actions, "Connect", submit, width=96, height=32,
                          primary=True).pack(side="right")
        self._soft_button(actions, "Cancel", cancel, width=84, height=32).pack(
            side="right", padx=(0, self.p(8)))
        window.bind("<Escape>", cancel)
        window.bind("<Return>", submit)
        window.protocol("WM_DELETE_WINDOW", cancel)
        window.update_idletasks()
        x, y = screens.clamp(self.root.winfo_rootx(), self.root.winfo_rooty() + self.p(40),
                             window.winfo_width(), window.winfo_height(),
                             screens.work_area(*self.pos), margin=self.p(12))
        window.geometry(f"+{x}+{y}")
        from mora.ui.ui_widgets import style_window_chrome
        style_window_chrome(window, self.ui.get("theme") == "dark")
        window.grab_set()
        entry.focus_force()
        self.root.wait_window(window)
        return result[0]

    def _configure_ai(self):
        if self.ai is None:
            self._show_ai_status("AI is unavailable in this preview.")
            return False
        key = self._ask_connection_key()
        if not key:
            return False
        try:
            self.ai.set_api_key(key)
        except Exception as exc:
            self._show_ai_status(str(exc))
            return False
        self._ai_message = "API key saved securely."
        if self.mode == "settings":
            self._refresh_items()
            self._draw_items()
            self._set_notice(self._ai_message)
        elif self.mode == "translate":
            self._translate_message = "AI key saved · Translation is ready."
            self._show_translate_status(self._translate_message)
        else:
            self._show_ai_status(self._ai_message)
        return True

    def _selection_hint(self):
        """"Select text first" only if nothing was really selected.

        If reading itself failed (shortcut held too long, window changed), "select
        first" does not help - the selection is there.
        """
        if getattr(self._target, "reason", ""):
            return "Couldn't read selection"
        return "Select text first"

    def _defer_selection(self, resume):
        """Delayed clipboard rendering and modifier waits run off the Tk thread."""
        target = self._target
        if not getattr(target, "fetch_later", False):
            return False
        pending = getattr(self, "_selection_job", None)
        if pending is not None and not pending.done():
            # One clipboard transaction at a time; retry the current target
            # after the old transaction has restored its backup.
            self.root.after(25, resume)
            return True
        from concurrent.futures import Future
        future = Future()
        self._selection_job = future
        def read():
            try:
                future.set_result(self.selection_text(target) if callable(self.selection_text) else None)
            except Exception as exc:
                future.set_exception(exc)
        threading.Thread(target=read, name="selection-clipboard", daemon=True).start()
        def poll():
            if future is not self._selection_job or target is not self._target:
                return
            if not future.done():
                self.root.after(25, poll)
                return
            self._selection_job = None
            try:
                future.result()
            except Exception:
                logging.exception("selection could not be read")
                object.__setattr__(target, "fetch_later", False)
                object.__setattr__(target, "reason", "read")
            resume()
        self.root.after(25, poll)
        return True

    def _start_ai(self, resumed=False):
        """Submit the captured selection without blocking the Tk thread."""
        if not self._tool_enabled("ai"):
            self._open_mode("ai")
            return
        card = getattr(self, "_revision_preview", None)
        working = card is not None and card.state == "working"
        if self._ai_job is not None and not self._ai_job.done():
            if not working:     # the card already says so: no status window over the text
                self._show_ai_status("Already working on this selection…", busy=True)
            return
        if not resumed and working and getattr(self, "_ai_reading", False):
            # the shortcut again while the selection is read (it arrived twice within
            # 0.25 s, 24 October, and the second opened the "working" status window)
            return
        self._ai_reading = False
        if resumed and self.get("ai_preview") and not working:
            return              # Esc while the selection was read: the card is gone, so is the job
        # The card first, the moment the shortcut is pressed: reading a copied selection
        # and starting the model take seconds, and nothing on screen looked like a
        # shortcut that did nothing (user, 24 October).
        early = self._preview_for_ai("")
        if self._defer_selection(lambda: self._start_ai(resumed=True)):
            self._ai_reading = True
            return
        selected = None
        if callable(self.selection_text):
            try:
                selected = self.selection_text(self._target)
            except Exception:
                logging.exception("AI selection could not be read")
        if not selected:
            # Logged so that "nothing detected" can be counted.
            logging.info("AI: no selection (window %s, reason %r, copied %s)",
                         bool(getattr(self._target, "hwnd", 0)),
                         getattr(self._target, "reason", ""),
                         getattr(self._target, "copied", False))
            if early is not None:
                early.message("Nothing selected",
                              f"Select text first, then press {self._hotkey_label('ai_hotkey')}.")
                return
            if self._live_enabled():
                # A hint, not a task: in the island, without focus.
                self.live.hint(self._selection_hint(), self._hotkey_label("ai_hotkey"))
                return
            self._show_ai_status(
                f"Select text first, then press {self._hotkey_label('ai_hotkey')}.")
            return
        if self.ai is None:
            if early is not None:
                early.message("AI is unavailable", "Nothing was changed.")
                return
            self._show_ai_status("AI is unavailable.")
            return
        if not self.ai.configured():
            self._show_ai_status("Connect AI to get started.")
            if not self._configure_ai():
                return
        target = self._target
        preview = self._preview_for_ai(selected)
        if preview is not None:
            # The card appears at once next to the text and fills in when the model is
            # done; Enter replaces, Esc keeps the original (revision_preview.py).
            self._ai_busy = True
        elif self._live_enabled():
            # No window that takes the focus from the editor: progress shows in the
            # island, and so does the result.
            self._ai_busy = True
            self.live.ai_start("Improving")
            if self.stage == "bar":
                self._collapse()
        else:
            self._show_ai_status("Improving grammar and spelling…",
                                 busy=True)
        try:
            self._ai_job = self.ai.submit(selected)
        except Exception as exc:
            if preview is not None:
                preview.message("Didn't work", str(exc))
                self._ai_busy = False
                return
            self.live.ai_cancel()
            self._show_ai_status(str(exc))
            return
        future = self._ai_job
        self.root.after(50, lambda: self._await_ai(future, selected, target))

    # -- the revision preview ------------------------------------------------------

    def _preview_for_ai(self, original):
        """The preview card in its working state, or None (setting ai_preview off)."""
        if getattr(self, "preview", False) or not self.get("ai_preview"):
            return None
        if getattr(self, "root", None) is None:
            return None
        try:
            current = getattr(self, "_revision_preview", None)
            if current is not None and current.state == "working":
                # already open since the shortcut was pressed: the selection fills it in
                if original:
                    current.reading(original)
                return current
            if getattr(self, "_revision_preview", None) is None:
                from mora.ui.revision_preview import RevisionPreview
                self._revision_preview = RevisionPreview(self.root, self.tk)
                self._revision_preview.on_visible = self._preview_visible
            anchor, below = self._preview_anchor()
            try:
                self._revision_preview.style_name = self.get("card_style")     # the card's look
            except Exception:
                self._revision_preview.style_name = None
            self._revision_preview.working(original, anchor, below, on_cancel=self._cancel_ai)
            return self._revision_preview
        except Exception:
            logging.exception("revision preview could not be shown")
            return None

    def _preview_anchor(self):
        """Where the text is: the caret's line, else the mouse."""
        try:
            state = self.get_caret() if callable(self.get_caret) else None
            rect = getattr(state, "rect", None)
            if rect is not None:
                return (int(rect.x), int(rect.y)), int(rect.height)
        except Exception:
            logging.debug("caret for the preview unavailable", exc_info=True)
        from mora.ui import win11
        return win11.cursor_pos(), 20

    def _preview_visible(self, visible):
        """While the card is open, Enter/Esc (and any other key) reach it through the hook."""
        if not callable(self.on_modal_keys):
            return
        preview = self._revision_preview

        def key(what):          # hook thread -> UI thread
            self.commands.put(("call", lambda: preview.key(what)))
        # the card's screen rectangle: a click there is no input to the application
        key.area = lambda: getattr(preview, "rect", None)
        key.on_button = getattr(preview, "on_button", None)     # its round button replaces
        try:
            self.on_modal_keys(key if visible else None)
        except Exception:
            logging.exception("modal keys could not be set")

    def _cancel_ai(self):
        """Esc (or another key) while the model works or the card shows: keep the original."""
        self._ai_job = None
        self._ai_busy = False

    def _await_ai(self, future, original, target):
        if future is not getattr(self, "_ai_job", future):
            return
        if not self._tool_enabled("ai"):
            self._ai_busy = False
            self.live.ai_cancel()
            return
        if not future.done():
            self.root.after(50, lambda: self._await_ai(future, original, target))
            return
        preview = getattr(self, "_revision_preview", None)
        if preview is not None and preview.state == "working":
            self._ai_busy = False
            try:
                revised = future.result()
            except Exception as exc:
                logging.info("AI revision failed: %s", exc)
                short = next((k for part, k in self._SHORT if part in str(exc).lower()), "Didn't work")
                preview.message(short, "Nothing was changed.")
                return
            if revised.split() == original.split() and revised.strip() == original.strip():
                preview.message("Looks good", "No changes needed.")
                return
            preview.result(original, revised, changed=_changed(original, revised),
                           on_accept=lambda: self._replace_ai(original, revised, target, preview),
                           on_cancel=self._cancel_ai)
            return
        try:
            revised = future.result()
        except Exception as exc:
            logging.info("AI revision failed: %s", exc)
            if self._error_in_notch(str(exc)):
                self._ai_busy = False
                return
            self.live.ai_cancel()
            self._show_ai_status(str(exc))
            return
        self._replace_ai(original, revised, target)

    def _replace_ai(self, original, revised, target, preview=None):
        try:
            outcome = (self.on_replace_selection(revised, target)
                       if callable(self.on_replace_selection) else "unverified")
        except Exception:
            logging.exception("AI selection could not be replaced")
            outcome = "failed"
        good, message = AI_REPLACE_OUTCOMES.get(outcome, (False, "Unexpected replacement response"))
        logging.info("AI replacement outcome: %s", outcome)
        self.notice = message
        if preview is not None:
            # accepted in the card: only a failure needs words (success is in the text)
            self._ai_busy = False
            if not good:
                preview.message(message, "Nothing was changed.")
            return
        if good and self._live_enabled():
            self._ai_busy = False
            if outcome == "unchanged":
                self.live.ai_end("No changes needed")
            else:
                self.live.ai_end("Applied", _changed(original, revised))
        elif good:
            self._show_ai_success(unchanged=outcome == "unchanged")
        elif self._error_in_notch(message):
            self._ai_busy = False
        else:
            self.live.ai_cancel()
            self._show_ai_status(message + " · Nothing was changed.")

    # Errors that require SETTING something UP need the panel (it has the
    # explanation and "Connect AI"). All others - cancelled, busy, unreachable,
    # field not confirmed - are a message, not a task: they appear briefly in the
    # island and do not take the focus from the editor (the panel used to grab the
    # focus mid-text).
    _SETUP = ("key", "Connect", "configured", "not supported")
    _SHORT = (("incomplete", "AI didn't finish"), ("rate limit", "AI is busy"),
             ("unavailable", "AI unreachable"), ("unreadable", "AI answer unreadable"),
             ("changed too much", "Answer changed too much"),
             ("paragraph structure", "Layout would break"))

    def _error_in_notch(self, message):
        if not self._live_enabled() or any(w in message for w in self._SETUP):
            return False
        short = next((k for part, k in self._SHORT if part in message.lower()),
                    "Didn't work")
        self.live.ai_end(short, "Nothing changed", ok=False)
        return True

    # The island springs open first (LIVE_SHAPE_FRAMES x LIVE_TICK_MS), then the
    # calculation runs: reading the selection and replacing run in the Tk thread
    # and would otherwise stop the motion halfway. The result appears no earlier
    # than CALC_MIN_S - a calculation takes milliseconds, and without this span the
    # calculation glyph would only twitch.
    CALC_LEAD_MS = 280
    CALC_MIN_S = 0.9
    CALCULATION_CHARS = 28

    def _start_calc_selection(self):
        """Calculate the selected expression.

        The same path as the AI correction: capture the selection (also via copy
        where the application exposes no text), calculate, replace the confirmed
        selection. Afterwards expression and result are in the text: "12*3 = 36". In
        the island: a breathing equals sign with glow, then "12*3 =  36" with a green
        glyph.
        """
        if not self._tool_enabled("calc"):
            self._open_mode("calc")
            return
        target = self._target
        # If the AI is already running, the island belongs to it; the calculation only
        # reports with its result.
        live = self._live_enabled() and not (self._ai_busy or self._translate_busy)
        started = time.monotonic()
        if live:
            self.live.calc_start()
            self._live_tick()
            self.root.after(self.CALC_LEAD_MS,
                            lambda: self._calculate_selection(target, live, started))
        else:
            self._calculate_selection(target, live, started)

    def _calculate_selection(self, target, live, started):
        from mora import calculator
        try:
            selected = None
            if callable(self.selection_text):
                try:
                    selected = self.selection_text(target)
                except Exception:
                    logging.exception("calculation selection could not be read")
            if not selected:
                hint = ("Couldn't read selection" if getattr(target, "reason", "")
                           else "Select text first")
                self._calc_done(live, started, hint,
                                  self._hotkey_label("calc_hotkey"), ok=False)
                return
            try:
                result = calculator.calculate_selection(selected)
            except calculator.CalculatorError as exc:
                logging.info("No expression in calculator selection (%d characters)", len(selected))
                self._calc_done(live, started, "No calculation",
                                  str(exc).rstrip("."), ok=False)
                return
            try:
                outcome = (self.on_replace_selection(result, target)
                           if callable(self.on_replace_selection) else "unverified")
            except Exception:
                logging.exception("calculation selection could not be replaced")
                outcome = "failed"
            logging.info("Calculator replacement outcome: %s", outcome)
            links, _, right = result.rstrip().rpartition("=")
            right, calculation = right.strip(), " ".join(links.split())
            # For the island: real operator glyphs, and a long expression shortened at the
            # front - the result stands on the right and must never be missing.
            calculation = calculation.replace("*", "×").replace("/", "÷")
            if len(calculation) > self.CALCULATION_CHARS:
                calculation = "…" + calculation[-(self.CALCULATION_CHARS - 1):].lstrip()
            if outcome in ("sent", "unchanged"):
                self._calc_done(live, started, right, calculation)
            elif self._copy(right, "Result copied"):
                # Replacing failed (selection changed, field unconfirmed): at least the result
                # is on the clipboard.
                self._calc_done(live, started, "= " + right, key_cap="Ctrl+V")
            else:
                self._calc_done(live, started, "Didn't work", "Nothing changed", ok=False)
        except Exception:
            # The island must never get stuck calculating.
            logging.exception("calculation in the selection failed")
            self._calc_done(live, started, "Didn't work", "Nothing changed", ok=False)

    def _calc_done(self, live, started, text, beside="", ok=True, key_cap=""):
        """Report the result. `key_cap`: cap in the island ("Ctrl+V" = on the clipboard)."""
        if not live:
            if self._live_enabled():
                # The AI is running and keeps its display; the result comes as a hint.
                self.live.hint(text, beside or ("Paste with " + key_cap if key_cap else ""))
            else:
                self._set_notice(" · ".join(t for t in (
                    text, beside, "paste with " + key_cap if key_cap else "") if t))
            return
        rest = self.CALC_MIN_S - (time.monotonic() - started)
        notify = lambda: self.live.calc_end(text, beside, ok, key_cap=key_cap)
        if rest > 0:
            self.root.after(round(rest * 1000), notify)
        else:
            notify()

    def _snippet_notice(self, name, beside):
        if self._live_enabled():
            self.live.hint(name, beside)
        else:
            self._set_notice(f"{name} · {beside}")

    def _type_snippet(self, snippet_id, target=0):
        """Insert a snippet's content at the caret via its shortcut."""
        snippet = self.snippets.get(snippet_id)
        if snippet is None or not self._tool_enabled("snippets"):
            logging.info("snippet shortcut without snippet, or snippets off")
            return
        if not callable(self.on_type) or not target:
            logging.info("snippet via shortcut only copied: no target window")
            self._copy(snippet.text, "Copied · paste with Ctrl+V")
            self._snippet_notice(snippet.name, "Copied · paste with Ctrl+V")
            return
        # Release first: text typed with Ctrl/Alt held would be a shortcut in the
        # target application (tool_bridge._modifiers_released).
        from mora.win.tool_bridge import ToolBridge
        if not ToolBridge._modifiers_released(timeout=4.0):
            logging.info("snippet via shortcut: keys not released")
            self._snippet_notice(snippet.name, "Release the keys and try again")
            return
        try:
            future = self.on_type(snippet.text, target)
        except Exception:
            logging.exception("snippet could not be inserted")
            return
        self._await_snippet(future, snippet, INSERT_TIMEOUT_MS)

    def _await_snippet(self, future, snippet, remaining):
        if not future.done():
            if remaining <= 0:
                logging.info("snippet via shortcut: no answer from the hook")
                return
            self.root.after(50, lambda: self._await_snippet(future, snippet, remaining - 50))
            return
        try:
            outcome = future.result()
        except Exception:
            outcome = "failed"
        logging.info("snippet inserted via shortcut: %s", outcome)
        if outcome != "sent" and self._copy(snippet.text, "Copied · paste with Ctrl+V"):
            self._snippet_notice(snippet.name, "Copied · paste with Ctrl+V")

    def _start_translation(self):
        """Translate the freshly captured selection without blocking Tk."""
        if self._defer_selection(self._start_translation):
            return
        if not self._tool_enabled("translate"):
            self._open_mode("translate")
            return
        if self._translate_job is not None and not self._translate_job.done():
            self._show_translate_status("Already translating this selection…", busy=True)
            return
        selected = None
        if callable(self.selection_text):
            try:
                selected = self.selection_text(self._target)
            except Exception:
                logging.exception("translation selection could not be read")
        if not selected:
            if self._live_enabled():
                self.live.hint(self._selection_hint(), self._hotkey_label("translation_hotkey"))
                return
            self._show_translate_status(
                f"Select text first, then press {self._hotkey_label('translation_hotkey')}.")
            return
        if self.translator is None:
            self._show_translate_status("Translation is unavailable.")
            return
        target_language = self._translation_target()
        if not self.translator.configured(target_language):
            self._show_translate_status("Connect a translation service in Settings.")
            return
        target = self._target
        language = "German" if target_language == "de" else "English"
        provider = self.translator.provider_name(target_language)
        if self._live_enabled():
            self._translate_busy = True
            self.live.ai_start(f"Translating to {language}")
            if self.stage == "bar":
                self._collapse()
        else:
            self._show_translate_status(f"Translating to {language} · {provider}", busy=True)
        try:
            self._translate_job = self.translator.submit(selected, target_language)
        except Exception as exc:
            self.live.ai_cancel()
            self._show_translate_status(str(exc))
            return
        future = self._translate_job
        self.root.after(50, lambda: self._await_translation(
            future, selected, target, target_language))

    def _await_translation(self, future, original, target, target_language):
        if future is not getattr(self, "_translate_job", future):
            return
        if not self._tool_enabled("translate"):
            self._translate_busy = False
            self.live.ai_cancel()
            return
        if not future.done():
            self.root.after(50, lambda: self._await_translation(
                future, original, target, target_language))
            return
        try:
            translated = future.result()
        except Exception as exc:
            logging.info("selection translation failed: %s", exc)
            if self._error_in_notch(str(exc)):
                self._translate_busy = False
                return
            self.live.ai_cancel()
            self._show_translate_status(str(exc))
            return
        try:
            outcome = (self.on_replace_selection(translated, target)
                       if callable(self.on_replace_selection) else "unverified")
        except Exception:
            logging.exception("translation selection could not be replaced")
            outcome = "failed"
        good, message = AI_REPLACE_OUTCOMES.get(
            outcome, (False, "Unexpected replacement response"))
        self.notice = "Selection translated" if outcome == "sent" else message
        if good and self._live_enabled():
            self._translate_busy = False
            language = "German" if target_language == "de" else "English"
            self.live.ai_end("Already " + language if outcome == "unchanged" else "Translated",
                              "" if outcome == "unchanged" else "to " + language)
        elif good:
            self._show_translate_success(unchanged=outcome == "unchanged")
        elif self._error_in_notch(message):
            self._translate_busy = False
        else:
            self.live.ai_cancel()
            self._show_translate_status(message + " · Nothing was changed.")

    def _show_translate_success(self, unchanged=False):
        self._translate_busy = False
        if getattr(self, "mode", "translate") != "translate" or getattr(self, "stage", "panel") != "panel":
            return
        try:
            if self._translate_icon is not None and self._translate_icon.winfo_exists():
                self._translate_icon.configure(
                    image=self._pad_icon("check", self.colors.ACCENT, self.colors.SELECTED))
            if self._translate_title is not None and self._translate_title.winfo_exists():
                self._translate_title.configure(
                    text="Already in the target language" if unchanged else "Translation applied",
                    fg=self.colors.ACCENT)
            self._finish_activity()
            self._ai_anim_job = self.root.after(1100, self._collapse)
        except Exception:
            self._collapse()

    def _collapse(self):
        if self.preview:
            self.root.destroy()
            return
        self._live_stop()
        self._live_image = None
        self._live_metrics = None
        self.stage = "dot"
        self._notch_rearm = True
        self._notch_entered = self._notch_left = None
        self.query = ""
        self.editing = None
        self.notice = ""
        self._clear_feedback()
        self._cancel_hover_motion()
        self._handle_hover = False
        self._handle_hover_progress = 0.0
        # An aborted fade must not leave a half-transparent dot behind.
        try:
            self.root.attributes("-alpha", 1.0)
        except Exception:
            pass
        self._render()
        if self.ui.get("access_mode") == "notch":
            self._follow_notch()
        elif callable(self.get_field):
            self._follow_field()

    def _dismiss(self):
        """Escape returns to the field; clicking another app never restores it."""
        field = self._field
        self._collapse()
        if field is not None:
            import ctypes
            ctypes.windll.user32.SetForegroundWindow(ctypes.c_void_p(field.hwnd))

    def _cancel_focus_check(self):
        pending = getattr(self, "_focus_check_job", None)
        if pending is not None:
            self.root.after_cancel(pending)
            self._focus_check_job = None

    def _maybe_collapse(self, _event=None):
        """A click outside collapses - but first check who has the focus."""
        self._cancel_focus_check()
        if self.stage in ("dot", "live") or self.preview or (
                self.stage == "bar" and self.ui.get("access_mode") == "notch"):
            return

        observed_stage = self.stage
        def check():
            self._focus_check_job = None
            try:
                if self.stage == observed_stage and not self.root.focus_displayof():
                    self._collapse()
            except Exception:
                pass
        self._focus_check_job = self.root.after(140, check)

    def _raise(self):
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.update_idletasks()
            import ctypes
            user32 = ctypes.windll.user32
            user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            user32.GetParent.argtypes = [ctypes.c_void_p]
            user32.GetParent.restype = ctypes.c_void_p
            hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
            self.root.focus_force()
        except Exception:
            logging.exception("mora field could not be brought to the front")

    def _cycle_mode(self, step):
        index = MODES.index(self.mode) if self.mode in MODES else 0
        self._open_mode(MODES[(index + step) % len(MODES)])
        return True

    # -- dragging and following the caret --------------------------------------

    def _bind_drag(self, widget):
        widget.bind("<Button-1>", self._press, add="+")
        widget.bind("<B1-Motion>", self._move_window, add="+")
        widget.bind("<ButtonRelease-1>", self._release, add="+")
        widget.bind("<Button-3>", self._menu, add="+")
        widget.bind("<Enter>", self._capture, add="+")
        widget.bind("<Enter>", lambda e: self._hover_handle(True), add="+")
        widget.bind("<Leave>", lambda e: self._hover_handle(False), add="+")

    def _hover_handle(self, hover):
        if self.stage != "dot":
            return
        hover = bool(hover)
        if hover == self._handle_hover:
            return
        self._handle_hover = hover
        if self.ui.get("access_mode") != "notch":
            self.card_photo = self._card_photo(*self._size(), hover=hover)
            self.canvas.itemconfigure("karte", image=self.card_photo)
            return
        self._animate_notch_hover(1.0 if hover else 0.0)

    def _cancel_hover_motion(self):
        pending = getattr(self, "_hover_job", None)
        if pending is not None:
            try:
                self.root.after_cancel(pending)
            except Exception:
                pass
        self._hover_job = None

    def _apply_notch_hover_frame(self, progress):
        frames = self._notch_hover_frames()
        index = min(len(frames) - 1, max(0, round(progress * (len(frames) - 1))))
        width, height, photo = frames[index]
        if self._notch_area is not None:
            centre = self._notch_area.left + self._notch_area.width // 2
            y = self._notch_area.top
        elif self._geometry is not None:
            _, _, old_x, y = self._geometry
            centre = old_x + self._geometry[0] // 2
        else:
            centre = self.pos[0]
            y = self.pos[1]
        x = centre - width // 2
        self.card_photo = photo
        self.canvas.configure(width=width, height=height)
        self.canvas.itemconfigure("karte", image=photo)
        self.root.geometry(f"{width}x{height}+{x}+{y}")
        self._geometry = (width, height, x, y)

    def _animate_notch_hover(self, target):
        """100 ms in, 140 ms out; frames are prepared by ``_render``."""
        self._cancel_hover_motion()
        start = self._handle_hover_progress
        if not self.animate:
            self._handle_hover_progress = target
            self._apply_notch_hover_frame(target)
            return
        duration = (.10 if target > start else .14) * abs(target - start)
        if duration <= 0:
            return
        started = time.perf_counter()

        def frame():
            self._hover_job = None
            t = min(1.0, (time.perf_counter() - started) / duration)
            eased = 1 - (1 - t) ** 3
            self._handle_hover_progress = start + (target - start) * eased
            self._apply_notch_hover_frame(self._handle_hover_progress)
            if t < 1 and self.stage == "dot":
                self._hover_job = self.root.after(16, frame)
            else:
                self._handle_hover_progress = target
                if self.stage == "dot":
                    self._apply_notch_hover_frame(target)

        self._hover_job = self.root.after_idle(frame)

    def _press(self, event):
        if self.stage == "live":
            self._drag = None
            self._live_press = (event.x, event.y)
            return
        if self.stage == "dot":
            self._capture()
        self.root.update_idletasks()
        self._drag = (event.x_root, event.y_root, self.root.winfo_x(), self.root.winfo_y(), 0)

    def _move_window(self, event):
        if not self._drag:
            return
        if self.ui.get("access_mode") == "notch":
            return
        if callable(self.get_field) and self.stage == "dot":
            return  # Field attachment is stable; resting grips are not floating logos.
        sx, sy, wx, wy, moved = self._drag
        dx, dy = event.x_root - sx, event.y_root - sy
        w, h = self._size()
        area = screens.work_area(wx + dx + w // 2, wy + dy + h // 2)
        x, y = screens.clamp(wx + dx, wy + dy, w, h, area, margin=self.p(4))
        self.root.geometry(f"+{x}+{y}")
        self.pos = (x, y)
        if self.ui.get("access_mode") == "keyboard" and self.stage in ("panel", "editor"):
            self._keyboard_area = area
            self._keyboard_anchor = (x + w // 2, y)
            self._geometry = (w, h, x, y)
        self._drag = (sx, sy, wx, wy, max(moved, abs(dx) + abs(dy)))

    def _release(self, event):
        if self.stage == "live":
            press = getattr(self, "_live_press", None)
            self._live_press = None
            if press is not None and abs(press[0] - event.x) + abs(press[1] - event.y) <= 6:
                self._live_click(event.x, event.y)
            return
        if not self._drag:
            return
        moved = self._drag[4]
        self._drag = None
        if moved <= 4:
            if self.stage == "dot":
                if self.ui.get("access_mode") == "notch":
                    self._expand()
                elif callable(self.get_field):
                    self._open_mode("snippets")
                else:
                    self._expand()
            elif self.stage in ("bar", "panel", "editor"):
                self._collapse()
            return
        if self.ui.get("access_mode") == "keyboard":
            return  # Dragging adjusts this invocation, not the next shortcut.
        # Placed by hand: stay there instead of following the input.
        self.ui.set("bubble_x", self.pos[0])
        self.ui.set("bubble_y", self.pos[1])
        self.ui.set("bubble_follow", False)
        self._set_notice("Pinned · No longer follows the cursor")

    def _menu(self, event):
        menu = self.tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Tools", command=lambda: self._open_mode("search"))
        for label, mode in CYCLES["access_mode"]:
            menu.add_command(label=("✓ " if self.ui.get("access_mode") == mode else "     ") + label,
                             command=lambda m=mode: self._change("access_mode", m))
        menu.add_separator()
        menu.add_command(label="Settings", command=lambda: self._open_mode("settings"))
        if self.on_quit or self.preview:
            menu.add_command(label="Quit mora", command=self.on_quit or self.root.destroy)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _caret(self):
        """Caret rectangle of the target application as (x, y, height), or None."""
        try:
            if callable(self.get_caret):
                rect = self.get_caret()
            else:
                from mora.win.caret_win import caret_via_win32
                rect = caret_via_win32()
        except Exception:
            return None
        if rect is None:
            return None
        # caret_win.CaretTracker.latest() returns a state with .rect inside.
        rect = getattr(rect, "rect", rect)
        if rect is None:
            return None
        try:
            if isinstance(rect, (tuple, list)):
                x, y, height = rect[0], rect[1], rect[2]
            else:
                x, y, height = rect.x, rect.y, rect.height
            return int(x), int(y), int(height)
        except (AttributeError, IndexError, TypeError, ValueError):
            return None

    def _caret_spot(self, rect):
        """To the right of the caret on the line - the suggestion card sits above it."""
        x, y, height = rect
        size = self.p(DOT)
        area = screens.work_area(x, y)
        return screens.clamp(x + self.p(CARET_GAP), y + height // 2 - size // 2,
                             size, size, area, margin=self.p(4))

    def _follow_caret(self):
        """Follow the caret once it rests briefly - otherwise the dot dances."""
        if self.stage != "dot" or self._drag or not self.ui.get("bubble_follow"):
            return
        rect = self._caret()
        if rect is None:
            self._caret_still = 0
            return
        if rect != self._last_caret:
            self._last_caret = rect
            self._caret_still = 0
            return
        self._caret_still += 1
        if self._caret_still != 2:                  # about half a second at rest
            return
        spot = self._caret_spot(rect)
        if abs(spot[0] - self.pos[0]) + abs(spot[1] - self.pos[1]) < self.p(6):
            return
        self.pos = spot
        self._apply_scale()
        size = self.p(DOT)
        self.root.geometry(f"{size}x{size}+{spot[0]}+{spot[1]}")

    # -- Loop --------------------------------------------------------------

    def _follow_notch(self, force=False):
        """A short top-centre dwell opens a non-activating toolbar."""
        if not force and not self.ui.get("bubble_visible"):
            if self.stage in ("dot", "bar"):
                self.root.withdraw()
            return
        now = time.monotonic()
        px, py = self.root.winfo_pointerxy()
        if self.stage == "dot" or self._notch_area is None:
            area = screens.work_area(px, py)
            old = (self.pos, self.scale)
            self.pos = (area.left + area.width // 2, area.top)
            self._notch_area = area
            self._apply_scale()
            if self.stage == "dot" and old != (self.pos, self.scale):
                self._geometry = None
                self._render()
        area = self._notch_area
        centre = area.left + area.width // 2
        hot = abs(px - centre) <= self.p(64) and area.top <= py <= area.top + self.p(12)
        if self.stage == "live":
            # The display belongs to what happened; the bar only opens again from the
            # resting tab.
            return
        if self.stage == "dot":
            self.root.deiconify()
            if not hot:
                self._notch_entered = None
                self._notch_rearm = False
            elif not self._notch_rearm:
                if self._notch_entered is None:
                    self._notch_entered = now
                elif now - self._notch_entered >= .25:
                    self._capture()
                    if callable(self.get_field):
                        self._field = self.get_field()
                    self._expand()
        elif self.stage == "bar":
            w, h = self._size()
            # Include the bridge from the screen edge into the dropped pill.
            inside = (abs(px - centre) <= w // 2 + self.p(12)
                      and area.top <= py <= area.top + h + self.p(20))
            if inside:
                self._notch_left = None
            elif self._notch_left is None:
                self._notch_left = now
            elif now - self._notch_left >= .5:
                self._collapse()

    # -- the live island (notch_live.py, notch_render.py) --------------
    #
    # Three transitions, all with prepared frames and a single timer (`_live_job`):
    #
    #   tab -> display      the shape springs open (16 frames, ~260 ms), the colour
    #                       blends into the island, the content fades in while it
    #                       settles
    #   display -> display  content out, shape springs to the new width, content in
    #   display -> tab      content out, shape slides back into the tab
    #
    # Nothing is decided anew during a motion: `_live_tick` waits until it is over.
    # So there are never two motions on top of each other.

    LIVE_SHAPE_FRAMES = 16       # 16 x 16 ms: a good quarter of a second
    LIVE_TICK_MS = 16
    # Instances built without `__init__` (some tests) have no island; their
    # messages go nowhere instead of raising AttributeError.
    live = _QuietNotch()

    def _live_enabled(self):
        ui = getattr(self, "ui", None)
        if ui is None or getattr(self, "preview", False) or not ui.get("notch_activity"):
            return False
        if ui.get("access_mode") == "notch":
            return bool(ui.get("bubble_visible"))
        # Access "Off": no resting tab, but AI, translation, calculation and pause
        # still report - the island slides out of the top edge for that and fully
        # back in afterwards.
        return True

    def _live_without_tab(self):
        """Access "Off": the island comes out of nothing and goes back into nothing."""
        ui = getattr(self, "ui", None)
        return ui is not None and ui.get("access_mode") != "notch"

    def _live_area(self):
        if self._live_without_tab() and getattr(self, "_live_region", None) is not None:
            return self._live_region
        return self._notch_area or screens.work_area(*self.pos)

    def _live_choose_region(self):
        """Without a tab: the screen on which the user is currently writing."""
        x = y = None
        try:
            import ctypes
            import ctypes.wintypes
            user = ctypes.windll.user32
            user.GetForegroundWindow.restype = ctypes.c_void_p
            rect = ctypes.wintypes.RECT()
            hwnd = user.GetForegroundWindow()
            if hwnd and user.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
                x, y = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
        except Exception:
            pass
        if x is None:
            try:
                x, y = self.root.winfo_pointerxy()
            except Exception:
                x, y = self.pos
        area = screens.work_area(x, y)
        self.pos = (area.left + area.width // 2, area.top)
        self._apply_scale()
        self._live_region = area

    def _live_stop(self):
        if self._live_job is not None:
            try:
                self.root.after_cancel(self._live_job)
            except Exception:
                pass
        self._live_job = None

    def _live_tick(self):
        """From `_poll`: check whether the island should show something else."""
        if not self._live_enabled():
            if self.stage == "live":
                self._collapse()
            return
        if self.stage not in ("dot", "live") or self._live_job is not None and not self._live_idle:
            return
        if self.stage == "dot" and (self._handle_hover or self._notch_entered is not None):
            return          # the pointer is on its way to the bar
        picture = self.live.display()
        if picture == self._live_image:
            return
        if picture is None:
            self._live_close()
        else:
            self._live_open(picture)

    _live_idle = True
    _live_region = None

    def _live_p(self):
        return self.p

    def _live_photo(self, image):
        from PIL import ImageTk
        return ImageTk.PhotoImage(image, master=self.root)

    def _live_set(self, w, h, photo):
        area = self._live_area()
        x = area.left + (area.width - w) // 2
        self.card_photo = photo
        self.canvas.delete("all")
        self.canvas.configure(width=w, height=h)
        self.canvas.create_image(0, 0, image=photo, anchor="nw", tags="karte")
        self.root.geometry(f"{w}x{h}+{x}+{area.top}")
        self._geometry = (w, h, x, area.top)
        if self.stage == "live" and self._live_without_tab():
            try:
                if self.root.state() == "withdrawn":
                    # Show only now: size and position are set, no flash of the old grip at its
                    # old place.
                    self.root.attributes("-alpha", 1.0)
                    self._show_without_focus()
            except Exception:
                pass

    def _show_without_focus(self):
        """Show the island without taking the keyboard from the writing window.

        With access "Off" the island slides in mid-typing ("German detected"). If it
        became active, the following keys - including the release of AltGr/Ctrl -
        would go to mora instead of the application, and Chrome would then consider
        Ctrl pressed ("e" becomes Ctrl+E, a web search). The window is
        WS_EX_NOACTIVATE; if Windows brings it forward anyway, the focus goes back
        immediately.
        """
        import ctypes
        user = ctypes.windll.user32
        user.GetForegroundWindow.restype = ctypes.c_void_p
        user.GetParent.argtypes = [ctypes.c_void_p]
        user.GetParent.restype = ctypes.c_void_p
        user.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        before = user.GetForegroundWindow()
        self.root.deiconify()
        own = {self.root.winfo_id(), user.GetParent(self.root.winfo_id())}
        now = user.GetForegroundWindow()
        if before and before not in own and now in own:
            user.SetForegroundWindow(ctypes.c_void_p(before))
            logging.getLogger(__name__).warning(
                "island had the focus while sliding in - returned it to the writing window")

    def _live_frames_from_edge(self, picture, from_value=None):
        """Access "Off": the island slides out of (or into) the top edge.

        There is no tab it could grow out of. Instead the island is finished from
        the start and pushes into view from above - as if it came out from behind
        the screen edge: the window shows only the lower part of the image, and the
        visible part grows. The width springs open slightly as well. Sliding back in
        is the same backwards, without the spring.
        """
        from mora.ui import notch_render
        frames = []
        n = self.LIVE_SHAPE_FRAMES if self.animate else 1
        if picture is not None:
            metrics = notch_render.measure_display(picture, self.p)
            target_w, target_h = metrics.width, metrics.height
            start_w = round(target_w * 0.72)
            fade_in = 7
            for i in range(1, n + 1):
                t = i / n
                w = max(2, round(start_w + (target_w - start_w) * notch_render.spring(t)))
                view = max(1, round(target_h * notch_render.smooth(min(1.0, t * 1.7))))
                coverage = max(0.0, (i - (n - fade_in)) / fade_in)
                if i == n:
                    image = notch_render.draw(picture, self.colors, KEY_COLOR, self.p,
                                                 pulse=self._live_pulse,
                                                 cap_hover=self._live_cap_hover)
                elif coverage > 0:
                    image = notch_render.draw(picture, self.colors, KEY_COLOR, self.p,
                                                 coverage=coverage, pulse=self._live_pulse,
                                                 size=(w, target_h))
                else:
                    image = notch_render.form(w, target_h, self.colors, KEY_COLOR, self.p)
                if view < image.height:
                    image = image.crop((0, image.height - view, image.width, image.height))
                frames.append((image.width, image.height, self._live_photo(image.convert("RGB"))))
            return frames
        from_width, from_height = from_value
        for i in range(1, n):
            t = i / n
            eased = notch_render.smooth(t)
            w = max(2, round(from_width - from_width * 0.28 * eased))
            view = max(1, round(from_height * (1 - eased)))
            image = notch_render.form(w, from_height, self.colors, KEY_COLOR, self.p)
            image = image.crop((0, image.height - view, image.width, image.height))
            frames.append((image.width, image.height, self._live_photo(image.convert("RGB"))))
        return frames

    def _live_frames(self, from_value, picture, without_content_of=None):
        """All frames of a motion in advance - afterwards they are only swapped.

        Open: the shape springs to the new width (overshoots slightly once), the
        colour blends from the tab into the island, and the content fades in
        during the second half of the spring - the glyph pops in with it.
        Switch: the old content fades out while the shape starts to move and the
        new one fades in while it settles; the island is never empty in between
        (it used to be for about 200 ms). Close: the content fades while the shape
        slides back into the tab, without overshoot.
        """
        from PIL import Image
        from mora.ui import notch_render
        frames = []
        alt = without_content_of
        if self._live_without_tab():
            if alt is not None:
                for coverage in ((0.45, 0.0) if self.animate else (0.0,)):
                    image = notch_render.draw(alt, self.colors, KEY_COLOR, self.p, coverage=coverage)
                    frames.append((image.width, image.height, self._live_photo(image)))
            if picture is None:
                return frames + self._live_frames_from_edge(None, from_value)
            if alt is None:
                return frames + self._live_frames_from_edge(picture)
        if picture is None:
            target_w, target_h = self.p(NOTCH_W), self.p(NOTCH_H)
        else:
            metrics = notch_render.measure_display(picture, self.p)
            target_w, target_h = metrics.width, metrics.height
        from_width, from_height = from_value
        from_tab = alt is None and picture is not None
        shoulder = self.p(notch_render.SHOULDER)
        n = self.LIVE_SHAPE_FRAMES if self.animate else 1
        # Share of the motion after which the new content starts, and before which
        # the old one is gone.
        new_from = 0.4 if alt is not None else 0.5
        old_until = 0.42 if picture is not None else 0.3
        for i in range(1, n + 1):
            t = i / n
            if picture is None:
                eased = notch_render.smooth(t)
                color = notch_render.mix(notch_render.ISLAND, self.colors.CARD,
                                            max(0.0, (t - 0.55) / 0.45))
                s = round(shoulder * (1 - eased))
            else:
                eased = notch_render.spring(t)
                color = (notch_render.mix(self.colors.CARD, notch_render.ISLAND,
                                             min(1.0, t / 0.35)) if from_tab
                         else notch_render.ISLAND)
                s = round(shoulder * min(1.0, t / 0.4)) if from_tab else shoulder
            w = max(2, round(from_width + (target_w - from_width) * eased))
            # The height does not spring: it only slides (spring in the width only).
            h = max(2, round(from_height + (target_h - from_height) * notch_render.smooth(min(1.0, t * 1.4))))
            if picture is None and i == n:
                break           # `_render` draws the last frame as the tab
            image = None
            if picture is not None and alt is not None and self.animate:
                # A real crossfade: both messages drawn into the same moving shape and
                # mixed, the old one full until 25 %, the new one full from 60 %.
                k = notch_render.smooth((t - 0.25) / 0.35)
                old = notch_render.draw(alt, self.colors, KEY_COLOR, self.p, size=(w, h))
                if k <= 0:
                    image = old
                else:
                    fresh = notch_render.draw(picture, self.colors, KEY_COLOR, self.p,
                                              pulse=self._live_pulse, size=(w, h))
                    image = fresh if k >= 1 else Image.blend(old.convert("RGB"), fresh.convert("RGB"), k)
            elif picture is not None and color == notch_render.ISLAND and t > new_from:
                image = notch_render.draw(picture, self.colors, KEY_COLOR, self.p,
                                             coverage=min(1.0, (t - new_from) / (1 - new_from)),
                                             pulse=self._live_pulse, size=(w, h))
            elif alt is not None and t < old_until:
                image = notch_render.draw(alt, self.colors, KEY_COLOR, self.p,
                                             coverage=1.0 - t / old_until, size=(w, h))
            if image is None:
                image = notch_render.form(w, h, self.colors, KEY_COLOR, self.p,
                                          fill=color, shoulder=s)
            frames.append((image.width, image.height, self._live_photo(image.convert("RGB"))))
        if picture is not None:
            image = notch_render.draw(picture, self.colors, KEY_COLOR, self.p,
                                         pulse=self._live_pulse,
                                         cap_hover=self._live_cap_hover)
            frames.append((image.width, image.height, self._live_photo(image)))
        return frames

    def _live_play(self, frames, done):
        """Play the frames by the clock, not by count.

        Tk's `after` drifts when the machine is busy; counting frames then made a
        quarter-second motion last half a second and feel sticky. Each step now
        shows the frame that is due at this moment (skipping late ones, never the
        last) and waits exactly until the next one is due.
        """
        self._live_stop()
        if not self.animate:
            # Without motion (reduced motion, tests): straight to the target.
            if frames:
                self._live_set(*frames[-1])
            self._live_idle = True
            done()
            return
        self._live_idle = False
        started = time.perf_counter()
        tick = self.LIVE_TICK_MS / 1000.0
        last = len(frames) - 1

        def step(shown=-1):
            self._live_job = None
            if shown >= last:
                self._live_idle = True
                done()
                return
            due = int((time.perf_counter() - started) / tick)
            index = min(last, max(shown + 1, due))
            self._live_set(*frames[index])
            wait = started + (index + 1) * tick - time.perf_counter()
            self._live_job = self.root.after(max(1, round(wait * 1000)), lambda: step(index))

        step()

    def _live_open(self, picture):
        from mora.ui import notch_render
        self._cancel_hover_motion()
        alt = self._live_image if self.stage == "live" else None
        if self.stage == "dot":
            from_value = (self._geometry[0], self._geometry[1]) if self._geometry else (
                self.p(NOTCH_W), self.p(NOTCH_H))
            if self._live_without_tab():
                # No grip to grow out of: `_live_set` shows the window with the first frame of
                # the slide-in.
                self._live_choose_region()
                self._cancel_motion()
                self.root.withdraw()
                self.stage = "live"
                self._handle_hover = False
                self._passive(True)
            else:
                self.stage = "live"
                self._handle_hover = False
                self._passive(True)
                self.root.deiconify()
        else:
            from_value = (self._live_metrics.width, self._live_metrics.height) if self._live_metrics else (
                self.p(NOTCH_W), self.p(NOTCH_H))
        self._live_image = picture
        self._live_metrics = notch_render.measure_display(picture, self.p)
        self._live_cap_hover = False
        self._live_pulse = 0
        frames = self._live_frames(from_value, picture, without_content_of=alt)
        self._live_play(frames, lambda: self._live_rest(picture))

    def _live_rest(self, picture):
        self._report_notch_area()
        if picture.running:
            self._live_pulse_tick(picture)

    def _live_pulse_tick(self, picture):
        """The glow while the AI works - 30 frames per second (frames are cached per message)."""
        from mora.ui import notch_render
        if self.stage != "live" or self._live_image is not picture:
            return
        self._live_pulse = (self._live_pulse + 1) % notch_render.PULSE_FRAMES
        cache = self.card_photos.setdefault(("live-puls", picture.number, self.colors.CARD,
                                             self.scale), {})
        photo = cache.get(self._live_pulse)
        if photo is None:
            photo = self._live_photo(notch_render.draw(
                picture, self.colors, KEY_COLOR, self.p, pulse=self._live_pulse))
            cache[self._live_pulse] = photo
        self.card_photo = photo
        self.canvas.itemconfigure("karte", image=photo)
        self._live_job = self.root.after(33, lambda: self._live_pulse_tick(picture))

    def _live_state(self, picture):
        'Redraw the same live display without movement, for hover or theme changes.'
        from mora.ui import notch_render
        if picture is None or self.stage != "live":
            return
        self._live_metrics = notch_render.measure_display(picture, self.p)
        image = notch_render.draw(picture, self.colors, KEY_COLOR, self.p,
                                     pulse=self._live_pulse, cap_hover=self._live_cap_hover)
        self._live_set(image.width, image.height, self._live_photo(image))
        self._report_notch_area()

    def _live_close(self):
        if self.stage != "live":
            self._live_image = None
            return
        alt = self._live_image
        from_value = (self._live_metrics.width, self._live_metrics.height) if self._live_metrics else (
            self.p(NOTCH_W), self.p(NOTCH_H))
        self.live.hold(False)
        frames = self._live_frames(from_value, None, without_content_of=alt)

        def to_tab():
            self._live_image = None
            self._live_metrics = None
            self.stage = "dot"
            self._handle_hover = False
            self._handle_hover_progress = 0.0
            self._notch_rearm = True
            if self._live_without_tab():
                # Access "Off": gone entirely; the next `_poll` decides the rest (grip at the
                # field or nothing) as before.
                self.root.withdraw()
                self._geometry = None
                self._live_region = None
                self._report_notch_area()
                return
            self._render()

        self._live_play(frames, to_tab)

    def _live_over(self, over):
        if self.stage == "live":
            self.live.hold(over)
            if not over and self._live_cap_hover:
                self._live_cap_hover = False
                if self._live_idle and not (self._live_image and self._live_image.running):
                    self._live_state(self._live_image)

    def _live_pointer(self, event):
        if self.stage != "live" or not self._live_idle or self._live_metrics is None:
            return
        cap = self._live_metrics.cap
        inside = bool(cap) and cap[0] <= event.x <= cap[2] and cap[1] <= event.y <= cap[3]
        if inside != self._live_cap_hover:
            self._live_cap_hover = inside
            self.canvas.configure(cursor="hand2" if inside else "")
            if not (self._live_image and self._live_image.running):
                self._live_state(self._live_image)

    def _live_click(self, x, y):
        picture = self._live_image
        if picture is None:
            return
        cap = self._live_metrics.cap if self._live_metrics else None
        to_cap = bool(cap) and cap[0] - 4 <= x <= cap[2] + 4
        if picture.kind == "correction" and to_cap and callable(self.on_undo):
            try:
                self.on_undo(picture.epoch)
            except Exception:
                logging.exception("undo from the island failed")
        elif picture.kind == "ai" and not picture.ok:
            self.live.consumed()
            self._live_tick()
            self._show_ai_status(self._ai_message or picture.text)
            return
        self.live.consumed()
        self._live_tick()

    def _follow_field(self, force=False):
        if self.ui.get("access_mode") == "keyboard":
            if force:
                self._prepare_keyboard_panel(force=True)
            elif self.stage == "dot":
                self.root.withdraw()
            return
        if self.ui.get("access_mode") == "notch":
            self._follow_notch(force)
            return
        if not callable(self.get_field) or (self.stage != "dot" and not force) or self._drag:
            return
        from mora.win.field_context import FieldContext, anchor, foreground, monitor_point
        try:
            context = self.get_field()
        except Exception:
            context = None
        mode = self.ui.get("access_mode")
        if not force and (not self.ui.get("bubble_visible") or mode == "keyboard"
                          or context is None or not context.editable):
            self.root.withdraw()
            return
        if force and (context is None or not context.editable):
            context = FieldContext(foreground(), 0, editable=True)
        area = screens.work_area(*monitor_point(context))
        old = (self.pos, self._handle_kind, self.scale)
        # Determine the scale from the target's monitor, before calculating pixels.
        self.pos = (area.right - self.p(32), area.top + area.height // 2)
        self._apply_scale()
        spot = anchor(context, area, self.scale, "context" if force and mode == "keyboard" else mode)
        if spot is None:
            self.root.withdraw()
            return
        x, y, _, _, kind = spot
        self._field = context
        self.pos = (x, y)
        self._handle_kind = kind
        self._handle_dimensions = (16, 42) if kind == "edge" else (32, 18)
        if self.stage == "dot" and old != (self.pos, kind, self.scale):
            self._geometry = None  # Reattachment is immediate, never a flying bubble.
            self._render()
        if not force:
            self.root.deiconify()

    def _poll(self):
        try:
            while True:
                cmd = self.commands.get_nowait()
                if cmd == "welcome":
                    self._show_welcome()
                    continue
                if cmd == "quit":
                    self.root.destroy()
                    return
                if isinstance(cmd, tuple) and cmd[0] == "call":
                    # Work of the tray flyout and the app window (shell.py) that must
                    # run on this thread.
                    try:
                        cmd[1]()
                    except Exception:
                        logging.exception("mora UI call failed")
                    continue
                if (isinstance(cmd, tuple) and cmd[0] == "toggle"
                        and self.stage in ("panel", "editor") and self.root.focus_displayof()):
                    self._dismiss()
                    continue
                if isinstance(cmd, tuple) and cmd[0] == "ai":
                    self._start_ai()
                    logging.info("AI revision started through %s",
                                 self._hotkey_label("ai_hotkey"))
                    continue
                if isinstance(cmd, tuple) and cmd[0] == "translate":
                    self._start_translation()
                    logging.info("selection translation started via %s",
                                 self._hotkey_label("translation_hotkey"))
                    continue
                if isinstance(cmd, tuple) and cmd[0] == "calc_selection":
                    self._start_calc_selection()
                    continue
                if isinstance(cmd, tuple) and cmd[0] == "snippet_hotkey":
                    self._type_snippet(*cmd[1])
                    continue
                prefix = cmd[1] if isinstance(cmd, tuple) else ""
                if self.ui.get("access_mode") == "keyboard":
                    self._prepare_keyboard_panel(force=True)
                elif callable(self.get_field):
                    self._follow_field(force=True)
                else:
                    rect = self._caret()
                    if rect is not None and self.ui.get("bubble_follow"):
                        self.pos = self._caret_spot(rect)
                self._apply_scale()
                self._open_mode("search", prefix)
                logging.info("mora field opened")
        except queue.Empty:
            pass
        except Exception:
            logging.exception("mora field could not be opened")
        try:
            self._update_workspace_status()
            if bool(self.get("enabled")) != self._enabled_shown and self.stage == "dot":
                self._render()
            if self.quiet_mode and self.stage in ("dot", "bar"):
                # Quiet mode (quiet_mode.py): no island, no grip. A running message ("Writing
                # help paused") may still finish.
                if self.stage == "bar":
                    self._collapse()
                self.root.withdraw()
            elif self.quiet_mode and self.stage == "live":
                self._live_tick()
            elif self.ui.get("access_mode") == "notch":
                self._follow_notch()
                self._live_tick()
            else:
                if self.stage in ("dot", "live"):
                    self._live_tick()
                if self.stage == "live":
                    pass        # the island without a tab (access "Off") is running
                elif callable(self.get_field):
                    self._follow_field()
                else:
                    self._follow_caret()
        except Exception:
            logging.exception("mora-Punkt")
        fast_mode = self.ui.get("access_mode") == "notch" or self._live_enabled()
        self.root.after(100 if fast_mode else 250, self._poll)

    # -- Settings -----------------------------------------------------

    def _value(self, key):
        if key in TOOL_SETTINGS.values() or key in ("bubble_visible", "bubble_follow", "access_mode",
                                                   "uncertain_underline", "notch_activity"):
            return self.ui.get(key)
        if key == "start_with_windows" and not self.preview:
            from mora.win.app_lifecycle import starts_with_windows
            return starts_with_windows()
        return self.get(key)

    def _tool_enabled(self, mode):
        return bool(self.ui.get(TOOL_SETTINGS[mode]))

    def _hotkey_label(self, key):
        return shortcuts.label(key, self.get(key))

    def _value_text(self, key, kind):
        value = self._value(key)
        if kind == "toggle":
            return "On" if value else "Off"
        if kind == "hotkey":
            return shortcuts.label(key, value)
        if kind == "text":
            # Empty means "not set" and falls through to the default
            # (ai_improver._source) - the row must say so, otherwise an empty field looks
            # like a disabled one.
            text = " ".join(str(value or "").split())
            if not text:
                return "Default"
            return text if len(text) <= 28 else text[:27] + "…"
        return next((label for label, candidate in CYCLES[key] if candidate == value), str(value))

    def _edit_text_setting(self, key):
        """A free-text field in a small window of its own.

        Multi-line for the AI prompt, single-line for endpoint and model. Cancel
        leaves the stored value untouched; an empty field is a valid value and means
        "use the default".
        """
        import tkinter as tk
        hint, multiline = TEXT_SETTINGS[key]
        title = next((t for k, t, _ in SETTINGS if k == key), key)
        window = tk.Toplevel(self.root)
        window.title(title)
        window.transient(self.root)
        window.configure(bg=self.colors.CARD)
        frame = tk.Frame(window, bg=self.colors.CARD)
        frame.pack(fill="both", expand=True, padx=self.p(24), pady=self.p(22))
        self.label(frame, title, 20, bold=True).pack(anchor="w", pady=(0, self.p(8)))
        self.label(frame, hint, 10, color=self.colors.MUTED).pack(
            anchor="w", pady=(0, self.p(18)))
        current = str(self._value(key) or "")
        if not current and key in PROMPT_MODE_KEYS:
            # "Custom" starts from the working default instead of a blank
            # page, so adapting a prompt is quicker than recreating it.
            try:
                if key == "ai_prompt":
                    from mora.ai_improver import MODES
                    current = MODES.get(str(self._value("ai_mode")), "")
                else:
                    from mora.ai_improver import TRANSLATION_PROMPTS
                    current = TRANSLATION_PROMPTS.get(
                        str(self._value("translation_target") or "en"), "")
            except Exception:
                current = ""
        if multiline:
            field = tk.Text(frame, width=64, height=10, wrap="word",
                           font=self.font(10), bg=self.colors.FIELD,
                           fg=self.colors.TEXT, insertbackground=self.colors.TEXT,
                           relief="flat", highlightthickness=1,
                           highlightbackground=self.colors.BORDER,
                           highlightcolor=self.colors.FOCUS, padx=self.p(12), pady=self.p(12))
            field.insert("1.0", current)
        else:
            field = tk.Entry(frame, width=64, font=self.font(10),
                            bg=self.colors.FIELD, fg=self.colors.TEXT,
                            insertbackground=self.colors.TEXT, relief="flat",
                            highlightthickness=1, highlightbackground=self.colors.BORDER,
                            highlightcolor=self.colors.FOCUS)
            field.insert(0, current)
        field.pack(fill="both", expand=True)
        field.focus_set()
        buttons = tk.Frame(frame, bg=self.colors.CARD)
        buttons.pack(fill="x", pady=(self.p(10), 0))

        def save(_event=None):
            new_value = field.get("1.0", "end-1c") if multiline else field.get()
            window.destroy()
            self._change(key, new_value.strip())
            if key in PROMPT_MODE_KEYS:
                self._change(PROMPT_MODE_KEYS[key], "custom")
            self._refresh_items()
            self._draw_items()

        def cancel(_event=None):
            window.destroy()

        def standard():
            window.destroy()
            mode_key = PROMPT_MODE_KEYS.get(key)
            if mode_key:
                self._change(mode_key, "standard")
                self._refresh_items()
                self._draw_items()

        self._soft_button(buttons, "Save", save, width=88, primary=True).pack(side="right")
        self._soft_button(buttons, "Cancel", cancel, width=88).pack(
                      side="right", padx=(0, self.p(8)))
        if key in PROMPT_MODE_KEYS:
            self._soft_button(buttons, "Use standard", standard, width=116).pack(side="left")
        window.bind("<Escape>", cancel)
        if not multiline:
            field.bind("<Return>", save)
        else:
            # Enter writes a line; Ctrl+Enter saves.
            field.bind("<Control-Return>", save)
        from mora.ui.ui_widgets import style_window_chrome
        style_window_chrome(window, self.ui.get("theme") == "dark")
        return window

    def _change(self, key, value):
        if key == "access_mode":
            if value in ("context", "edge", "notch", "keyboard"):
                old_mode = self.ui.get(key)
                old_visible = self.ui.get("bubble_visible")
                saved = self.ui.set(key, value)
                # Choosing a visible entry point must not inherit the old
                # bubble's hidden state. Explicit hiding remains available.
                if value != "keyboard":
                    saved_visible = self.ui.set("bubble_visible", True)
                    saved = saved is not False and saved_visible is not False
                if saved is False:
                    # Keep the current session consistent with what will load
                    # after a restart.  A later click can retry the dirty file.
                    self.ui.set(key, old_mode)
                    self.ui.set("bubble_visible", old_visible)
                    self._set_notice("Could not save changes")
                    return
                self._notch_entered = self._notch_left = None
                self._notch_rearm = False
                self._set_notice(
                    f"Saved · {self._hotkey_label('ai_hotkey')} improves a selection" if FOCUSED else
                    f"Saved · {self._hotkey_label('tools_hotkey')} opens tools")
                self._follow_field()
            return
        if key in TOOL_SETTINGS.values() or key in ("bubble_visible", "bubble_follow", "uncertain_underline",
                                                   "notch_activity"):
            old = self.ui.get(key)
            saved = self.ui.set(key, bool(value))
            if saved is False:
                self.ui.set(key, old)
                self._set_notice("Could not save changes")
                return
            if not value and key in ("ai_enabled", "translation_enabled"):
                prefix = "_ai" if key == "ai_enabled" else "_translate"
                pending = getattr(self, prefix + "_job", None)
                if pending is not None:
                    pending.cancel()
                setattr(self, prefix + "_job", None)
                setattr(self, prefix + "_busy", False)
            if key == "bubble_visible" and not value:
                self._collapse()
                self.root.withdraw()
            elif key in TOOL_SETTINGS.values() and self.ui.get("access_mode") == "notch":
                self._render()
            else:
                self._set_notice("Saved")
            return
        old = self._value(key)
        try:
            if key == "start_with_windows" and not self.preview:
                from mora.win.app_lifecycle import set_start_with_windows
                set_start_with_windows(value)
            else:
                saved = self.set(key, value)
                if saved is False:
                    raise OSError("setting could not be persisted")
            if key == "language" and value != old:
                self.change_language(value)
            self._set_notice("Preview · Not saved" if self.preview else "Saved")
        except Exception:
            logging.exception("Changing mora setting %s", key)
            if key != "start_with_windows":
                try:
                    self.set(key, old)
                except Exception:
                    logging.exception("Restoring mora setting %s", key)
            self._set_notice("Could not save changes")

    @staticmethod
    def _choice_label(key, value):
        for label, candidate in CYCLES.get(key, ()):
            if candidate == value:
                return label
        return str(value or "")

    def _settings_section_summary(self, key, fallback):
        """A calm at-a-glance summary instead of five generic category hints."""
        if key == "writing":
            state = "Active" if self.get("enabled") else "Paused"
            language = self._choice_label("language", self.get("language"))
            detection = " · Auto-detect" if self.get("auto_language") else ""
            return f"{state} · {language}{detection}"
        if key == "tools":
            count = sum(bool(self.ui.get(setting)) for setting in TOOL_SETTINGS.values())
            return f"{count} of {len(TOOL_SETTINGS)} tools enabled"
        if key == "ai" and FOCUSED:
            return self._local_ai_summary()
        if key == "ai":
            mode = self._choice_label("ai_mode", self.get("ai_mode"))
            target = self._choice_label("translation_target", self.get("translation_target"))
            return f"{mode} · Translate to {target}"
        if key == "appearance":
            access = self._choice_label("access_mode", self.ui.get("access_mode"))
            access = {"context": "At the cursor", "edge": "Screen edge"}.get(access, access)
            theme = str(self.ui.get("theme") or "light").capitalize()
            return f"{'Shortcut' if access == 'Off' else access} · {theme}"
        if key == "words":
            try:
                saved = len(self.uncertainty.dictionary_words)
                review = len(self.uncertainty.snapshot()[2])
            except Exception:
                return fallback
            saved_label = "saved word" if saved == 1 else "saved words"
            review_label = "to review" if review else "none to review"
            return f"{saved} {saved_label} · {review_label}"
        return fallback

    def _phrase_memory(self):
        return getattr(getattr(self, "local_ai", None), "phrases", None)

    def _phrases_summary(self):
        if not self.get("learn_phrases"):
            return "Off · Learn the phrases you write often"
        memory = self._phrase_memory()
        count = len(memory.phrases()) if memory is not None else 0
        return f"On · {count} {'phrase' if count == 1 else 'phrases'} · Encrypted on this PC"

    def _local_ai_summary(self):
        """State of the local model in a few words: where it runs and whether it is ready."""
        local = getattr(self, "local_ai", None)
        if self.get("local_ai") is False:
            return "On this PC · Off while typing"
        if local is None:
            return "On this PC · Model not installed"
        if not local.ready:
            return "On this PC · Starting"
        try:
            snap = local.snapshot()
        except Exception:
            return "On this PC · Ready"
        if snap.get("corrections"):
            return f"On this PC · Ready · {snap['ms_correct_avg']:.0f} ms per word"
        return "On this PC · Ready"

    def _settings_items(self, query):
        needle = query.strip().casefold()
        if self._word_page:
            items = [palette.Item("action", "Back to words & dictionary",
                                  action="settings_page:words")]
            if self._word_page == "phrases":
                items.append(palette.Item("setting", "Learn my phrases", self._value_text("learn_phrases", "toggle"),
                                          action="toggle:learn_phrases"))
                memory = self._phrase_memory()
                rows = memory.phrases() if memory is not None else []
                items += [palette.Item("action", phrase, f"Used {n} times · Enter removes it",
                                       action="phrase_forget:" + phrase)
                          for phrase, n in rows if needle in phrase.casefold()]
                if rows:
                    items.append(palette.Item("action", "Delete all phrases",
                                              "Also forgets everything seen only once", action="phrases_clear"))
                else:
                    items.append(palette.Item("info", "No phrases yet",
                                              "A phrase appears here once you have written it twice"
                                              if self.get("learn_phrases") else
                                              "Off: mora keeps no word sequences"))
                return items
            if self._word_page == "dictionary":
                items += [palette.Item("action", word, "Remove from your dictionary",
                                       action="word_remove:" + word)
                          for word in self.uncertainty.dictionary_words if needle in word.casefold()]
            else:
                for word in self.uncertainty.snapshot()[2]:
                    if needle in word.text.casefold():
                        items.extend([
                            palette.Item("action", word.text, word.reason + " · Add to dictionary",
                                         action="word_add:" + word.text),
                            palette.Item("action", word.text, "Ignore for this session",
                                         action="word_ignore:" + word.text)])
            if len(items) == 1:
                items.append(palette.Item("info", "No words yet",
                    "Writing engine is not connected" if not callable(self.uncertainty.action) else ""))
            return items
        if needle:
            items = []
            for key, label, kind in SETTINGS:
                choices = " ".join(option for option, _ in CYCLES.get(key, ()))
                if needle in f"{label} {key} {choices}".casefold():
                    items.append(palette.Item("setting", label, self._value_text(key, kind),
                                              action=f"{kind}:{key}"))
            for key, title, subtitle in SETTINGS_SECTIONS:
                if needle in f"{title} {subtitle}".casefold():
                    items.append(palette.Item("action", title,
                                              self._settings_section_summary(key, subtitle),
                                              action=f"settings_page:{key}"))
        elif self._settings_page == "home":
            items = [palette.Item("action", title,
                                  self._settings_section_summary(key, subtitle),
                                  action=f"settings_page:{key}")
                     for key, title, subtitle in SETTINGS_SECTIONS]
        else:
            items = []
            if self._settings_page == "words":
                items.extend([
                    palette.Item("action", "Words to review", "Check uncertain words",
                                 action="words:uncertain"),
                    palette.Item("action", "Personal dictionary", "View and remove saved words",
                                 action="words:dictionary"),
                    palette.Item("action", "My phrases", self._phrases_summary(), action="words:phrases"),
                ])
            else:
                visible_settings = SETTINGS_BY_PAGE.get(self._settings_page, ())
                if self._settings_page == "ai":
                    hidden = set()
                    if self._value("ai_prompt_mode") != "custom":
                        hidden.add("ai_prompt")
                    else:
                        # A fully custom task replaces the Correct/Refine/
                        # Rewrite preset, so showing both would be misleading.
                        hidden.add("ai_mode")
                    if self._value("translation_prompt_mode") != "custom":
                        hidden.add("translation_prompt")
                    visible_settings = tuple(
                        setting for setting in visible_settings if setting[0] not in hidden)
                items.extend(
                    palette.Item("setting", label, self._value_text(key, kind),
                                 action=f"{kind}:{key}")
                    for key, label, kind in visible_settings
                )
        if needle and needle in "quit exit mora":
            items.append(palette.Item("action", "Quit mora", "", action="quit"))
        if FOCUSED and self._settings_page == "ai" and not needle:
            items.insert(0, palette.Item("info", "Local model", self._local_ai_summary()))

        if self.ai is not None and self._settings_page == "ai" and not needle and not FOCUSED:
            status = "Connected" if self.ai.configured() else "Not connected"
            items.append(palette.Item("action", "Connection", status,
                                      action="settings_page:connection"))
        if self.ai is not None and not FOCUSED and ((self._settings_page == "connection" and not needle)
                                    or (needle and needle in "ai api connection key")):
            status = "Connected · Enter to change" if self.ai.configured() else "Not connected · Enter to set up"
            items.append(palette.Item("action", "API key", status, action="ai_config"))
        if needle:
            for label, subtitle, action in (
                    ("Words to review", "Check uncertain words", "words:uncertain"),
                    ("Personal dictionary", "View and remove saved words", "words:dictionary")):
                if needle in f"{label} {subtitle}".casefold():
                    items.append(palette.Item("action", label, subtitle, action=action))
            items.sort(key=lambda item: (item.title.casefold() != needle,
                                         item.kind != "setting"))
        return items

    # -- Liste --------------------------------------------------------------

    def _on_query(self, event=None):
        if event is not None and event.keysym in ("Up", "Down", "Return", "Escape", "Tab"):
            return
        self.query = self.entry.get()
        self.selected = self.offset = 0
        self._refresh_items()
        self._resize_for_items()
        self._draw_items()

    # The focused home: the one action, then the three switches that matter most.
    HOME_SWITCHES = (("autofill", "Complete words", "toggle"),
                     ("autocorrect", "Correct spelling", "toggle"),
                     ("local_ai", "AI while typing", "toggle"))

    def _focused_home(self):
        needle = self.query.strip()
        items = []
        if not needle:
            items = [palette.Item("action", f"Keep \u201c{typed}\u201d",
                                  f"Changed to \u201c{corrected}\u201d \u00b7 Click to keep your spelling",
                                  action="keep:" + typed)
                     for typed, corrected in self.uncertainty.recent_corrections()[:1]]
            items += [palette.Item("setting", label, self._value_text(key, kind), action=f"{kind}:{key}")
                      for key, label, kind in self.HOME_SWITCHES]
        else:
            items = self._settings_items(needle)
        self.items = items
        self.notice = ""

    def _refresh_items(self):
        if self.mode == "search" and FOCUSED:
            self._focused_home()
        elif self.mode == "settings":
            self.items = self._settings_items(self.query)
            self.notice = ""
        else:
            text = self.query if self.query.startswith("/") else MODE_PREFIX[self.mode] + self.query
            store = None if self.snippets.read_only else self.snippets
            result = palette.evaluate(text, store)
            self.items = result.items
            if self.mode == "search":
                tools = tool_items(self.query, self._tool_enabled)
                needle = self.query.strip().lower()
                if not needle:
                    # Recently corrected words first: whoever opens mora after a wrong correction
                    # is looking for exactly this row.
                    self.items = [palette.Item("action", f"Keep “{typed}”",
                                               f"Changed to “{corrected}” · Click to keep your spelling",
                                               action="keep:" + typed)
                                  for typed, corrected in self.uncertainty.recent_corrections()[:1]]
                    self.items += tools
                    if store is not None and self._tool_enabled("snippets"):
                        self.items += [palette.Item("snippet", s.name, "Pinned · " + s.preview,
                                                    text=s.text, snippet_id=s.id)
                                       for s in store.find("") if s.favorite][:3]
                elif not needle.startswith("/"):
                    self.items = tools + self.items
            self.items = [item for item in self.items
                          if not (item.snippet_id and not self._tool_enabled("snippets"))
                          and not (item.kind == "calc" and not self._tool_enabled("calc"))]
            if not self.items and not self.query:
                self.items = [palette.Item("action", "Enable tools in Settings", action="settings")]
            if self.mode == "snippets" and any(item.snippet_id for item in self.items):
                self.items = [item for item in self.items if item.action != "new"]
            if self.snippets.read_only:
                self.notice = self.snippets.load_error or ""
            else:
                self.notice = result.error or ("" if self.mode == "snippets" else result.hint or MODE_HINT[self.mode])
                if self.mode == "search" and self.items:
                    self.notice = ""
        self.selected = min(self.selected, max(len(self.items) - 1, 0))
        self.offset = min(self.offset, max(len(self.items) - ROWS, 0))
        if self.footer is not None and self.footer.winfo_exists():
            self.footer.configure(text=self._feedback_text or self.notice or self._navigation_hint())

    def _resize_for_items(self):
        """The card grows and shrinks with the list, at most ROWS lines."""
        if self.stage != "panel":
            return
        w, h = self._size()
        if (w, h) == (self.root.winfo_width(), self.root.winfo_height()):
            return
        previous = (self.root.winfo_width(), self.root.winfo_height(),
                    self.root.winfo_x(), self.root.winfo_y())
        if getattr(self, "list_viewport", None):
            self.list_viewport.master.configure(height=self._list_rows() * self._row_pixels())
        self.card_photo = self._card_photo(w, h)
        self.canvas.delete("all")
        self.canvas.configure(width=w, height=h)
        self.canvas.create_image(0, 0, image=self.card_photo, anchor="nw")
        self._place_body(w, h)
        self._place(w, h)
        if self.mode == "search" and self.animate:
            self._grow(previous, self._geometry, steps=12)

    def _home_tiles(self):
        """The focused home without a query: one row of tiles instead of a list."""
        if not FOCUSED or self.query.strip() or not self.items:
            return False
        if self.mode == "search":
            return True
        # The settings overview: four sections as tiles; their pages stay lists.
        return (self.mode == "settings" and self._settings_page == "home" and not self._word_page
                and all((i.action or "").startswith("settings_page:") for i in self.items))

    TILE_CAPTIONS = {"tool:ai": "Fix", "toggle:autofill": "Complete",
                     "toggle:autocorrect": "Correct", "toggle:local_ai": "AI typing",
                     "toggle:sentence_check": "Sentences",
                     "settings_page:writing": "Writing", "settings_page:ai": "AI",
                     "settings_page:appearance": "App", "settings_page:words": "Words"}

    def _tile_icon(self, name, color):
        key = ("tile", name, color, self.p(TILE_ICON))
        if key not in self.icon_photos:
            from PIL import ImageTk
            self.icon_photos[key] = ImageTk.PhotoImage(
                glyphs.ICONS[name](self.p(TILE_ICON), color), master=self.root)
        return self.icon_photos[key]

    def _draw_tiles(self):
        """Icons first: a tile per action or switch, a short word under it.

        A switch that is on shows its icon in the accent colour; off, it is grey.
        The full name, the state and the Alt shortcut are in the tooltip.
        """
        tk = self.tk
        strip = tk.Frame(self.list_frame, bg=self.colors.CARD)
        strip.pack(fill="x", anchor="n")
        gap = self.p(3)
        self.list_viewport.update_idletasks()
        available = self.list_viewport.winfo_width()
        if available <= 1:
            available = self._size()[0] - self.p(24)
        tile_w = max(self.p(40), (available - 2 * gap * len(self.items)) // max(1, len(self.items)))
        for index, item in enumerate(self.items):
            kind, _, key = (item.action or "").partition(":")
            chosen = index == self.selected
            bg = self.colors.SELECTED if chosen else self.colors.FIELD
            on = bool(self._value(key)) if kind == "toggle" else True
            icon_name = ("undo" if kind == "keep" else "ai" if key in ("ai", "local_ai")
                         else {"autofill": "keyboard", "autocorrect": "pen", "writing": "pen",
                               "sentence_check": "book",
                               "appearance": "keyboard", "words": "book"}.get(key, "settings"))
            color = (self.colors.SWITCH_ON if kind == "toggle" and on else
                     self.colors.MUTED if kind == "toggle" else self.colors.TEXT)
            tile = self._surface(strip, fill=bg, border=None, radius=12, shadow=False,
                                 width=tile_w, height=self.p(TILE_H) - 2 * gap)
            tile.pack(side="left", anchor="n", padx=gap, pady=gap)
            tile.pack_propagate(False)
            glyph = tk.Label(tile, image=self._tile_icon(icon_name, color), bg=bg, bd=0)
            glyph.place(relx=0.5, rely=0.40, anchor="center")
            caption = ("Keep" if kind == "keep" else self.TILE_CAPTIONS.get(item.action, item.title))
            word = self.label(tile, caption, 8, color=self.colors.TEXT if on else self.colors.MUTED)
            word.configure(bg=bg)
            word.place(relx=0.5, rely=0.80, anchor="center")
            state = ((" · On" if on else " · Off") if kind == "toggle" else
                     f" · {item.subtitle}" if kind == "settings_page" and item.subtitle else "")
            hint = f"{item.title}{state}" + (f" \u00b7 Alt {index + 1}" if index < 9 else "")
            for widget in (tile, glyph, word):
                widget.configure(cursor="hand2")
                widget.bind("<Button-1>", lambda e, i=index: self._click(i))
                self._tooltip(widget, hint)

    def _list_rows(self):
        return 1 if self._home_tiles() else min(ROWS, max(1, len(self.items)))

    def _row_pixels(self):
        if self._home_tiles():
            return self.p(TILE_H)
        if self.mode == "search":
            return self.p(SEARCH_ROW_H)
        if self.mode == "settings":
            # Controls need one line; categories and search results may need two.
            controls_only = self.items and all(item.kind == "setting" for item in self.items)
            return self.p(SETTINGS_ROW_H if controls_only else 42)
        return self.p(SNIPPET_ROW_H if self.mode == "snippets" else ROW_H)

    def _layout_list(self, event=None):
        if not getattr(self, "list_viewport", None) or not self.list_viewport.winfo_exists():
            return
        width = event.width if event else self.list_viewport.winfo_width()
        height = max(1, (1 if self._home_tiles() else len(self.items)) * self._row_pixels())
        self.list_viewport.itemconfigure(self._list_window, width=max(1, width), height=height)
        self.list_viewport.configure(scrollregion=(0, 0, max(1, width), height))
        self._position_list()

    def _position_list(self):
        row = self._row_pixels()
        total = max(1, len(self.items) * row)
        limit = max(0, (len(self.items) - ROWS) * row)
        self._scroll_pixels = min(limit, max(0.0, self._scroll_pixels))
        self.offset = min(max(0, len(self.items) - ROWS), int(self._scroll_pixels / row + 1e-8))
        self.list_viewport.yview_moveto(self._scroll_pixels / total)
        self.list_scrollbar.set(self._scroll_pixels / total,
                               min(1, (self._scroll_pixels + ROWS * row) / total))

    def _on_wheel(self, event):
        if event.delta and getattr(self, "list_viewport", None):
            # Preserve high-resolution touchpad deltas, including fractions of
            # a row. Scrolling never rebuilds controls or changes selection.
            self._scroll_pixels -= event.delta / 120.0 * self._row_pixels()
            self._position_list()
        return "break"

    def _scroll_list(self, action, amount, units="units"):
        row = self._row_pixels()
        if action == "moveto":
            self._scroll_pixels = float(amount) * len(self.items) * row
        else:
            self._scroll_pixels += float(amount) * row * (ROWS if units == "pages" else 1)
        self._position_list()

    def _stop(self, action, *args):
        """Execute a key press and suppress Tk's default binding."""
        action(*args)
        return "break"

    def _move(self, step):
        if not self.items:
            return True
        self.selected = max(0, min(len(self.items) - 1, self.selected + step))
        if self.selected < self.offset:
            self.offset = self.selected
        elif self.selected >= self.offset + ROWS:
            self.offset = self.selected - ROWS + 1
        self._draw_items()
        return True

    def _click(self, index):
        self.selected = index
        self._draw_items()
        self._activate_selected()

    def _current(self):
        return self.items[self.selected] if 0 <= self.selected < len(self.items) else None

    def _clear_feedback(self):
        pending = getattr(self, "_notice_job", None)
        if pending is not None:
            try:
                self.root.after_cancel(pending)
            except Exception:
                pass
        self._notice_job = None
        self._feedback_text = ""

    def _expire_notice(self, expected):
        self._notice_job = None
        if self._feedback_text != expected:
            return
        self._feedback_text = ""
        if self.notice == expected:
            self.notice = ""
        if self.footer is not None and self.footer.winfo_exists():
            fallback = self.notice or self._navigation_hint()
            self.footer.configure(text=fallback)
        if getattr(self, "_copied_snippet", None) is not None:
            self._copied_snippet = None
            if self.stage == "panel" and self.mode in ("search", "snippets"):
                self._draw_items()

    def _set_notice(self, text, *, timeout=2600):
        self._clear_feedback()
        self.notice = text
        self._feedback_text = text
        if self.footer is not None and self.footer.winfo_exists():
            self.footer.configure(text=text)
            self.footer.lift()
        elif text and self.mode == "calc" and self.stage == "panel":
            self.calc_value.set(text[:22])
            self.calc_display.configure(font=self.font(10), fg=self.colors.DANGER)
            self._tooltip(self.calc_display, text)
        if timeout and getattr(self, "root", None) is not None:
            self._notice_job = self.root.after(
                max(1, int(timeout)), lambda value=text: self._expire_notice(value))

    def _activate_selected(self):
        item = self._current()
        if item is None:
            return True
        if item.action:
            kind, _, argument = item.action.partition(":")
            if kind == "tool":
                if argument == "ai":
                    self._start_ai()
                elif argument == "translate":
                    self._start_translation()
                else:
                    self._open_mode(argument)
            elif kind == "settings_page":
                self._open_settings_page(argument)
            elif kind == "complete":
                self.entry.delete(0, "end")
                self.entry.insert(0, argument)
                self.entry.icursor("end")
                self._on_query()
            elif kind in ("toggle", "cycle", "hotkey", "text"):
                if kind == "hotkey":
                    self._begin_hotkey_recording(argument, self._hotkey_buttons.get(argument))
                    return True
                if kind == "text":
                    self._edit_text_setting(argument)
                    return True
                if kind == "toggle":
                    self._change(argument, not bool(self._value(argument)))
                else:
                    choices = [value for _, value in CYCLES[argument]]
                    current = self._value(argument)
                    index = choices.index(current) if current in choices else -1
                    self._change(argument, choices[(index + 1) % len(choices)])
                self._refresh_items()
                self._draw_items()
            elif kind == "words":
                self._settings_page = "words"
                self._word_page = argument
                self._open_mode("settings", "")
            elif kind in ("phrase_forget", "phrases_clear"):
                memory = self._phrase_memory()
                if memory is not None:
                    if kind == "phrases_clear":
                        memory.clear()
                        self._set_notice("All phrases deleted")
                    else:
                        memory.forget(argument)
                        self._set_notice("Phrase removed")
                self._refresh_items()
                self._draw_items()
            elif kind in ("word_add", "word_ignore", "word_remove", "keep"):
                if self._word_job is not None:
                    return True
                try:
                    # "keep" comes from the recent corrections in the workspace: the typed word
                    # becomes the user's own word and is no longer corrected.
                    self._word_keep = argument if kind == "keep" else None
                    self._word_job = self.uncertainty.request(
                        "add" if kind == "keep" else kind[5:], argument)
                    if self._word_job is None:
                        raise RuntimeError("The writing engine must confirm completion")
                    self._set_notice("Working…", timeout=0)
                    self.root.after(50, self._await_word_action)
                except Exception as exc:
                    self._word_job = None
                    self._set_notice(str(exc))
            elif kind == "quit":
                (self.on_quit or self.root.destroy)()
            elif kind == "new":
                self._open_editor(None)
            elif kind == "edit":
                self._open_editor(argument)
            elif kind == "settings":
                self._settings_home()
            elif kind == "ai_config":
                self._configure_ai()
            return True
        if item.text is None:
            self._set_notice(item.subtitle or "Nothing to insert.")
            return True
        if item.snippet_id:
            if self._copy(item.text, "✓ Copied · Ctrl+V to paste"):
                self._copied_snippet = item.snippet_id
                self._draw_items()
        else:
            self._insert(item.text)
        return True

    def _await_word_action(self):
        if not self._word_job.done():
            self.root.after(50, self._await_word_action)
            return
        try:
            words = self._word_job.result()
            if isinstance(words, tuple):
                self.uncertainty.dictionary_words = words
            kept = getattr(self, "_word_keep", None)
            if kept:
                self.uncertainty.forget_correction(kept)
            self._refresh_items()
            self._draw_items()
            if kept:
                self._resize_for_items()
            self._set_notice(f"mora keeps “{kept}” from now on" if kept else "Applied")
        except Exception:
            self._set_notice("Change failed · Please try again")
        finally:
            self._word_job = None

    def _copy_query_or_item(self, _event=None):
        if self.entry is not None and self.entry.selection_present():
            return None  # Let Tk copy the selected search text normally.
        return self._stop(self._copy_selected)

    def _copy_selected(self):
        item = self._current()
        if item is None or item.text is None:
            self._set_notice("Nothing to copy.")
            return True
        if self._copy(item.text, "Copied to clipboard") and item.snippet_id:
            self._copied_snippet = item.snippet_id
            self._draw_items()
        return True

    def _edit_selected(self):
        item = self._current()
        if item is not None and item.snippet_id:
            self._open_editor(item.snippet_id)
        return True

    def _favorite_selected(self):
        item = self._current()
        if item is None or not item.snippet_id:
            return True
        try:
            self.snippets.toggle_favorite(item.snippet_id)
        except SnippetError as exc:
            self._set_notice(str(exc))
        else:
            self._set_notice("Favorite updated")
        self._refresh_items()
        self._draw_items()
        return True

    # -- Building blocks ----------------------------------------------------

    def _open_editor(self, snippet_id):
        if not self._tool_enabled("snippets"):
            self._open_mode("snippets")
            return
        self._prepare_keyboard_panel()
        self._clear_feedback()
        self.editing = snippet_id
        self._snippet_draft = ""
        self.stage = "editor"
        self.notice = ""
        if snippet_id is None and self._target is not None and callable(self.selection_text):
            try:
                captured = str(self.selection_text(self._target) or "")
            except Exception:
                logging.exception("Selected text could not be captured for a snippet")
            else:
                if captured.strip():
                    self._snippet_draft = captured
                    self.notice = "Selection captured · Add a name and shortcut"
        self._render()
        self._raise()

    def _snippet_hotkey_text(self):
        binding = shortcuts.decode(self._snippet_hotkey_value) if self._snippet_hotkey_value else None
        if binding is None:
            return "Click to record · optional"
        return shortcuts.shortcut_label(binding) + "  ·  click to change"

    def _begin_snippet_hotkey(self):
        self._snippet_hotkey_armed = True
        self.f_hotkey.configure(text="Press a shortcut…", fg=self.colors.ACCENT,
                                highlightbackground=self.colors.ACCENT)
        self.f_hotkey.focus_set()
        self._set_notice("Press a shortcut · Esc cancels · Delete removes", timeout=0)

    def _record_snippet_hotkey(self, event):
        """Record the next shortcut in the editor field - like the app shortcuts."""
        if not getattr(self, "_snippet_hotkey_armed", False):
            if str(getattr(event, "keysym", "")) in ("Return", "space"):
                self._begin_snippet_hotkey()
                return "break"
            return None
        keysym = str(getattr(event, "keysym", ""))
        vk = int(getattr(event, "keycode", 0) or 0)
        if vk in shortcuts.MODIFIER_VKS or keysym in {
                "Shift_L", "Shift_R", "Control_L", "Control_R",
                "Alt_L", "Alt_R", "Win_L", "Win_R", "Super_L", "Super_R"}:
            return "break"
        state = int(getattr(event, "state", 0) or 0)
        ctrl = bool(state & 0x0004) or self._key_is_down(0x11)
        alt = bool(state & 0x0008 or state & 0x20000) or self._key_is_down(0x12)
        shift = bool(state & 0x0001) or self._key_is_down(0x10)
        win = bool(state & 0x0040) or self._key_is_down(0x5B) or self._key_is_down(0x5C)
        plain = not (ctrl or alt or shift or win)
        if keysym == "Escape" and plain:
            value = self._snippet_hotkey_value
        elif keysym in ("Delete", "BackSpace") and plain:
            value = ""
        else:
            binding = shortcuts.Shortcut(vk, ctrl, alt, shift, win)
            problem = shortcuts.snippet_gesture_problem(binding)
            if problem is None:
                for key in shortcuts.HOTKEY_KEYS:
                    if shortcuts.resolve(key, self.get(key)) == binding:
                        problem = "mora already uses this shortcut."
                        break
            if problem is None:
                other = next((s for s in self.snippets.all()
                              if s.id != self.editing and s.hotkey
                              and shortcuts.decode(s.hotkey) == binding), None)
                if other is not None:
                    problem = f"That shortcut already belongs to „{other.name}”."
            if problem is not None:
                self.f_hotkey.configure(text=problem, fg=self.colors.DANGER)
                self._set_notice(problem, timeout=0)
                return "break"
            value = shortcuts.encode(binding)
        self._snippet_hotkey_armed = False
        self._snippet_hotkey_value = value
        self.f_hotkey.configure(text=self._snippet_hotkey_text(), fg=self.colors.TEXT,
                                highlightbackground=self.colors.FIELD)
        self._set_notice("")
        return "break"

    def _save_snippet(self):
        # No abbreviation in the editor any more: an existing one stays unchanged when
        # editing, new snippets get none.
        name = self.f_name.get()
        text = self.f_text.get("1.0", "end-1c")
        hotkey = getattr(self, "_snippet_hotkey_value", "") or ""
        try:
            if self.editing:
                self.snippets.update(self.editing, name=name, text=text,
                                     hotkey=hotkey)
            else:
                self.snippets.add(name, "", text, hotkey=hotkey)
        except SnippetError as exc:
            self._set_notice(str(exc))
            return
        self._report_snippet_hotkeys()
        self._snippet_draft = ""
        self._open_mode("snippets")
        self._set_notice(f"„{' '.join(name.split())}” saved")

    def _delete_snippet(self, snippet_id):
        try:
            self.snippets.delete(snippet_id)
        except SnippetError as exc:
            self._set_notice(str(exc))
            return
        self._report_snippet_hotkeys()
        self._open_mode("snippets")
        self._set_notice("Snippet deleted")

    # -- inserting ----------------------------------------------------------

    def _copy(self, text, notice):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
        except Exception:
            logging.exception("Zwischenablage")
            self._set_notice("Clipboard unavailable")
            return False
        self._set_notice(notice)
        return True

    def _insert(self, text):
        """Pass text on. Without a callback nothing is inserted - and nothing claimed."""
        if not text:
            return
        if not callable(self.on_insert):
            self._copy(text, "Copied · No target connected")
            return
        # Collapse first, then insert: the target application gets the focus back
        # before the callback checks window, focus and the text before the caret.
        mode, query = self.mode, self.query
        self._collapse()
        try:
            outcome = (self.on_insert(text) if self._insert_arity <= 1
                       else self.on_insert(text, self._target))
        except Exception as exc:
            logging.exception("insert failed")
            self._failed(f"Insertion failed: {exc}", mode, query)
            return
        if hasattr(outcome, "result") and hasattr(outcome, "done"):
            self._await_insert(outcome, INSERT_TIMEOUT_MS, mode, query)
        else:
            self._report_insert(outcome, mode, query)

    def _await_insert(self, future, remaining, mode, query):
        """A future is polled, never awaited: the Tk thread stays free."""
        if future.done():
            try:
                outcome = future.result()
            except Exception as exc:
                logging.exception("insert failed")
                self._failed(f"Insertion failed: {exc}", mode, query)
                return
            self._report_insert(outcome, mode, query)
            return
        if remaining <= 0:
            self._failed("No response from target · Not retried", mode, query)
            return
        self.root.after(50, lambda: self._await_insert(future, remaining - 50, mode, query))

    def _report_insert(self, outcome, mode, query):
        if isinstance(outcome, str):
            good, message = INSERT_OUTCOMES.get(
                outcome, (False, f"Not inserted · Unexpected response “{outcome}“"))
        elif outcome:
            good, message = True, "Inserted"
        else:
            good, message = False, "Not inserted · Target unavailable"
        if good:
            self.notice = message
        else:
            self._failed(message, mode, query)

    def _failed(self, message, mode="search", query=""):
        """Nothing arrived: extend again, state the reason, offer to copy."""
        try:
            self._open_mode(mode, query)
        except Exception:
            logging.exception("field could not be shown again")
        self._set_notice(message + " · Ctrl+C to copy")


if __name__ == "__main__":
    import argparse
    from mora.settings import DEFAULTS
    parser = argparse.ArgumentParser(description="mora UI preview (in-memory settings)")
    parser.add_argument("--preview", action="store_true", required=True)
    parser.parse_args()
    values = dict(DEFAULTS)
    center = ControlCenter(values.get, values.__setitem__, lambda code: None, preview=True)
    center.commands.put(("open", ""))
    center._run()
