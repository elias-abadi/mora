"""mora's app window: an ordinary Windows 11 window with navigation on the left.

It opens from the Start menu (a second start asks the running instance), from
"Settings" in the tray flyout and from the tray menu. Closing it hides it:
mora keeps running in the tray, and the next open is instant.

Pages: Overview (state, today's numbers, recent corrections), Writing, AI,
Words (dictionary, phrases), App & shortcuts, About. Every row is a Fluent
setting card - title and description on the left, the control on the right.
Values are read from and written through the shell (``shell.py``); the window
keeps no state of its own and re-reads the visible values every two seconds,
so a change from the flyout, the tray or a shortcut shows up here as well.
"""
from __future__ import annotations

import logging
import time
import types
import tkinter as tk

from mora import shortcuts
from mora.ui import fluent, screens, win11
from mora.ui.fluent import ICON, PillButton, Switch

__all__ = ["AppWindow", "PAGES"]

PAGES = (
    ("overview", "Overview", "home"),
    ("writing", "Writing", "pen"),
    ("ai", "AI", "sparkle"),
    ("words", "Words", "book"),
    ("app", "App & shortcuts", "keyboard"),
    ("about", "About", "info"),
)
NAV_W = 280
REFRESH_MS = 2000
MAX_WORD_ROWS = 150
PROJECT_URL = "https://github.com/elias-abadi/mora"


class _Card(tk.Canvas):
    """A Fluent setting card: icon, title, description, control on the right."""

    def __init__(self, app, parent, title, description="", icon=None, min_height=None,
                 title_font=None, image=None):
        self.app = app
        c = app.colors
        self.min_h = min_height or app.p(68 if description else 52)
        super().__init__(parent, bg=c.BG, height=self.min_h, bd=0, highlightthickness=0)
        self._bg_image = None
        self._bg_key = None
        self.control = None
        self._control_item = None
        self.text_x = app.p(20)
        self.bg_item = self.create_image(0, 0, anchor="nw")
        self.icon_item = None
        self.image_item = None
        if image is not None:
            self._image = image
            self.image_item = self.create_image(app.p(20), 0, image=image, anchor="w")
            self.text_x = app.p(20) + image.width() + app.p(16)
        elif icon:
            self.icon_item = self.create_text(app.p(20) + app.p(10), 0, text=ICON[icon],
                                              font=app.fonts.icon(18), fill=c.TEXT)
            self.text_x = app.p(60)
        self.title_item = self.create_text(self.text_x, 0, text=title, anchor="nw",
                                           font=title_font or app.fonts.body(), fill=c.TEXT)
        self.desc_item = self.create_text(self.text_x, 0, text=description, anchor="nw",
                                          font=app.fonts.caption(), fill=c.MUTED)
        # The current width, not the event's: a burst of resizes while the page is
        # built can deliver an older width last.
        self.bind("<Configure>", lambda e: self._layout(self.winfo_width()))

    def set_control(self, control):
        self.control = control
        control.update_idletasks()      # its requested width, before the first layout
        self._control_item = self.create_window(-1000, 0, window=control, anchor="e")
        self._layout(self.winfo_width())
        return control

    def set_text(self, title=None, description=None):
        if title is not None:
            self.itemconfigure(self.title_item, text=title)
        if description is not None:
            self.itemconfigure(self.desc_item, text=description)
        self._layout(self.winfo_width())

    def _layout(self, width):
        if width <= 1:
            return
        app, c = self.app, self.app.colors
        pad = app.p(14)
        control_w = 0
        if self.control is not None:
            control_w = self.control.winfo_reqwidth() + app.p(24)
        available = max(app.p(120), width - self.text_x - control_w - app.p(20))
        self.itemconfigure(self.title_item, width=available)
        self.itemconfigure(self.desc_item, width=available)
        self.coords(self.title_item, self.text_x, 0)
        title_box = self.bbox(self.title_item) or (0, 0, 0, 0)
        title_h = title_box[3] - title_box[1]
        has_desc = bool(self.itemcget(self.desc_item, "text"))
        desc_box = (0, 0, 0, 0)
        if has_desc:
            self.coords(self.desc_item, self.text_x, title_h + app.p(1))
            desc_box = self.bbox(self.desc_item) or (0, 0, 0, 0)
        block = (desc_box[3] if has_desc else title_box[3]) - title_box[1]
        height = max(self.min_h, block + 2 * pad)
        top = (height - block) // 2
        self.coords(self.title_item, self.text_x, top)
        if has_desc:
            self.coords(self.desc_item, self.text_x, top + title_h + app.p(1))
        if self.icon_item is not None:
            self.coords(self.icon_item, app.p(30), height // 2)
        if self.image_item is not None:
            self.coords(self.image_item, app.p(20), height // 2)
        if self._control_item is not None:
            self.coords(self._control_item, width - app.p(20), height // 2)
        if int(self.cget("height")) != height:
            self.configure(height=height)
        key = (width, height)
        if key != self._bg_key:
            self._bg_key = key
            self._bg_image = fluent.rounded(self, width, height, app.p(5), c.CARD, c.STROKE,
                                            max(1, app.p(1)), c.BG)
            self.itemconfigure(self.bg_item, image=self._bg_image)


class _Stat(tk.Canvas):
    """A number with its caption (the overview's "Today" tiles)."""

    def __init__(self, app, parent, caption):
        self.app = app
        c = app.colors
        super().__init__(parent, bg=c.BG, height=app.p(92), bd=0, highlightthickness=0)
        self._key = None
        self._image = None
        self.bg_item = self.create_image(0, 0, anchor="nw")
        self.number = self.create_text(app.p(16), app.p(16), text="0", anchor="nw",
                                       font=app.fonts.title(), fill=c.TEXT)
        self.caption = self.create_text(app.p(16), app.p(60), text=caption, anchor="nw",
                                        font=app.fonts.caption(), fill=c.MUTED)
        self.bind("<Configure>", self._paint)

    def set(self, value):
        self.itemconfigure(self.number, text=f"{int(value):,}".replace(",", " "))

    def _paint(self, _event=None):
        width, height = self.winfo_width(), self.winfo_height()
        key = (width, height)
        if key == self._key or width <= 1:
            return
        self._key = key
        c = self.app.colors
        self._image = fluent.rounded(self, width, height, self.app.p(5), c.CARD, c.STROKE,
                                     max(1, self.app.p(1)), c.BG)
        self.itemconfigure(self.bg_item, image=self._image)
        self.itemconfigure(self.caption, width=width - self.app.p(32))


class AppWindow:
    def __init__(self, shell):
        self.shell = shell
        self.tk = shell.tk
        self.window = None
        self.page = "overview"
        self._refresh_job = None
        self._dpi_job = None
        self._notice_job = None
        self._updaters = []
        self._nav = {}
        self._recording = None
        self.scale = 1.0
        self.mode = None
        self.last_open_ms = None
        self.force_scale = None         # previews: a fixed scale instead of the monitor's
        self.canvas = None

    # -- outward -------------------------------------------------------------------

    def show(self, page=None, *, focus=True):
        """Show (and focus) the window; ``focus=False`` shows it without activating
        it - for previews and screenshots that must not take the user's focus."""
        started = time.perf_counter()
        if page in dict((p, t) for p, t, _ in PAGES):
            self.page = page
        mode = self._theme_mode()
        if self.window is None or not self.window.winfo_exists():
            self._build()
        elif mode != self.mode:
            self.rebuild()
        elif page is not None:
            self.select(page)
        else:
            self.refresh()
        if focus:
            self.window.deiconify()
            self.window.lift()
            self.window.update_idletasks()
            win11.bring_to_front(win11.toplevel_hwnd(self.window))
            self.window.focus_force()
        else:
            win11.show_quietly(self.window)
            self.window.update()
        self._schedule_refresh()
        self.last_open_ms = (time.perf_counter() - started) * 1000
        logging.info("app window shown in %.0f ms", self.last_open_ms)

    def hide(self):
        self._cancel(("_refresh_job", "_notice_job"))
        if self.window is not None and self.window.winfo_exists():
            self.window.withdraw()

    def rebuild(self):
        """New theme or monitor scale: build again in place."""
        geometry = None
        if self.window is not None and self.window.winfo_exists():
            geometry = (self.window.winfo_x(), self.window.winfo_y())
            self._cancel(("_refresh_job", "_notice_job", "_dpi_job"))
            self.window.destroy()
        self.window = None
        self._build(position=geometry)

    # -- building ------------------------------------------------------------------

    def p(self, n):
        return max(1, round(n * self.scale))

    def _theme_mode(self):
        chosen = self.shell.value("shell_theme") or "system"
        return win11.apps_theme() if chosen == "system" else chosen

    def _build(self, position=None):
        tk_ = self.tk
        root = self.shell.root
        if position is None:
            x, y = win11.cursor_pos()
        else:
            x, y = position[0] + 40, position[1] + 40
        self.scale = self.force_scale or max(1.0, screens.dpi_scale(x, y))
        self.mode = self._theme_mode()
        self.colors = fluent.theme(self.mode, win11.accent_colors())
        self.fonts = fluent.Fonts(root, self.scale)
        win11.allow_dark_menus(self.mode == "dark")
        c = self.colors
        window = tk_.Toplevel(root)
        self.window = window
        window.withdraw()
        window.title("mora")
        window.configure(bg=c.BG)
        from PIL import ImageTk
        from mora.ui.brand import icon_image
        self._window_icons = [ImageTk.PhotoImage(icon_image(size=s), master=window) for s in (32, 16)]
        window.iconphoto(False, *self._window_icons)
        window.protocol("WM_DELETE_WINDOW", self.hide)
        area = screens.work_area(x, y)
        width = min(self.p(1000), area.width - self.p(40))
        height = min(self.p(700), area.height - self.p(40))
        if position is None:
            left = area.left + (area.width - width) // 2
            top = area.top + (area.height - height) // 2
        else:
            left, top = position
        window.geometry(f"{width}x{height}+{left}+{top}")
        window.minsize(min(self.p(760), width), min(self.p(500), height))
        window.columnconfigure(1, weight=1)
        window.rowconfigure(0, weight=1)
        window.bind("<MouseWheel>", self._wheel)
        window.bind("<Configure>", self._configured, add="+")
        window.bind("<Control-w>", lambda _e: self.hide())
        self._build_nav(window)
        content = tk_.Frame(window, bg=c.BG)
        content.grid(row=0, column=1, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(1, weight=1)
        head = tk_.Frame(content, bg=c.BG)
        head.grid(row=0, column=0, sticky="ew", padx=(self.p(40), self.p(40)), pady=(self.p(30), self.p(16)))
        self.title_label = tk_.Label(head, text="", font=self.fonts.title(), bg=c.BG, fg=c.TEXT, anchor="w")
        self.title_label.pack(side="left")
        self.notice_label = tk_.Label(head, text="", font=self.fonts.caption(), bg=c.BG, fg=c.MUTED)
        self.notice_label.pack(side="right")
        self._build_scroll(content)
        window.update_idletasks()
        self._hwnd = win11.toplevel_hwnd(window)
        win11.style_window(self._hwnd, dark=self.mode == "dark", corners=None, caption=c.BG, text=c.TEXT)
        self.select(self.page)

    def _build_nav(self, window):
        tk_, c = self.tk, self.colors
        nav = tk_.Frame(window, bg=c.NAV, width=self.p(NAV_W))
        nav.grid(row=0, column=0, sticky="ns")
        nav.grid_propagate(False)
        nav.pack_propagate(False)
        head = tk_.Frame(nav, bg=c.NAV)
        head.pack(fill="x", padx=self.p(20), pady=(self.p(20), self.p(18)))
        from PIL import ImageTk
        from mora.ui.brand import icon_image
        self._logo = ImageTk.PhotoImage(icon_image(size=self.p(40)), master=window)
        tk_.Label(head, image=self._logo, bg=c.NAV).pack(side="left")
        names = tk_.Frame(head, bg=c.NAV)
        names.pack(side="left", padx=(self.p(12), 0))
        tk_.Label(names, text="mora", font=self.fonts.body_strong(), bg=c.NAV, fg=c.TEXT,
                  anchor="w").pack(anchor="w")
        self.nav_state = tk_.Label(names, text="", font=self.fonts.caption(), bg=c.NAV, fg=c.MUTED,
                                   anchor="w")
        self.nav_state.pack(anchor="w")
        self._nav = {}
        for key, title, icon in PAGES:
            item = tk_.Canvas(nav, bg=c.NAV, height=self.p(36), bd=0, highlightthickness=0,
                              takefocus=True, cursor="hand2")
            item.pack(fill="x", padx=self.p(8), pady=self.p(1))
            item.key, item.title, item.icon = key, title, icon
            item.hover = False
            item.bind("<Configure>", lambda e, w=item: self._paint_nav(w))
            item.bind("<Enter>", lambda e, w=item: (setattr(w, "hover", True), self._paint_nav(w)))
            item.bind("<Leave>", lambda e, w=item: (setattr(w, "hover", False), self._paint_nav(w)))
            item.bind("<Button-1>", lambda e, k=key: self.select(k))
            item.bind("<KeyPress-Return>", lambda e, k=key: self.select(k))
            item.bind("<KeyPress-space>", lambda e, k=key: self.select(k))
            item.bind("<FocusIn>", lambda e, w=item: self._paint_nav(w))
            item.bind("<FocusOut>", lambda e, w=item: self._paint_nav(w))
            self._nav[key] = item

    def _paint_nav(self, item):
        c = self.colors
        width, height = item.winfo_width(), item.winfo_height()
        if width <= 1:
            return
        selected = item.key == self.page
        item.delete("all")
        fill = None
        if selected:
            fill = c.SELECTED
        elif item.hover:
            fill = fluent._mix(c.NAV, c.SELECTED, 0.6)
        focused = item.focus_displayof() is item
        if fill or focused:
            item._image = fluent.rounded(item, width, height, self.p(4), fill or c.NAV,
                                         c.FOCUS if focused else None, max(1, self.p(1)), c.NAV)
            item.create_image(0, 0, image=item._image, anchor="nw")
        if selected:
            bar_h = self.p(16)
            item._pill = fluent.rounded(item, self.p(3), bar_h, self.p(2), c.ACCENT, None, 1, fill)
            item.create_image(0, (height - bar_h) // 2, image=item._pill, anchor="nw")
        item.create_text(self.p(16) + self.p(8), height // 2, text=ICON[item.icon],
                         font=self.fonts.icon(16), fill=c.TEXT)
        item.create_text(self.p(48), height // 2, text=item.title, anchor="w",
                         font=self.fonts.body(), fill=c.TEXT)

    def _build_scroll(self, content):
        tk_, c = self.tk, self.colors
        frame = tk_.Frame(content, bg=c.BG)
        frame.grid(row=1, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        canvas = tk_.Canvas(frame, bg=c.BG, bd=0, highlightthickness=0,
                            yscrollincrement=self.p(24))
        canvas.grid(row=0, column=0, sticky="nsew", padx=(self.p(40), self.p(20)))
        from mora.ui.ui_widgets import SlimScrollbar
        bar_colors = types.SimpleNamespace(CARD=c.BG, MUTED=c.MUTED,
                                           BORDER="#8A8A8A" if c.name == "light" else "#6E6E6E")
        bar = SlimScrollbar(frame, canvas.yview, self.scale, bar_colors)
        bar.grid(row=0, column=1, sticky="ns", padx=(0, self.p(6)), pady=self.p(4))
        body = tk_.Frame(canvas, bg=c.BG)
        item = canvas.create_window(0, 0, window=body, anchor="nw")

        def on_body(_event):
            canvas.configure(scrollregion=(0, 0, body.winfo_reqwidth(), body.winfo_reqheight()))

        def on_canvas(event):
            canvas.itemconfigure(item, width=event.width)

        def on_scroll(first, last):
            bar.set(first, last)
            if float(first) <= 0.0 and float(last) >= 1.0:
                bar.grid_remove()
            else:
                bar.grid()

        body.bind("<Configure>", on_body)
        canvas.bind("<Configure>", on_canvas)
        canvas.configure(yscrollcommand=on_scroll)
        self.canvas, self.body, self.scrollbar = canvas, body, bar

    def _wheel(self, event):
        if self.canvas is None:
            return
        first, last = self.canvas.yview()
        if first <= 0.0 and last >= 1.0:
            return
        self.canvas.yview_scroll(int(-event.delta / 40), "units")

    def _configured(self, event):
        if event.widget is not self.window:
            return
        self._cancel(("_dpi_job",))
        self._dpi_job = self.window.after(400, self._check_dpi)

    def _check_dpi(self):
        self._dpi_job = None
        if self.force_scale or self.window is None or not self.window.winfo_exists():
            return
        x = self.window.winfo_rootx() + self.window.winfo_width() // 2
        y = self.window.winfo_rooty() + self.window.winfo_height() // 2
        scale = max(1.0, screens.dpi_scale(x, y))
        if abs(scale - self.scale) > 0.01:
            logging.info("app window moved to a %.0f %% monitor: rebuilding", scale * 100)
            self.rebuild()
            self.window.deiconify()

    def _cancel(self, names):
        for name in names:
            job = getattr(self, name, None)
            if job is not None and self.window is not None:
                try:
                    self.window.after_cancel(job)
                except Exception:
                    pass
            setattr(self, name, None)

    # -- pages ---------------------------------------------------------------------

    def select(self, page):
        if page not in self._nav:
            page = "overview"
        self.page = page
        self._recording = None
        for item in self._nav.values():
            self._paint_nav(item)
        self.title_label.configure(text=dict((k, t) for k, t, _ in PAGES)[page])
        for child in self.body.winfo_children():
            child.destroy()
        self._updaters = []
        getattr(self, f"_page_{page}")()
        self.canvas.yview_moveto(0)
        self.refresh()

    def refresh(self):
        if self.window is None or not self.window.winfo_exists():
            return
        self.nav_state.configure(text=f"{self.shell.state_text()} · {self.shell.language_label()}")
        for update in list(self._updaters):
            try:
                update()
            except tk.TclError:
                pass
            except Exception:
                logging.exception("app window refresh")

    def _schedule_refresh(self):
        self._cancel(("_refresh_job",))

        def tick():
            self._refresh_job = None
            if self.window is None or not self.window.winfo_exists() \
                    or self.window.state() == "withdrawn":
                return
            self.refresh()
            self._refresh_job = self.window.after(REFRESH_MS, tick)

        self._refresh_job = self.window.after(REFRESH_MS, tick)

    def notice(self, text, timeout=3000):
        self._cancel(("_notice_job",))
        self.notice_label.configure(text=text)
        if timeout:
            self._notice_job = self.window.after(timeout, lambda: self.notice_label.configure(text=""))

    # -- building blocks -------------------------------------------------------------

    def section(self, title, first=False):
        label = self.tk.Label(self.body, text=title, font=self.fonts.body_strong(), bg=self.colors.BG,
                              fg=self.colors.TEXT, anchor="w")
        label.pack(fill="x", pady=(0 if first else self.p(22), self.p(8)))
        return label

    def note(self, text):
        label = self.tk.Label(self.body, text=text, font=self.fonts.caption(), bg=self.colors.BG,
                              fg=self.colors.MUTED, anchor="w", justify="left",
                              wraplength=self.p(640))
        label.pack(fill="x", pady=(self.p(6), 0))
        return label

    def card(self, title, description="", icon=None, **kw):
        card = _Card(self, self.body, title, description, icon, **kw)
        card.pack(fill="x", pady=(0, self.p(4)))
        return card

    def toggle(self, key, title, description="", icon=None, on_change=None):
        card = self.card(title, description, icon)
        c = self.colors
        holder = self.tk.Frame(card, bg=c.CARD)
        state = self.tk.Label(holder, text="", font=self.fonts.body(), bg=c.CARD, fg=c.TEXT)
        state.pack(side="left", padx=(0, self.p(12)))

        def changed(value):
            self.shell.change(key, value)
            actual = bool(self.shell.value(key))
            switch.set(actual)
            state.configure(text="On" if actual else "Off")
            if actual != value:
                self.notice("Could not save changes")
            if callable(on_change):
                on_change(actual)

        switch = Switch(holder, bool(self.shell.value(key)), changed, c, self.scale, c.CARD)
        switch.pack(side="left")
        card.set_control(holder)

        def update():
            value = bool(self.shell.value(key))
            switch.set(value)
            state.configure(text="On" if value else "Off")

        update()
        self._updaters.append(update)
        return card

    def choice(self, key, title, description, options, icon=None, on_change=None):
        card = self.card(title, description, icon)
        labels = dict((value, label) for label, value in options)

        def chosen(value):
            self.shell.change(key, value)
            update()
            if callable(on_change):
                on_change(value)

        current = self.shell.value(key)
        button = PillButton(card, labels.get(current, str(current)), chosen, self.colors, self.fonts,
                            self.colors.CARD, menu=options, current=current, min_width=self.p(160))
        card.set_control(button)

        def update():
            value = self.shell.value(key)
            text = labels.get(value, str(value))
            if text != button.text or value != button.current:
                button.configure_text(text, value)

        self._updaters.append(update)
        return card

    def action(self, title, description, text, command, icon=None, accent=False, button_icon=None):
        card = self.card(title, description, icon)
        button = PillButton(card, text, command, self.colors, self.fonts, self.colors.CARD,
                            accent=accent, icon=button_icon)
        card.set_control(button)
        return card

    def hotkey(self, key, title, description):
        card = self.card(title, description, "keyboard")
        button = PillButton(card, self.shell.hotkey_label(key), None, self.colors, self.fonts,
                            self.colors.CARD, min_width=self.p(160))
        button.command = lambda: self._record(key, button)
        card.set_control(button)

        def update():
            if self._recording != key and button.text != self.shell.hotkey_label(key):
                button.configure_text(self.shell.hotkey_label(key))

        self._updaters.append(update)
        return card

    # -- shortcut recording ------------------------------------------------------------

    def _record(self, key, button):
        self._recording = key
        button.configure_text("Press a shortcut…")
        tag = "MoraHotkeyRecord"
        button.bindtags((tag,) + tuple(t for t in button.bindtags() if t != tag))
        button.bind_class(tag, "<KeyPress>", lambda e: self._record_event(e, key, button))
        button.bind_class(tag, "<FocusOut>", lambda e: self._stop_recording(key, button, "Shortcut unchanged"))
        button.focus_set()
        self.notice("Press a shortcut · Esc cancels · Delete turns it off", timeout=0)

    def _stop_recording(self, key, button, message):
        if self._recording != key:
            return
        self._recording = None
        try:
            button.bindtags(tuple(t for t in button.bindtags() if t != "MoraHotkeyRecord"))
            button.configure_text(self.shell.hotkey_label(key))
        except tk.TclError:
            pass
        self.notice(message)

    @staticmethod
    def _key_down(vk):
        try:
            import ctypes
            return bool(ctypes.windll.user32.GetKeyState(vk) & 0x8000)
        except Exception:
            return False

    def _record_event(self, event, key, button):
        keysym = str(getattr(event, "keysym", ""))
        vk = int(getattr(event, "keycode", 0) or 0)
        if keysym == "Escape":
            self._stop_recording(key, button, "Shortcut unchanged")
            return "break"
        if vk in shortcuts.MODIFIER_VKS or keysym in {
                "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
                "Win_L", "Win_R", "Super_L", "Super_R"}:
            return "break"
        state = int(getattr(event, "state", 0) or 0)
        ctrl = bool(state & 0x0004) or self._key_down(0x11)
        alt = bool(state & 0x0008 or state & 0x20000) or self._key_down(0x12)
        shift = bool(state & 0x0001) or self._key_down(0x10)
        win = bool(state & 0x0040) or self._key_down(0x5B) or self._key_down(0x5C)
        if keysym in ("Delete", "BackSpace") and not (ctrl or alt or shift or win):
            value = "off"
        else:
            try:
                value = shortcuts.capture(vk, ctrl=ctrl, alt=alt, shift=shift, win=win)
            except ValueError:
                self.notice("Include Ctrl, Alt or Windows, or use a function key", timeout=0)
                return "break"
        binding = shortcuts.resolve(key, value)
        if binding is not None:
            for other in shortcuts.HOTKEY_KEYS:
                if other != key and shortcuts.resolve(other, self.shell.get(other)) == binding:
                    self.notice("That shortcut is already in use", timeout=0)
                    return "break"
        self.shell.change(key, value)
        self._stop_recording(key, button, f"Saved · {self.shell.hotkey_label(key)}")
        return "break"

    # -- overview --------------------------------------------------------------------

    def _page_overview(self):
        shell, c = self.shell, self.colors
        from PIL import ImageTk
        from mora.ui.brand import icon_image
        self._hero_icon = ImageTk.PhotoImage(icon_image(size=self.p(48)), master=self.window)
        hero = _Card(self, self.body, "", "", min_height=self.p(96), title_font=self.fonts.subtitle(),
                     image=self._hero_icon)
        hero.pack(fill="x", pady=(0, self.p(4)))
        holder = self.tk.Frame(hero, bg=c.CARD)
        switch = Switch(holder, bool(shell.get("enabled")),
                        lambda value: (shell.change("enabled", value), update_hero()),
                        c, self.scale, c.CARD)
        switch.pack()
        hero.set_control(holder)

        def update_hero():
            enabled = bool(shell.get("enabled"))
            state = shell.state_text()
            title = {"On": "mora is on", "Paused": "mora is paused"}.get(state, "mora is quiet")
            if state == "On":
                what = []
                if shell.get("autocorrect"):
                    what.append("correcting")
                if shell.get("autofill"):
                    what.append("completing")
                doing = " and ".join(what).capitalize() or "Watching"
                detail = f"{doing} in {shell.language_label().replace(' (detected)', '')}"
                if shell.get("auto_language"):
                    detail += " · language detected as you write"
            elif state == "Paused":
                detail = f"Turn it on here, in the tray or with {shell.hotkey_label('toggle_hotkey')}"
            else:
                detail = "A full-screen app is in front · mora steps aside until it closes"
            hero.set_text(title, detail)
            switch.set(enabled)

        update_hero()
        self._updaters.append(update_hero)

        self.section("Today")
        grid = self.tk.Frame(self.body, bg=c.BG)
        grid.pack(fill="x")
        stats = {}
        for column, (key, caption) in enumerate((
                ("corrections", "Words corrected"), ("completions", "Completions accepted"),
                ("saved_keys", "Keystrokes saved"), ("undos", "Corrections undone"))):
            grid.columnconfigure(column, weight=1, uniform="stat")
            tile = _Stat(self, grid, caption)
            tile.grid(row=0, column=column, sticky="ew",
                      padx=(0 if column == 0 else self.p(4), 0))
            stats[key] = tile
        week = self.note("")

        def update_stats():
            today = shell.today()
            for key, tile in stats.items():
                tile.set(today.get(key, 0))
            days = shell.last_days(7)
            week.configure(text=(
                f"Last 7 days: {days['corrections']:,} words corrected · {days['completions']:,} completions · "
                f"{days['saved_keys']:,} keystrokes saved").replace(",", " "))

        update_stats()
        self._updaters.append(update_stats)

        self.section("Status")
        self.choice("language_mode", "Writing language", "mora follows the language you write in",
                    _language_modes(), icon="language")
        ai = self.card("Local AI", shell.local_ai_summary(), icon="sparkle")
        self._updaters.append(lambda: ai.set_text(description=shell.local_ai_summary()))
        self.action("Quick settings", "Click the mora icon in the system tray for the main switches",
                    "Open", self.shell.flyout.show if self.shell.flyout is not None else (lambda: None),
                    icon="settings")
        self._recent_corrections(limit=3)

    def _recent_corrections(self, limit=3):
        try:
            recent = self.shell.words.recent_corrections()[:limit]
        except Exception:
            recent = []
        if not recent:
            return
        self.section("Recent corrections")
        for typed, corrected in recent:
            self.action(f"{typed}  →  {corrected}", "Keep what you typed: mora will not change it again",
                        f"Keep “{typed}”", lambda word=typed: self._keep(word), icon="undo")

    def _keep(self, word):
        self._word_action("add", word, f"mora keeps “{word}” from now on", forget=word)

    def _word_action(self, operation, word, done_text, forget=None):
        try:
            future = self.shell.word_action(operation, word)
            if future is None:
                raise RuntimeError("The writing engine must confirm completion")
        except Exception as exc:
            self.notice(str(exc))
            return
        self.notice("Working…", timeout=0)
        started = time.monotonic()

        def wait():
            if self.window is None or not self.window.winfo_exists():
                return
            if not future.done():
                if time.monotonic() - started > 10:
                    self.notice("No answer from the writing engine")
                    return
                self.window.after(50, wait)
                return
            try:
                words = future.result()
                if isinstance(words, tuple):
                    self.shell.words.dictionary_words = words
                if forget:
                    self.shell.words.forget_correction(forget)
                self.notice(done_text)
            except Exception:
                self.notice("Change failed · Please try again")
            self.select(self.page)

        self.window.after(50, wait)

    # -- settings pages ------------------------------------------------------------------

    def _page_writing(self):
        from mora.ui.control_center import CYCLES
        self.section("Writing assistance", first=True)
        self.toggle("enabled", "Writing assistance", "Corrections and completions in every app", "pen")
        self.choice("language_mode", "Writing language",
                    "Automatic switches between German and English as you write",
                    _language_modes(), icon="language")
        self.toggle("autocorrect", "Correct spelling", "Fixes typos as you type · Ctrl+Z undoes a correction",
                    "spelling")
        self.toggle("autofill", "Complete words", "Shows the rest of a word · Tab accepts it", "autofill")
        self.toggle("commas", "Add commas", "German and English comma rules", "lines")
        self.toggle("fix_case", "Fix capitalization",
                    "Off: your upper and lower case stays - in corrections, completions and the AI shortcut")
        self.toggle("tab_space", "Space after Tab", "Keep typing right after accepting a completion")
        self.section("Suggestions")
        self.toggle("overlay", "Show suggestions", "The completion next to the cursor")
        self.choice("overlay_style", "Suggestion style", "A card above the word, or grey text after the cursor",
                    CYCLES["overlay_style"])
        self.choice("card_style", "Card look", "From the capsule with the tab key down to only the word",
                    CYCLES["card_style"])
        self.choice("suggest_timing", "Suggestions appear", "Only when you pause for a moment, or with every key",
                    CYCLES["suggest_timing"])
        self.toggle("correction_mark", "Mark corrections", "A fine line under a corrected word, fading in 1.5 s")
        self.choice("style", "English contractions", "Leave them, write casually (I'm) or formally (I am)",
                    CYCLES["style"])
        self.toggle("backspace_undo", "Backspace undoes a correction",
                    "Off: Backspace deletes a character and Ctrl+Z undoes")

    def _page_ai(self):
        from mora.ui.control_center import CYCLES, FOCUSED
        shell = self.shell
        self.section("On this PC", first=True)
        model = self.card("Local model", shell.local_ai_summary(), "sparkle")
        self._updaters.append(lambda: model.set_text(description=shell.local_ai_summary()))
        self.toggle("local_ai", "AI while typing",
                    "A small model on this PC improves completions and corrections · "
                    "switching it on after start takes a restart")
        self.toggle("learn_phrases", "Learn my phrases",
                    "Phrases you write often, encrypted on this PC · see Words")
        if not FOCUSED:
            self.section("Selection tools")
            self.choice("ai_mode", "What the AI may change", "", CYCLES["ai_mode"])
            self.choice("translation_target", "Translate to", "", CYCLES["translation_target"])
        self.section("Improve a selection")
        self.card("Shortcut", f"Select text anywhere and press {shell.hotkey_label('ai_hotkey')}",
                  "keyboard")
        self.note("Everything runs on this PC, the AI included. Nothing you type is sent anywhere.")

    def _page_app(self):
        shell = self.shell
        self.section("Startup", first=True)
        self.toggle("start_with_windows", "Launch at login", "mora starts quietly in the system tray", "power")
        self.toggle("quiet_fullscreen", "Quiet in full screen",
                    "Games, videos and presentations: mora steps aside", "game")
        self.section("Appearance")
        from mora.ui.shell import SHELL_THEMES
        self.choice("shell_theme", "App theme", "The flyout always follows the taskbar", SHELL_THEMES,
                    on_change=lambda _v: self.window.after(10, self._apply_theme))
        self.toggle("notch_tab", "Tab at the top of the screen",
                    "A small island at the top edge that opens the tools")
        self.toggle("notch_activity", "Activity at the top edge",
                    "Briefly shows AI progress, language switches and pauses")
        self.section("Shortcuts")
        for key, title, description in shell.hotkey_rows():
            self.hotkey(key, title, description)
        self.note("Click a shortcut, then press the new keys. Esc keeps the old one, Delete turns it off.")

    def _apply_theme(self):
        page = self.page
        self.rebuild()
        self.select(page)
        self.window.deiconify()

    def _page_words(self):
        shell, c = self.shell, self.colors
        self.section("Your dictionary", first=True)
        row = self.tk.Frame(self.body, bg=c.BG)
        row.pack(fill="x", pady=(0, self.p(8)))
        entry = self.tk.Entry(row, font=self.fonts.body(), bg=c.CONTROL, fg=c.TEXT, insertbackground=c.TEXT,
                              relief="flat", highlightthickness=max(1, self.p(1)),
                              highlightbackground=c.STROKE if c.name == "light" else "#424242",
                              highlightcolor=c.ACCENT)
        entry.pack(side="left", fill="x", expand=True, ipady=self.p(5))

        def add(_event=None):
            word = " ".join(entry.get().split())
            if not word:
                self.notice("Type a word first")
                return
            self._word_action("add", word, f"“{word}” added to your dictionary")

        entry.bind("<Return>", add)
        PillButton(row, "Add word", add, c, self.fonts, c.BG, accent=True, icon=ICON["add"]).pack(
            side="left", padx=(self.p(8), 0))
        try:
            words = sorted(shell.words.dictionary_words, key=str.casefold)
        except Exception:
            words = []
        filter_var = self.tk.StringVar(master=self.window)
        listing = self.tk.Frame(self.body, bg=c.BG)
        if len(words) > 12:
            search = self.tk.Entry(self.body, textvariable=filter_var, font=self.fonts.body(),
                                   bg=c.CONTROL, fg=c.TEXT, insertbackground=c.TEXT, relief="flat",
                                   highlightthickness=max(1, self.p(1)),
                                   highlightbackground=c.STROKE if c.name == "light" else "#424242",
                                   highlightcolor=c.ACCENT)
            search.pack(fill="x", pady=(0, self.p(8)), ipady=self.p(5))
            self._placeholder(search, "Search your words")
        listing.pack(fill="x")

        def fill(*_):
            for child in listing.winfo_children():
                child.destroy()
            needle = filter_var.get().strip().casefold()
            if needle == "search your words":
                needle = ""
            shown = [w for w in words if needle in w.casefold()]
            if not words:
                self._listing_card(listing, "No words yet",
                                   "Words you add, or keep from a correction, appear here")
            for word in shown[:MAX_WORD_ROWS]:
                self._listing_card(listing, word, "", "Remove",
                                   lambda w=word: self._word_action("remove", w, f"“{w}” removed"))
            if len(shown) > MAX_WORD_ROWS:
                self.tk.Label(listing, text=f"and {len(shown) - MAX_WORD_ROWS} more · search to find them",
                              font=self.fonts.caption(), bg=c.BG, fg=c.MUTED, anchor="w").pack(fill="x")

        filter_var.trace_add("write", fill)
        fill()
        self._recent_corrections(limit=3)
        self.section("My phrases")
        self.toggle("learn_phrases", "Learn my phrases",
                    "mora completes phrases you write often · encrypted on this PC",
                    on_change=lambda _v: self.window.after(10, lambda: self.select("words")))
        memory = shell.phrase_memory()
        rows = []
        if memory is not None:
            try:
                rows = memory.phrases()
            except Exception:
                rows = []
        for phrase, count in rows[:MAX_WORD_ROWS]:
            self.action(phrase, f"Used {count} times", "Remove", lambda ph=phrase: self._forget_phrase(ph))
        if rows:
            self.action("Delete all phrases", "Also forgets everything seen only once", "Delete all",
                        self._clear_phrases)
        else:
            self.note("A phrase appears here once you have written it twice."
                      if shell.get("learn_phrases") else "Off: mora keeps no word sequences.")

    def _listing_card(self, parent, title, description="", button=None, command=None):
        card = _Card(self, parent, title, description, min_height=self.p(48))
        card.pack(fill="x", pady=(0, self.p(4)))
        if button:
            card.set_control(PillButton(card, button, command, self.colors, self.fonts, self.colors.CARD,
                                        icon=ICON["delete"]))
        return card

    def _placeholder(self, entry, text):
        c = self.colors

        def show(_e=None):
            if not entry.get():
                entry.insert(0, text)
                entry.configure(fg=c.MUTED)

        def hide(_e=None):
            if entry.get() == text and entry.cget("fg") == c.MUTED:
                entry.delete(0, "end")
                entry.configure(fg=c.TEXT)

        entry.bind("<FocusIn>", hide, add="+")
        entry.bind("<FocusOut>", show, add="+")
        show()

    def _forget_phrase(self, phrase):
        memory = self.shell.phrase_memory()
        if memory is not None:
            memory.forget(phrase)
            self.notice("Phrase removed")
        self.select("words")

    def _clear_phrases(self):
        memory = self.shell.phrase_memory()
        if memory is not None:
            memory.clear()
            self.notice("All phrases deleted")
        self.select("words")

    def _page_about(self):
        shell = self.shell
        from PIL import ImageTk
        from mora.ui.brand import icon_image
        self._about_icon = ImageTk.PhotoImage(icon_image(size=self.p(48)), master=self.window)
        hero = _Card(self, self.body, "mora", f"Version {shell.version} · Autocorrect and autofill for Windows",
                     min_height=self.p(96), title_font=self.fonts.subtitle(), image=self._about_icon)
        hero.pack(fill="x", pady=(0, self.p(4)))
        self.section("Privacy")
        self.card("Everything stays on this PC",
                  "Typing assistance and the AI run locally. mora keeps learned words and counts, "
                  "never your sentences. Password fields are skipped.", "shield")
        self.section("Help")
        self.action("Diagnostics", "Logs and status for a problem report", "Open folder", shell.report,
                    icon="folder")
        self.action("Source code", PROJECT_URL, "Open", self._open_project, icon="link")
        self.card("License", "MIT · free to use, change and share", "info")

    @staticmethod
    def _open_project():
        import webbrowser
        webbrowser.open(PROJECT_URL)


def _language_modes():
    from mora.ui.shell import LANGUAGE_MODES
    return LANGUAGE_MODES
