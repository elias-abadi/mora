"""Native Tk controls sharing mora's quiet visual language."""
import tkinter as tk
import math
import time

from PIL import ImageTk

from mora.ui import glyphs
from mora.ui.appearance import LIGHT


def style_window_chrome(window, dark=False):
    """Match native Windows title bars to the dialog's appearance, if supported."""
    try:
        import ctypes
        from ctypes import wintypes
        window.update_idletasks()
        user = ctypes.windll.user32
        user.GetParent.argtypes = [wintypes.HWND]
        user.GetParent.restype = wintypes.HWND
        handle = user.GetParent(window.winfo_id()) or window.winfo_id()
        set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
        set_attribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        value = ctypes.c_int(bool(dark))
        set_attribute(handle, 20, ctypes.byref(value), ctypes.sizeof(value))
        from mora.ui.appearance import palette
        colors = palette("dark" if dark else "light")
        for attribute, color in ((35, colors.CARD), (36, colors.TEXT)):
            red, green, blue = (int(color[i:i+2], 16) for i in (1, 3, 5))
            value = ctypes.c_uint32(red | green << 8 | blue << 16)
            set_attribute(handle, attribute, ctypes.byref(value), ctypes.sizeof(value))
    except (AttributeError, OSError):
        pass  # Native light chrome remains usable on older Windows versions.


def motion_allowed():
    """Honor Windows' client-area animation preference without changing it."""
    try:
        import ctypes
        enabled = ctypes.c_int(1)
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return bool(enabled.value)
    except (AttributeError, OSError):
        pass
    return True


class ImageFeedback:
    """Immediate button states using only the three existing images."""

    def __init__(self, widget, normal, hover, pressed, animate=True):
        self.widget = widget
        self.job = None  # No per-button animation timer.
        self.inside, self.focused, self.down = False, False, False
        self._shown = None
        self.update_images(normal, hover, pressed)
        for event, callback in (("<Enter>", lambda e: self.state(inside=True)),
                                ("<Leave>", lambda e: self.state(inside=False, down=False)),
                                ("<FocusIn>", lambda e: self.state(focused=True)),
                                ("<FocusOut>", lambda e: self.state(focused=False, down=False)),
                                ("<ButtonPress-1>", lambda e: self.state(down=True)),
                                ("<ButtonRelease-1>", lambda e: self.state(down=False))):
            widget.bind(event, callback, add="+")

    def update_images(self, normal, hover, pressed):
        self.normal, self.hover, self.pressed = normal, hover, pressed
        self.state()

    def state(self, **values):
        for key, value in values.items():
            setattr(self, key, value)
        image = self.pressed if self.down else (self.hover if self.inside or self.focused else self.normal)
        if image is not self._shown:
            self.widget.configure(image=image)
            self._shown = image


class RowFeedback:
    """One hit area across a row's labels; leaving cancels a pressed action."""

    def __init__(self, row, widgets, *, paint, normal, hover, pressed, command):
        self.row, self.paint = row, paint
        self.normal, self.hover, self.pressed = normal, hover, pressed
        self.command, self.armed = command, False
        self._shown = normal
        for widget in widgets:
            widget.configure(cursor="hand2")
            widget.bind("<Enter>", self.enter, add="+")
            widget.bind("<Leave>", self.leave, add="+")
            widget.bind("<ButtonPress-1>", self.press, add="+")
            widget.bind("<ButtonRelease-1>", self.release, add="+")

    def inside(self, event):
        x = event.x_root - self.row.winfo_rootx()
        y = event.y_root - self.row.winfo_rooty()
        return 0 <= x < self.row.winfo_width() and 0 <= y < self.row.winfo_height()

    def show(self, color):
        if color != self._shown:
            self.paint(color)
            self._shown = color

    def enter(self, event):
        self.show(self.pressed if self.armed else self.hover)

    def leave(self, event):
        if not self.inside(event):
            self.armed = False
            self.show(self.normal)

    def press(self, event):
        self.armed = self.inside(event)
        if self.armed:
            self.show(self.pressed)

    def release(self, event):
        invoke = self.armed and self.inside(event)
        self.armed = False
        self.show(self.hover if self.inside(event) else self.normal)
        if invoke:
            self.command()


def ellipsize(label, text):
    """Fit to actual available pixels, preserving the full string for resizing."""
    from tkinter.font import Font
    font = Font(root=label, font=label.cget("font"))
    label.full_text = text

    def fit(event):
        available = max(0, event.width - 2 * int(label.cget("padx")))
        result = text
        if font.measure(text) > available:
            lo, hi = 0, len(text)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if font.measure(text[:mid] + "…") <= available:
                    lo = mid
                else:
                    hi = mid - 1
            result = text[:lo].rstrip() + "…" if font.measure("…") <= available else ""
        if label.cget("text") != result:
            label.configure(text=result)

    label.bind("<Configure>", fit, add="+")


class ActivityRibbon(tk.Canvas):
    """Indeterminate activity, then a drawn confirmation; owns its timer."""

    def __init__(self, parent, *, scale=1, colors=LIGHT, animate=True):
        super().__init__(parent, height=round(38 * scale), bg=colors.CARD,
                         highlightthickness=0, bd=0)
        self.colors, self.scale, self.animate = colors, scale, animate
        self.job = None
        self.completed = False
        self.started = time.perf_counter()
        s, c = scale, colors
        self.create_oval(0, 3*s, 32*s, 35*s, fill=c.SELECTED, outline="")
        self._arc = self.create_arc(8*s, 11*s, 24*s, 27*s, extent=255,
                                    outline=c.ACCENT, width=2*s, style="arc")
        self._track = self.create_line(0, 0, 0, 0, fill=c.BORDER, width=3*s, capstyle="round")
        self._segment = self.create_line(0, 0, 0, 0, fill=c.ACCENT, width=3*s, capstyle="round")
        self._check = self.create_line(0, 0, 0, 0, fill=c.ACCENT, width=2*s,
                                      capstyle="round", joinstyle="round", state="hidden")
        self._width = None
        self.bind("<Destroy>", self._dispose)
        self.bind("<Configure>", lambda e: self._paint())
        self._tick()

    def _dispose(self, event=None):
        if event is not None and event.widget is not self:
            return
        if self.job is not None:
            self.after_cancel(self.job)
            self.job = None

    def complete(self):
        self._dispose()
        self.completed = True
        self.itemconfigure(self._arc, state="hidden")
        self.itemconfigure(self._segment, state="hidden")
        self.itemconfigure(self._check, state="normal")
        self.itemconfigure(self._track, fill=self.colors.ACCENT)
        self.started = time.perf_counter()
        self._tick()

    def _paint(self):
        s = self.scale
        elapsed = time.perf_counter() - self.started
        w = max(80 * s, self.winfo_width())
        y = 19 * s
        if w != self._width:
            self.coords(self._track, 45*s, y, w-3*s, y)
            self._width = w
        if self.completed:
            t = min(1, elapsed / .24) if self.animate else 1
            points = [(10*s, 19*s), (14*s, 23*s), (23*s, 14*s)]
            a, b, d = points
            middle = (a[0]+(b[0]-a[0])*min(1,t*3), a[1]+(b[1]-a[1])*min(1,t*3))
            end = (b[0]+(d[0]-b[0])*max(0,(t-1/3)*1.5), b[1]+(d[1]-b[1])*max(0,(t-1/3)*1.5))
            self.coords(self._check, *(a+middle+(end if t > 1/3 else middle)))
        else:
            angle = elapsed * 160 if self.animate else 45
            self.itemconfigure(self._arc, start=-angle)
            travel = max(0, w-78*s)
            x = 45*s + travel * ((math.sin(elapsed*2.5)+1)/2 if self.animate else .5)
            self.coords(self._segment, x, y, x+30*s, y)

    def _tick(self):
        self.job = None
        self._paint()
        if self.animate and (not self.completed or time.perf_counter()-self.started < .24):
            self.job = self.after(33, self._tick)


class SlimScrollbar(tk.Canvas):
    """Rounded thumb with paging, dragging and the standard set/get contract."""

    def __init__(self, parent, command, scale=1, colors=LIGHT):
        super().__init__(parent, width=round(10 * scale), bg=colors.CARD,
                         bd=0, highlightthickness=0, cursor="hand2")
        self.colors = colors
        self._paint_key = None
        self._thumb_item = None
        self.command = command
        self.scale = scale
        self.first, self.last = 0.0, 1.0
        self.hover = False
        self.drag = None
        self.bind("<Configure>", self._paint)
        self.bind("<Enter>", lambda e: self._hover(True))
        self.bind("<Leave>", lambda e: self._hover(False))
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", lambda e: setattr(self, "drag", None))
        self.bind("<MouseWheel>", lambda e: self.command("scroll", -e.delta / 120.0, "units"))

    def set(self, first, last):
        self.first, self.last = float(first), float(last)
        self._paint()

    def get(self):
        return self.first, self.last

    def _geometry(self):
        track = max(1, self.winfo_height() - 8)
        thumb = min(track, max(round(28 * self.scale), round(track * (self.last - self.first))))
        travel = track - thumb
        top = 4 + travel * self.first / max(.0001, 1 - (self.last - self.first))
        return top, thumb, travel

    def _paint(self, _=None):
        top, height, _ = self._geometry()
        width = max(3, round((6 if self.hover else 4) * self.scale))
        key = (width, max(1, int(height)), self.hover)
        if key != self._paint_key:
            self.photo = ImageTk.PhotoImage(glyphs.pill(key[0], key[1],
                                           self.colors.MUTED if self.hover else self.colors.BORDER), master=self)
            self._paint_key = key
            if self._thumb_item is None:
                self._thumb_item = self.create_image(0, 0, anchor="n", image=self.photo)
            else:
                self.itemconfigure(self._thumb_item, image=self.photo)
        self.coords(self._thumb_item, self.winfo_width() / 2, top)

    def _hover(self, value):
        self.hover = value
        self._paint()

    def _press(self, event):
        top, height, _ = self._geometry()
        if top <= event.y <= top + height:
            self.drag = (event.y, self.first)
        else:
            self.command("scroll", -1 if event.y < top else 1, "pages")

    def _motion(self, event):
        if self.drag is None:
            return
        _, _, travel = self._geometry()
        first = self.drag[1] + (event.y - self.drag[0]) / max(1, travel) * (1 - self.last + self.first)
        self.command("moveto", str(max(0, min(1, first))))
