"""Tray icon with menu.

The menu is deliberately small: on/off, language, the switches for
completion, correction, commas and suggestions - and a status line.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable

import pystray
from PIL import Image

from mora.settings import LANGUAGES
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
) -> pystray.Icon:
    icon: pystray.Icon

    def refresh_icon() -> None:
        icon.icon = _make_icon_image(bool(get_setting("enabled")))

    def toggle_enabled(_icon, _item) -> None:
        set_setting("enabled", not bool(get_setting("enabled")))
        refresh_icon()

    def make_language_item(code: str, label: str) -> pystray.MenuItem:
        def choose(_icon, _item) -> None:
            if get_setting("language") != code:
                set_setting("language", code)
                on_language_change(code)

        return pystray.MenuItem(label, choose, checked=lambda _item, c=code: get_setting("language") == c,
                                radio=True)

    def make_toggle(key: str, label: str) -> pystray.MenuItem:
        def flip(_icon, _item) -> None:
            set_setting(key, not bool(get_setting(key)))

        return pystray.MenuItem(label, flip, checked=lambda _i, k=key: bool(get_setting(k)))

    def quit_action(_icon, _item) -> None:
        on_quit()
        icon.stop()

    def report_action(_icon, _item) -> None:
        if on_report is None:
            return
        try:
            on_report()
        except Exception:
            logging.exception("mora diagnostics folder could not be opened")

    menu = pystray.Menu(
        pystray.MenuItem("Open mora", lambda _i, _it: on_open(), default=True, visible=on_open is not None),
        pystray.MenuItem(lambda _i: "Pause writing assistance" if get_setting("enabled") else "Resume writing assistance",
                         toggle_enabled, default=on_open is None),
        # Quiet mode in full screen (quiet_mode.py): games, videos, presentations.
        make_toggle("quiet_fullscreen", "Quiet while gaming (fullscreen)"),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Report a problem", report_action, visible=on_report is not None),
        pystray.MenuItem("Quit mora", quit_action),
    )

    icon = pystray.Icon("mora", _make_icon_image(bool(get_setting("enabled"))), "mora", menu=menu)
    threading.Thread(target=icon.run, daemon=True, name="tray").start()
    return icon
