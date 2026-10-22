"""Windows 11 (Fluent) look for the tray flyout and the app window.

Colours follow the Windows 11 design tokens (layer, card, stroke, text
primary/secondary) in a light and a dark set; the accent comes from the
system (``win11.accent_colors``). Rounded shapes are drawn with Pillow at four
times the size and reduced - Tk's own canvas draws no smooth curves. Icons use
the system icon font (Segoe Fluent Icons on Windows 11, Segoe MDL2 Assets on
Windows 10), exactly like Windows' own Quick Settings.

Every text reaches 4.5:1 against the surface it sits on (``test_shell``).
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
import tkinter as tk

from PIL import Image, ImageDraw, ImageTk

__all__ = ["Theme", "theme", "contrast", "rounded", "measure", "Fonts", "PillButton", "Switch", "ICON"]

# Glyphs of Segoe Fluent Icons / Segoe MDL2 Assets.
ICON = {
    "settings": "", "pause": "", "play": "", "power": "",
    "globe": "", "pen": "", "check": "", "keyboard": "",
    "info": "", "home": "", "close": "", "game": "",
    "spelling": "", "autofill": "", "lines": "", "language": "",
    "sparkle": "", "book": "", "delete": "", "chevron": "",
    "add": "", "undo": "", "folder": "", "link": "",
    "shield": "", "chart": "",
}


@dataclass(frozen=True)
class Theme:
    name: str
    BG: str            # window / flyout layer
    NAV: str           # navigation pane
    CARD: str          # setting rows, tiles off
    CARD_HOVER: str
    CARD_PRESS: str
    STROKE: str        # card border
    DIVIDER: str
    FOOTER: str        # flyout footer
    TEXT: str
    MUTED: str         # secondary text
    DISABLED: str
    CONTROL: str       # dropdown / button fill
    CONTROL_HOVER: str
    SELECTED: str      # selected navigation item
    ACCENT: str
    ACCENT_HOVER: str
    ON_ACCENT: str
    SWITCH_STROKE: str
    DANGER: str
    FOCUS: str


def _mix(a: str, b: str, amount: float) -> str:
    pa = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    pb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * amount):02X}" for x, y in zip(pa, pb))


def _luminance(color: str) -> float:
    def channel(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


LIGHT = Theme(
    name="light", BG="#F3F3F3", NAV="#F3F3F3", CARD="#FBFBFB", CARD_HOVER="#F6F6F6",
    CARD_PRESS="#F0F0F0", STROKE="#E5E5E5", DIVIDER="#E5E5E5", FOOTER="#EBEBEB",
    TEXT="#1B1B1B", MUTED="#5F5F5F", DISABLED="#8A8A8A", CONTROL="#FDFDFD",
    CONTROL_HOVER="#F4F4F4", SELECTED="#E9E9E9", ACCENT="#005FB8", ACCENT_HOVER="#196EBF",
    ON_ACCENT="#FFFFFF", SWITCH_STROKE="#5F5F5F", DANGER="#C42B1C", FOCUS="#1B1B1B",
)
DARK = Theme(
    name="dark", BG="#202020", NAV="#202020", CARD="#2B2B2B", CARD_HOVER="#323232",
    CARD_PRESS="#272727", STROKE="#1D1D1D", DIVIDER="#3A3A3A", FOOTER="#1C1C1C",
    TEXT="#FFFFFF", MUTED="#C8C8C8", DISABLED="#8F8F8F", CONTROL="#373737",
    CONTROL_HOVER="#3D3D3D", SELECTED="#2D2D2D", ACCENT="#60CDFF", ACCENT_HOVER="#5BBDEA",
    ON_ACCENT="#000000", SWITCH_STROKE="#CFCFCF", DANGER="#FF99A4", FOCUS="#FFFFFF",
)


def theme(mode: str, accent: tuple[str, str] | None = None) -> Theme:
    """The light or dark set with the system accent filled in."""
    base = DARK if mode == "dark" else LIGHT
    if accent is None:
        return base
    color = accent[1] if base is DARK else accent[0]
    # The accent must still carry text: fall back to Windows' default where a
    # personal accent is too pale (light) or too dark (dark) for it.
    if contrast(color, base.CARD) < 3.0:
        return base
    on = "#000000" if contrast("#000000", color) >= contrast("#FFFFFF", color) else "#FFFFFF"
    return replace(base, ACCENT=color, ACCENT_HOVER=_mix(color, base.BG, 0.12), ON_ACCENT=on)


def _rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5)) + (alpha,)


@lru_cache(maxsize=256)
def _rounded(width: int, height: int, radius: int, fill: str, outline: str | None,
             line: int, background: str | None) -> Image.Image:
    ss = 4
    im = Image.new("RGBA", (width * ss, height * ss), _rgba(background) if background else (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    box = (0, 0, width * ss - 1, height * ss - 1)
    if outline and line:
        draw.rounded_rectangle(box, radius=radius * ss, fill=_rgba(outline))
        inset = line * ss
        draw.rounded_rectangle((inset, inset, width * ss - 1 - inset, height * ss - 1 - inset),
                               radius=max(0, (radius - line) * ss), fill=_rgba(fill))
    else:
        draw.rounded_rectangle(box, radius=radius * ss, fill=_rgba(fill))
    return im.resize((width, height), Image.Resampling.LANCZOS)


def rounded(master, width: int, height: int, radius: int, fill: str, outline: str | None = None,
            line: int = 1, background: str | None = None) -> ImageTk.PhotoImage:
    """A smooth rounded rectangle as a Tk image (keep a reference!)."""
    width, height = max(1, int(width)), max(1, int(height))
    radius = max(0, min(int(radius), width // 2, height // 2))
    return ImageTk.PhotoImage(_rounded(width, height, radius, fill, outline, line, background),
                              master=master)


def measure(widget, font, text: str) -> int:
    """Width of ``text`` in pixels without creating a named font."""
    try:
        return int(widget.tk.call("font", "measure", font, text))
    except tk.TclError:
        return 8 * len(text)


class Fonts:
    """Segoe UI Variable in pixel sizes (scaled), the system icon font."""

    def __init__(self, root, scale: float):
        import tkinter.font as tkfont
        self.scale = scale
        try:
            families = set(tkfont.families(root))
        except tk.TclError:
            families = set()
        variable = {"Segoe UI Variable Text", "Segoe UI Variable Display"} <= families
        self.text = "Segoe UI Variable Text" if variable else "Segoe UI"
        self.display = "Segoe UI Variable Display" if variable else "Segoe UI"
        self.semibold = ("Segoe UI Variable Text Semibold" if variable and
                         "Segoe UI Variable Text Semibold" in families else self.text)
        self.display_semibold = ("Segoe UI Variable Display Semibold" if variable and
                                 "Segoe UI Variable Display Semibold" in families else self.display)
        self._semibold_weight = "normal" if self.semibold != self.text else "bold"
        self.icons = ("Segoe Fluent Icons" if "Segoe Fluent Icons" in families
                      else "Segoe MDL2 Assets")

    def px(self, n: float) -> int:
        return max(1, round(n * self.scale))

    def caption(self):
        return (self.text, -self.px(12), "normal")

    def body(self):
        return (self.text, -self.px(14), "normal")

    def body_strong(self):
        return (self.semibold, -self.px(14), self._semibold_weight)

    def subtitle(self):
        return (self.display_semibold, -self.px(20), self._semibold_weight)

    def title(self):
        return (self.display_semibold, -self.px(28), self._semibold_weight)

    def display_big(self):
        return (self.display_semibold, -self.px(32), self._semibold_weight)

    def icon(self, size: float = 16):
        return (self.icons, -self.px(size), "normal")


class PillButton(tk.Canvas):
    """A Windows 11 button: rounded, 1 px stroke, optional icon and chevron.

    ``accent=True`` gives the filled accent button. ``menu`` turns it into a
    drop-down: a list of (label, value) shown as a native popup menu, the
    chosen value goes to ``command(value)``.
    """

    def __init__(self, parent, text: str, command, colors: Theme, fonts: Fonts, bg: str, *,
                 accent: bool = False, icon: str | None = None, menu=None, current=None,
                 min_width: int = 0, danger: bool = False):
        self.colors, self.fonts = colors, fonts
        self.text = text
        self.command = command
        self.accent = accent
        self.danger = danger
        self.icon = icon
        self.menu_items = menu
        self.current = current
        self.min_width = min_width
        self.hover = self.pressed = self.focused = False
        self.h = fonts.px(32)
        super().__init__(parent, height=self.h, width=10, bg=bg, bd=0, highlightthickness=0,
                         takefocus=True, cursor="hand2")
        self._images = []
        self.bind("<Enter>", lambda _e: self._state(hover=True))
        self.bind("<Leave>", lambda _e: self._state(hover=False, pressed=False))
        self.bind("<ButtonPress-1>", lambda _e: self._state(pressed=True))
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<KeyPress-space>", lambda _e: self.invoke())
        self.bind("<KeyPress-Return>", lambda _e: self.invoke())
        self.bind("<FocusIn>", lambda _e: self._state(focused=True))
        self.bind("<FocusOut>", lambda _e: self._state(focused=False))
        self._paint()

    def configure_text(self, text: str, current=None) -> None:
        self.text = text
        if current is not None:
            self.current = current
        self._paint()

    def _state(self, **changes):
        for key, value in changes.items():
            setattr(self, key, value)
        self._paint()

    def _release(self, event):
        inside = 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()
        self._state(pressed=False)
        if inside:
            self.invoke()

    def invoke(self):
        if self.menu_items:
            self._popup()
        elif callable(self.command):
            self.command()
        return "break"

    def _popup(self):
        menu = tk.Menu(self, tearoff=0, font=self.fonts.body())
        choice = tk.StringVar(master=menu, value=str(self.current))
        for label, value in self.menu_items:
            menu.add_radiobutton(label=label, value=str(value), variable=choice,
                                 command=lambda v=value: self.command(v))
        menu._choice = choice          # keep the variable alive with the menu
        try:
            menu.tk_popup(self.winfo_rootx(), self.winfo_rooty() + self.winfo_height())
        finally:
            menu.grab_release()

    def _paint(self):
        c, f = self.colors, self.fonts
        font = f.body()
        text_w = measure(self, font, self.text)
        pad = f.px(12)
        icon_w = f.px(16) + f.px(8) if self.icon else 0
        chevron_w = f.px(12) + f.px(10) if self.menu_items else 0
        width = max(self.min_width, text_w + 2 * pad + icon_w + chevron_w)
        if self.accent:
            fill = c.ACCENT_HOVER if self.hover else c.ACCENT
            outline, ink = None, c.ON_ACCENT
        else:
            fill = c.CARD_PRESS if self.pressed else c.CONTROL_HOVER if self.hover else c.CONTROL
            outline, ink = c.STROKE if c.name == "light" else "#424242", c.TEXT
            if self.danger:
                ink = c.DANGER
        if self.focused:
            outline = c.FOCUS
        self.configure(width=width, height=self.h)
        image = rounded(self, width, self.h, f.px(4), fill, outline, max(1, f.px(1)), self["bg"])
        self._images = [image]
        self.delete("all")
        self.create_image(0, 0, image=image, anchor="nw")
        x = pad
        if self.icon:
            self.create_text(x, self.h // 2, text=self.icon, font=f.icon(14), fill=ink, anchor="w")
            x += icon_w
        self.create_text(x, self.h // 2, text=self.text, font=font, fill=ink, anchor="w")
        if self.menu_items:
            self.create_text(width - pad, self.h // 2 + f.px(1), text=ICON["chevron"],
                             font=f.icon(10), fill=c.MUTED if not self.accent else ink, anchor="e")


class Switch(tk.Canvas):
    """The Windows 11 toggle switch (40 x 20, pill with a knob).

    Off: outlined pill with a small knob in the text colour. On: accent pill
    with the knob in the on-accent colour. Space or a click toggles;
    ``command(value)`` receives the new state.
    """

    def __init__(self, parent, value: bool, command, colors: Theme, scale: float, bg: str):
        self.scale = scale
        self.w, self.h = max(1, round(40 * scale)), max(1, round(20 * scale))
        super().__init__(parent, width=self.w, height=self.h, bg=bg, bd=0,
                         highlightthickness=0, takefocus=True, cursor="hand2")
        self.colors = colors
        self.value = bool(value)
        self.command = command
        self.hover = False
        self.focused = False
        self._image = None
        self.bind("<Button-1>", lambda _e: self.toggle())
        self.bind("<KeyPress-space>", lambda _e: self.toggle())
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.bind("<FocusIn>", lambda _e: self._set_focus(True))
        self.bind("<FocusOut>", lambda _e: self._set_focus(False))
        self._paint()

    def _set_hover(self, hover):
        self.hover = hover
        self._paint()

    def _set_focus(self, focused):
        self.focused = focused
        self._paint()

    def set(self, value: bool) -> None:
        if bool(value) != self.value:
            self.value = bool(value)
            self._paint()

    def toggle(self):
        self.value = not self.value
        self._paint()
        if callable(self.command):
            self.command(self.value)
        return "break"

    def _paint(self):
        c = self.colors
        ss = 4
        w, h = self.w * ss, self.h * ss
        im = Image.new("RGBA", (w, h), _rgba(self["bg"]))
        d = ImageDraw.Draw(im)
        line = max(1, round(self.scale)) * ss
        if self.value:
            fill = c.ACCENT_HOVER if self.hover else c.ACCENT
            d.rounded_rectangle((0, 0, w - 1, h - 1), radius=h // 2, fill=_rgba(fill))
            knob = round(h * (0.7 if self.hover else 0.6))
            cx = w - h // 2
            d.ellipse((cx - knob // 2, h // 2 - knob // 2, cx + knob // 2, h // 2 + knob // 2),
                      fill=_rgba(c.ON_ACCENT))
        else:
            d.rounded_rectangle((0, 0, w - 1, h - 1), radius=h // 2, fill=_rgba(c.SWITCH_STROKE))
            inner = c.CONTROL_HOVER if self.hover else c.CARD
            d.rounded_rectangle((line, line, w - 1 - line, h - 1 - line), radius=h // 2 - line,
                                fill=_rgba(inner))
            knob = round(h * (0.6 if self.hover else 0.5))
            cx = h // 2
            d.ellipse((cx - knob // 2, h // 2 - knob // 2, cx + knob // 2, h // 2 + knob // 2),
                      fill=_rgba(c.SWITCH_STROKE))
        image = im.resize((self.w, self.h), Image.Resampling.LANCZOS)
        self._image = ImageTk.PhotoImage(image, master=self)
        self.delete("all")
        self.create_image(0, 0, image=self._image, anchor="nw")
        if self.focused:
            self.create_rectangle(0, 0, self.w - 1, self.h - 1, outline=c.FOCUS, dash=(1, 1))
