"""Presentation-only workspace: intent search and a live writing status card."""
from mora.ui.palette import Item
from mora.ui.ui_state import ARCHIVED_TOOLS

TOOLS = (
    ("snippets", "Snippets", "Your words, ready to use", "template saved text baustein vorlage"),
    ("ai", "Improve selection", "Fix the selected text · on this PC" if ARCHIVED_TOOLS else "Correct, refine or rewrite",
     "rewrite polish grammar fix correct korrigieren verbessern"),
    ("translate", "Translate selection", "Find the words in another language", "language german english übersetzen sprache"),
    ("calc", "Calculator", "An answer, without switching apps", "calculate math rechnen rechner"),
)


def tool_items(query, enabled):
    words = query.strip().casefold().split()
    return [Item("action", title, subtitle, action="tool:" + key)
            for key, title, subtitle, aliases in TOOLS
            if enabled(key) and all(word in f"{title} {subtitle} {aliases}".casefold()
                                    for word in words)]


class WorkspaceUi:
    def _fill_island_head(self, head):
        """Header of the workspace: state on the left, pause and settings on the right.

        One line instead of logo, wordmark, close button and a separate status line.
        The dot is green like the island's stroke while assistance is running.
        """
        tk = self.tk
        line = tk.Frame(head, bg=self.colors.CARD, height=self.p(30))
        line.pack(fill="x", padx=(self.p(8), self.p(2)))
        line.pack_propagate(False)
        status_line = tk.Frame(line, bg=self.colors.CARD)
        status_line.pack(side="left")
        dot = self.p(8)
        self._workspace_dot = tk.Canvas(status_line, width=dot, height=dot, bg=self.colors.CARD,
                                        highlightthickness=0, bd=0)
        self._workspace_dot.pack(side="left", padx=(0, self.p(7)))
        self._workspace_status = self.label(status_line, "", 10)
        self._workspace_status.pack(side="left")
        self._workspace_detail = self.label(status_line, "", 9, color=self.colors.MUTED)
        self._workspace_detail.pack(side="left", padx=(self.p(6), 0))
        gear_glyph = self._tool_icon_button(line, "settings")
        gear_glyph.pack_forget()
        gear_glyph.pack(side="right")
        self._workspace_pause = tk.Button(
            line, text="", command=self._toggle_workspace_assistance,
            font=self.font(9), bg=self.colors.CARD, fg=self.colors.MUTED,
            activebackground=self.colors.HOVER, activeforeground=self.colors.TEXT,
            relief="flat", bd=0, highlightthickness=0, padx=self.p(6), pady=0,
            cursor="hand2", takefocus=True)
        self._workspace_pause.bind("<FocusIn>", lambda e: e.widget.configure(bg=self.colors.SELECTED))
        self._workspace_pause.bind("<FocusOut>", lambda e: e.widget.configure(bg=self.colors.CARD))
        self._workspace_pause.pack(side="right", padx=(0, self.p(2)))
        self._tooltip(self._workspace_status, "Writing assistance · Tools remain available when paused")
        self._workspace_state = None
        self._update_workspace_status()

    def _fill_field_tools(self, field):
        """Pause and settings at the right end of the search field.

        While assistance runs, only two quiet icons stand there. When paused, the
        pause icon sits on a pill and the placeholder says "Paused" - the only state
        one needs to see.
        """
        gear_glyph = self._tool_icon_button(field, "settings")
        gear_glyph.pack_forget()
        gear_glyph.configure(bg=self.colors.FIELD)
        gear_glyph.pack(side="right", padx=(0, self.p(3)))
        self._workspace_gear = gear_glyph
        self._workspace_pause = None
        # The state as text, for tests and screen readers; visually it shows through
        # the placeholder and the pill around the pause icon.
        self._workspace_status = self.label(field, "", 9, color=self.colors.MUTED)
        self._workspace_dot = None
        self._workspace_detail = None
        self._workspace_state = None
        self._update_workspace_status()

    def _set_pause_key(self, enabled):
        """Pause icon: quiet while assistance runs; on a pill when paused."""
        alt = getattr(self, "_workspace_pause", None)
        if alt is not None and alt.winfo_exists():
            alt.destroy()
        key_activity = self._icon_button(
            self._workspace_gear.master, "power", active=not enabled,
            command=self._toggle_workspace_assistance,
            tooltip=("Pause writing help · Tools stay available" if enabled
                     else "Resume writing help"))
        key_activity.pack_forget()
        key_activity.configure(bg=self.colors.FIELD)
        key_activity.pack(side="right", after=self._workspace_gear)
        self._workspace_pause = key_activity
        hint = getattr(self, "hint", None)
        if hint is not None and hint.winfo_exists() and self.mode == "search":
            if ARCHIVED_TOOLS:
                hint.configure(text="Search settings" if enabled else "Paused \u00b7 Search settings")
            else:
                hint.configure(text="Search tools and snippets" if enabled
                               else "Paused · Search tools")

    def _fill_workspace_status(self, body):
        tk = self.tk
        card = tk.Frame(body, bg=self.colors.CARD, height=self.p(22))
        card.pack(fill="x", padx=self.p(4), pady=(self.p(1), self.p(2)))
        card.pack_propagate(False)
        # Status and language form one statement ("Active · EN · Auto"). The language
        # used to sit at a fixed x position in the middle of the row and hung between
        # the ends depending on font width and scaling.
        status_line = tk.Frame(card, bg=self.colors.CARD)
        status_line.place(x=self.p(2), rely=.5, anchor="w")
        # A dot shows the state without reading: filled = active, ring = paused.
        # Colour is reserved for errors.
        dot = self.p(8)
        self._workspace_dot = tk.Canvas(status_line, width=dot, height=dot, bg=self.colors.CARD,
                                        highlightthickness=0, bd=0)
        self._workspace_dot.pack(side="left", padx=(0, self.p(6)))
        self._workspace_status = self.label(status_line, "", 9, bold=True)
        self._workspace_status.pack(side="left")
        self._workspace_detail = self.label(status_line, "", 8, color=self.colors.MUTED)
        self._workspace_detail.pack(side="left", padx=(self.p(6), 0))
        self._workspace_pause = tk.Button(
            card, text="", command=self._toggle_workspace_assistance,
            font=self.font(9), bg=self.colors.CARD, fg=self.colors.LINK,
            activebackground=self.colors.HOVER, activeforeground=self.colors.LINK,
            relief="flat", bd=0, highlightthickness=0, padx=self.p(3), pady=0,
            cursor="hand2", takefocus=True)
        self._workspace_pause.bind("<FocusIn>", lambda e: e.widget.configure(bg=self.colors.SELECTED))
        self._workspace_pause.bind("<FocusOut>", lambda e: e.widget.configure(bg=self.colors.CARD))
        self._workspace_pause.place(relx=1.0, rely=.5, anchor="e")
        self._tooltip(self._workspace_status, "Writing assistance · Tools remain available when paused")
        self._workspace_state = None
        self._update_workspace_status()

    def _update_workspace_status(self):
        label = getattr(self, "_workspace_status", None)
        if label is None or not label.winfo_exists():
            return
        enabled = bool(self.get("enabled"))
        state = (enabled, self.get("language"), bool(self.get("auto_language")))
        if state == self._workspace_state:
            return
        self._workspace_state = state
        if getattr(self, "_workspace_detail", None) is None:
            # Search field form: only show "Paused", and the button says what a click does.
            label.configure(text="Active" if enabled else "Paused")
            gear = getattr(self, "_workspace_gear", None)
            if gear is not None and gear.winfo_exists():
                self._set_pause_key(enabled)
            return
        label.configure(text="Active" if enabled else "Paused",
                        fg=self.colors.TEXT if enabled else self.colors.MUTED)
        dot = getattr(self, "_workspace_dot", None)
        if dot is not None and dot.winfo_exists():
            dot.delete("all")
            n, rand = self.p(8), max(1, self.p(1))
            color = self.colors.SWITCH_ON if enabled else self.colors.MUTED
            dot.create_oval(rand, rand, n - rand, n - rand, width=rand,
                            outline=color, fill=color if enabled else "")
        language = "EN" if self.get("language") == "en" else "DE"
        detail = f"{language} · Auto" if self.get("auto_language") else language
        self._workspace_detail.configure(text=detail)
        self._workspace_pause.configure(text="Pause" if enabled else "Resume")

    def _toggle_workspace_assistance(self):
        self._change("enabled", not bool(self.get("enabled")))
        self._update_workspace_status()

    def _shortcut_rows(self):
        """Rows with an Alt digit: everything except the recent corrections before them.

        Corrections come and go; if they got digits, "Alt 1" would sometimes be
        snippets and sometimes "Keep ...". The digits stay fixed.
        """
        return [i for i, item in enumerate(self.items)
                if not (item.action or "").startswith("keep:")]

    def _workspace_quick_action(self, index):
        rows = self._shortcut_rows() if self.mode == "search" else []
        if 0 <= index < len(rows):
            self.selected = rows[index]
            self._activate_selected()
        return "break"

    def _workspace_row(self, inner, item, index, bg):
        """Use existing cached glyphs; no per-frame images or extra animation loops."""
        kind, _, icon_name = (item.action or "").partition(":")
        if kind == "keep":
            icon_name = "undo"
        elif kind in ("toggle", "cycle", "hotkey", "text"):
            # Switches on the focused home (ControlCenter.HOME_SWITCHES) and settings
            # found by its search.
            icon_name = {"autofill": "keyboard", "autocorrect": "pen", "local_ai": "ai",
                         "sentence_check": "book"}.get(icon_name, "settings")
        elif kind in ("settings_page", "words"):
            icon_name = "book" if icon_name in ("words", "uncertain", "dictionary") else "settings"
        elif icon_name not in ("snippets", "ai", "translate", "calc"):
            # A pinned snippet is content, not a tool: with the "Snippets" icon it looked
            # like a second entry for it.
            icon_name = "star" if item.snippet_id else "search"
        glyph = self.tk.Label(inner, image=self.icon(icon_name, self.colors.TEXT), bg=bg)
        glyph.pack(side="left", padx=(0, self.p(8)))
        copied = bool(item.snippet_id and getattr(self, "_copied_snippet", None) == item.snippet_id)
        if kind == "keep":
            # On the right stands what mora made of it - the row then reads "Keep kinderen
            # ... Kindern".
            badge_text = "→ " + item.subtitle.split("“", 1)[-1].split("”", 1)[0]
        else:
            rows = self._shortcut_rows()
            number = rows.index(index) + 1 if index in rows else 0
            badge_text = "Copied" if copied else (f"Alt {number}" if 0 < number <= 9 else "")
        if badge_text.startswith("Alt "):
            # A key cap like "tab" in the bubble.
            badge = self.tk.Label(inner, image=self._keycap(badge_text, bg), bg=bg, bd=0)
        else:
            badge = self.label(inner, badge_text, 8, color=self.colors.MUTED)
        badge.configure(bg=bg)
        badge.pack(side="right", padx=(self.p(5), self.p(1)))
        text = self.tk.Frame(inner, bg=bg)
        text.pack(side="left", fill="both", expand=True)
        return text, [glyph, badge, text]

    def _keycap(self, text, reason=None):
        """Small pill with a shortcut - the same shape as "tab" in the bubble.

        The fill sits one step above the row background so the cap stays visible on
        the selected row too.
        """
        reason = reason or self.colors.CARD
        fill = self._mix_color(reason, self.colors.TEXT, .09)
        key = ("kappe", text, fill, self.colors.MUTED, self.scale)
        photo = self.icon_photos.get(key)
        if photo is None:
            from PIL import Image, ImageDraw, ImageTk
            from mora.ui import notch_render
            font = notch_render._font(self.p(10), False)
            h = self.p(17)
            w = int(font.getlength(text)) + h
            ss = 4
            upper_value = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
            ImageDraw.Draw(upper_value).rounded_rectangle((0, 0, w * ss - 1, h * ss - 1),
                                                    radius=self.p(5) * ss,
                                                    fill=fill)
            picture = upper_value.resize((w, h), Image.Resampling.LANCZOS)
            # Centred on the capital letters like the island and the bubble.
            ImageDraw.Draw(picture).text((w / 2, notch_render.base_line(0, h, font)), text,
                                      font=font, fill=self.colors.MUTED, anchor="ms")
            photo = ImageTk.PhotoImage(picture, master=self.root)
            self.icon_photos[key] = photo
        return photo
