"""The tray flyout: Windows 11 Quick Settings for mora.

A click on the tray icon opens it right above the icon, anchored to the
taskbar edge of that monitor (``win11.anchor_flyout``), in the theme of the
taskbar. Six tiles switch what matters while typing; the footer opens the app
window or quits. Focus loss, a click elsewhere or Esc closes it.

Why Tk and not a native window: the flyout shares the Tk thread with the rest
of the UI, so it costs no second message loop, no extra dependency and opens
from memory (it is built once, withdrawn, and only re-coloured on show). The
Windows 11 part comes from DWM: rounded corners and the system border on the
popup window. Mica/acrylic is not used - it needs a window that leaves its
client area to DWM, which Tk does not; the flyout uses the solid Fluent layer
colour of the taskbar theme instead.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import time

from mora.ui import fluent, screens, win11
from mora.ui.fluent import ICON

__all__ = ["TrayFlyout", "TILES", "layout"]

WIDTH = 360
PAD = 16
HEADER_H = 28
TILE_H = 48
TILE_GAP = 8
LABEL_GAP = 6
LABEL_H = 16
ROW_GAP = 10
FOOTER_H = 48
COLUMNS = 3
WATCH_MS = 60


@dataclass(frozen=True)
class Tile:
    key: str
    icon: str
    label: str


TILES = (
    Tile("autocorrect", "spelling", "Autocorrect"),
    Tile("autofill", "autofill", "Autofill"),
    Tile("commas", "lines", "Commas"),
    Tile("language_mode", "language", "Language"),
    Tile("quiet_fullscreen", "game", "Quiet in games"),
    Tile("pause", "pause", "Pause"),
)


def layout(scale: float = 1.0) -> dict:
    """Pixel geometry of the flyout at ``scale`` (pure; used by tests)."""
    def p(n):
        return max(1, round(n * scale))
    width = p(WIDTH)
    tile_w = (width - 2 * p(PAD) - (COLUMNS - 1) * p(TILE_GAP)) // COLUMNS
    rows = (len(TILES) + COLUMNS - 1) // COLUMNS
    top = p(PAD) + p(HEADER_H) + p(16)
    cell_h = p(TILE_H) + p(LABEL_GAP) + p(LABEL_H)
    tiles = []
    for index in range(len(TILES)):
        row, column = divmod(index, COLUMNS)
        x = p(PAD) + column * (tile_w + p(TILE_GAP))
        y = top + row * (cell_h + p(ROW_GAP))
        tiles.append((x, y, tile_w, p(TILE_H)))
    footer_top = top + rows * cell_h + (rows - 1) * p(ROW_GAP) + p(16)
    return {"width": width, "height": footer_top + p(FOOTER_H), "tiles": tiles,
            "footer_top": footer_top, "tile_w": tile_w}


class TrayFlyout:
    def __init__(self, shell):
        self.shell = shell
        self.window = None
        self.canvas = None
        self.visible = False
        self.hidden_at = 0.0
        self.hidden_by_focus = False
        self.scale = None
        self.mode = None
        self.colors = None
        self._images = {}
        self._hover = None
        self._focus = None
        self._seen_foreground = False
        self._shown_at = 0.0
        self._foreground_at_show = 0
        self._watch_job = None
        self._hwnd = 0
        self.last_show_ms = None
        # Previews and tests: a fixed theme and scale instead of the system's.
        self.force_mode = None
        self.force_scale = None

    # -- building ----------------------------------------------------------------

    def prepare(self, anchor=None) -> None:
        """Build (or rebuild) for the monitor of ``anchor`` and the taskbar theme."""
        tk = self.shell.tk
        x, y = anchor or win11.cursor_pos()
        scale = self.force_scale or max(1.0, screens.dpi_scale(x, y))
        mode = self.force_mode or win11.system_theme()
        if self.window is not None and scale == self.scale and mode == self.mode:
            return
        self.scale, self.mode = scale, mode
        self.colors = fluent.theme(mode, win11.accent_colors())
        self.fonts = fluent.Fonts(self.shell.root, scale)
        self.geometry = layout(scale)
        if self.window is None:
            self.window = tk.Toplevel(self.shell.root)
            self.window.withdraw()
            self.window.overrideredirect(True)
            self.window.title("mora quick settings")
            try:
                self.window.attributes("-topmost", True)
            except tk.TclError:
                pass
            self.canvas = tk.Canvas(self.window, bd=0, highlightthickness=0, takefocus=True)
            self.canvas.pack(fill="both", expand=True)
            self.window.bind("<Escape>", lambda _e: self.hide())
            self.canvas.bind("<Tab>", lambda _e: self._move_focus(1))
            self.canvas.bind("<Shift-Tab>", lambda _e: self._move_focus(-1))
            self.canvas.bind("<Right>", lambda _e: self._move_focus(1))
            self.canvas.bind("<Left>", lambda _e: self._move_focus(-1))
            self.canvas.bind("<Down>", lambda _e: self._move_focus(COLUMNS))
            self.canvas.bind("<Up>", lambda _e: self._move_focus(-COLUMNS))
            self.canvas.bind("<Return>", lambda _e: self._activate_focus())
            self.canvas.bind("<space>", lambda _e: self._activate_focus())
        g = self.geometry
        self.window.geometry(f"{g['width']}x{g['height']}")
        self.canvas.configure(width=g["width"], height=g["height"], bg=self.colors.BG)
        self._draw()
        self.window.update_idletasks()
        self._hwnd = win11.toplevel_hwnd(self.window)
        win11.style_window(self._hwnd, dark=mode == "dark", corners="round",
                           border="#404040" if mode == "dark" else "#D9D9D9")

    def _p(self, n):
        return max(1, round(n * self.scale))

    def _image(self, kind, w, h, fill, outline=None):
        key = (kind, w, h, fill, outline)
        image = self._images.get(key)
        if image is None:
            image = fluent.rounded(self.canvas, w, h, self._p(4) if kind == "button" else self._p(6),
                                   fill, outline, max(1, self._p(1)), None)
            self._images[key] = image
        return image

    def _draw(self) -> None:
        c, f, g, p = self.colors, self.fonts, self.geometry, self._p
        canvas = self.canvas
        canvas.delete("all")
        self._images.clear()
        width, height = g["width"], g["height"]
        canvas.create_rectangle(0, 0, width, height, fill=c.BG, outline="")
        # Header: the mark, the name, the state.
        from PIL import ImageTk
        from mora.ui.brand import icon_image
        self._mark = ImageTk.PhotoImage(icon_image(size=p(20)), master=canvas)
        mid = p(PAD) + p(HEADER_H) // 2
        canvas.create_image(p(PAD), mid, image=self._mark, anchor="w")
        canvas.create_text(p(PAD) + p(28), mid, text="mora", font=f.body_strong(), fill=c.TEXT, anchor="w")
        canvas.create_text(width - p(PAD), mid, text="", font=f.caption(), fill=c.MUTED, anchor="e",
                           tags=("state",))
        # Tiles.
        for index, (tile, (x, y, w, h)) in enumerate(zip(TILES, g["tiles"])):
            tag = f"tile{index}"
            canvas.create_image(x, y, anchor="nw", tags=(tag, f"{tag}bg"))
            canvas.create_text(x + w // 2, y + h // 2, text=ICON[tile.icon], font=f.icon(16),
                               tags=(tag, f"{tag}icon"))
            canvas.create_text(x + w // 2, y + h + p(LABEL_GAP), text=tile.label, font=f.caption(),
                               fill=c.TEXT, anchor="n", tags=(f"{tag}label",))
            canvas.tag_bind(tag, "<Enter>", lambda _e, i=index: self._set_hover(("tile", i)))
            canvas.tag_bind(tag, "<Leave>", lambda _e: self._set_hover(None))
            canvas.tag_bind(tag, "<ButtonRelease-1>", lambda _e, i=index: self._activate(("tile", i)))
            canvas.itemconfigure(tag, state="normal")
        # Footer: today's numbers, settings and quit.
        top = g["footer_top"]
        canvas.create_rectangle(0, top, width, height, fill=c.FOOTER, outline="")
        canvas.create_line(0, top, width, top, fill=c.DIVIDER)
        canvas.create_text(p(PAD), top + p(FOOTER_H) // 2, text="", font=f.caption(), fill=c.MUTED,
                           anchor="w", tags=("today",))
        size = p(32)
        for index, (name, icon) in enumerate((("settings", "settings"), ("quit", "power"))):
            # Quit sits at the right edge, settings just before it.
            x = width - p(PAD) + p(6) - size - (1 - index) * (size + p(4))
            y = top + (p(FOOTER_H) - size) // 2
            tag = f"foot{name}"
            canvas.create_image(x, y, anchor="nw", tags=(tag, f"{tag}bg"))
            canvas.create_text(x + size // 2, y + size // 2, text=ICON[icon], font=f.icon(16),
                               fill=c.TEXT, tags=(tag,))
            canvas.tag_bind(tag, "<Enter>", lambda _e, n=name: self._set_hover(("foot", n)))
            canvas.tag_bind(tag, "<Leave>", lambda _e: self._set_hover(None))
            canvas.tag_bind(tag, "<ButtonRelease-1>", lambda _e, n=name: self._activate(("foot", n)))
        self.refresh()

    # -- state -------------------------------------------------------------------

    def _tile_state(self, tile: Tile) -> tuple[bool, str, str]:
        """(on, icon, label) of a tile from the current settings."""
        shell = self.shell
        if tile.key == "pause":
            paused = not shell.get("enabled")
            return paused, ICON["play" if paused else "pause"], "Resume" if paused else "Pause"
        if tile.key == "language_mode":
            mode = shell.language_mode()
            code = str(shell.get("language") or "en").upper()
            label = {"auto": f"Auto · {code}", "de": "German", "en": "English"}.get(mode, mode)
            return mode == "auto", ICON[tile.icon], label
        return bool(shell.value(tile.key)), ICON[tile.icon], tile.label

    def refresh(self) -> None:
        if self.canvas is None:
            return
        c, g, canvas = self.colors, self.geometry, self.canvas
        for index, (tile, (x, y, w, h)) in enumerate(zip(TILES, g["tiles"])):
            on, icon, label = self._tile_state(tile)
            hover = self._hover == ("tile", index)
            if on:
                fill, outline, ink = (c.ACCENT_HOVER if hover else c.ACCENT), None, c.ON_ACCENT
            else:
                fill = c.CARD_HOVER if hover else c.CARD
                outline, ink = ("#E0E0E0" if c.name == "light" else "#383838"), c.TEXT
            if self._focus == ("tile", index):
                outline = c.FOCUS
            canvas.itemconfigure(f"tile{index}bg", image=self._image("tile", w, h, fill, outline))
            canvas.itemconfigure(f"tile{index}icon", text=icon, fill=ink)
            canvas.itemconfigure(f"tile{index}label", text=label)
        size = self._p(32)
        for name in ("settings", "quit"):
            hover = self._hover == ("foot", name)
            focused = self._focus == ("foot", name)
            fill = c.CARD_HOVER if hover else c.FOOTER
            canvas.itemconfigure(f"foot{name}bg", image=self._image(
                "button", size, size, fill, c.FOCUS if focused else None))
        state = self.shell.state_text()
        language = self.shell.language_label()
        canvas.itemconfigure("state", text=f"{state} · {language}" if state == "On" else state)
        canvas.itemconfigure("today", text=self._today_text())

    def _today_text(self) -> str:
        try:
            today = self.shell.today()
        except Exception:
            return ""
        fixes, completions = today.get("corrections", 0), today.get("completions", 0)
        if not fixes and not completions:
            return "Nothing to fix yet today"
        parts = []
        if fixes:
            parts.append(f"{fixes} {'fix' if fixes == 1 else 'fixes'}")
        if completions:
            parts.append(f"{completions} {'completion' if completions == 1 else 'completions'}")
        return "Today · " + " · ".join(parts)

    def _set_hover(self, target) -> None:
        if target != self._hover:
            self._hover = target
            self.refresh()

    # -- actions -----------------------------------------------------------------

    def _targets(self):
        return [("tile", i) for i in range(len(TILES))] + [("foot", "settings"), ("foot", "quit")]

    def _move_focus(self, step) -> str:
        targets = self._targets()
        if self._focus not in targets:
            self._focus = targets[0 if step > 0 else -1]
        else:
            index = targets.index(self._focus) + step
            self._focus = targets[max(0, min(len(targets) - 1, index))] if abs(step) > 1 \
                else targets[index % len(targets)]
        self.refresh()
        return "break"

    def _activate_focus(self) -> str:
        if self._focus is not None:
            self._activate(self._focus)
        return "break"

    def _activate(self, target) -> None:
        kind, which = target
        shell = self.shell
        if kind == "foot":
            if which == "settings":
                shell._open_window(None)
            else:
                shell.quit()
            return
        tile = TILES[which]
        if tile.key == "pause":
            shell.change("enabled", not shell.get("enabled"))
        elif tile.key == "language_mode":
            order = ["auto", "de", "en"]
            current = shell.language_mode()
            shell.change("language_mode", order[(order.index(current) + 1) % 3]
                         if current in order else "auto")
        else:
            shell.change(tile.key, not bool(shell.value(tile.key)))
        self.refresh()

    # -- showing -----------------------------------------------------------------

    def _anchor(self):
        """Centre of the tray icon, else the mouse (the click was on the icon)."""
        icon = self.shell.tray_icon
        rect = None
        if icon is not None and getattr(icon, "_hwnd", None):
            rect = win11.notify_icon_rect(icon._hwnd, id(icon))
        if rect is not None:
            return (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
        return win11.cursor_pos()

    def position(self, anchor):
        monitor, work = win11.monitor_and_work_area(*anchor)
        edge, bar = win11.taskbar()
        if bar is not None and not (monitor.left <= (bar.left + bar.right) // 2 < monitor.right
                                    and monitor.top <= (bar.top + bar.bottom) // 2 < monitor.bottom):
            edge, bar = None, None     # the primary taskbar is on another monitor
        g = self.geometry
        return win11.anchor_flyout(anchor, (g["width"], g["height"]), monitor, work, edge, bar,
                                   margin=self._p(12))

    def show(self, *, focus=True) -> None:
        started = time.perf_counter()
        anchor = self._anchor()
        self.prepare(anchor)
        self._hover = None
        self._focus = None
        self.refresh()
        x, y = self.position(anchor)
        g = self.geometry
        self.window.geometry(f"{g['width']}x{g['height']}+{x}+{y}")
        if focus:
            self.window.deiconify()
            self.window.lift()
        else:
            # Previews: visible, but the focus stays where the user is typing.
            win11.show_quietly(self.window)
            self.window.update()
        self.visible = True
        self.hidden_by_focus = False
        self._seen_foreground = False
        self._shown_at = time.monotonic()
        if focus:
            self.window.update_idletasks()
            win11.bring_to_front(self._hwnd)
            self._foreground_at_show = win11.foreground_window()
            self.canvas.focus_force()
            self._watch()
        self.last_show_ms = (time.perf_counter() - started) * 1000
        logging.info("tray flyout shown in %.0f ms", self.last_show_ms)

    def hide(self, *, by_focus=False) -> None:
        if self._watch_job is not None:
            try:
                self.window.after_cancel(self._watch_job)
            except Exception:
                pass
            self._watch_job = None
        if self.window is not None and self.visible:
            self.window.withdraw()
        self.visible = False
        self.hidden_at = time.monotonic()
        self.hidden_by_focus = by_focus

    def _watch(self) -> None:
        """Close on focus loss or a click elsewhere, like Windows' own flyouts."""
        self._watch_job = None
        if not self.visible:
            return
        foreground = win11.foreground_window()
        if foreground == self._hwnd:
            self._seen_foreground = True
        elif self._seen_foreground or (foreground != self._foreground_at_show
                                       and time.monotonic() - self._shown_at > 0.3):
            # Our flyout had the focus and lost it - or Windows refused it the focus
            # and the user has since switched to another window.
            self.hide(by_focus=True)
            return
        if win11.mouse_button_down():
            rect = win11.window_rect(self._hwnd)
            x, y = win11.cursor_pos()
            if rect is not None and not rect.contains(x, y):
                self.hide(by_focus=True)
                return
        self._watch_job = self.window.after(WATCH_MS, self._watch)
