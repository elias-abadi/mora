"""Tray icon: a click opens the quick settings flyout, a right-click a menu.

Left click (the icon's default action) calls ``on_flyout`` - the Windows 11
style flyout in ``flyout.py``. The right-click menu stays small and native:
open the app window, pause, report a problem, quit. Without ``on_flyout``
(tests, a failed flyout) a click opens the app window instead.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable

import pystray
from PIL import Image

from mora.ui.brand import icon_image


def _make_icon_image(active: bool) -> Image.Image:
    return icon_image(active)


def start_tray(
    get_setting: Callable[[str], object],
    set_setting: Callable[[str, object], None],
    on_language_change: Callable[[str], None],
    get_status: Callable[[], str],
    on_quit: Callable[[], None],
    on_open: Callable[[], None] | None = None,
    on_report: Callable[[], None] | None = None,
    on_flyout: Callable[[], None] | None = None,
) -> pystray.Icon:
    icon: pystray.Icon

    def refresh_icon() -> None:
        icon.icon = _make_icon_image(bool(get_setting("enabled")))

    def toggle_enabled(_icon, _item) -> None:
        set_setting("enabled", not bool(get_setting("enabled")))
        refresh_icon()

    def guarded(action, what):
        def run(_icon=None, _item=None) -> None:
            if action is None:
                return
            try:
                action()
            except Exception:
                logging.exception("mora tray: %s failed", what)
        return run

    def quit_action(_icon, _item) -> None:
        on_quit()
        icon.stop()

    click = on_flyout or on_open
    menu = pystray.Menu(
        # The default item is what a left click does; hidden, the menu shows "Open mora".
        pystray.MenuItem("Quick settings", guarded(click, "click"), default=True, visible=False),
        pystray.MenuItem("Open mora", guarded(on_open, "open"), visible=on_open is not None),
        pystray.MenuItem(lambda _i: "Pause writing assistance" if get_setting("enabled")
                         else "Resume writing assistance", toggle_enabled),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Report a problem", guarded(on_report, "report"), visible=on_report is not None),
        pystray.MenuItem("Quit mora", quit_action),
    )

    def title() -> str:
        return "mora" if get_setting("enabled") else "mora · paused"

    icon = pystray.Icon("mora", _make_icon_image(bool(get_setting("enabled"))), title(), menu=menu)
    threading.Thread(target=icon.run, daemon=True, name="tray").start()
    return icon
