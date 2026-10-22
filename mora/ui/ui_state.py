"""UI memory: where the bubble sits and whether it is visible.

A file of its own (``ui_state.json``) so that ``settings.json`` stays
untouched - it only holds the settings the typing engine reads. An unreadable
file leads to the defaults; it contains nothing that could be lost except a
window position.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from mora.persistence import atomic_write_bytes, atomic_write_text

__all__ = ["UiState", "DEFAULTS"]

# Archived tools (ARCHIVE.md): off, and an old "on" in a stored profile does not
# bring them back. MORA_ARCHIVED_TOOLS=1 keeps them available - the tests of
# their code use it until the code itself is removed.
ARCHIVED_TOOLS = (frozenset() if os.environ.get("MORA_ARCHIVED_TOOLS") == "1"
                  else frozenset({"snippets_enabled", "calculator_enabled", "translation_enabled"}))

DEFAULTS: dict[str, Any] = {
    "uncertain_underline": True,
    "snippets_enabled": "snippets_enabled" not in ARCHIVED_TOOLS,
    "calculator_enabled": "calculator_enabled" not in ARCHIVED_TOOLS,
    "ai_enabled": True,
    "translation_enabled": "translation_enabled" not in ARCHIVED_TOOLS,
    "onboarding_complete": False,
    "theme": "light",
    # The UI offers two ways to reach the tools: the island, or none (shortcut
    # only). "context" and "edge" stay valid values so their code and tests are
    # kept; a stored old value is migrated in ControlCenter.__init__.
    "access_mode": "notch",  # notch | keyboard (| context | edge, not offered)
    "bubble_visible": True,
    # The live island: last correction, AI progress, language switch
    # (notch_live.py). Only with access "notch".
    "notch_activity": True,
    # The dot sits next to the input. Placing it by hand pins it; it then stays
    # until this is switched on again.
    "bubble_follow": False,
    # None = place at the bottom right on first start.
    "bubble_x": None,
    "bubble_y": None,
    # Tray flyout + app window (shell.py): theme of the app window, and whether the
    # one-time move away from the island as the way in has happened.
    "shell_theme": "system",
    "shell_v2": False,
}

_BOOLEAN_KEYS = {
    "uncertain_underline", "snippets_enabled", "calculator_enabled",
    "ai_enabled", "translation_enabled", "bubble_visible", "bubble_follow", "notch_activity",
    "onboarding_complete", "shell_v2",
}
_ENUMS = {
    "theme": {"light", "dark"},
    "access_mode": {"context", "edge", "notch", "keyboard"},
    "shell_theme": {"system", "light", "dark"},
}
_COORDINATES = {"bubble_x", "bubble_y"}


class UiState:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._dirty = False
        self.load_error: str | None = None
        self.recovery_path: Path | None = None
        self._broken_bytes: bytes | None = None
        self._data: dict[str, Any] = dict(DEFAULTS)
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return
        except OSError as exc:
            self.load_error = str(exc)
            return
        try:
            stored = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
            self.load_error = f"UI state file is damaged ({exc})."
            self._broken_bytes = raw
            return
        if not isinstance(stored, dict):
            self.load_error = "Unknown UI state file format."
            self._broken_bytes = raw
            return
        for key in DEFAULTS:
            if key in ARCHIVED_TOOLS:
                continue        # archived: an old "on" in the file must not bring them back
            if key in stored and self._valid(key, stored[key]):
                self._data[key] = stored[key]

    @staticmethod
    def _valid(key: str, value: Any) -> bool:
        if key in _BOOLEAN_KEYS:
            return isinstance(value, bool)
        if key in _ENUMS:
            return isinstance(value, str) and value in _ENUMS[key]
        if key in _COORDINATES:
            return value is None or (isinstance(value, int) and not isinstance(value, bool))
        return True

    def _preserve_broken_file(self) -> bool:
        if self._broken_bytes is None:
            return True
        backup = self.path.with_suffix(self.path.suffix + ".broken")
        number = 1
        while backup.exists():
            backup = self.path.with_suffix(self.path.suffix + f".broken.{number}")
            number += 1
        try:
            atomic_write_bytes(backup, self._broken_bytes)
        except OSError:
            return False
        self.recovery_path = backup
        self._broken_bytes = None
        return True

    def get(self, key: str) -> Any:
        with self._lock:
            return self._data.get(key, DEFAULTS.get(key))

    def set(self, key: str, value: Any) -> bool:
        with self._lock:
            if self._data.get(key) == value and not self._dirty:
                return True
            self._data[key] = value
            payload = json.dumps(self._data, ensure_ascii=False, indent=2)
            if not self._preserve_broken_file():
                self._dirty = True
                return False
            try:
                atomic_write_text(self.path, payload)
            except OSError:
                self._dirty = True
                return False
            self._dirty = False
            return True
