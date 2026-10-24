"""The preview of the shortcut revision: before -> after, Enter replaces, Esc keeps.

The revision runs for a few seconds on the CPU, so the card appears at once
("Improving...") next to the text and fills in when the model is done. It
shows the revised text with the changes marked in place - removed words
struck through, new words tinted - so one look tells what the model did.

It never takes the focus: the selection stays where it is in the application,
and Enter/Esc reach the card through the keyboard hook while it is open
(hook.TypingAssistant.modal_keys). Any other key closes it and goes on to the
application. A click on its buttons works too; replacing restores the focus
(tool_bridge.replace_selection).
"""
from __future__ import annotations

import difflib
import logging
import re
import time
from typing import Callable, Optional

from mora.ui import fluent, screens, win11

__all__ = ["RevisionPreview", "diff_runs"]

WIDTH = 520
PAD = 16
MAX_LINES = 14
THINKING = "Thinking"
_TOKEN = re.compile(r"\s+|[^\W_]+(?:['’][^\W_]+)*|[^\w\s]|_")


def diff_runs(before: str, after: str) -> list[tuple[str, str]]:
    """`after` with `before`'s removed words in it: [(text, "same"|"new"|"gone")].

    Word level, spaces kept as they are in `after`; a replaced word shows the old
    one struck through right before the new one, as an editor would mark it.
    """
    a, b = _TOKEN.findall(before), _TOKEN.findall(after)
    runs: list[tuple[str, str]] = []

    def add(text: str, kind: str) -> None:
        if not text:
            return
        if runs and runs[-1][1] == kind:
            runs[-1] = (runs[-1][0] + text, kind)
        else:
            runs.append((text, kind))

    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag == "equal":
            add("".join(b[j1:j2]), "same")
            continue
        gone = "".join(a[i1:i2]).strip()
        new = "".join(b[j1:j2])
        if gone and gone != new.strip():
            # the space after a struck word belongs to it: without the struck runs
            # the card reads exactly as the revised text
            add(gone + (" " if new.strip() else ""), "gone")
        if new.strip() or not gone:
            add(new, "new" if new.strip() else "same")
        elif new:
            add(new, "same")
    return runs


def wrapped_lines(text: str, measure: Callable[[str], int], width: int) -> int:
    """Lines `text` takes when wrapped at word boundaries to `width` pixels."""
    total = 0
    for para in text.split("\n"):
        line, lines = "", 1
        for word in re.findall(r"\S+\s*", para):
            if line and measure((line + word).rstrip()) > width:
                lines, line = lines + 1, word
            else:
                line += word
        total += lines
    return total


class RevisionPreview:
    def __init__(self, root, tk_module) -> None:
        self.root, self.tk = root, tk_module
        self.window = None
        self.text = None
        self.visible = False
        self._accept: Optional[Callable[[], None]] = None
        self._cancel: Optional[Callable[[], None]] = None
        self.state = "hidden"            # hidden | working | result | message
        self.on_visible: Optional[Callable[[bool], None]] = None
        self._started = 0.0
        self._ticking = False

    # -- building ----------------------------------------------------------------

    def _build(self, anchor: tuple[int, int]) -> None:
        tk = self.tk
        x, y = anchor
        self.scale = max(1.0, screens.dpi_scale(x, y))
        self.mode = win11.apps_theme()
        self.colors = c = fluent.theme(self.mode, win11.accent_colors())
        self.fonts = f = fluent.Fonts(self.root, self.scale)
        p = f.px
        if self.window is not None:
            self.window.destroy()
        w = self.window = tk.Toplevel(self.root)
        w.withdraw()
        w.overrideredirect(True)
        w.title("mora revision")
        try:
            w.attributes("-topmost", True)
        except tk.TclError:
            pass
        w.configure(bg=c.BG)
        frame = tk.Frame(w, bg=c.BG, padx=p(PAD), pady=p(12))
        frame.pack(fill="both", expand=True)
        head = tk.Frame(frame, bg=c.BG)
        head.pack(fill="x")
        tk.Label(head, text=fluent.ICON["sparkle"], font=f.icon(14), fg=c.ACCENT, bg=c.BG).pack(side="left")
        self.title = tk.Label(head, text="", font=f.body_strong(), fg=c.TEXT, bg=c.BG)
        self.title.pack(side="left", padx=(p(8), 0))
        self.note = tk.Label(head, text="", font=f.caption(), fg=c.MUTED, bg=c.BG)
        self.note.pack(side="right")
        # the working state's sign of life: a segment gliding along a hairline
        self.bar = tk.Canvas(frame, height=p(3), bg=c.DIVIDER, highlightthickness=0, bd=0)
        self.bar.pack(fill="x", pady=(p(10), 0))
        self.text = tk.Text(frame, wrap="word", font=f.body(), fg=c.TEXT, bg=c.CARD, relief="flat",
                            bd=0, highlightthickness=1, highlightbackground=c.DIVIDER, padx=p(12), pady=p(10),
                            width=1, height=1, cursor="arrow", takefocus=False,
                            spacing1=p(2), spacing3=p(2))
        self.text.pack(fill="both", expand=True, pady=(p(10), p(12)))
        green = "#1E3A2A" if self.mode == "dark" else "#DDF3E4"
        self.text.tag_configure("new", background=green)
        self.text.tag_configure("gone", foreground=c.DANGER, overstrike=True)
        self.text.tag_configure("muted", foreground=c.MUTED)
        self.buttons = tk.Frame(frame, bg=c.BG)
        self.buttons.pack(fill="x")
        self.width = p(WIDTH)

    def _place(self, anchor: tuple[int, int], below: int) -> None:
        """Under the line of text at `anchor`, inside that monitor's work area."""
        w = self.window
        w.update_idletasks()
        width, height = self.width, w.winfo_reqheight()
        _monitor, work = win11.monitor_and_work_area(*anchor)
        x = min(max(work.left + 8, anchor[0] - width // 3), work.right - width - 8)
        y = anchor[1] + below + self.fonts.px(8)
        if y + height > work.bottom - 8:          # no room below: above the line
            y = max(work.top + 8, anchor[1] - height - self.fonts.px(8))
        w.geometry(f"{width}x{height}+{int(x)}+{int(y)}")

    def _fill(self, runs: list[tuple[str, str]]) -> None:
        t = self.text
        t.configure(state="normal")
        t.delete("1.0", "end")
        for text, kind in runs:
            t.insert("end", text, () if kind == "same" else (kind,))
        t.configure(state="disabled")
        # Width in characters of "0" and height in wrapped lines, measured with the
        # font: the window is not mapped yet, so Tk cannot count display lines.
        import tkinter.font as tkfont
        font = tkfont.Font(root=self.root, font=self.fonts.body())
        inner = self.width - 2 * self.fonts.px(PAD) - 2 * self.fonts.px(12) - 4
        t.configure(width=max(10, inner // max(1, font.measure("0"))),
                    height=max(1, min(MAX_LINES, wrapped_lines("".join(r[0] for r in runs), font.measure, inner))))

    def _set_buttons(self, items: list[tuple[str, Callable[[], None], bool]]) -> None:
        for child in self.buttons.winfo_children():
            child.destroy()
        for label, command, accent in reversed(items):
            fluent.PillButton(self.buttons, label, command, self.colors, self.fonts, self.colors.BG,
                              accent=accent, min_width=self.fonts.px(96)).pack(side="right", padx=(self.fonts.px(8), 0))

    def _show(self) -> None:
        w = self.window
        w.update_idletasks()
        win11.show_quietly(w)
        try:
            win11.style_window(win11.toplevel_hwnd(w), dark=self.mode == "dark", corners="round",
                               border="#404040" if self.mode == "dark" else "#D9D9D9")
        except Exception:
            logging.debug("preview style failed", exc_info=True)
        if not self.visible:
            self.visible = True
            if self.on_visible:
                self.on_visible(True)

    # -- the three states --------------------------------------------------------

    def working(self, original: str, anchor: tuple[int, int], below: int, on_cancel: Callable[[], None]) -> None:
        """Shown the moment the shortcut is pressed - `original` may still be empty while
        the selection is read (then `reading` fills it in)."""
        self._build(anchor)
        self.anchor, self.below = anchor, below
        self._accept, self._cancel = None, on_cancel
        self.state = "working"
        self._started = time.monotonic()
        self.title.configure(text=THINKING)
        self.note.configure(text="Esc to cancel")
        self._fill([(original or "Reading the selection…", "muted")])
        self._set_buttons([("Cancel", self.cancel, False)])
        self._place(anchor, below)
        self._show()
        if not self._ticking:
            self._ticking = True
            self._tick()

    def reading(self, original: str) -> None:
        """The selection arrived while the card already works."""
        if self.window is None or self.state != "working":
            return
        self._fill([(original, "muted")])
        self._place(self.anchor, self.below)

    # One glide of the bar in ms, and the frame interval.
    GLIDE_MS = 1100
    TICK_MS = 33

    def _tick(self) -> None:
        """While working: the gliding segment, "Thinking" with its dots, the seconds."""
        if self.state != "working" or self.window is None:
            self._ticking = False
            try:
                if self.window is not None:
                    self.bar.delete("all")
            except Exception:
                pass
            return
        ms = (time.monotonic() - self._started) * 1000
        try:
            width = max(1, self.bar.winfo_width())
            seg = width // 4
            t = (ms % self.GLIDE_MS) / self.GLIDE_MS
            t = t * t * (3 - 2 * t)                     # ease in and out
            x = -seg + t * (width + seg)
            self.bar.delete("all")
            self.bar.create_rectangle(x, 0, x + seg, self.bar.winfo_height(),
                                      fill=self.colors.ACCENT, width=0)
            dots = int(ms // 400) % 4
            self.title.configure(text=THINKING + "." * dots)
            seconds = int(ms // 1000)
            self.note.configure(text=f"{seconds} s · Esc to cancel" if seconds else "Esc to cancel")
        except Exception:
            logging.debug("preview tick failed", exc_info=True)
        self.root.after(self.TICK_MS, self._tick)

    def result(self, original: str, revised: str, on_accept: Callable[[], None],
               on_cancel: Callable[[], None], changed: str = "") -> None:
        if self.window is None or self.state == "hidden":
            return
        self._accept, self._cancel = on_accept, on_cancel
        self.state = "result"
        self.bar.delete("all")
        self.title.configure(text="Suggested revision")
        self.note.configure(text=changed)
        self._fill(diff_runs(original, revised))
        self._set_buttons([("Keep original", self.cancel, False), ("Replace  ⏎", self.accept, True)])
        self._place(self.anchor, self.below)
        self._show()

    def message(self, title: str, detail: str = "") -> None:
        """Nothing to replace (no change needed, refused, failed): shown briefly."""
        if self.window is None:
            return
        self._accept, self._cancel = None, None
        self.state = "message"
        self.bar.delete("all")
        self.title.configure(text=title)
        self.note.configure(text="")
        if detail:
            self._fill([(detail, "muted")])
        else:
            self.text.pack_forget()
        self._set_buttons([("Close", self.hide, False)])
        self._place(self.anchor, self.below)
        self._show()
        self.root.after(2600, lambda: self.state == "message" and self.hide())

    # -- keys and buttons ----------------------------------------------------------

    def key(self, what: str) -> None:
        """From the hook (through the UI thread): "accept", "cancel" or "other"."""
        if what == "accept" and self.state == "result":
            self.accept()
        elif what == "accept" and self.state == "message":
            self.hide()
        elif what in ("cancel", "other"):
            self.cancel()

    def accept(self) -> None:
        action = self._accept
        self.hide()
        if action:
            action()

    def cancel(self) -> None:
        action = self._cancel
        self.hide()
        if action:
            action()

    def hide(self) -> None:
        self._accept = self._cancel = None
        self.state = "hidden"
        if self.window is not None:
            try:
                self.window.withdraw()
            except Exception:
                pass
        if self.visible:
            self.visible = False
            if self.on_visible:
                self.on_visible(False)
