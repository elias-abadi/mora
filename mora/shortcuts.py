"""Central shortcut definitions shared by the hook and the UI.

Ctrl+Alt plus a printable key overlaps with AltGr on many keyboard layouts.
The defaults therefore use function keys: they cannot accidentally type a
character into the active editor. User-recorded combinations are stored as a
small, portable virtual-key description and resolved by the same hook path.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Shortcut:
    vk: int
    ctrl: bool = False
    alt: bool = False
    shift: bool = False
    win: bool = False

    def matches(self, event) -> bool:
        return bool(
            event.down
            and event.vk == self.vk
            and event.ctrl == self.ctrl
            and event.alt == self.alt
            and event.shift == self.shift
            and event.win == self.win
        )


HOTKEY_KEYS = ("tools_hotkey", "ai_hotkey", "translation_hotkey", "toggle_hotkey",
               "calc_hotkey")
MODIFIER_VKS = frozenset({0x10, 0x11, 0x12, 0x5B, 0x5C,
                          0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5})
_CUSTOM = "custom:"
_CTRL, _ALT, _SHIFT, _WIN = 1, 2, 4, 8


# Windows virtual-key codes: F7=0x76 through F11=0x7A.
PRESETS: dict[str, Shortcut | None] = {
    "off": None,
    "ctrl_shift_f7": Shortcut(0x76, ctrl=True, shift=True),
    "ctrl_shift_f8": Shortcut(0x77, ctrl=True, shift=True),
    "ctrl_shift_f9": Shortcut(0x78, ctrl=True, shift=True),
    "ctrl_shift_f10": Shortcut(0x79, ctrl=True, shift=True),
    "ctrl_shift_f11": Shortcut(0x7A, ctrl=True, shift=True),
    "ctrl_alt_space": Shortcut(0x20, ctrl=True, alt=True),
    "ctrl_alt_k": Shortcut(0x4B, ctrl=True, alt=True),
    "ctrl_alt_t": Shortcut(0x54, ctrl=True, alt=True),
}

LABELS = {
    "off": "Off",
    "ctrl_shift_f7": "Ctrl+Shift+F7",
    "ctrl_shift_f8": "Ctrl+Shift+F8",
    "ctrl_shift_f9": "Ctrl+Shift+F9",
    "ctrl_shift_f10": "Ctrl+Shift+F10",
    "ctrl_shift_f11": "Ctrl+Shift+F11",
    "ctrl_alt_space": "Ctrl+Alt+Space",
    "ctrl_alt_k": "Ctrl+Alt+K",
    "ctrl_alt_t": "Ctrl+Alt+T",
}

DEFAULT_KEYS = {
    "tools_hotkey": "ctrl_shift_f8",
    "ai_hotkey": "ctrl_shift_f9",
    "translation_hotkey": "ctrl_shift_f10",
    "toggle_hotkey": "ctrl_shift_f11",
    # Calculate the selected expression (tester request, 23 September 2026).
    "calc_hotkey": "ctrl_shift_f7",
}

# Action-specific alternatives prevent duplicate assignments in the UI.
CHOICES = {
    "tools_hotkey": [
        (LABELS["ctrl_shift_f8"], "ctrl_shift_f8"),
        (LABELS["ctrl_alt_space"], "ctrl_alt_space"),
        (LABELS["off"], "off"),
    ],
    "ai_hotkey": [
        (LABELS["ctrl_shift_f9"], "ctrl_shift_f9"),
        (LABELS["ctrl_alt_k"], "ctrl_alt_k"),
        (LABELS["off"], "off"),
    ],
    "translation_hotkey": [
        (LABELS["ctrl_shift_f10"], "ctrl_shift_f10"),
        (LABELS["ctrl_alt_t"], "ctrl_alt_t"),
        (LABELS["off"], "off"),
    ],
    "toggle_hotkey": [
        (LABELS["ctrl_shift_f11"], "ctrl_shift_f11"),
        (LABELS["off"], "off"),
    ],
    "calc_hotkey": [
        (LABELS["ctrl_shift_f7"], "ctrl_shift_f7"),
        (LABELS["off"], "off"),
    ],
}


def _assignable(shortcut: Shortcut) -> bool:
    """Reject gestures that would swallow ordinary typing.

    A function key is safe on its own. Other keys need Ctrl, Alt or Win;
    Shift alone would otherwise capture normal capital letters.
    """
    if shortcut.vk in MODIFIER_VKS or not 0x08 <= shortcut.vk <= 0xFE:
        return False
    return bool(shortcut.ctrl or shortcut.alt or shortcut.win
                or 0x70 <= shortcut.vk <= 0x87)


def encode(shortcut: Shortcut) -> str:
    """Return the stable value stored in ``settings.json``."""
    if not _assignable(shortcut):
        raise ValueError("Use Ctrl, Alt, Win or a function key for the shortcut")
    modifiers = (_CTRL if shortcut.ctrl else 0) | (_ALT if shortcut.alt else 0)
    modifiers |= (_SHIFT if shortcut.shift else 0) | (_WIN if shortcut.win else 0)
    return f"{_CUSTOM}{shortcut.vk:02X}:{modifiers:X}"


def decode(value) -> Shortcut | None:
    """Resolve presets and recorded values; ``off`` deliberately returns None."""
    if isinstance(value, str) and value in PRESETS:
        return PRESETS[value]
    if not isinstance(value, str) or not value.startswith(_CUSTOM):
        return None
    try:
        vk_text, modifier_text = value[len(_CUSTOM):].split(":", 1)
        vk, modifiers = int(vk_text, 16), int(modifier_text, 16)
    except (TypeError, ValueError):
        return None
    if modifiers & ~0xF:
        return None
    shortcut = Shortcut(vk, ctrl=bool(modifiers & _CTRL),
                        alt=bool(modifiers & _ALT),
                        shift=bool(modifiers & _SHIFT),
                        win=bool(modifiers & _WIN))
    return shortcut if _assignable(shortcut) else None


def capture(vk: int, *, ctrl=False, alt=False, shift=False, win=False) -> str:
    """Validate and encode one gesture captured by the settings UI."""
    return encode(Shortcut(int(vk), bool(ctrl), bool(alt), bool(shift), bool(win)))


def snippet_gesture_problem(shortcut: Shortcut) -> str | None:
    """Why this shortcut is unsuitable for a snippet - or None.

    A snippet shortcut is swallowed; the application never sees it. But Ctrl+key
    or Alt+key alone are the applications' shortcuts (Ctrl+C, Ctrl+V, Alt+F);
    Ctrl+Alt+key is AltGr on the German keyboard and types characters
    (Ctrl+Alt+Q = @, Ctrl+Alt+7 = {). A function key may stand alone; otherwise
    Shift or Win is required.
    """
    if not _assignable(shortcut):
        return "Use Ctrl, Alt, Win or a function key for the shortcut."
    if 0x70 <= shortcut.vk <= 0x87 or shortcut.win:
        return None
    if not (shortcut.ctrl or shortcut.alt):
        return "Add Ctrl or Alt to the key."
    if not shortcut.shift:
        if shortcut.ctrl and shortcut.alt:
            return "Ctrl+Alt types characters on many keyboards – add Shift."
        return "Apps use this shortcut themselves – add Shift."
    return None


def valid_value(setting_key: str, value) -> bool:
    if setting_key not in HOTKEY_KEYS:
        return False
    return value == "off" or decode(value) is not None


def resolve(setting_key: str, value) -> Shortcut | None:
    """Resolve a stored value, falling back safely when it is invalid/missing."""
    chosen = value if valid_value(setting_key, value) else DEFAULT_KEYS[setting_key]
    return decode(chosen)


def _fallback_key_name(vk: int) -> str:
    names = {
        0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x1B: "Esc",
        0x20: "Space", 0x21: "Page Up", 0x22: "Page Down",
        0x23: "End", 0x24: "Home", 0x25: "Left", 0x26: "Up",
        0x27: "Right", 0x28: "Down", 0x2D: "Insert", 0x2E: "Delete",
        0x13: "Pause", 0x6A: "Num *", 0x6B: "Num +", 0x6D: "Num -",
        0x6E: "Num ,", 0x6F: "Num /",
    }
    if vk in names:
        return names[vk]
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        return chr(vk)
    if 0x60 <= vk <= 0x69:
        return f"Num {vk - 0x60}"
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    return f"Key {vk}"


def key_name(vk: int) -> str:
    """Use Windows' localized key name when available, with a stable fallback."""
    # Numpad and Pause keys get fixed short names: Windows returns "- (NUM
    # KEYPAD)" there - too long for the island and the menu.
    if (vk in {0x08, 0x09, 0x0D, 0x13, 0x1B, 0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26,
               0x27, 0x28, 0x2D, 0x2E} or 0x60 <= vk <= 0x6F):
        return _fallback_key_name(vk)
    try:
        import ctypes
        user32 = ctypes.windll.user32
        scan = user32.MapVirtualKeyW(int(vk), 0)
        buffer = ctypes.create_unicode_buffer(64)
        if scan and user32.GetKeyNameTextW(scan << 16, buffer, len(buffer)):
            return buffer.value
    except Exception:
        pass
    return _fallback_key_name(int(vk))


def shortcut_label(shortcut: Shortcut) -> str:
    parts = []
    if shortcut.ctrl:
        parts.append("Ctrl")
    if shortcut.alt:
        parts.append("Alt")
    if shortcut.shift:
        parts.append("Shift")
    if shortcut.win:
        parts.append("Win")
    parts.append(key_name(shortcut.vk))
    return "+".join(parts)


def label(setting_key: str, value) -> str:
    chosen = value if valid_value(setting_key, value) else DEFAULT_KEYS[setting_key]
    if chosen in LABELS:
        return LABELS[chosen]
    shortcut = decode(chosen)
    return shortcut_label(shortcut) if shortcut is not None else LABELS[DEFAULT_KEYS[setting_key]]
