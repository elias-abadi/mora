"""Settings that survive a restart (settings.json in the user data folder).

Deliberately tiny: no dependencies; a broken or missing file simply leads to
the defaults instead of a crash.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from mora import shortcuts
from mora.persistence import atomic_write_bytes, atomic_write_text

LANGUAGES: dict[str, str] = {
    "de": "German",
    "en": "English",
}

DEFAULTS: dict[str, Any] = {
    # English by default. This only applies on the very first start and when
    # settings.json contains something unknown; afterwards what is stored there
    # applies, and while typing `language_guess` detects the language anyway.
    "language": "en",
    # Target language of the deliberate selection translation. It is independent
    # of the automatically detected writing language.
    "translation_target": "en",
    # No letter keys and no AltGr in the defaults: otherwise international
    # keyboard layouts could type characters into the active text field.
    **shortcuts.DEFAULT_KEYS,
    # Detect the language of the running text and switch automatically
    # (language_guess.py). Without that the rules of the selected language run on
    # text in the other one: an English sentence got no comma and no capital "I"
    # because German was selected.
    "auto_language": True,
    "enabled": True,
    # Quiet mode in full screen (games): while a full-screen application is in
    # front, mora removes the keyboard hook and hides the island (quiet_mode.py).
    "quiet_fullscreen": True,
    # `min_prefix`, `caution` and `offers` are not user settings but measured
    # constants in `core.DEFAULTS`. Old settings files may still contain them;
    # they fall through here so that `core` uses its own measured values.
    "autofill": True,
    "autocorrect": True,
    "commas": True,
    # Off: mora never changes capitalisation - not in autocorrection, autofill or the
    # AI revision; the writer's casing stays (keep_case.py).
    "fix_case": True,
    # Backspace right after a correction undoes it (legacy behaviour). Off:
    # Backspace deletes one character, Ctrl+Z undoes (core.Engine.undo).
    "backspace_undo": False,
    # Accepting with Tab adds the space: typing goes on without a second key.
    "tab_space": True,
    "overlay": True,
    # A fine green line under a word mora just corrected, fading out in 1.5 s.
    "correction_mark": True,
    # Learn the user's own recurring phrases (encrypted, on this PC only; a sequence
    # seen once is kept only as a keyed hash). Word sequences need consent: off.
    "learn_phrases": False,
    # "bubble": rounded card above the word showing the whole word (needs no
    # calibration to the target application's font); "inline": ghost text after
    # the caret in the target application's font.
    # The card: grey inline text needs a font estimate per application and showed
    # nothing where that failed (tester, 17 October 2026).
    "overlay_style": "bubble",
    # How much the card says (ui/overlay.CARD_STYLES): "capsule" (word, alternatives,
    # tab key cap), "slim" (smaller, a small arrow for Tab), "minimal" (only the word),
    # "paper" (only the word, light on a light page). Paper since 13 November (user:
    # fewer elements, smaller, more discreet).
    "card_style": "paper",
    # When the card comes: "instant" - with every suggestion (default: after a pause it
    # felt too slow, user, 14 November), "pause" - only once typing rests for a moment
    # (main.Presenter.PAUSE_S).
    "suggest_timing": "instant",
    # Schreibhaltung: "neutral", "informal" (I am -> I'm) oder "formal"
    # (we'll -> we will). See english.EnglishContext.word_edit.
    "style": "neutral",
    # --- Local AI (mora/ai): autofill and autocorrection by a small model on the CPU
    "local_ai": True,
    # Sentence check (archived, ARCHIVE.md): off - mora is autofill and word-level
    # autocorrection; no second model is loaded.
    "sentence_check": False,
    # --- AI for the deliberate selection (ai_improver.py) --------------------
    # Show the revision as a preview first: Enter replaces, Esc keeps the original.
    "ai_preview": True,
    # How far it may intervene: "correct" (errors only), "refine" (also smooth the
    # wording) or "rewrite" (may rephrase freely).
    "ai_mode": "refine",
    # Standard uses the maintained built-in instruction. With "custom" the user's
    # own prompt is used; the stored text is kept when switching back to standard.
    "ai_prompt_mode": "standard",
    "ai_prompt": "",
    "translation_prompt_mode": "standard",
    "translation_prompt": "",
    # Provider and model. Empty means: the environment variable, otherwise the
    # default from `ai_improver`. An OpenAI-compatible API is expected.
    "ai_endpoint": "",
    "ai_model": "",
}

_BOOLEAN_KEYS = {
    "auto_language", "enabled", "autofill", "autocorrect", "commas", "fix_case",
    "tab_space", "overlay", "backspace_undo", "quiet_fullscreen", "local_ai", "sentence_check",
    "correction_mark", "learn_phrases",
}
# Values written by earlier builds, mapped on load.
_LEGACY_VALUES = {
    "ai_mode": {"korrigieren": "correct", "anpassen": "refine", "optimieren": "rewrite"},
}
_TEXT_KEYS = {"ai_prompt", "translation_prompt", "ai_endpoint", "ai_model"}
_ENUMS = {
    "overlay_style": {"bubble", "inline"},
    "card_style": {"capsule", "slim", "minimal", "paper"},
    "suggest_timing": {"pause", "instant"},
    "style": {"neutral", "informal", "formal"},
    "ai_mode": {"correct", "refine", "rewrite"},
    "ai_prompt_mode": {"standard", "custom"},
    "translation_prompt_mode": {"standard", "custom"},
}


class Settings:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()
        self._dirty = False
        self.load_error: str | None = None
        self.recovery_path: Path | None = None
        self._broken_bytes: bytes | None = None
        self._data: dict[str, Any] = dict(DEFAULTS)
        self._load()
        self.save()

    def _load(self) -> None:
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
            self.load_error = f"Settings file is damaged ({exc})."
            self._broken_bytes = raw
            return
        if not isinstance(stored, dict):
            self.load_error = "Unknown settings file format."
            self._broken_bytes = raw
            return
        if isinstance(stored, dict):
            for key in DEFAULTS:
                value = stored.get(key)
                value = _LEGACY_VALUES.get(key, {}).get(value, value) \
                    if isinstance(value, str) else value
                if key in stored and self._valid(key, value):
                    self._data[key] = value
            # Before this choice existed, a non-empty AI prompt always meant "use it".
            # Existing setups keep that behaviour.
            if ("ai_prompt_mode" not in stored
                    and str(stored.get("ai_prompt") or "").strip()):
                self._data["ai_prompt_mode"] = "custom"

    @staticmethod
    def _valid(key: str, value: Any) -> bool:
        if key in _BOOLEAN_KEYS:
            return isinstance(value, bool)
        if key in _TEXT_KEYS:
            return isinstance(value, str)
        if key in ("language", "translation_target"):
            return isinstance(value, str) and value in LANGUAGES
        if key in _ENUMS:
            return isinstance(value, str) and value in _ENUMS[key]
        if key in shortcuts.DEFAULT_KEYS:
            return shortcuts.valid_value(key, value)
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

    def save(self) -> bool:
        # Keep snapshot creation and replacement in the same critical section.
        # A tray click and the UI thread may otherwise persist an older snapshot
        # after a newer one and silently undo the latest setting.
        with self._lock:
            if not self._preserve_broken_file():
                self._dirty = True
                return False
            payload = json.dumps(self._data, ensure_ascii=False, indent=2)
            try:
                atomic_write_text(self.path, payload, durable=True)
            except OSError:
                self._dirty = True
                return False
            self._dirty = False
            return True

    def get(self, key: str) -> Any:
        with self._lock:
            return self._data.get(key, DEFAULTS.get(key))

    def set(self, key: str, value: Any) -> bool:
        with self._lock:
            if self._data.get(key) == value and not self._dirty:
                return True
            self._data[key] = value
            return self.save()
