"""Keep every test away from the real user profile."""
import os
import tempfile

# Settings, snippets, the personal model and logs normally live in
# %LOCALAPPDATA%\mora. Tests get a throw-away folder instead.
os.environ.setdefault("MORA_DATA_DIR", tempfile.mkdtemp(prefix="mora-test-"))
# The archived tools (ARCHIVE.md) still have code, and their tests keep it honest
# until it is removed.
os.environ.setdefault("MORA_ARCHIVED_TOOLS", "1")

# The typing tests build key events for German text with the keyboard layout
# of this thread (VkKeyScanW). A US layout, as on CI runners, has no key for
# "ü" and the letter would silently vanish. Load German (Germany) for the
# test process so the results do not depend on the machine's layout.
if os.name == "nt":
    import ctypes
    _layout = ctypes.windll.user32.LoadKeyboardLayoutW("00000407", 0x00000001)  # KLF_ACTIVATE
    if _layout:
        ctypes.windll.user32.ActivateKeyboardLayout(_layout, 0)

import sys
from pathlib import Path

# Test modules share fixtures by importing each other (``from test_win import
# engine``); make that work regardless of the working directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
